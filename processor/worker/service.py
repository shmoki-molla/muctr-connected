import hashlib
import json
import logging
import os
import subprocess
import sys
import tempfile
import time
import uuid
from dataclasses import dataclass
from pathlib import Path

import psycopg
import urllib3
from minio import Minio
from psycopg.rows import dict_row
from psycopg.types.json import Jsonb

from .achievements import PARSER_VERSION, parse_achievement
from .achievement_imports import save_import
from .competition_analysis import COMPETITION_PARSER_VERSION
from .competition_processing import process_competition
from .llm import LLMClient, LLMError

MAX_BYTES = 25 * 1024 * 1024
LOG = logging.getLogger(__name__)


@dataclass(frozen=True)
class Settings:
    language: str = "rus+eng"
    job_timeout: int = 300
    lease_seconds: int = 600
    retry_seconds: int = 30

    def __post_init__(self):
        if self.job_timeout < 1 or self.lease_seconds < self.job_timeout + 60 or self.retry_seconds < 0:
            raise ValueError("Lease must exceed processing timeout by at least 60 seconds")
        if self.language not in ("rus+eng", "rus", "eng"):
            raise ValueError("OCR_LANG must be rus+eng, rus or eng")

    @property
    def extractor_version(self):
        # Bump v1 when extraction logic, dependencies, OCR data or limits change.
        return f"document-text-v1:{self.language}"

    @classmethod
    def from_env(cls):
        return cls(
            language=os.getenv("OCR_LANG", "rus+eng"),
            job_timeout=int(os.getenv("PROCESSOR_JOB_TIMEOUT", "300")),
            lease_seconds=int(os.getenv("PROCESSOR_LEASE_SECONDS", "600")),
            retry_seconds=int(os.getenv("PROCESSOR_RETRY_SECONDS", "30")),
        )


def connect():
    return psycopg.connect(os.environ["DATABASE_URL"], autocommit=True, row_factory=dict_row, connect_timeout=10)


def storage_client():
    return Minio(
        os.getenv("S3_ENDPOINT", "minio:9000"),
        access_key=os.environ["S3_ACCESS_KEY"],
        secret_key=os.environ["S3_SECRET_KEY"],
        secure=os.getenv("S3_SECURE", "false").lower() == "true",
        http_client=urllib3.PoolManager(timeout=urllib3.Timeout(connect=5, read=15), retries=0),
    )


def enqueue(conn, document_id, settings, hint="auto"):
    """Internal service operation; public API will enforce user permissions later."""
    if hint not in ("auto", "publication", "diploma", "certificate"):
        raise ValueError("Unsupported achievement type hint")
    with conn.transaction():
        document = conn.execute(
            "SELECT purpose,storage_status,original_filename FROM recommendation_documents WHERE id=%s FOR UPDATE", (document_id,)
        ).fetchone()
        if not document or document["storage_status"] != "ready":
            raise ValueError("Document must exist and have ready storage status")
        if Path(document["original_filename"]).suffix.lower() not in (".pdf", ".docx", ".png", ".jpg", ".jpeg"):
            raise ValueError("Unsupported document format")
        key = f"extract_document:{document_id}:{settings.extractor_version}"
        max_attempts = 1 if document["purpose"] == "achievement" else 3
        conn.execute(
            """INSERT INTO processing_jobs(kind,document_id,idempotency_key,payload,max_attempts)
               VALUES('extract_document',%s,%s,%s,%s) ON CONFLICT(idempotency_key) DO NOTHING""",
            (document_id, key, Jsonb({"extractor_version": settings.extractor_version, "achievement_hint": hint}), max_attempts),
        )
        return conn.execute("SELECT id,status FROM processing_jobs WHERE idempotency_key=%s", (key,)).fetchone()


class Worker:
    def __init__(self, conn, storage, settings=None, llm=None):
        self.conn = conn
        self.storage = storage
        self.settings = settings or Settings()
        self.llm = llm if llm is not None else LLMClient.from_env()

    def recover_expired(self):
        # Recover only this handler/version. Other kinds await their own processors.
        return self.conn.execute(
            """WITH expired AS (
                 SELECT id FROM processing_jobs WHERE status='running'
                   AND ((kind='extract_document' AND payload->>'extractor_version'=%s)
                     OR (kind='extract_achievement' AND payload->>'parser_version'=%s)
                     OR (kind='extract_competition' AND payload->>'parser_version'=%s AND payload->>'extractor_version'=%s))
                   AND locked_at < now() - %s * interval '1 second' FOR UPDATE SKIP LOCKED
               ) UPDATE processing_jobs j SET
                 status=CASE WHEN attempts >= max_attempts THEN 'failed' ELSE 'queued' END,
                 finished_at=CASE WHEN attempts >= max_attempts THEN now() ELSE NULL END,
                 locked_at=NULL,locked_by=NULL,available_at=now(),last_error='Worker lease expired'
               FROM expired e WHERE j.id=e.id""",
            (self.settings.extractor_version, PARSER_VERSION, COMPETITION_PARSER_VERSION,
             self.settings.extractor_version, self.settings.lease_seconds),
        ).rowcount

    def claim(self):
        token = str(uuid.uuid4())
        return self.conn.execute(
            """WITH next_job AS (
                 SELECT id FROM processing_jobs WHERE status='queued'
                   AND ((kind='extract_document' AND payload->>'extractor_version'=%s)
                     OR (kind='extract_achievement' AND payload->>'parser_version'=%s)
                     OR (kind='extract_competition' AND payload->>'parser_version'=%s AND payload->>'extractor_version'=%s))
                   AND attempts < max_attempts AND available_at <= now()
                 ORDER BY available_at,created_at,id FOR UPDATE SKIP LOCKED LIMIT 1
               ) UPDATE processing_jobs j SET status='running',attempts=attempts+1,
                 locked_at=now(),locked_by=%s,last_error=NULL
               FROM next_job n WHERE j.id=n.id RETURNING j.*""",
            (self.settings.extractor_version, PARSER_VERSION, COMPETITION_PARSER_VERSION,
             self.settings.extractor_version, token),
        ).fetchone()

    def fail(self, job, error, permanent=False):
        self.conn.execute(
            """UPDATE processing_jobs SET
                 status=CASE WHEN %s OR attempts >= max_attempts THEN 'failed' ELSE 'queued' END,
                 finished_at=CASE WHEN %s OR attempts >= max_attempts THEN now() ELSE NULL END,
                 available_at=now() + %s * interval '1 second',locked_at=NULL,locked_by=NULL,last_error=%s
               WHERE id=%s AND status='running' AND locked_by=%s""",
            (permanent, permanent, self.settings.retry_seconds * job["attempts"], str(error)[:1000], job["id"], job["locked_by"]),
        )

    def succeed(self, job):
        self.conn.execute(
            """UPDATE processing_jobs SET status='succeeded',finished_at=now(),locked_at=NULL,locked_by=NULL
               WHERE id=%s AND status='running' AND locked_by=%s""",
            (job["id"], job["locked_by"]),
        )

    def download(self, document, destination):
        if not 0 < document["file_size"] <= MAX_BYTES:
            raise ValueError("Invalid document size")
        response = self.storage.get_object(document["s3_bucket_name"], document["s3_object_key"])
        size = 0
        checksum = hashlib.sha256()
        deadline = time.monotonic() + 40
        try:
            with destination.open("wb") as output:
                while chunk := response.read(64 * 1024):
                    if time.monotonic() > deadline:
                        raise TimeoutError("Object download exceeded time limit")
                    size += len(chunk)
                    if size > document["file_size"] or size > MAX_BYTES:
                        raise ValueError("Object size exceeds declared size")
                    checksum.update(chunk)
                    output.write(chunk)
        finally:
            response.close()
            response.release_conn()
        if size != document["file_size"]:
            raise ValueError("Object size differs from declared size")
        digest = checksum.hexdigest()
        if document["sha256"] and document["sha256"] != digest:
            raise ValueError("Object checksum differs from declared checksum")
        return digest

    def finish(self, job, document, result, digest):
        # Check claim ownership and commit extraction + success together. A late worker
        # cannot write output after another process has recovered its lease.
        with self.conn.transaction():
            current = self.conn.execute("SELECT status,locked_by FROM processing_jobs WHERE id=%s FOR UPDATE", (job["id"],)).fetchone()
            if not current or current["status"] != "running" or current["locked_by"] != job["locked_by"]:
                return False
            current_doc = self.conn.execute(
                "SELECT * FROM recommendation_documents WHERE id=%s FOR UPDATE", (document["id"],)
            ).fetchone()
            if not current_doc or current_doc["storage_status"] != "ready":
                raise ValueError("Document is no longer available")
            if (current_doc["s3_bucket_name"], current_doc["s3_object_key"]) != (document["s3_bucket_name"], document["s3_object_key"]):
                raise ValueError("Document storage reference changed")
            if current_doc["sha256"] and current_doc["sha256"] != digest:
                raise ValueError("Document checksum changed")
            self.conn.execute(
                """INSERT INTO document_extractions(document_id,extractor_version,text_content,fragments,extracted_fields,warnings)
                   VALUES(%s,%s,%s,%s,%s,%s) ON CONFLICT(document_id,extractor_version) DO NOTHING""",
                (document["id"], self.settings.extractor_version, result["text_content"], Jsonb(result["fragments"]), Jsonb(result["extracted_fields"]), Jsonb(result["warnings"])),
            )
            self.conn.execute("UPDATE recommendation_documents SET sha256=%s WHERE id=%s", (digest, document["id"]))
            if current_doc["purpose"] == "achievement":
                extraction = self.conn.execute(
                    "SELECT id FROM document_extractions WHERE document_id=%s AND extractor_version=%s",
                    (document["id"], self.settings.extractor_version),
                ).fetchone()
                self.conn.execute(
                    """INSERT INTO processing_jobs(kind,document_id,idempotency_key,payload,max_attempts)
                       VALUES('extract_achievement',%s,%s,%s,1) ON CONFLICT(idempotency_key) DO NOTHING""",
                    (document["id"], f'extract_achievement:{document["id"]}:{PARSER_VERSION}',
                     Jsonb({"parser_version": PARSER_VERSION, "extraction_id": str(extraction["id"]),
                            "achievement_hint": job["payload"].get("achievement_hint", "auto")})),
                )
            self.succeed(job)
        return True

    def process(self, job):
        try:
            if job["kind"] in ("extract_achievement", "extract_competition") and not self.conn.execute(
                "SELECT id FROM processing_jobs WHERE id=%s AND status='running' AND locked_by=%s",
                (job["id"], job["locked_by"]),
            ).fetchone():
                return
            if job["kind"] == "extract_competition":
                process_competition(self, job)
                return
            if job["kind"] == "extract_achievement":
                self.process_achievement(job)
                return
            document = self.conn.execute("SELECT * FROM recommendation_documents WHERE id=%s", (job["document_id"],)).fetchone()
            if not document or document["storage_status"] != "ready":
                raise ValueError("Document is not ready")
            suffix = Path(document["original_filename"]).suffix.lower()
            if suffix not in (".pdf", ".docx", ".jpg", ".jpeg", ".png"):
                raise ValueError("Unsupported format")
            with tempfile.TemporaryDirectory(prefix="muctr-extract-") as temporary:
                source = Path(temporary) / ("input" + suffix)
                target = Path(temporary) / "result.json"
                digest = self.download(document, source)
                subprocess.run(
                    [sys.executable, "-m", "worker.extract_cli", str(source), str(target), self.settings.language],
                    check=True, timeout=self.settings.job_timeout, capture_output=True,
                )
                envelope = json.loads(target.read_text(encoding="utf-8"))
                if "error" in envelope:
                    self.fail(job, envelope["error"], envelope.get("permanent", False))
                    return
                self.finish(job, document, envelope["result"], digest)
        except LLMError as exc:
            self.fail(job, exc, permanent=not exc.retryable)
        except ValueError as exc:
            self.fail(job, exc, permanent=True)
        except Exception as exc:
            # Keep subprocess output and connection credentials out of job diagnostics.
            LOG.warning("Job %s failed: %s", job["id"], type(exc).__name__)
            self.fail(job, type(exc).__name__)

    def process_achievement(self, job):
        existing = self.conn.execute(
            "SELECT id FROM achievement_imports WHERE document_id=%s AND parser_version=%s",
            (job["document_id"], PARSER_VERSION),
        ).fetchone()
        if existing:
            self.succeed(job)
            return
        extraction = self.conn.execute(
            """SELECT e.* FROM document_extractions e JOIN recommendation_documents d ON d.id=e.document_id
               WHERE e.id=%s AND e.document_id=%s AND d.storage_status='ready' AND d.purpose='achievement'""",
            (job["payload"].get("extraction_id"), job["document_id"]),
        ).fetchone()
        if not extraction:
            raise ValueError("Source extraction is missing")
        parsed = parse_achievement(extraction["fragments"], job["payload"].get("achievement_hint", "auto"),
                                   self.llm, self.settings.job_timeout)
        # Existing imported results remain unchanged; claims and document lock serialize retries.
        with self.conn.transaction():
            self.conn.execute("SELECT pg_advisory_xact_lock(746633)")
            current = self.conn.execute("SELECT status,locked_by FROM processing_jobs WHERE id=%s FOR UPDATE", (job["id"],)).fetchone()
            if not current or current["status"] != "running" or current["locked_by"] != job["locked_by"]:
                return
            document = self.conn.execute("SELECT * FROM recommendation_documents WHERE id=%s FOR UPDATE", (job["document_id"],)).fetchone()
            if not document or document["purpose"] != "achievement" or not document["student_id"] or document["storage_status"] != "ready":
                raise ValueError("Document is not a ready student achievement")
            parsed["warnings"] = extraction["warnings"] + parsed["warnings"]
            save_import(self.conn, document, extraction, parsed)
            self.succeed(job)

    def run_once(self):
        self.recover_expired()
        job = self.claim()
        if not job:
            return False
        self.process(job)
        return True
