BEGIN;
ALTER TABLE achievement_document_deletions ADD COLUMN IF NOT EXISTS retained_for_history BOOLEAN NOT NULL DEFAULT false;
CREATE TABLE IF NOT EXISTS competition_deletions (
 competition_id UUID PRIMARY KEY REFERENCES competitions(id) ON DELETE RESTRICT,
 deleted_by UUID NOT NULL REFERENCES auth_users(id) ON DELETE RESTRICT,
 reason TEXT NOT NULL CHECK(length(trim(reason))>0),
 deleted_at TIMESTAMPTZ NOT NULL DEFAULT now()
);
DROP TRIGGER IF EXISTS competition_deletion_guard ON competition_deletions;
CREATE TRIGGER competition_deletion_guard BEFORE UPDATE OR DELETE ON competition_deletions
FOR EACH ROW EXECUTE FUNCTION guard_achievement_audit();
COMMIT;
