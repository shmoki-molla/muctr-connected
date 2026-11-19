"""Extraction subprocess: a timeout or native-parser failure cannot hang the worker."""

import json
import sys
from pathlib import Path
from zipfile import BadZipFile

import pypdfium2 as pdfium

from .extraction import ExtractionError, extract


def main():
    try:
        result = extract(sys.argv[1], sys.argv[3])
        envelope = {"result": result}
    except (ExtractionError, ValueError, OSError, BadZipFile, pdfium.PdfiumError) as exc:
        envelope = {"error": str(exc)[:1000], "permanent": True}
    except Exception as exc:
        envelope = {"error": f"{type(exc).__name__}: {exc}"[:1000], "permanent": False}
    Path(sys.argv[2]).write_text(json.dumps(envelope, ensure_ascii=False), encoding="utf-8")


if __name__ == "__main__":
    main()
