BEGIN;

-- End already scheduled automatic retries. Let in-flight attempts finish under the new limit.
UPDATE processing_jobs j
SET status = CASE WHEN j.status = 'queued' AND j.attempts > 0 THEN 'failed' ELSE j.status END,
    finished_at = CASE WHEN j.status = 'queued' AND j.attempts > 0 THEN now() ELSE j.finished_at END,
    max_attempts = GREATEST(j.attempts, 1)
FROM recommendation_documents d
WHERE j.document_id = d.id
  AND d.purpose = 'achievement'
  AND j.kind IN ('extract_document', 'extract_achievement')
  AND j.status IN ('queued', 'running');

COMMIT;
