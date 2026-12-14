import subprocess
from io import BytesIO
from pathlib import Path

from docx import Document

from worker.achievements import PARSER_VERSION, parse_achievement
from worker.achievement_imports import save_import
from worker.service import Settings, Worker, enqueue
from .test_queue import environment, setup, add_document
from .llm_fixtures import PUBLICATION, FakeLLM, publication_reply
from psycopg.types.json import Jsonb
import pytest


@pytest.fixture
def llm():
    return FakeLLM(publication_reply)


def source_document(setup, text):
    conn, _, _, _ = setup
    document = Document()
    for line in text.splitlines():
        document.add_paragraph(line)
    output = BytesIO()
    document.save(output)
    doc_id = add_document(setup, content=output.getvalue())
    conn.execute("UPDATE recommendation_documents SET purpose='achievement',student_id='f47ac10b-58cc-4372-a567-0e02b2c3d479' WHERE id=%s", (doc_id,))
    return doc_id


def test_text_to_draft_pipeline_is_atomic_and_retry_does_not_duplicate(setup, llm):
    conn, storage, _, _ = setup
    settings = Settings(retry_seconds=0)
    doc_id = source_document(setup, PUBLICATION)
    enqueue(conn, doc_id, settings)
    worker = Worker(conn, storage, settings, llm)
    assert worker.run_once()  # Text extraction schedules the parser atomically.
    assert worker.run_once()
    assert len(llm.calls) == 1
    imported = conn.execute("SELECT * FROM achievement_imports WHERE document_id=%s", (doc_id,)).fetchone()
    assert imported["outcome"] == "draft_created"
    version_id = imported["achievement_version_id"]
    version = conn.execute("SELECT * FROM achievement_versions WHERE id=%s", (version_id,)).fetchone()
    assert version["status"] == "draft" and version["reviewed_by"] is None
    assert version["event_date"].isoformat() == "2026-04-15"
    assert version["provenance"]["extraction_id"] == str(imported["extraction_id"])
    publication = conn.execute("SELECT * FROM publication_details WHERE achievement_version_id=%s", (version_id,)).fetchone()
    assert publication["doi"] == "10.1234/abc.2026.7"
    assert publication["quartile"] is None
    assert conn.execute("SELECT count(*) n FROM achievement_evidence WHERE achievement_version_id=%s", (version_id,)).fetchone()["n"] == 1
    conn.execute("UPDATE processing_jobs SET status='queued',attempts=0,finished_at=NULL WHERE document_id=%s AND kind='extract_achievement'", (doc_id,))
    assert worker.run_once()
    assert len(llm.calls) == 1
    assert conn.execute("SELECT achievement_version_id FROM achievement_imports WHERE document_id=%s", (doc_id,)).fetchone()["achievement_version_id"] == version_id
    assert conn.execute("SELECT count(*) n FROM recommendation_audit_events WHERE achievement_version_id=%s", (version_id,)).fetchone()["n"] == 1
    conn.execute(Path("/migrations/06-achievement-imports.sql").read_text(encoding="utf-8"))
    assert conn.execute("SELECT id FROM achievement_imports WHERE document_id=%s", (doc_id,)).fetchone()["id"] == imported["id"]
    # A new parser version must not overwrite or duplicate a card already linked to the document.
    document = conn.execute("SELECT * FROM recommendation_documents WHERE id=%s", (doc_id,)).fetchone()
    extraction = conn.execute("SELECT * FROM document_extractions WHERE id=%s", (imported["extraction_id"],)).fetchone()
    proposal = parse_achievement(extraction["fragments"], "auto", llm, settings.job_timeout)
    proposal["parser_version"] += "-next"
    before = conn.execute("SELECT count(*) n FROM achievements").fetchone()["n"]
    with conn.transaction():
        save_import(conn, document, extraction, proposal)
    assert conn.execute("SELECT count(*) n FROM achievements").fetchone()["n"] == before
    assert conn.execute("SELECT achievement_id FROM achievement_document_links WHERE document_id=%s", (doc_id,)).fetchone()["achievement_id"] == version["achievement_id"]


def test_unknown_type_retains_proposal_without_fabricated_card(setup, llm):
    conn, storage, _, _ = setup
    doc_id = source_document(setup, "Неизвестный документ без реквизитов")
    settings = Settings()
    enqueue(conn, doc_id, settings)
    worker = Worker(conn, storage, settings, llm)
    assert worker.run_once() and worker.run_once()
    result = conn.execute("SELECT * FROM achievement_imports WHERE document_id=%s", (doc_id,)).fetchone()
    assert result["outcome"] == "needs_information" and result["achievement_version_id"] is None
    assert any(w["code"] == "unknown_document_type" for w in result["warnings"])


def test_parser_failure_rolls_back_card_and_import(setup, monkeypatch, llm):
    conn, storage, _, _ = setup
    doc_id = source_document(setup, PUBLICATION)
    settings = Settings(retry_seconds=0)
    enqueue(conn, doc_id, settings)
    worker = Worker(conn, storage, settings, llm)
    assert worker.run_once()

    def fail_after_insert(conn, document, extraction, parsed):
        conn.execute("INSERT INTO achievements(student_id,kind) VALUES(%s,'other')", (document["student_id"],))
        raise RuntimeError("simulated interruption")

    before = conn.execute("SELECT count(*) n FROM achievements").fetchone()["n"]
    monkeypatch.setattr("worker.service.save_import", fail_after_insert)
    assert worker.run_once()
    assert conn.execute("SELECT count(*) n FROM achievements").fetchone()["n"] == before
    assert conn.execute("SELECT count(*) n FROM achievement_imports WHERE document_id=%s", (doc_id,)).fetchone()["n"] == 0
    stored = conn.execute("SELECT status,attempts FROM processing_jobs WHERE document_id=%s AND kind='extract_achievement'", (doc_id,)).fetchone()
    assert stored == {"status": "failed", "attempts": 1}
    assert not worker.run_once()


def test_achievement_text_timeout_waits_for_manual_retry(setup, monkeypatch):
    conn, storage, _, _ = setup
    doc_id = source_document(setup, PUBLICATION)
    settings = Settings(retry_seconds=0)
    job = enqueue(conn, doc_id, settings)

    def timeout(*args, **kwargs):
        raise subprocess.TimeoutExpired("extractor", settings.job_timeout)

    monkeypatch.setattr("worker.service.subprocess.run", timeout)
    worker = Worker(conn, storage, settings)
    assert worker.run_once()
    stored = conn.execute("SELECT status,attempts FROM processing_jobs WHERE id=%s", (job["id"],)).fetchone()
    assert stored == {"status": "failed", "attempts": 1}
    assert not worker.run_once()


def test_migration_stops_legacy_automatic_retries(setup):
    conn, storage, _, _ = setup
    doc_id = source_document(setup, PUBLICATION)
    settings = Settings(retry_seconds=0)
    job = enqueue(conn, doc_id, settings)
    conn.execute("UPDATE processing_jobs SET attempts=1,max_attempts=3,last_error='TimeoutExpired' WHERE id=%s", (job["id"],))
    migration = Path("/migrations/14-achievement-manual-retry.sql").read_text(encoding="utf-8")
    conn.execute(migration)
    conn.execute(migration)
    stored = conn.execute("SELECT status,attempts,max_attempts,last_error FROM processing_jobs WHERE id=%s", (job["id"],)).fetchone()
    assert stored == {"status": "failed", "attempts": 1, "max_attempts": 1, "last_error": "TimeoutExpired"}
    assert not Worker(conn, storage, settings).run_once()


def test_migration_reschedules_old_job_and_preserves_existing_card(setup, llm):
    conn, storage, _, _ = setup
    doc_id = source_document(setup, PUBLICATION)
    settings = Settings(retry_seconds=0)
    enqueue(conn, doc_id, settings)
    worker = Worker(conn, storage, settings, llm)
    assert worker.run_once()
    legacy_version = "achievement-nlp-v3"
    conn.execute(
        """UPDATE processing_jobs SET idempotency_key=%s,payload=jsonb_set(payload,'{parser_version}',%s),
                 status='running',locked_at=now(),locked_by='previous-worker',attempts=1
           WHERE document_id=%s AND kind='extract_achievement'""",
        (f"extract_achievement:{doc_id}:{legacy_version}", Jsonb(legacy_version), doc_id),
    )
    document = conn.execute("SELECT * FROM recommendation_documents WHERE id=%s", (doc_id,)).fetchone()
    extraction = conn.execute("SELECT * FROM document_extractions WHERE document_id=%s", (doc_id,)).fetchone()
    parsed = parse_achievement(extraction["fragments"], "auto", llm, settings.job_timeout)
    parsed["parser_version"] = legacy_version
    with conn.transaction():
        save_import(conn, document, extraction, parsed)
    old = conn.execute("SELECT * FROM achievement_imports WHERE document_id=%s", (doc_id,)).fetchone()
    assert old["parser_version"] == legacy_version
    migration = Path("/migrations/13-llm-extraction.sql").read_text(encoding="utf-8")
    conn.execute(migration)
    conn.execute(migration)
    jobs = conn.execute(
        "SELECT status,payload->>'parser_version' AS parser FROM processing_jobs WHERE document_id=%s AND kind='extract_achievement'",
        (doc_id,),
    ).fetchall()
    assert sorted((job["parser"], job["status"]) for job in jobs) == [(PARSER_VERSION, "queued"), (legacy_version, "failed")]
    assert worker.run_once()
    new = conn.execute("SELECT * FROM achievement_imports WHERE document_id=%s AND parser_version=%s", (doc_id,PARSER_VERSION)).fetchone()
    assert new["outcome"] == "needs_information" and new["achievement_version_id"] is None
    assert any(w["code"] == "existing_card_retained" for w in new["warnings"])
    assert conn.execute("SELECT count(*) n FROM achievement_document_links WHERE document_id=%s", (doc_id,)).fetchone()["n"] == 1
    assert conn.execute("SELECT title FROM achievement_versions WHERE id=%s", (old["achievement_version_id"],)).fetchone()["title"] == "Объяснимый подбор научных конкурсов"
