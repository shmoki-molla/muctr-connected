import json
import re

def schema(ids):
    properties = {}
    properties["text"] = {"type": "string"}
    properties["source_ids"] = {"type": "array", "items": {"type": "string", "enum": ids}}
    return {"type": "object", "properties": {"requirements": {"type": "array", "items": {
        "type": "object", "properties": properties, "required": list(properties), "additionalProperties": False}}},
        "required": ["requirements"], "additionalProperties": False}


def parse_result(raw, ids):
    try:
        data = json.loads(raw)
    except ValueError:
        return [], [{"code": "invalid_json"}]
    if not isinstance(data, dict) or set(data) != {"requirements"} or not isinstance(data["requirements"], list):
        return [], [{"code": "invalid_shape"}]
    valid, issues = [], []
    for index, item in enumerate(data["requirements"]):
        if (not isinstance(item, dict) or set(item) != {"text", "source_ids"}
                or not isinstance(item["text"], str) or not item["text"].strip()
                or not isinstance(item["source_ids"], list)
                or any(not isinstance(s, str) or s not in ids for s in item["source_ids"])):
            issues.append({"code": "invalid_item", "index": index})
            continue
        if not item["source_ids"]:
            issues.append({"code": "missing_evidence", "index": index})
        valid.append(item)
    return valid, issues


def merge_results(results, sources):
    # Only exact normalized duplicates; never merge different numeric limits.
    merged = {}
    for chunk_id, items in results:
        for item in items:
            key = re.sub(r"\s+", " ", item["text"] or "").strip().casefold()
            if key not in merged:
                merged[key] = {**item, "source_ids": [], "chunks": []}
            target = merged[key]
            target["source_ids"] = list(dict.fromkeys(target["source_ids"] + item["source_ids"]))
            target["chunks"] = list(dict.fromkeys(target["chunks"] + [chunk_id]))
    return [{**item, "quotes": [{"source_id": s, "text": sources[s]} for s in item["source_ids"]]}
            for item in merged.values()]


