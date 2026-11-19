-- Additive foundation: existing portfolio rows and objects are not converted.
BEGIN;

CREATE TABLE IF NOT EXISTS recommendation_documents (
    id UUID PRIMARY KEY DEFAULT gen_random_uuid(),
    uploaded_by UUID NOT NULL REFERENCES auth_users(id) ON DELETE RESTRICT,
    student_id UUID REFERENCES students(id) ON DELETE RESTRICT,
    purpose TEXT NOT NULL CHECK (purpose IN ('achievement','academic_profile','competition','application')),
    original_filename TEXT NOT NULL CHECK (length(trim(original_filename)) > 0),
    s3_bucket_name TEXT NOT NULL,
    s3_object_key TEXT NOT NULL,
    file_size BIGINT NOT NULL CHECK (file_size > 0 AND file_size <= 26214400),
    mime_type TEXT NOT NULL,
    sha256 TEXT CHECK (sha256 ~ '^[0-9a-f]{64}$'),
    storage_status TEXT NOT NULL DEFAULT 'pending' CHECK (storage_status IN ('pending','ready','missing','deleting')),
    created_at TIMESTAMPTZ NOT NULL DEFAULT now(),
    UNIQUE (s3_bucket_name,s3_object_key),
    UNIQUE (id,student_id),
    CHECK (purpose NOT IN ('achievement','academic_profile') OR student_id IS NOT NULL)
);
-- Not unique: identical files can have different owners and must be reviewed.
CREATE INDEX IF NOT EXISTS recommendation_documents_hash_idx ON recommendation_documents(sha256);
CREATE INDEX IF NOT EXISTS recommendation_documents_owner_idx ON recommendation_documents(student_id);

CREATE TABLE IF NOT EXISTS document_extractions (
    id UUID PRIMARY KEY DEFAULT gen_random_uuid(),
    document_id UUID NOT NULL REFERENCES recommendation_documents(id) ON DELETE RESTRICT,
    extractor_version TEXT NOT NULL,
    text_content TEXT NOT NULL DEFAULT '',
    fragments JSONB NOT NULL DEFAULT '[]' CHECK (jsonb_typeof(fragments) = 'array'),
    extracted_fields JSONB NOT NULL DEFAULT '{}' CHECK (jsonb_typeof(extracted_fields) = 'object'),
    warnings JSONB NOT NULL DEFAULT '[]' CHECK (jsonb_typeof(warnings) = 'array'),
    created_at TIMESTAMPTZ NOT NULL DEFAULT now(),
    UNIQUE (document_id,extractor_version)
);

CREATE TABLE IF NOT EXISTS achievements (
    id UUID PRIMARY KEY DEFAULT gen_random_uuid(),
    student_id UUID NOT NULL REFERENCES students(id) ON DELETE RESTRICT,
    kind TEXT NOT NULL CHECK (kind IN ('publication','academic','olympiad','project','social','sport','other')),
    created_at TIMESTAMPTZ NOT NULL DEFAULT now(),
    UNIQUE (id,student_id)
);

CREATE TABLE IF NOT EXISTS achievement_versions (
    id UUID PRIMARY KEY DEFAULT gen_random_uuid(),
    achievement_id UUID NOT NULL,
    student_id UUID NOT NULL,
    version INTEGER NOT NULL CHECK (version > 0),
    title TEXT NOT NULL CHECK (length(trim(title)) > 0),
    event_date DATE,
    attributes JSONB NOT NULL DEFAULT '{}' CHECK (jsonb_typeof(attributes) = 'object'),
    provenance JSONB NOT NULL DEFAULT '{}' CHECK (jsonb_typeof(provenance) = 'object'),
    status TEXT NOT NULL DEFAULT 'draft' CHECK (status IN ('draft','pending_review','confirmed','needs_changes','rejected','revoked')),
    created_by UUID NOT NULL REFERENCES auth_users(id) ON DELETE RESTRICT,
    reviewed_by UUID REFERENCES auth_users(id) ON DELETE RESTRICT,
    reviewed_at TIMESTAMPTZ,
    review_comment TEXT,
    change_reason TEXT NOT NULL,
    created_at TIMESTAMPTZ NOT NULL DEFAULT now(),
    FOREIGN KEY (achievement_id,student_id) REFERENCES achievements(id,student_id) ON DELETE RESTRICT,
    UNIQUE (achievement_id,version),
    UNIQUE (id,student_id),
    CHECK ((reviewed_by IS NULL) = (reviewed_at IS NULL)),
    CHECK (status NOT IN ('confirmed','rejected','revoked','needs_changes') OR reviewed_by IS NOT NULL)
);
CREATE INDEX IF NOT EXISTS achievement_versions_owner_status_idx ON achievement_versions(student_id,status);

CREATE TABLE IF NOT EXISTS publication_details (
    achievement_version_id UUID PRIMARY KEY REFERENCES achievement_versions(id) ON DELETE RESTRICT,
    authors JSONB NOT NULL DEFAULT '[]' CHECK (jsonb_typeof(authors) = 'array'),
    doi TEXT CHECK (doi IS NULL OR (doi = lower(trim(doi)) AND length(doi) > 0)),
    abstract TEXT,
    keywords JSONB NOT NULL DEFAULT '[]' CHECK (jsonb_typeof(keywords) = 'array'),
    udc TEXT,
    venue TEXT,
    venue_category TEXT,
    quartile SMALLINT CHECK (quartile BETWEEN 1 AND 4),
    quartile_year SMALLINT CHECK (quartile_year BETWEEN 1900 AND 2200),
    quartile_source TEXT,
    CHECK (quartile IS NULL OR (quartile_year IS NOT NULL AND quartile_source IS NOT NULL AND length(trim(quartile_source)) > 0))
);
-- A DOI can recur in old versions or coauthored publications.
CREATE INDEX IF NOT EXISTS publication_details_doi_idx ON publication_details(doi);

CREATE TABLE IF NOT EXISTS achievement_evidence (
    achievement_version_id UUID NOT NULL,
    student_id UUID NOT NULL,
    document_id UUID NOT NULL,
    source_fragments JSONB NOT NULL DEFAULT '[]' CHECK (jsonb_typeof(source_fragments) = 'array'),
    PRIMARY KEY (achievement_version_id,document_id),
    FOREIGN KEY (achievement_version_id,student_id) REFERENCES achievement_versions(id,student_id) ON DELETE RESTRICT,
    FOREIGN KEY (document_id,student_id) REFERENCES recommendation_documents(id,student_id) ON DELETE RESTRICT
);

CREATE TABLE IF NOT EXISTS academic_profile_versions (
    id UUID PRIMARY KEY DEFAULT gen_random_uuid(),
    student_id UUID NOT NULL REFERENCES students(id) ON DELETE RESTRICT,
    version INTEGER NOT NULL CHECK (version > 0),
    valid_from DATE NOT NULL,
    valid_to DATE,
    education_level TEXT,
    education_direction TEXT,
    study_status TEXT,
    course SMALLINT CHECK (course BETWEEN 1 AND 6),
    average_grade NUMERIC(5,3),
    grade_scale_max NUMERIC(5,3),
    grade_period_start DATE,
    grade_period_end DATE,
    grade_calculation_rule TEXT,
    completeness JSONB NOT NULL DEFAULT '[]' CHECK (jsonb_typeof(completeness) = 'array'),
    provenance JSONB NOT NULL DEFAULT '{}' CHECK (jsonb_typeof(provenance) = 'object'),
    status TEXT NOT NULL DEFAULT 'draft' CHECK (status IN ('draft','pending_review','confirmed','needs_changes','rejected','revoked')),
    created_by UUID NOT NULL REFERENCES auth_users(id) ON DELETE RESTRICT,
    reviewed_by UUID REFERENCES auth_users(id) ON DELETE RESTRICT,
    reviewed_at TIMESTAMPTZ,
    review_comment TEXT,
    created_at TIMESTAMPTZ NOT NULL DEFAULT now(),
    UNIQUE (student_id,version),
    UNIQUE (id,student_id),
    CHECK (valid_to IS NULL OR valid_to >= valid_from),
    CHECK ((reviewed_by IS NULL) = (reviewed_at IS NULL)),
    CHECK (status NOT IN ('confirmed','rejected','revoked','needs_changes') OR reviewed_by IS NOT NULL),
    CHECK (average_grade IS NULL OR (average_grade >= 0 AND grade_scale_max IS NOT NULL AND grade_scale_max > 0
        AND average_grade <= grade_scale_max AND grade_period_start IS NOT NULL AND grade_period_end IS NOT NULL
        AND grade_calculation_rule IS NOT NULL AND length(trim(grade_calculation_rule)) > 0)),
    CHECK (grade_period_end IS NULL OR grade_period_start IS NULL OR grade_period_end >= grade_period_start)
);

CREATE TABLE IF NOT EXISTS academic_profile_evidence (
    profile_version_id UUID NOT NULL,
    student_id UUID NOT NULL,
    document_id UUID NOT NULL,
    PRIMARY KEY (profile_version_id,document_id),
    FOREIGN KEY (profile_version_id,student_id) REFERENCES academic_profile_versions(id,student_id) ON DELETE RESTRICT,
    FOREIGN KEY (document_id,student_id) REFERENCES recommendation_documents(id,student_id) ON DELETE RESTRICT
);

CREATE TABLE IF NOT EXISTS competitions (
    id UUID PRIMARY KEY DEFAULT gen_random_uuid(),
    created_by UUID NOT NULL REFERENCES auth_users(id) ON DELETE RESTRICT,
    created_at TIMESTAMPTZ NOT NULL DEFAULT now(),
    archived_at TIMESTAMPTZ
);

CREATE TABLE IF NOT EXISTS competition_versions (
    id UUID PRIMARY KEY DEFAULT gen_random_uuid(),
    competition_id UUID NOT NULL REFERENCES competitions(id) ON DELETE RESTRICT,
    version INTEGER NOT NULL CHECK (version > 0),
    title TEXT NOT NULL CHECK (length(trim(title)) > 0),
    organizer TEXT,
    source_description TEXT,
    thematic_description TEXT,
    udc TEXT,
    opens_at TIMESTAMPTZ,
    deadline_at TIMESTAMPTZ,
    deadline_timezone TEXT,
    evaluation_date DATE,
    -- Recursive AND/OR tree; semantic validation is implemented with the parser.
    requirements JSONB NOT NULL DEFAULT '{}' CHECK (jsonb_typeof(requirements) = 'object'),
    required_documents JSONB NOT NULL DEFAULT '[]' CHECK (jsonb_typeof(required_documents) = 'array'),
    unresolved_conditions JSONB NOT NULL DEFAULT '[]' CHECK (jsonb_typeof(unresolved_conditions) = 'array'),
    bibliometric_advantage BOOLEAN NOT NULL DEFAULT false,
    status TEXT NOT NULL DEFAULT 'draft' CHECK (status IN ('draft','needs_review','published','withdrawn')),
    created_by UUID NOT NULL REFERENCES auth_users(id) ON DELETE RESTRICT,
    reviewed_by UUID REFERENCES auth_users(id) ON DELETE RESTRICT,
    reviewed_at TIMESTAMPTZ,
    created_at TIMESTAMPTZ NOT NULL DEFAULT now(),
    UNIQUE (competition_id,version),
    CHECK ((reviewed_by IS NULL) = (reviewed_at IS NULL)),
    CHECK (deadline_at IS NULL OR opens_at IS NULL OR deadline_at >= opens_at),
    CHECK (status <> 'published' OR (reviewed_by IS NOT NULL AND deadline_at IS NOT NULL
        AND evaluation_date IS NOT NULL AND requirements <> '{}'::jsonb AND unresolved_conditions = '[]'::jsonb))
);

CREATE TABLE IF NOT EXISTS competition_documents (
    competition_version_id UUID NOT NULL REFERENCES competition_versions(id) ON DELETE RESTRICT,
    document_id UUID NOT NULL REFERENCES recommendation_documents(id) ON DELETE RESTRICT,
    role TEXT NOT NULL CHECK (role IN ('regulations','appendix','amendment','application_template')),
    PRIMARY KEY (competition_version_id,document_id)
);

CREATE TABLE IF NOT EXISTS recommendation_models (
    id UUID PRIMARY KEY DEFAULT gen_random_uuid(),
    version TEXT NOT NULL UNIQUE,
    preprocessing_version TEXT NOT NULL,
    vocabulary_version TEXT NOT NULL,
    artifact_bucket TEXT,
    artifact_key TEXT,
    parameters JSONB NOT NULL CHECK (jsonb_typeof(parameters) = 'object'),
    created_at TIMESTAMPTZ NOT NULL DEFAULT now(),
    CHECK ((artifact_bucket IS NULL) = (artifact_key IS NULL))
);

CREATE TABLE IF NOT EXISTS publication_features (
    achievement_version_id UUID NOT NULL REFERENCES publication_details(achievement_version_id) ON DELETE RESTRICT,
    model_id UUID NOT NULL REFERENCES recommendation_models(id) ON DELETE RESTRICT,
    features JSONB NOT NULL CHECK (jsonb_typeof(features) = 'object'),
    created_at TIMESTAMPTZ NOT NULL DEFAULT now(),
    PRIMARY KEY (achievement_version_id,model_id)
);

CREATE TABLE IF NOT EXISTS recommendation_runs (
    id UUID PRIMARY KEY DEFAULT gen_random_uuid(),
    competition_version_id UUID NOT NULL REFERENCES competition_versions(id) ON DELETE RESTRICT,
    model_id UUID NOT NULL REFERENCES recommendation_models(id) ON DELETE RESTRICT,
    evaluation_date DATE NOT NULL,
    status TEXT NOT NULL DEFAULT 'queued' CHECK (status IN ('queued','running','completed','failed')),
    requested_by UUID NOT NULL REFERENCES auth_users(id) ON DELETE RESTRICT,
    created_at TIMESTAMPTZ NOT NULL DEFAULT now(),
    finished_at TIMESTAMPTZ,
    stale_at TIMESTAMPTZ,
    stale_reason TEXT,
    error TEXT,
    CHECK ((status IN ('completed','failed')) = (finished_at IS NOT NULL)),
    CHECK ((stale_at IS NULL) = (stale_reason IS NULL))
);

CREATE TABLE IF NOT EXISTS recommendation_results (
    id UUID PRIMARY KEY DEFAULT gen_random_uuid(),
    run_id UUID NOT NULL REFERENCES recommendation_runs(id) ON DELETE RESTRICT,
    student_id UUID NOT NULL REFERENCES students(id) ON DELETE RESTRICT,
    profile_version_id UUID,
    eligibility TEXT NOT NULL CHECK (eligibility IN ('eligible','ineligible','needs_information')),
    criteria_results JSONB NOT NULL CHECK (jsonb_typeof(criteria_results) = 'array'),
    input_snapshot JSONB NOT NULL CHECK (jsonb_typeof(input_snapshot) = 'object'),
    thematic_score DOUBLE PRECISION CHECK (thematic_score BETWEEN 0 AND 1),
    quality_score DOUBLE PRECISION CHECK (quality_score BETWEEN 0 AND 1),
    final_score DOUBLE PRECISION CHECK (final_score BETWEEN 0 AND 1),
    rating_kind TEXT NOT NULL CHECK (rating_kind IN ('none','thematic','full')),
    explanation JSONB NOT NULL DEFAULT '{}' CHECK (jsonb_typeof(explanation) = 'object'),
    created_at TIMESTAMPTZ NOT NULL DEFAULT now(),
    UNIQUE (run_id,student_id),
    UNIQUE (id,student_id),
    FOREIGN KEY (profile_version_id,student_id) REFERENCES academic_profile_versions(id,student_id) ON DELETE RESTRICT,
    CHECK (eligibility = 'eligible' OR rating_kind = 'none'),
    CHECK ((rating_kind = 'none' AND final_score IS NULL AND thematic_score IS NULL AND quality_score IS NULL)
        OR (rating_kind = 'thematic' AND thematic_score IS NOT NULL AND final_score IS NOT NULL AND final_score = thematic_score AND quality_score IS NULL)
        OR (rating_kind = 'full' AND thematic_score IS NOT NULL AND quality_score IS NOT NULL AND final_score IS NOT NULL))
);

CREATE TABLE IF NOT EXISTS recommendation_result_publications (
    result_id UUID NOT NULL,
    student_id UUID NOT NULL,
    achievement_version_id UUID NOT NULL REFERENCES publication_details(achievement_version_id) ON DELETE RESTRICT,
    position SMALLINT NOT NULL CHECK (position BETWEEN 1 AND 3),
    udc_score DOUBLE PRECISION CHECK (udc_score BETWEEN 0 AND 1),
    abstract_score DOUBLE PRECISION CHECK (abstract_score BETWEEN 0 AND 1),
    title_score DOUBLE PRECISION CHECK (title_score BETWEEN 0 AND 1),
    thematic_score DOUBLE PRECISION CHECK (thematic_score BETWEEN 0 AND 1),
    PRIMARY KEY (result_id,achievement_version_id),
    UNIQUE (result_id,position),
    FOREIGN KEY (result_id,student_id) REFERENCES recommendation_results(id,student_id) ON DELETE RESTRICT,
    FOREIGN KEY (achievement_version_id,student_id) REFERENCES achievement_versions(id,student_id) ON DELETE RESTRICT
);

CREATE TABLE IF NOT EXISTS processing_jobs (
    id UUID PRIMARY KEY DEFAULT gen_random_uuid(),
    kind TEXT NOT NULL CHECK (kind IN ('extract_document','extract_achievement','extract_competition','build_features','recalculate')),
    document_id UUID REFERENCES recommendation_documents(id) ON DELETE RESTRICT,
    competition_version_id UUID REFERENCES competition_versions(id) ON DELETE RESTRICT,
    achievement_version_id UUID REFERENCES achievement_versions(id) ON DELETE RESTRICT,
    run_id UUID REFERENCES recommendation_runs(id) ON DELETE RESTRICT,
    idempotency_key TEXT NOT NULL UNIQUE,
    payload JSONB NOT NULL DEFAULT '{}' CHECK (jsonb_typeof(payload) = 'object'),
    status TEXT NOT NULL DEFAULT 'queued' CHECK (status IN ('queued','running','succeeded','failed')),
    attempts INTEGER NOT NULL DEFAULT 0 CHECK (attempts >= 0),
    max_attempts INTEGER NOT NULL DEFAULT 3 CHECK (max_attempts > 0),
    available_at TIMESTAMPTZ NOT NULL DEFAULT now(),
    locked_at TIMESTAMPTZ,
    locked_by TEXT,
    finished_at TIMESTAMPTZ,
    last_error TEXT,
    created_at TIMESTAMPTZ NOT NULL DEFAULT now(),
    CHECK (attempts <= max_attempts),
    CHECK ((status = 'running') = (locked_at IS NOT NULL AND locked_by IS NOT NULL)),
    CHECK ((locked_at IS NULL) = (locked_by IS NULL)),
    CHECK ((status IN ('succeeded','failed')) = (finished_at IS NOT NULL)),
    CHECK ((kind IN ('extract_document','extract_achievement','extract_competition') AND document_id IS NOT NULL)
        OR (kind = 'build_features' AND achievement_version_id IS NOT NULL)
        OR (kind = 'recalculate' AND run_id IS NOT NULL))
);
CREATE INDEX IF NOT EXISTS processing_jobs_claim_idx ON processing_jobs(available_at,created_at) WHERE status = 'queued';
CREATE INDEX IF NOT EXISTS recommendation_runs_competition_idx ON recommendation_runs(competition_version_id,created_at DESC);

CREATE TABLE IF NOT EXISTS recommendation_audit_events (
    id UUID PRIMARY KEY DEFAULT gen_random_uuid(),
    actor_id UUID NOT NULL REFERENCES auth_users(id) ON DELETE RESTRICT,
    achievement_version_id UUID REFERENCES achievement_versions(id) ON DELETE RESTRICT,
    profile_version_id UUID REFERENCES academic_profile_versions(id) ON DELETE RESTRICT,
    competition_version_id UUID REFERENCES competition_versions(id) ON DELETE RESTRICT,
    action TEXT NOT NULL CHECK (length(trim(action)) > 0),
    reason TEXT NOT NULL,
    details JSONB NOT NULL DEFAULT '{}' CHECK (jsonb_typeof(details) = 'object'),
    created_at TIMESTAMPTZ NOT NULL DEFAULT now(),
    CHECK (num_nonnulls(achievement_version_id,profile_version_id,competition_version_id) = 1)
);

COMMIT;
