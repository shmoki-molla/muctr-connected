"""Prepare sources for manual review while the LLM is tested offline.

No inferred metadata or conditions, no issue for every document line.
One unresolved gate prevents missing requirements from becoming eligibility.
"""
COMPETITION_PARSER_VERSION = "competition-criteria-v3"
LEGACY_MANUAL_PARSER_VERSION = "competition-manual-v2"
LEGACY_COMPETITION_PARSER_VERSION = "competition-rules-v1"


def prepare_competition(sources):
    if not sources or sum(len(item["text"]) for item in sources) > 2_000_000:
        raise ValueError("Competition sources must be nonempty and at most 2 million characters")
    proof = None
    for document in sources:
        for index, fragment in enumerate(document["fragments"]):
            if fragment["text"].strip():
                proof = {"documentId": document["documentId"], "extractionId": document["extractionId"],
                         "fragmentIndex": index, "quote": fragment["text"][:3000], "locator": fragment["locator"], "method": "extracted"}
                break
        if proof:
            break
    issue = {"id": "manual-review", "code": "automatic_extraction_disabled"}
    children = []
    if proof:
        issue["source"] = proof
        issue["ruleIds"] = ["review-required"]
        children.append({"id": "review-required", "attribute": "manual_check", "operator": "unknown", "required": True,
                         "value": "Требования пока не извлечены автоматически. Нужна проверка положения.", "source": proof})
    else:
        issue["code"] = "no_text"
    return {"fields": {}, "requirements": {"id": "root", "op": "and", "children": children},
            "requiredDocuments": [], "issues": [issue],
            "sources": [{key: item[key] for key in ("documentId", "extractionId", "role", "sha256")} for item in sources]}
