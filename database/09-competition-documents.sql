BEGIN;
ALTER TABLE competition_versions ADD COLUMN IF NOT EXISTS change_reason TEXT NOT NULL DEFAULT 'Initial competition version';
ALTER TABLE competitions ADD COLUMN IF NOT EXISTS published_version_id UUID;
CREATE UNIQUE INDEX IF NOT EXISTS competition_versions_identity_idx ON competition_versions(id,competition_id);
DO $$ BEGIN
    IF NOT EXISTS(SELECT 1 FROM pg_constraint WHERE conrelid='competitions'::regclass AND conname='competition_published_version_fk') THEN
        ALTER TABLE competitions ADD CONSTRAINT competition_published_version_fk
            FOREIGN KEY(published_version_id,id) REFERENCES competition_versions(id,competition_id) ON DELETE RESTRICT;
    END IF;
END $$;
CREATE UNIQUE INDEX IF NOT EXISTS competition_one_regulations_idx ON competition_documents(competition_version_id) WHERE role='regulations';
CREATE INDEX IF NOT EXISTS competition_documents_document_idx ON competition_documents(document_id);

CREATE OR REPLACE FUNCTION guard_competition_version() RETURNS trigger LANGUAGE plpgsql AS $$
BEGIN
    IF TG_OP='DELETE' THEN RAISE EXCEPTION 'Competition history cannot be deleted' USING ERRCODE='23514'; END IF;
    IF (to_jsonb(NEW)-ARRAY['status','reviewed_by','reviewed_at']) IS DISTINCT FROM
       (to_jsonb(OLD)-ARRAY['status','reviewed_by','reviewed_at']) THEN
        RAISE EXCEPTION 'Create a new competition version to edit content' USING ERRCODE='23514';
    END IF;
    IF NOT ((OLD.status='draft' AND NEW.status IN ('needs_review','withdrawn'))
        OR (OLD.status='needs_review' AND NEW.status IN ('published','withdrawn'))
        OR (OLD.status='published' AND NEW.status='withdrawn')) THEN
        RAISE EXCEPTION 'Invalid competition status transition' USING ERRCODE='23514';
    END IF;
    RETURN NEW;
END $$;
DROP TRIGGER IF EXISTS competition_version_guard ON competition_versions;
CREATE TRIGGER competition_version_guard BEFORE UPDATE OR DELETE ON competition_versions FOR EACH ROW EXECUTE FUNCTION guard_competition_version();

CREATE OR REPLACE FUNCTION guard_competition_document() RETURNS trigger LANGUAGE plpgsql AS $$
DECLARE target_status TEXT; doc_purpose TEXT; doc_status TEXT; owner_id UUID; BEGIN
    IF TG_OP<>'INSERT' THEN RAISE EXCEPTION 'Competition document snapshots are immutable' USING ERRCODE='23514'; END IF;
    SELECT status INTO target_status FROM competition_versions WHERE id=NEW.competition_version_id;
    SELECT purpose,storage_status,student_id INTO doc_purpose,doc_status,owner_id FROM recommendation_documents WHERE id=NEW.document_id;
    IF target_status<>'draft' OR doc_purpose<>'competition' OR doc_status<>'ready' OR owner_id IS NOT NULL THEN
        RAISE EXCEPTION 'Competition documents require a draft and ready competition source' USING ERRCODE='23514';
    END IF;
    RETURN NEW;
END $$;
DROP TRIGGER IF EXISTS competition_document_guard ON competition_documents;
CREATE TRIGGER competition_document_guard BEFORE INSERT OR UPDATE OR DELETE ON competition_documents FOR EACH ROW EXECUTE FUNCTION guard_competition_document();

CREATE OR REPLACE FUNCTION guard_competition_publication() RETURNS trigger LANGUAGE plpgsql AS $$
BEGIN
    IF NEW.published_version_id IS NOT NULL AND NOT EXISTS(SELECT 1 FROM competition_versions
        WHERE id=NEW.published_version_id AND competition_id=NEW.id AND status='published') THEN
        RAISE EXCEPTION 'Only a published version can be exposed to students' USING ERRCODE='23514';
    END IF;
    RETURN NEW;
END $$;
DROP TRIGGER IF EXISTS competition_publication_guard ON competitions;
CREATE TRIGGER competition_publication_guard BEFORE INSERT OR UPDATE ON competitions FOR EACH ROW EXECUTE FUNCTION guard_competition_publication();
COMMIT;
