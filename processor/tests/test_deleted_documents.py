from worker.service import Settings, Worker, enqueue
from .test_queue import environment, setup, add_document


def delete(conn, document):
    conn.execute("""INSERT INTO achievement_document_deletions(document_id,student_id,deleted_by,reason)
                    SELECT id,student_id,uploaded_by,'test deletion' FROM recommendation_documents WHERE id=%s""", (document,))
    conn.execute("UPDATE processing_jobs SET status='failed',finished_at=now(),locked_at=NULL,locked_by=NULL WHERE document_id=%s AND status IN ('queued','running')", (document,))
    conn.execute("UPDATE recommendation_documents SET storage_status='deleting' WHERE id=%s", (document,))


def test_late_text_worker_cannot_restore_deleted_document(setup):
    conn, storage, _, _ = setup
    doc = add_document(setup)
    conn.execute("UPDATE recommendation_documents SET purpose='achievement',student_id='f47ac10b-58cc-4372-a567-0e02b2c3d479' WHERE id=%s", (doc,))
    settings = Settings(retry_seconds=0)
    enqueue(conn, doc, settings)
    worker = Worker(conn, storage, settings)
    job = worker.claim()
    original = conn.execute("SELECT * FROM recommendation_documents WHERE id=%s", (doc,)).fetchone()
    delete(conn, doc)
    assert not worker.finish(job, original, {"text_content":"text","fragments":[],"extracted_fields":{},"warnings":[]}, 'a'*64)
    assert conn.execute("SELECT count(*) n FROM document_extractions WHERE document_id=%s", (doc,)).fetchone()['n'] == 0
    assert conn.execute("SELECT storage_status FROM recommendation_documents WHERE id=%s", (doc,)).fetchone()['storage_status'] == 'deleting'


def test_late_achievement_parser_cannot_create_deleted_card(setup):
    conn, storage, _, _ = setup
    doc = add_document(setup)
    conn.execute("UPDATE recommendation_documents SET purpose='achievement',student_id='f47ac10b-58cc-4372-a567-0e02b2c3d479' WHERE id=%s", (doc,))
    settings = Settings(retry_seconds=0)
    enqueue(conn, doc, settings)
    worker = Worker(conn, storage, settings)
    assert worker.run_once()
    job = worker.claim()
    assert job['kind'] == 'extract_achievement'
    delete(conn, doc)
    worker.process(job)
    assert conn.execute("SELECT count(*) n FROM achievement_imports WHERE document_id=%s", (doc,)).fetchone()['n'] == 0
    assert conn.execute("SELECT count(*) n FROM achievement_document_links WHERE document_id=%s", (doc,)).fetchone()['n'] == 0
