"""Verify the live bridge on a saved extraction without changing app data."""
import argparse
import json
import os
from pathlib import Path

from worker.publications import parse_publication


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("extraction", type=Path)
    parser.add_argument("--env-file", type=Path, required=True)
    parser.add_argument("--output", type=Path, required=True)
    args = parser.parse_args()
    if args.output.exists():
        raise ValueError("Use a new report path")
    settings = dict(line.split("=", 1) for line in args.env_file.read_text(encoding="utf-8-sig").splitlines()
                    if "=" in line and not line.lstrip().startswith("#"))
    os.environ["PUBLICATION_MODEL_URL"] = "http://127.0.0.1:8091"
    os.environ["PUBLICATION_MODEL_TOKEN"] = settings["PUBLICATION_MODEL_TOKEN"].strip().strip('"\'')
    extraction = json.loads(args.extraction.read_text(encoding="utf-8"))
    parsed = parse_publication(extraction["fragments"])
    args.output.write_text(json.dumps(parsed, ensure_ascii=False, indent=2, allow_nan=False), encoding="utf-8")
    print(json.dumps({"parser_version": parsed["parser_version"], "fields": list(parsed["fields"]),
                      "title": parsed["fields"].get("title", {}).get("value"), "report": str(args.output)}, ensure_ascii=False))


if __name__ == "__main__":
    main()
