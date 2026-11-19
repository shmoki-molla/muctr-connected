BEGIN;
CREATE TABLE IF NOT EXISTS achievement_document_deletions (
    document_id UUID PRIMARY KEY,
    student_id UUID NOT NULL,
    deleted_by UUID NOT NULL REFERENCES auth_users(id) ON DELETE RESTRICT,
    reason TEXT NOT NULL CHECK(length(trim(reason))>0),
    deleted_at TIMESTAMPTZ NOT NULL DEFAULT now(),
    FOREIGN KEY(document_id,student_id) REFERENCES recommendation_documents(id,student_id) ON DELETE RESTRICT
);
DROP TRIGGER IF EXISTS achievement_document_deletion_guard ON achievement_document_deletions;
CREATE TRIGGER achievement_document_deletion_guard BEFORE UPDATE OR DELETE ON achievement_document_deletions
FOR EACH ROW EXECUTE FUNCTION guard_achievement_audit();

-- Preserve the previous fingerprint for every student without a deletion.
CREATE OR REPLACE FUNCTION student_achievement_fingerprint(target UUID) RETURNS TEXT LANGUAGE SQL STABLE AS $$
    SELECT md5(jsonb_build_object(
      'achievements',(SELECT COALESCE(jsonb_agg(jsonb_build_array(a.id,v.id,v.status) ORDER BY a.id),'[]'::jsonb)
        FROM achievements a JOIN LATERAL(SELECT id,status FROM achievement_versions WHERE achievement_id=a.id ORDER BY version DESC LIMIT 1)v ON true
        WHERE a.student_id=target AND a.merged_into_id IS NULL AND NOT EXISTS(
          SELECT 1 FROM achievement_document_links l JOIN achievement_document_deletions dd ON dd.document_id=l.document_id WHERE l.achievement_id=a.id)),
      'documents',(SELECT COALESCE(jsonb_agg(jsonb_build_array(d.id,d.sha256,d.storage_status) ORDER BY d.id),'[]'::jsonb)
        FROM recommendation_documents d WHERE d.student_id=target AND d.purpose='achievement'
        AND NOT EXISTS(SELECT 1 FROM achievement_document_deletions dd WHERE dd.document_id=d.id))
    )::text)
$$;
COMMIT;
