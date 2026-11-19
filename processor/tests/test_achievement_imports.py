from io import BytesIO
from pathlib import Path

from docx import Document

from worker.achievements import PARSER_VERSION, LEGACY_PARSER_VERSION, parse_achievement
from worker.achievement_imports import save_import
from worker.service import Settings, Worker, enqueue
from .test_queue import environment, setup, add_document
from .test_achievements import PUBLICATION
from psycopg.types.json import Jsonb
import uuid
import pytest
from .test_publications import response


@pytest.fixture(autouse=True)
def publication_model_response(monkeypatch):
    # Deterministic HTTP boundary substitute: DB atomicity/idempotency tests do
    # not need a GPU. Actual artifact parity is checked separately.
    def predict(text):
        return response(text, title=["Объяснимый подбор научных конкурсов"], authors=["Иванов И.И.", "Петров П.П."],
                        publication_date=["15 апреля 2026 года"], journal=["Университетская наука"],
                        doi=["https://doi.org/10.1234/ABC.2026.7."], udc=["004.891.2"],
                        abstract=["Предложена система подбора конкурсов."], keywords=["конкурсы; рекомендации; портфолио"])
    monkeypatch.setattr("worker.publications.predict", predict)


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


def test_text_to_draft_pipeline_is_atomic_and_retry_does_not_duplicate(setup):
    conn, storage, _, _ = setup
    settings = Settings(retry_seconds=0)
    doc_id = source_document(setup, PUBLICATION)
    enqueue(conn, doc_id, settings)
    worker = Worker(conn, storage, settings)
    assert worker.run_once()  # Text extraction schedules the parser atomically.
    assert worker.run_once()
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
    conn.execute("UPDATE processing_jobs SET status='queued',finished_at=NULL WHERE document_id=%s AND kind='extract_achievement'", (doc_id,))
    assert worker.run_once()
    assert conn.execute("SELECT achievement_version_id FROM achievement_imports WHERE document_id=%s", (doc_id,)).fetchone()["achievement_version_id"] == version_id
    assert conn.execute("SELECT count(*) n FROM recommendation_audit_events WHERE achievement_version_id=%s", (version_id,)).fetchone()["n"] == 1
    conn.execute(Path("/migrations/06-achievement-imports.sql").read_text(encoding="utf-8"))
    assert conn.execute("SELECT id FROM achievement_imports WHERE document_id=%s", (doc_id,)).fetchone()["id"] == imported["id"]
    # A new parser version must not overwrite or duplicate a card already linked to the document.
    document = conn.execute("SELECT * FROM recommendation_documents WHERE id=%s", (doc_id,)).fetchone()
    extraction = conn.execute("SELECT * FROM document_extractions WHERE id=%s", (imported["extraction_id"],)).fetchone()
    proposal = parse_achievement(extraction["fragments"])
    proposal["parser_version"] += "-next"
    before = conn.execute("SELECT count(*) n FROM achievements").fetchone()["n"]
    with conn.transaction():
        save_import(conn, document, extraction, proposal)
    assert conn.execute("SELECT count(*) n FROM achievements").fetchone()["n"] == before
    assert conn.execute("SELECT achievement_id FROM achievement_document_links WHERE document_id=%s", (doc_id,)).fetchone()["achievement_id"] == version["achievement_id"]


def test_unknown_type_retains_proposal_without_fabricated_card(setup):
    conn, storage, _, _ = setup
    doc_id = source_document(setup, "Неизвестный документ без реквизитов")
    settings = Settings()
    enqueue(conn, doc_id, settings)
    worker = Worker(conn, storage, settings)
    assert worker.run_once() and worker.run_once()
    result = conn.execute("SELECT * FROM achievement_imports WHERE document_id=%s", (doc_id,)).fetchone()
    assert result["outcome"] == "needs_information" and result["achievement_version_id"] is None
    assert any(w["code"] == "unknown_or_ambiguous_type" for w in result["warnings"])


def test_parser_failure_rolls_back_card_and_import(setup, monkeypatch):
    conn, storage, _, _ = setup
    doc_id = source_document(setup, PUBLICATION)
    settings = Settings(retry_seconds=0)
    enqueue(conn, doc_id, settings)
    worker = Worker(conn, storage, settings)
    assert worker.run_once()

    def fail_after_insert(conn, document, extraction, parsed):
        conn.execute("INSERT INTO achievements(student_id,kind) VALUES(%s,'other')", (document["student_id"],))
        raise RuntimeError("simulated interruption")

    before = conn.execute("SELECT count(*) n FROM achievements").fetchone()["n"]
    monkeypatch.setattr("worker.service.save_import", fail_after_insert)
    assert worker.run_once()
    assert conn.execute("SELECT count(*) n FROM achievements").fetchone()["n"] == before
    assert conn.execute("SELECT count(*) n FROM achievement_imports WHERE document_id=%s", (doc_id,)).fetchone()["n"] == 0


def test_legacy_queue_then_new_proposal_preserves_existing_card(setup):
    conn, storage, _, _ = setup
    doc_id = source_document(setup, PUBLICATION)
    settings = Settings(retry_seconds=0)
    enqueue(conn, doc_id, settings)
    worker = Worker(conn, storage, settings)
    assert worker.run_once()
    # Simulate an achievement job already queued before the deployment.
    conn.execute("UPDATE processing_jobs SET payload=jsonb_set(payload,'{parser_version}',%s) WHERE document_id=%s AND kind='extract_achievement'", (Jsonb(LEGACY_PARSER_VERSION), doc_id))
    assert worker.run_once()
    old = conn.execute("SELECT * FROM achievement_imports WHERE document_id=%s", (doc_id,)).fetchone()
    assert old["parser_version"] == LEGACY_PARSER_VERSION
    conn.execute("""INSERT INTO processing_jobs(kind,document_id,idempotency_key,payload) VALUES('extract_achievement',%s,%s,%s)""", (doc_id,str(uuid.uuid4()),Jsonb({"parser_version":PARSER_VERSION,"extraction_id":str(old["extraction_id"])})))
    assert worker.run_once()
    new = conn.execute("SELECT * FROM achievement_imports WHERE document_id=%s AND parser_version=%s", (doc_id,PARSER_VERSION)).fetchone()
    assert new["outcome"] == "needs_information" and new["achievement_version_id"] is None
    assert any(w["code"] == "existing_card_retained" for w in new["warnings"])
    assert conn.execute("SELECT count(*) n FROM achievement_document_links WHERE document_id=%s", (doc_id,)).fetchone()["n"] == 1
    assert conn.execute("SELECT title FROM achievement_versions WHERE id=%s", (old["achievement_version_id"],)).fetchone()["title"] == "Объяснимый подбор научных конкурсов"
