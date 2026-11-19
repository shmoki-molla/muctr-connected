BEGIN;
CREATE TABLE IF NOT EXISTS competition_extractions (
    id UUID PRIMARY KEY DEFAULT gen_random_uuid(),
    competition_version_id UUID NOT NULL REFERENCES competition_versions(id) ON DELETE RESTRICT,
    parser_version TEXT NOT NULL,
    extractor_version TEXT NOT NULL,
    fields JSONB NOT NULL CHECK(jsonb_typeof(fields)='object'),
    requirements JSONB NOT NULL CHECK(jsonb_typeof(requirements)='object'),
    required_documents JSONB NOT NULL CHECK(jsonb_typeof(required_documents)='array'),
    issues JSONB NOT NULL CHECK(jsonb_typeof(issues)='array'),
    sources JSONB NOT NULL CHECK(jsonb_typeof(sources)='array'),
    created_at TIMESTAMPTZ NOT NULL DEFAULT now(),
    UNIQUE(competition_version_id,parser_version,extractor_version),
    UNIQUE(id,competition_version_id)
);
CREATE TABLE IF NOT EXISTS competition_rule_reviews (
    version_id UUID PRIMARY KEY,
    competition_id UUID NOT NULL,
    source_version_id UUID NOT NULL,
    proposal_id UUID NOT NULL,
    metadata_sources JSONB NOT NULL CHECK(jsonb_typeof(metadata_sources)='object'),
    resolutions JSONB NOT NULL CHECK(jsonb_typeof(resolutions)='array'),
    documents_reviewed BOOLEAN NOT NULL CHECK(documents_reviewed),
    reason TEXT NOT NULL CHECK(length(trim(reason))>0),
    reviewed_by UUID NOT NULL REFERENCES auth_users(id) ON DELETE RESTRICT,
    reviewed_at TIMESTAMPTZ NOT NULL DEFAULT now(),
    FOREIGN KEY(version_id,competition_id) REFERENCES competition_versions(id,competition_id) ON DELETE RESTRICT,
    FOREIGN KEY(source_version_id,competition_id) REFERENCES competition_versions(id,competition_id) ON DELETE RESTRICT,
    FOREIGN KEY(proposal_id,source_version_id) REFERENCES competition_extractions(id,competition_version_id) ON DELETE RESTRICT
);
DROP TRIGGER IF EXISTS competition_extraction_guard ON competition_extractions;
CREATE TRIGGER competition_extraction_guard BEFORE UPDATE OR DELETE ON competition_extractions FOR EACH ROW EXECUTE FUNCTION guard_achievement_audit();
DROP TRIGGER IF EXISTS competition_review_guard ON competition_rule_reviews;
CREATE TRIGGER competition_review_guard BEFORE UPDATE OR DELETE ON competition_rule_reviews FOR EACH ROW EXECUTE FUNCTION guard_achievement_audit();
COMMIT;
