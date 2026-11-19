"""Authenticated local HTTP bridge from the Docker worker to the Windows GPU."""
import argparse
import hmac
import json
import logging
import os
import threading
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

from .runtime import PublicationModel

MAX_REQUEST = 8_100_000


def handler(model, token):
    lock = threading.Lock()

    class Handler(BaseHTTPRequestHandler):
        def setup(self):
            super().setup()
            self.connection.settimeout(30)

        def reply(self, status, data):
            body = json.dumps(data, ensure_ascii=False, allow_nan=False).encode("utf-8")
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
            self.reply(200, {"ready": True, "model_version": model.version})

        def do_POST(self):
            if not self.authorized():
                return self.reply(401, {"error": "unauthorized"})
            if self.path != "/extract":
                return self.reply(404, {"error": "not_found"})
            try:
                length = int(self.headers.get("Content-Length", "0"))
                if not 0 < length <= MAX_REQUEST:
                    return self.reply(413, {"error": "request_too_large"})
                data = json.loads(self.rfile.read(length))
                text = data.get("text")
                if not isinstance(text, str) or len(text) > 2_000_000:
                    return self.reply(400, {"error": "invalid_text"})
            except (ValueError, AttributeError):
                return self.reply(400, {"error": "invalid_request"})
            if not lock.acquire(blocking=False):
                return self.reply(503, {"error": "model_busy"})
            try:
                self.reply(200, model.predict(text))
            except Exception:
                logging.exception("Publication inference failed")
                self.reply(500, {"error": "inference_failed"})
            finally:
                lock.release()

    return Handler


def main():
    args = argparse.ArgumentParser()
    args.add_argument("--checkpoint", type=Path, required=True)
    args.add_argument("--env-file", type=Path, required=True)
    args.add_argument("--host", default="127.0.0.1")
    args.add_argument("--port", type=int, default=8091)
    args.add_argument("--pid-file", type=Path)
    settings = args.parse_args()
    env = dict(line.strip().split("=", 1) for line in settings.env_file.read_text(encoding="utf-8-sig").splitlines()
               if line.strip() and not line.lstrip().startswith("#") and "=" in line)
    token = env.get("PUBLICATION_MODEL_TOKEN", "").strip().strip('"\'')
    if len(token) < 32:
        raise ValueError("Set PUBLICATION_MODEL_TOKEN to at least 32 random characters")
    logging.basicConfig(level=logging.INFO)
    model = PublicationModel(settings.checkpoint)
    server = ThreadingHTTPServer((settings.host, settings.port), handler(model, token))
    if settings.pid_file:
        settings.pid_file.write_text(str(os.getpid()), encoding="ascii")
    print(f"Publication model ready at {settings.host}:{settings.port}: {model.version}", flush=True)
    server.serve_forever()


if __name__ == "__main__":
    main()
