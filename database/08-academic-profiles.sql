BEGIN;
CREATE TABLE IF NOT EXISTS academic_profiles (
    id UUID PRIMARY KEY DEFAULT gen_random_uuid(),
    student_id UUID NOT NULL REFERENCES students(id) ON DELETE RESTRICT,
    created_at TIMESTAMPTZ NOT NULL DEFAULT now(),
    UNIQUE(id,student_id)
);
ALTER TABLE academic_profile_versions ADD COLUMN IF NOT EXISTS profile_id UUID;
ALTER TABLE academic_profile_versions ADD COLUMN IF NOT EXISTS faculty TEXT;
ALTER TABLE academic_profile_versions ADD COLUMN IF NOT EXISTS group_name TEXT;
ALTER TABLE academic_profile_versions ADD COLUMN IF NOT EXISTS change_reason TEXT NOT NULL DEFAULT 'Initial academic profile';
ALTER TABLE academic_profile_versions ALTER COLUMN average_grade TYPE NUMERIC(7,3);
ALTER TABLE academic_profile_versions ALTER COLUMN grade_scale_max TYPE NUMERIC(7,3);
DO $$ DECLARE item RECORD; new_id UUID; BEGIN
    FOR item IN SELECT DISTINCT student_id,valid_from,valid_to FROM academic_profile_versions WHERE profile_id IS NULL LOOP
        INSERT INTO academic_profiles(student_id) VALUES(item.student_id) RETURNING id INTO new_id;
        UPDATE academic_profile_versions SET profile_id=new_id WHERE profile_id IS NULL AND student_id=item.student_id
            AND valid_from=item.valid_from AND valid_to IS NOT DISTINCT FROM item.valid_to;
    END LOOP;
    IF NOT EXISTS(SELECT 1 FROM pg_constraint WHERE conrelid='academic_profile_versions'::regclass AND conname='academic_profile_family_fk') THEN
        ALTER TABLE academic_profile_versions ADD CONSTRAINT academic_profile_family_fk
            FOREIGN KEY(profile_id,student_id) REFERENCES academic_profiles(id,student_id) ON DELETE RESTRICT;
    END IF;
END $$;
ALTER TABLE academic_profile_versions ALTER COLUMN profile_id SET NOT NULL;
CREATE INDEX IF NOT EXISTS academic_profile_latest_idx ON academic_profile_versions(profile_id,version DESC);

CREATE TABLE IF NOT EXISTS academic_profile_attestations (
    profile_version_id UUID PRIMARY KEY REFERENCES academic_profile_versions(id) ON DELETE RESTRICT,
    achievement_fingerprint TEXT NOT NULL,
    reviewed_by UUID NOT NULL REFERENCES auth_users(id) ON DELETE RESTRICT,
    reviewed_at TIMESTAMPTZ NOT NULL DEFAULT now()
);

CREATE OR REPLACE FUNCTION guard_academic_profile_version() RETURNS trigger LANGUAGE plpgsql AS $$
BEGIN
    IF TG_OP='INSERT' THEN
        IF NEW.profile_id IS NULL THEN
            INSERT INTO academic_profiles(student_id) VALUES(NEW.student_id) RETURNING id INTO NEW.profile_id;
        END IF;
        RETURN NEW;
    END IF;
    IF TG_OP='DELETE' THEN RAISE EXCEPTION 'Profile history cannot be deleted' USING ERRCODE='23514'; END IF;
    IF (to_jsonb(NEW)-ARRAY['status','reviewed_by','reviewed_at','review_comment']) IS DISTINCT FROM
       (to_jsonb(OLD)-ARRAY['status','reviewed_by','reviewed_at','review_comment']) THEN
        RAISE EXCEPTION 'Create a new profile version to edit content' USING ERRCODE='23514';
    END IF;
    IF NOT ((OLD.status='draft' AND NEW.status='pending_review')
        OR (OLD.status='pending_review' AND NEW.status IN ('confirmed','needs_changes','rejected'))
        OR (OLD.status='confirmed' AND NEW.status='revoked')) THEN
        RAISE EXCEPTION 'Invalid profile status transition' USING ERRCODE='23514';
    END IF;
    RETURN NEW;
END $$;
DROP TRIGGER IF EXISTS academic_profile_version_guard ON academic_profile_versions;
CREATE TRIGGER academic_profile_version_guard BEFORE INSERT OR UPDATE OR DELETE ON academic_profile_versions
FOR EACH ROW EXECUTE FUNCTION guard_academic_profile_version();

CREATE OR REPLACE FUNCTION guard_academic_profile_evidence() RETURNS trigger LANGUAGE plpgsql AS $$
DECLARE target_status TEXT; BEGIN
    IF TG_OP<>'INSERT' THEN RAISE EXCEPTION 'Profile evidence is immutable' USING ERRCODE='23514'; END IF;
    SELECT status INTO target_status FROM academic_profile_versions WHERE id=NEW.profile_version_id;
    IF target_status<>'draft' THEN RAISE EXCEPTION 'Evidence requires a draft profile' USING ERRCODE='23514'; END IF;
    RETURN NEW;
END $$;
DROP TRIGGER IF EXISTS academic_profile_evidence_guard ON academic_profile_evidence;
CREATE TRIGGER academic_profile_evidence_guard BEFORE INSERT OR UPDATE OR DELETE ON academic_profile_evidence
FOR EACH ROW EXECUTE FUNCTION guard_academic_profile_evidence();
DROP TRIGGER IF EXISTS academic_profile_attestation_guard ON academic_profile_attestations;
CREATE TRIGGER academic_profile_attestation_guard BEFORE UPDATE OR DELETE ON academic_profile_attestations
FOR EACH ROW EXECUTE FUNCTION guard_achievement_audit();

-- An inventory fingerprint is a change detector, not a cryptographic signature.
CREATE OR REPLACE FUNCTION student_achievement_fingerprint(target UUID) RETURNS TEXT LANGUAGE SQL STABLE AS $$
    SELECT md5(jsonb_build_object(
      'achievements',(SELECT COALESCE(jsonb_agg(jsonb_build_array(a.id,v.id,v.status) ORDER BY a.id),'[]'::jsonb)
        FROM achievements a JOIN LATERAL(SELECT id,status FROM achievement_versions WHERE achievement_id=a.id ORDER BY version DESC LIMIT 1)v ON true
        WHERE a.student_id=target AND a.merged_into_id IS NULL),
      'documents',(SELECT COALESCE(jsonb_agg(jsonb_build_array(d.id,d.sha256,d.storage_status) ORDER BY d.id),'[]'::jsonb)
        FROM recommendation_documents d WHERE d.student_id=target AND d.purpose='achievement')
    )::text)
$$;
COMMIT;
