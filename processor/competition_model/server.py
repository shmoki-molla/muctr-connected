"""Authenticated local bridge from Docker to the Windows GPU ensemble."""
import argparse
import hmac
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
import json
import logging
from pathlib import Path
import threading
import uuid

from .pipeline import Ensemble


def handler(engine, token):
    lock = threading.Lock()

    class Handler(BaseHTTPRequestHandler):
        def setup(self):
            super().setup()
            self.connection.settimeout(30)

        def reply(self, status, data):
            body = json.dumps(data, ensure_ascii=False).encode("utf-8")
            self.send_response(status)
            self.send_header("Content-Type", "application/json; charset=utf-8")
            self.send_header("Content-Length", str(len(body)))
            self.end_headers()
            try:
                self.wfile.write(body)
            except (BrokenPipeError, ConnectionResetError):
                pass

        def authorized(self):
            return hmac.compare_digest(self.headers.get("Authorization", ""), "Bearer " + token)

        def do_GET(self):
            if not self.authorized():
                return self.reply(401, {"error": "unauthorized"})
            if self.path != "/health":
                return self.reply(404, {"error": "not_found"})
            self.reply(200, {"ready": True, "model_version": "competition-criteria-v3", "device": "gpu"})

        def do_POST(self):
            if not self.authorized():
                return self.reply(401, {"error": "unauthorized"})
            if self.path != "/extract":
                return self.reply(404, {"error": "not_found"})
            try:
                size = int(self.headers.get("Content-Length", "0"))
                if not 0 < size <= 18_000_000:
                    return self.reply(413, {"error": "request_too_large"})
                data = json.loads(self.rfile.read(size))
                sources = data["sources"]
                if not isinstance(sources, list) or not 0 < len(sources) <= 100:
                    raise ValueError("invalid sources")
                characters = 0
                for source in sources:
                    if not all(isinstance(source.get(k), str) for k in ("documentId", "extractionId", "sha256", "role", "text")):
                        raise ValueError("invalid source")
                    if not isinstance(source.get("fragments"), list):
                        raise ValueError("invalid fragments")
                    for fragment in source["fragments"]:
                        if not isinstance(fragment.get("text"), str) or not isinstance(fragment.get("locator", {}), dict):
                            raise ValueError("invalid fragment")
                        characters += len(fragment["text"])
                if characters > 2_000_000:
                    raise ValueError("text too long")
            except (KeyError, TypeError, AttributeError, ValueError):
                return self.reply(400, {"error": "invalid_request"})
            if not lock.acquire(blocking=False):
                return self.reply(503, {"error": "model_busy"})
            request_id = uuid.uuid4().hex
            try:
                self.reply(200, engine.predict(sources, request_id))
            except Exception:
                logging.exception("Competition inference failed: %s", request_id)
                self.reply(500, {"error": "inference_failed", "request_id": request_id})
            finally:
                lock.release()

    return Handler


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("--env-file", type=Path, required=True)
    parser.add_argument("--host", default="127.0.0.1")
    parser.add_argument("--port", type=int, default=8092)
    args = parser.parse_args()
    env = dict(line.strip().split("=", 1) for line in args.env_file.read_text(encoding="utf-8-sig").splitlines()
               if line.strip() and not line.lstrip().startswith("#") and "=" in line)
    token = env.get("COMPETITION_MODEL_TOKEN", "").strip().strip('"\'')
    if len(token) < 32:
        raise ValueError("COMPETITION_MODEL_TOKEN must contain at least 32 characters")
    root = Path(__file__).resolve().parents[2]
    engine = Ensemble(root, root / "processor/experiments/.venv/competition-service/runs")
    logging.basicConfig(level=logging.INFO)
    server = ThreadingHTTPServer((args.host, args.port), handler(engine, token))
    print(f"Competition ensemble ready on port {args.port}; GPU only", flush=True)
    server.serve_forever()


if __name__ == "__main__":
    main()
