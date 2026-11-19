import argparse
import json
import logging
import signal
import threading
import uuid

import psycopg

from .service import Settings, Worker, connect, enqueue, storage_client


def main():
    parser = argparse.ArgumentParser(description="Internal document processing worker")
    commands = parser.add_subparsers(dest="command", required=True)
    run = commands.add_parser("run")
    run.add_argument("--once", action="store_true", help="Process at most one job and exit")
    add = commands.add_parser("enqueue")
    add.add_argument("document_id", type=uuid.UUID)
    add.add_argument("--type", choices=("auto", "publication", "diploma", "certificate"), default="auto")
    args = parser.parse_args()
    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(message)s")
    settings = Settings.from_env()
    if args.command == "enqueue":
        with connect() as conn:
            print(json.dumps(enqueue(conn, args.document_id, settings, args.type), default=str))
        return
    stop = threading.Event()
    for sig in (signal.SIGINT, signal.SIGTERM):
        signal.signal(sig, lambda *_: stop.set())
    storage = storage_client()
    while not stop.is_set():
        try:
            with connect() as conn:
                worker = Worker(conn, storage, settings)
                while not stop.is_set():
                    processed = worker.run_once()
                    if args.once:
                        return
                    if not processed:
                        stop.wait(2)
        except psycopg.Error as exc:
            logging.warning("Database unavailable: %s", type(exc).__name__)
            if args.once:
                raise
            stop.wait(5)


if __name__ == "__main__":
    main()
