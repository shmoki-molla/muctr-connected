import os
import subprocess
import time
import uuid
from concurrent.futures import ThreadPoolExecutor
from io import BytesIO
from pathlib import Path

import psycopg
import pytest
from docx import Document
from minio import Minio
from psycopg import sql
from psycopg.conninfo import conninfo_to_dict
from psycopg.rows import dict_row
from psycopg.types.json import Jsonb

from worker.service import Settings, Worker, enqueue


@pytest.fixture(scope="module")
def environment():
    dsn = os.getenv("TEST_DATABASE_URL")
    if not dsn:
        pytest.skip("requires isolated PostgreSQL and MinIO (compose.test.yml)")
    if conninfo_to_dict(dsn).get("dbname") != "portfolio_test":
        pytest.fail("Integration tests require dedicated portfolio_test database")
    schema = "processor_test_" + uuid.uuid4().hex
    base = psycopg.connect(dsn, autocommit=True)
    base.execute('CREATE EXTENSION IF NOT EXISTS "uuid-ossp"; CREATE EXTENSION IF NOT EXISTS pgcrypto')
    base.execute(sql.SQL("CREATE SCHEMA {}").format(sql.Identifier(schema)))

    def connection():
        return psycopg.connect(dsn, autocommit=True, row_factory=dict_row, options=f"-csearch_path={schema},public")

    storage = Minio(os.environ["TEST_S3_ENDPOINT"], access_key="test-minio", secret_key="test-minio-password", secure=False)
    bucket = "processor-test-" + uuid.uuid4().hex
    created_bucket = False
    try:
        with connection() as conn:
            for filename in ("init-db.sql", "02-auth.sql", "04-portfolio-upload.sql", "05-recommendations.sql", "06-achievement-imports.sql", "07-achievement-workflow.sql", "08-academic-profiles.sql", "09-competition-documents.sql", "10-competition-requirements.sql", "11-achievement-document-deletions.sql", "12-entity-deletions.sql", "13-llm-extraction.sql", "14-achievement-manual-retry.sql", "09-competition-documents.sql", "10-competition-requirements.sql", "11-achievement-document-deletions.sql", "12-entity-deletions.sql", "13-llm-extraction.sql", "14-achievement-manual-retry.sql", "03-dev-auth-seed.sql"):
                conn.execute((Path("/migrations") / filename).read_text(encoding="utf-8"))
        for attempt in range(30):
            try:
                storage.make_bucket(bucket)
                created_bucket = True
                break
            except Exception:
                if attempt == 29:
                    raise
                time.sleep(0.2)
        yield connection, storage, bucket
    finally:
        if created_bucket:
            for obj in storage.list_objects(bucket, recursive=True):
                storage.remove_object(bucket, obj.object_name)
            storage.remove_bucket(bucket)
        base.execute(sql.SQL("DROP SCHEMA {} CASCADE").format(sql.Identifier(schema)))
        base.close()


@pytest.fixture
def setup(environment):
    connection, storage, bucket = environment
    with connection() as conn:
        yield conn, storage, bucket, connection
        # Do not let unfinished jobs from one case leak into the next.
        conn.execute("UPDATE processing_jobs SET status='failed',finished_at=now(),locked_at=NULL,locked_by=NULL WHERE status IN ('queued','running')")


def add_document(setup, content=None, filename="paper.docx", upload=True):
    conn, storage, bucket, _ = setup
    if content is None:
        document = Document()
        document.add_paragraph("Научный конкурс. Не менее двух публикаций за последние два года.")
        output = BytesIO()
        document.save(output)
        content = output.getvalue()
    doc_id = uuid.uuid4()
    admin = conn.execute("SELECT id FROM auth_users WHERE role='admin'").fetchone()["id"]
    if upload:
        storage.put_object(bucket, str(doc_id), BytesIO(content), len(content))
    conn.execute(
        """INSERT INTO recommendation_documents(id,uploaded_by,purpose,original_filename,s3_bucket_name,s3_object_key,file_size,mime_type,storage_status)
           VALUES(%s,%s,'competition',%s,%s,%s,%s,'application/octet-stream','ready')""",
        (doc_id, admin, filename, bucket, str(doc_id), len(content)),
    )
    return doc_id


@pytest.mark.parametrize("purpose", ["competition", "academic_profile"])
def test_minio_to_extraction_atomic_success_and_idempotency(setup, purpose):
    conn, storage, _, _ = setup
    settings = Settings(retry_seconds=0)
    doc_id = add_document(setup)
    if purpose == "academic_profile":
        conn.execute("UPDATE recommendation_documents SET purpose='academic_profile',student_id='f47ac10b-58cc-4372-a567-0e02b2c3d479' WHERE id=%s", (doc_id,))
    first = enqueue(conn, doc_id, settings)
    assert enqueue(conn, doc_id, settings)["id"] == first["id"]
    worker = Worker(conn, storage, settings)
    assert worker.run_once()
    job = conn.execute("SELECT * FROM processing_jobs WHERE id=%s", (first["id"],)).fetchone()
    assert (job["status"], job["attempts"]) == ("succeeded", 1)
    result = conn.execute("SELECT * FROM document_extractions WHERE document_id=%s", (doc_id,)).fetchone()
    assert "двух публикаций" in result["text_content"]
    assert result["extracted_fields"] == {}
    doc = conn.execute("SELECT sha256 FROM recommendation_documents WHERE id=%s", (doc_id,)).fetchone()
    assert len(doc["sha256"]) == 64
    assert not worker.run_once()
    assert enqueue(conn, doc_id, settings)["status"] == "succeeded"


def test_claims_are_exclusive_between_workers(setup):
    conn, storage, _, connection = setup
    settings = Settings()
    doc_id = add_document(setup)
    enqueue(conn, doc_id, settings)

    def claim():
        with connection() as other:
            return Worker(other, storage, settings).claim()

    with ThreadPoolExecutor(max_workers=2) as pool:
        claims = list(pool.map(lambda _: claim(), range(2)))
    assert sum(job is not None for job in claims) == 1


def test_stale_worker_cannot_commit_after_lease_recovery(setup):
    conn, storage, _, _ = setup
    settings = Settings(job_timeout=30, lease_seconds=90, retry_seconds=0)
    doc_id = add_document(setup)
    enqueue(conn, doc_id, settings)
    worker = Worker(conn, storage, settings)
    first = worker.claim()
    conn.execute("UPDATE processing_jobs SET locked_at=now()-interval '2 minutes' WHERE id=%s", (first["id"],))
    assert worker.recover_expired() == 1
    second = worker.claim()
    assert second["locked_by"] != first["locked_by"]
    document = conn.execute("SELECT * FROM recommendation_documents WHERE id=%s", (doc_id,)).fetchone()
    assert not worker.finish(first, document, {}, "a" * 64)
    worker.process(second)
    assert conn.execute("SELECT status FROM processing_jobs WHERE id=%s", (second["id"],)).fetchone()["status"] == "succeeded"


def test_missing_object_retries_then_fails_without_extraction(setup):
    conn, storage, _, _ = setup
    settings = Settings(retry_seconds=0)
    doc_id = add_document(setup, upload=False)
    job = enqueue(conn, doc_id, settings)
    worker = Worker(conn, storage, settings)
    for _ in range(3):
        assert worker.run_once()
    stored = conn.execute("SELECT * FROM processing_jobs WHERE id=%s", (job["id"],)).fetchone()
    assert (stored["status"], stored["attempts"]) == ("failed", 3)
    assert conn.execute("SELECT count(*) n FROM document_extractions WHERE document_id=%s", (doc_id,)).fetchone()["n"] == 0


def test_corrupt_document_and_checksum_mismatch_are_not_retried(setup):
    conn, storage, _, _ = setup
    settings = Settings(retry_seconds=0)
    for filename, content, checksum in [("broken.docx", b"broken ZIP", None), ("valid.docx", None, "0" * 64)]:
        doc_id = add_document(setup, content=content, filename=filename)
        if checksum:
            conn.execute("UPDATE recommendation_documents SET sha256=%s WHERE id=%s", (checksum, doc_id))
        job = enqueue(conn, doc_id, settings)
        Worker(conn, storage, settings).run_once()
        stored = conn.execute("SELECT status,attempts FROM processing_jobs WHERE id=%s", (job["id"],)).fetchone()
        assert (stored["status"], stored["attempts"]) == ("failed", 1)


def test_exhausted_lease_fails_and_future_handlers_are_ignored(setup):
    conn, storage, _, _ = setup
    settings = Settings()
    doc_id = add_document(setup)
    job = enqueue(conn, doc_id, settings)
    worker = Worker(conn, storage, settings)
    worker.claim()
    conn.execute("UPDATE processing_jobs SET attempts=max_attempts,locked_at=now()-interval '1 hour' WHERE id=%s", (job["id"],))
    assert worker.recover_expired() == 1
    assert conn.execute("SELECT status FROM processing_jobs WHERE id=%s", (job["id"],)).fetchone()["status"] == "failed"
    conn.execute("INSERT INTO processing_jobs(kind,document_id,idempotency_key,payload) VALUES('extract_achievement',%s,%s,%s)", (doc_id, str(uuid.uuid4()), Jsonb({})))
    assert not worker.run_once()


def test_parser_timeout_requeues_without_partial_result(setup, monkeypatch):
    conn, storage, _, _ = setup
    settings = Settings(retry_seconds=0)
    doc_id = add_document(setup)
    job = enqueue(conn, doc_id, settings)

    def timeout(*args, **kwargs):
        raise subprocess.TimeoutExpired("extractor", settings.job_timeout)

    monkeypatch.setattr("worker.service.subprocess.run", timeout)
    assert Worker(conn, storage, settings).run_once()
    stored = conn.execute("SELECT status,last_error FROM processing_jobs WHERE id=%s", (job["id"],)).fetchone()
    assert stored == {"status": "queued", "last_error": "TimeoutExpired"}
    assert conn.execute("SELECT count(*) n FROM document_extractions WHERE document_id=%s", (doc_id,)).fetchone()["n"] == 0
