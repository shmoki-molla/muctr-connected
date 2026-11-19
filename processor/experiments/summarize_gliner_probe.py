"""Export measurements/candidates without copying complete input articles into Git."""
import argparse
import json
from pathlib import Path


def summarize(path):
    raw = json.loads(path.read_text(encoding="utf-8"))
    result = {key: value for key, value in raw.items() if key != "documents"}
    documents = []
    for document in raw["documents"]:
        fields = document["baseline"]["fields"]
        baseline = {key: fields[key]["value"] for key in ("title", "authors", "udc", "doi", "venue", "event_date", "publication_year") if key in fields}
        baseline["abstractCharacters"] = len(fields.get("abstract", {}).get("value", ""))
        baseline["keywordCount"] = len(fields.get("keywords", {}).get("value", []))
        documents.append({key: document[key] for key in ("name", "sourceMode", "sha256", "fragmentCount", "inputTruncated")})
        documents[-1].update({"inputCharacters": len(document["text"]), "selectedFragments": len(document["inputFragments"]), "baseline": baseline, "runs": document["runs"]})
    result["documents"] = documents
    return result


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("reports", nargs="+", type=Path)
    parser.add_argument("--output", required=True, type=Path)
    args = parser.parse_args()
    args.output.parent.mkdir(parents=True, exist_ok=True)
    args.output.write_text(json.dumps([summarize(path) for path in args.reports], ensure_ascii=False, indent=2), encoding="utf-8")


if __name__ == "__main__":
    main()
