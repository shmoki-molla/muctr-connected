"""Publication model client and lossless mapping to the existing draft schema."""
import json
import math
import os
import re
import urllib.error
import urllib.request

from .adaptive_achievements import parse_date

PARSER_VERSION = "achievement-nlp-v3"
MODEL_FIELDS = ("title", "authors", "abstract", "keywords", "journal", "publication_year",
                "doi", "udc", "publication_date", "received_date", "accepted_date")


class PublicationModelUnavailable(RuntimeError):
    """Retryable service failure; never silently substitute the old templates."""


def predict(text):
    url = os.getenv("PUBLICATION_MODEL_URL", "").rstrip("/")
    token = os.getenv("PUBLICATION_MODEL_TOKEN", "")
    if not url or len(token) < 32:
        raise PublicationModelUnavailable("Publication model service is not configured")
    request = urllib.request.Request(url + "/extract", data=json.dumps({"text": text}, ensure_ascii=False).encode("utf-8"),
                                     headers={"Content-Type": "application/json", "Authorization": "Bearer " + token}, method="POST")
    try:
        # No proxy for the local bridge; do not forward documents or tokens elsewhere.
        with urllib.request.build_opener(urllib.request.ProxyHandler({})).open(request, timeout=180) as response:
            raw = response.read(4_000_001)
        if len(raw) > 4_000_000:
            raise ValueError("Model response is too large")
        return json.loads(raw)
    except (urllib.error.URLError, TimeoutError, OSError, ValueError) as exc:
        raise PublicationModelUnavailable("Publication model service is unavailable or returned invalid data") from exc


def parse_publication(fragments, predictor=None):
    # Keep exact offsets into extraction fragments, including OCR output.
    text, ranges = "", []
    for index, fragment in enumerate(fragments):
        if not fragment["text"]:
            continue
        # Match extraction.text_content exactly: blank blocks are omitted and
        # paragraphs/pages are separated by two newlines.
        if ranges:
            text += "\n\n"
        start = len(text)
        text += fragment["text"]
        ranges.append((start, len(text), index, fragment))
    if len(text) > 2_000_000:
        raise ValueError("Achievement text exceeds 2 million characters")
    result = (predictor or predict)(text)
    if (not isinstance(result.get("model_version"), str) or not result["model_version"].startswith("gliner-article-int8-v2:")
            or result.get("context_characters") != min(len(text), 16000)
            or result.get("truncated") != (len(text) > 16000)
            or set(result.get("predicted", {})) != set(MODEL_FIELDS)):
        raise PublicationModelUnavailable("Unexpected publication model response")
    fields, warnings = {}, [{"code": "model_requires_review"}, {"code": "ownership_requires_review"}]
    if result["truncated"]:
        warnings.append({"code": "model_context_limit"})
    for name, spans in result["predicted"].items():
        candidates = []
        if not isinstance(spans, list):
            raise PublicationModelUnavailable("Invalid publication candidates")
        for span in sorted(spans, key=lambda item: item["start"]):
            a, b, quote, score = span["start"], span["end"], span["text"], span["mean_score"]
            if (type(a) is not int or type(b) is not int or not 0 <= a < b <= min(len(text), 16000)
                    or quote != text[a:b] or not math.isfinite(score) or not 0 <= score <= 1):
                raise PublicationModelUnavailable("Invalid publication source offsets/scores")
            sources = []
            for start, end, index, fragment in ranges:
                left, right = max(a, start), min(b, end)
                if left < right:
                    sources.append({"quote": text[left:right], "locator": fragment["locator"], "fragment_index": index,
                                    "method": "nlp_model", "model_version": result["model_version"],
                                    "confidence": score, "start": left-start, "end": right-start})
            value = re.sub(r"\s+", " ", quote).strip()
            if name == "doi":
                value = re.sub(r"^(?:https?://(?:dx\.)?doi\.org/|doi\s*:\s*)", "", value, flags=re.I).rstrip(".,;").lower()
            if value:
                candidates.append({"value": value, "sources": sources, "confidence": score})
        if not candidates:
            continue
        target = "venue" if name == "journal" else name
        if name in ("authors", "keywords"):
            values = []
            for candidate in candidates:
                for item in re.split(r"[;\n]+" + (r"|,\s*" if name == "keywords" else ""), candidate["value"]):
                    item = item.strip(" ,;\t")
                    if item and item.casefold() not in {v.casefold() for v in values}:
                        values.append(item)
            fields[target] = {"value": values, "sources": [s for c in candidates for s in c["sources"]]}
        else:
            # First region is the editable primary value. Never hide alternatives.
            fields[target] = dict(candidates[0])
            unique = {c["value"].casefold() for c in candidates}
            if len(unique) > 1:
                fields[target]["candidates"] = candidates
                warnings.append({"code": "model_alternatives", "field": target})
        fields[target]["model_version"] = result["model_version"]
    if "publication_date" in fields:
        date = parse_date(fields["publication_date"]["value"])
        if date:
            fields["event_date"] = dict(fields["publication_date"], value=date)
        else:
            warnings.append({"code": "invalid_or_incomplete_date", "field": "publication_date"})
    for required in ("title", "abstract", "event_date"):
        if required not in fields:
            warnings.append({"code": "missing_field", "field": required})
    if "publication_year" in fields and "event_date" not in fields:
        warnings.append({"code": "date_year_only"})
    return {"parser_version": PARSER_VERSION, "document_type": "publication", "kind": "publication",
            "fields": fields, "warnings": warnings}
