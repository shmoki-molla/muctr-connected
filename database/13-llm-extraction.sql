BEGIN;

ALTER TABLE competition_extractions ADD COLUMN IF NOT EXISTS requirement_items JSONB NOT NULL
    DEFAULT '[]'::jsonb CHECK (jsonb_typeof(requirement_items) = 'array');
ALTER TABLE competition_versions ADD COLUMN IF NOT EXISTS requirement_items JSONB NOT NULL
    DEFAULT '[]'::jsonb CHECK (jsonb_typeof(requirement_items) = 'array');

-- Retire only unfinished jobs for the known previous parsers. Keep old results and reviewed revisions.
WITH retired AS (
    UPDATE processing_jobs
       SET status='failed',finished_at=now(),locked_at=NULL,locked_by=NULL,
           last_error='Replaced by the provider LLM job'
     WHERE status IN ('queued','running') AND (
        (kind='extract_achievement' AND payload->>'parser_version' IN (
            'achievement-rules-v1','achievement-adaptive-v2','achievement-nlp-v3'))
        OR (kind='extract_competition' AND payload->>'parser_version' IN (
            'competition-rules-v1','competition-manual-v2','competition-ensemble-v1','competition-criteria-v2','competition-criteria-v3'))
     )
     RETURNING id,kind,document_id,competition_version_id,payload,created_at
), replacements AS (
    SELECT r.*,
           CASE r.kind WHEN 'extract_achievement' THEN 'achievement-llm-v1' ELSE 'competition-llm-v1' END AS parser,
           CASE r.kind WHEN 'extract_achievement' THEN 'extract_achievement:'||r.document_id||':achievement-llm-v1'
           ELSE 'extract_competition:'||r.competition_version_id||':competition-llm-v1:'||(r.payload->>'extractor_version') END AS job_key
      FROM retired r JOIN recommendation_documents d ON d.id=r.document_id AND d.storage_status='ready'
)
INSERT INTO processing_jobs(kind,document_id,competition_version_id,idempotency_key,payload)
    SELECT DISTINCT ON (job_key) kind,document_id,competition_version_id,job_key,
           payload || jsonb_build_object('parser_version',parser)
      FROM replacements WHERE job_key IS NOT NULL
     ORDER BY job_key,created_at DESC,id DESC
ON CONFLICT (idempotency_key) DO NOTHING;

COMMIT;
