BEGIN;
ALTER TABLE achievements ADD COLUMN IF NOT EXISTS merged_into_id UUID;
DO $$ BEGIN
    IF NOT EXISTS (SELECT 1 FROM pg_constraint WHERE conrelid='achievements'::regclass AND conname='achievements_merge_owner_fk') THEN
        ALTER TABLE achievements ADD CONSTRAINT achievements_merge_owner_fk
            FOREIGN KEY (merged_into_id,student_id) REFERENCES achievements(id,student_id) ON DELETE RESTRICT;
        ALTER TABLE achievements ADD CONSTRAINT achievements_not_self_merged CHECK (merged_into_id IS DISTINCT FROM id);
    END IF;
END $$;
ALTER TABLE achievement_versions ADD COLUMN IF NOT EXISTS kind TEXT;
UPDATE achievement_versions v SET kind=a.kind FROM achievements a WHERE a.id=v.achievement_id AND v.kind IS NULL;
ALTER TABLE achievement_versions ALTER COLUMN kind SET NOT NULL;

CREATE TABLE IF NOT EXISTS achievement_document_links (
    document_id UUID PRIMARY KEY,
    student_id UUID NOT NULL,
    achievement_id UUID NOT NULL,
    FOREIGN KEY (document_id,student_id) REFERENCES recommendation_documents(id,student_id) ON DELETE RESTRICT,
    FOREIGN KEY (achievement_id,student_id) REFERENCES achievements(id,student_id) ON DELETE RESTRICT
);
INSERT INTO achievement_document_links(document_id,student_id,achievement_id)
SELECT DISTINCT ON (i.document_id) i.document_id,i.student_id,v.achievement_id
FROM achievement_imports i JOIN achievement_versions v ON v.id=i.achievement_version_id
ORDER BY i.document_id,i.created_at,i.id ON CONFLICT(document_id) DO NOTHING;

CREATE TABLE IF NOT EXISTS achievement_duplicate_decisions (
    version_a_id UUID NOT NULL,
    version_b_id UUID NOT NULL,
    student_id UUID NOT NULL,
    decision TEXT NOT NULL CHECK (decision IN ('distinct','merged')),
    reviewed_by UUID NOT NULL REFERENCES auth_users(id) ON DELETE RESTRICT,
    reason TEXT NOT NULL CHECK (length(trim(reason)) > 0),
    created_at TIMESTAMPTZ NOT NULL DEFAULT now(),
    PRIMARY KEY (version_a_id,version_b_id),
    CHECK (version_a_id < version_b_id),
    FOREIGN KEY (version_a_id,student_id) REFERENCES achievement_versions(id,student_id) ON DELETE RESTRICT,
    FOREIGN KEY (version_b_id,student_id) REFERENCES achievement_versions(id,student_id) ON DELETE RESTRICT
);

CREATE OR REPLACE FUNCTION guard_achievement_version() RETURNS trigger LANGUAGE plpgsql AS $$
BEGIN
    IF TG_OP='INSERT' THEN
        IF NEW.kind IS NULL THEN SELECT kind INTO NEW.kind FROM achievements WHERE id=NEW.achievement_id; END IF;
        IF NEW.kind NOT IN ('publication','academic','olympiad','project','social','sport','other') THEN
            RAISE EXCEPTION 'Invalid achievement kind' USING ERRCODE='23514';
        END IF;
        RETURN NEW;
    END IF;
    IF TG_OP='DELETE' THEN RAISE EXCEPTION 'Achievement history cannot be deleted' USING ERRCODE='23514'; END IF;
    IF (to_jsonb(NEW)-ARRAY['status','reviewed_by','reviewed_at','review_comment']) IS DISTINCT FROM
       (to_jsonb(OLD)-ARRAY['status','reviewed_by','reviewed_at','review_comment']) THEN
        RAISE EXCEPTION 'Create a new achievement version to edit content' USING ERRCODE='23514';
    END IF;
    IF NOT ((OLD.status='draft' AND NEW.status='pending_review')
        OR (OLD.status='pending_review' AND NEW.status IN ('confirmed','needs_changes','rejected'))
        OR (OLD.status='confirmed' AND NEW.status='revoked')) THEN
        RAISE EXCEPTION 'Invalid achievement status transition' USING ERRCODE='23514';
    END IF;
    RETURN NEW;
END $$;
DROP TRIGGER IF EXISTS achievement_version_guard ON achievement_versions;
CREATE TRIGGER achievement_version_guard BEFORE INSERT OR UPDATE OR DELETE ON achievement_versions
FOR EACH ROW EXECUTE FUNCTION guard_achievement_version();

CREATE OR REPLACE FUNCTION guard_achievement_attachment() RETURNS trigger LANGUAGE plpgsql AS $$
DECLARE target_status TEXT; target_kind TEXT;
BEGIN
    IF TG_OP <> 'INSERT' THEN RAISE EXCEPTION 'Achievement attachments are immutable' USING ERRCODE='23514'; END IF;
    SELECT status,kind INTO target_status,target_kind FROM achievement_versions WHERE id=NEW.achievement_version_id;
    IF target_status <> 'draft' THEN RAISE EXCEPTION 'Attachments require a draft version' USING ERRCODE='23514'; END IF;
    IF TG_TABLE_NAME='publication_details' AND target_kind <> 'publication' THEN
        RAISE EXCEPTION 'Publication fields require publication kind' USING ERRCODE='23514';
    END IF;
    RETURN NEW;
END $$;
DROP TRIGGER IF EXISTS publication_details_guard ON publication_details;
CREATE TRIGGER publication_details_guard BEFORE INSERT OR UPDATE OR DELETE ON publication_details FOR EACH ROW EXECUTE FUNCTION guard_achievement_attachment();
DROP TRIGGER IF EXISTS achievement_evidence_guard ON achievement_evidence;
CREATE TRIGGER achievement_evidence_guard BEFORE INSERT OR UPDATE OR DELETE ON achievement_evidence FOR EACH ROW EXECUTE FUNCTION guard_achievement_attachment();

CREATE OR REPLACE FUNCTION guard_achievement_audit() RETURNS trigger LANGUAGE plpgsql AS $$
BEGIN
    RAISE EXCEPTION 'Audit history is append only' USING ERRCODE='23514';
END $$;
DROP TRIGGER IF EXISTS recommendation_audit_guard ON recommendation_audit_events;
CREATE TRIGGER recommendation_audit_guard BEFORE UPDATE OR DELETE ON recommendation_audit_events FOR EACH ROW EXECUTE FUNCTION guard_achievement_audit();
DROP TRIGGER IF EXISTS duplicate_decisions_guard ON achievement_duplicate_decisions;
CREATE TRIGGER duplicate_decisions_guard BEFORE UPDATE OR DELETE ON achievement_duplicate_decisions FOR EACH ROW EXECUTE FUNCTION guard_achievement_audit();
COMMIT;
