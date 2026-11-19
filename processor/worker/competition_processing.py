import uuid

from psycopg.types.json import Jsonb

from .competition_manual import COMPETITION_PARSER_VERSION
from .competition_client import prepare_competition


def process_competition(worker, job):
    conn = worker.conn
    version_id = job["competition_version_id"]
    version = job["payload"]["extractor_version"]
    rows = conn.execute(
        """SELECT d.id,d.sha256,d.storage_status,cd.role,e.id extraction_id,e.text_content,e.fragments,e.warnings,
           j.status job_status FROM competition_documents cd JOIN recommendation_documents d ON d.id=cd.document_id
           LEFT JOIN document_extractions e ON e.document_id=d.id AND e.extractor_version=%s
           LEFT JOIN processing_jobs j ON j.idempotency_key='extract_document:'||d.id::text||':'||%s
           WHERE cd.competition_version_id=%s ORDER BY cd.role,d.id""", (version, version, version_id)
    ).fetchall()
    if not rows:
        raise ValueError("Competition has no sources")
    if any(row["storage_status"] != "ready" for row in rows):
        raise ValueError("Competition source is unavailable")
    if any(not row["extraction_id"] for row in rows):
        if any(not row["extraction_id"] and row["job_status"] in (None, "failed") for row in rows):
            raise ValueError("Text extraction failed or was not scheduled; retry processing or replace the source")
        # Waiting for OCR is a dependency wait, not a failed parser attempt.
        conn.execute("""UPDATE processing_jobs SET status='queued',attempts=attempts-1,locked_at=NULL,locked_by=NULL,
                       available_at=now()+interval '2 seconds' WHERE id=%s AND locked_by=%s AND status='running'""", (job["id"], job["locked_by"]))
        return
    sources = [{"documentId": str(row["id"]), "extractionId": str(row["extraction_id"]), "sha256": row["sha256"],
                "role": row["role"], "text": row["text_content"], "fragments": row["fragments"], "warnings": row["warnings"]} for row in rows]
    result = prepare_competition(sources)
    with conn.transaction():
        # Same lock order as administrator mutations, with ownership rechecked before writing.
        conn.execute("SELECT pg_advisory_xact_lock(746634)")
        current = conn.execute("SELECT status,locked_by FROM processing_jobs WHERE id=%s FOR UPDATE", (job["id"],)).fetchone()
        if not current or current["status"] != "running" or current["locked_by"] != job["locked_by"]:
            return
        conn.execute("""INSERT INTO competition_extractions(id,competition_version_id,parser_version,extractor_version,fields,requirements,required_documents,issues,sources)
                        VALUES(%s,%s,%s,%s,%s,%s,%s,%s,%s)
                        ON CONFLICT(competition_version_id,parser_version,extractor_version) DO NOTHING""",
                     (uuid.uuid4(), version_id, COMPETITION_PARSER_VERSION, version, Jsonb(result["fields"]), Jsonb(result["requirements"]),
                      Jsonb(result["requiredDocuments"]), Jsonb(result["issues"]), Jsonb(result["sources"])))
        conn.execute("UPDATE processing_jobs SET status='succeeded',finished_at=now(),locked_at=NULL,locked_by=NULL WHERE id=%s", (job["id"],))
