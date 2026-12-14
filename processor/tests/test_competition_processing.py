import uuid

import psycopg
import pytest
from psycopg.types.json import Jsonb

from worker.competition_analysis import COMPETITION_PARSER_VERSION
from worker.service import Settings, Worker, enqueue
from .test_queue import environment, setup, add_document
from .llm_fixtures import FakeLLM, competition_reply


def contest(setup):
    conn, storage, _, _ = setup
    doc = add_document(setup)
    admin = conn.execute("SELECT id FROM auth_users WHERE role='admin'").fetchone()["id"]
    root = conn.execute("INSERT INTO competitions(created_by) VALUES(%s) RETURNING id", (admin,)).fetchone()["id"]
    version = conn.execute("INSERT INTO competition_versions(competition_id,version,title,created_by) VALUES(%s,1,'Test',%s) RETURNING id", (root, admin)).fetchone()["id"]
    conn.execute("INSERT INTO competition_documents(competition_version_id,document_id,role) VALUES(%s,%s,'regulations')", (version, doc))
    settings = Settings(retry_seconds=0)
    # Deliberately claim the parser before text extraction: waiting must not exhaust attempts.
    job = conn.execute("""INSERT INTO processing_jobs(kind,document_id,competition_version_id,idempotency_key,payload)
                          VALUES('extract_competition',%s,%s,%s,%s) RETURNING *""",
                       (doc, version, str(uuid.uuid4()), Jsonb({"parser_version": COMPETITION_PARSER_VERSION, "extractor_version": settings.extractor_version}))).fetchone()
    enqueue(conn, doc, settings)
    return Worker(conn, storage, settings, FakeLLM(competition_reply)), version, job


def test_dependency_wait_pipeline_and_idempotent_snapshot(setup):
    conn, _, _, _ = setup
    worker, version, job = contest(setup)
    assert worker.run_once()
    assert conn.execute("SELECT status,attempts FROM processing_jobs WHERE id=%s", (job["id"],)).fetchone() == {"status": "queued", "attempts": 0}
    assert worker.run_once()  # DOCX -> extraction
    conn.execute("UPDATE processing_jobs SET available_at=now() WHERE id=%s", (job["id"],))
    assert worker.run_once()
    proposal = conn.execute("SELECT * FROM competition_extractions WHERE competition_version_id=%s", (version,)).fetchone()
    assert proposal and proposal["sources"][0]["extractionId"]
    assert proposal["sources"][0]["sha256"]
    assert proposal["fields"] == {}
    assert proposal["required_documents"] == []
    assert [r["attribute"] for r in proposal["requirements"]["children"]] == ["achievement_count"]
    assert [item["number"] for item in proposal["requirement_items"]] == ["1.1"]
    assert [issue["code"] for issue in proposal["issues"]] == ["model_review_required"]
    conn.execute("UPDATE processing_jobs SET status='queued',finished_at=NULL,available_at=now() WHERE id=%s", (job["id"],))
    assert worker.run_once()
    assert len(worker.llm.calls) == 1
    assert conn.execute("SELECT count(*) n FROM competition_extractions WHERE competition_version_id=%s", (version,)).fetchone()["n"] == 1
    with pytest.raises(psycopg.errors.CheckViolation):
        conn.execute("UPDATE competition_extractions SET fields='{}' WHERE id=%s", (proposal["id"],))


def test_failed_source_fails_parser_without_fabricating_proposal(setup):
    conn, _, _, _ = setup
    worker, version, job = contest(setup)
    conn.execute("UPDATE processing_jobs SET status='failed',finished_at=now() WHERE document_id=%s AND kind='extract_document'", (job["document_id"],))
    assert worker.run_once()
    assert conn.execute("SELECT status FROM processing_jobs WHERE id=%s", (job["id"],)).fetchone()["status"] == "failed"
    assert conn.execute("SELECT count(*) n FROM competition_extractions WHERE competition_version_id=%s", (version,)).fetchone()["n"] == 0


def test_expired_parser_cannot_write_result(setup):
    conn, _, _, _ = setup
    worker, version, job = contest(setup)
    stale = worker.claim()
    assert stale["id"] == job["id"]
    assert worker.run_once()  # text extraction while first parser holds its lease
    conn.execute("UPDATE processing_jobs SET locked_at=now()-interval '1 hour' WHERE id=%s", (job["id"],))
    worker.recover_expired()
    fresh = worker.claim()
    assert fresh["id"] == stale["id"] and fresh["locked_by"] != stale["locked_by"]
    worker.process(stale)
    assert conn.execute("SELECT count(*) n FROM competition_extractions WHERE competition_version_id=%s", (version,)).fetchone()["n"] == 0
    worker.process(fresh)
    assert conn.execute("SELECT count(*) n FROM competition_extractions WHERE competition_version_id=%s", (version,)).fetchone()["n"] == 1
