BEGIN;
CREATE UNIQUE INDEX IF NOT EXISTS document_extractions_identity_idx ON document_extractions(id,document_id);
CREATE TABLE IF NOT EXISTS achievement_imports (
    id UUID PRIMARY KEY DEFAULT gen_random_uuid(),
    document_id UUID NOT NULL,
    student_id UUID NOT NULL,
    extraction_id UUID NOT NULL,
    parser_version TEXT NOT NULL,
    outcome TEXT NOT NULL CHECK (outcome IN ('draft_created','needs_information')),
    achievement_version_id UUID,
    parsed_fields JSONB NOT NULL CHECK (jsonb_typeof(parsed_fields) = 'object'),
    warnings JSONB NOT NULL CHECK (jsonb_typeof(warnings) = 'array'),
    created_at TIMESTAMPTZ NOT NULL DEFAULT now(),
    UNIQUE (document_id,parser_version),
    UNIQUE (achievement_version_id),
    FOREIGN KEY (document_id,student_id) REFERENCES recommendation_documents(id,student_id) ON DELETE RESTRICT,
    FOREIGN KEY (extraction_id,document_id) REFERENCES document_extractions(id,document_id) ON DELETE RESTRICT,
    FOREIGN KEY (achievement_version_id,student_id) REFERENCES achievement_versions(id,student_id) ON DELETE RESTRICT,
    CHECK ((outcome = 'draft_created') = (achievement_version_id IS NOT NULL))
);
COMMIT;
