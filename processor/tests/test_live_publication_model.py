"""Opt-in real CUDA service -> queue -> draft, exclusively in the test DB."""
import os
from pathlib import Path

import pytest

from worker.service import Settings, Worker, enqueue
from .test_queue import environment, setup, add_document


@pytest.mark.skipif(os.getenv("RUN_REAL_PUBLICATION_MODEL") != "1", reason="requires the local CUDA service and a DOCX fixture")
def test_real_model_docx_creates_reviewable_publication_draft(setup):
    conn, storage, _, _ = setup
    doc_id = add_document(setup, content=Path(os.environ["REAL_MODEL_DOCX"]).read_bytes(), filename="article.docx")
    conn.execute("UPDATE recommendation_documents SET purpose='achievement',student_id='f47ac10b-58cc-4372-a567-0e02b2c3d479' WHERE id=%s", (doc_id,))
    settings = Settings(retry_seconds=0)
    enqueue(conn, doc_id, settings, hint="publication")
    worker = Worker(conn, storage, settings)
    assert worker.run_once()
    assert worker.run_once()
    imported = conn.execute("SELECT * FROM achievement_imports WHERE document_id=%s", (doc_id,)).fetchone()
    assert imported["parser_version"] == "achievement-nlp-v3"
    assert imported["outcome"] == "draft_created"
    fields = imported["parsed_fields"]
    assert fields["title"]["model_version"].startswith("gliner-article-int8-v2:")
    assert len(fields["title"]["value"]) > 5
    assert fields["authors"]["value"]
    assert fields["abstract"]["value"]
    version = conn.execute("SELECT * FROM achievement_versions WHERE id=%s", (imported["achievement_version_id"],)).fetchone()
    assert version["status"] == "draft" and version["reviewed_by"] is None
    assert version["title"] == fields["title"]["value"]
    publication = conn.execute("SELECT * FROM publication_details WHERE achievement_version_id=%s", (version["id"],)).fetchone()
    assert publication["abstract"] == fields["abstract"]["value"]
    fragments = conn.execute("SELECT fragments FROM document_extractions WHERE id=%s", (imported["extraction_id"],)).fetchone()["fragments"]
    for field in fields.values():
        for source in field["sources"]:
            assert source["method"] == "nlp_model"
            assert fragments[source["fragment_index"]]["text"][source["start"]:source["end"]] == source["quote"]
