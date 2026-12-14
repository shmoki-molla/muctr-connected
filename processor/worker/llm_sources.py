"""Build bounded text requests and resolve model quotes against original fragments."""

import re
from dataclasses import dataclass

INPUT_CHARS = 24_000
PASSAGE_CHARS = 6_000
PASSAGES_PER_REQUEST = 100


def bounded_text(value, limit):
    if not isinstance(value, str):
        return ""
    value = value.strip()
    if len(value) > limit or "\x00" in value:
        return ""
    try:
        value.encode("utf-8")
    except UnicodeEncodeError:
        return ""
    return value


@dataclass(frozen=True)
class Passage:
    ref: str
    text: str
    index: int
    offset: int
    locator: dict
    role: str
    document_id: str
    extraction_id: str

    def request_data(self):
        return {"ref": self.ref, "role": self.role, "text": self.text}


def passages(sources):
    serial = 0
    for source in sources:
        for index, fragment in enumerate(source["fragments"]):
            text = fragment["text"]
            start = 0
            while start < len(text):
                end = min(start + PASSAGE_CHARS, len(text))
                if end < len(text):
                    split = max(text.rfind(sep, start + PASSAGE_CHARS // 2, end) for sep in ("\n", " "))
                    if split >= 0:
                        end = split + 1
                part = text[start:end]
                if part.strip():
                    serial += 1
                    yield Passage(f"p{serial}", part, index, start, fragment["locator"], source["role"],
                                  source.get("documentId", ""), source.get("extractionId", ""))
                start = end


def batches(sources):
    batch = {}
    size = 0
    for part in passages(sources):
        cost = len(part.text)
        if batch and (size + cost > INPUT_CHARS or len(batch) == PASSAGES_PER_REQUEST):
            yield batch
            batch, size = {}, 0
        batch[part.ref] = part
        size += cost
    if batch:
        yield batch


def verified_quote(value, parts, limit=1200):
    if not isinstance(value, dict) or not isinstance(value.get("ref"), str):
        return None
    part = parts.get(value["ref"])
    quote = bounded_text(value.get("quote"), limit)
    if part is None or not quote:
        return None
    index = part.text.find(quote)
    if index < 0:
        pattern = r"\s+".join(re.escape(word) for word in quote.split())
        match = re.search(pattern, part.text)
        if match is None or len(match[0]) > limit:
            return None
        quote, index = match[0], match.start()
    return part, quote, part.offset + index


def competition_proof(value, parts):
    proof = verified_quote(value, parts)
    if proof is None:
        return None
    part, quote, _ = proof
    return {"documentId": part.document_id, "extractionId": part.extraction_id,
            "fragmentIndex": part.index, "locator": part.locator, "quote": quote, "method": "extracted"}
