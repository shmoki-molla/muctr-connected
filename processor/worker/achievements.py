"""Route publications to the trained model; preserve diploma/certificate rules."""
import re
from .adaptive_achievements import (LEGACY_PARSER_VERSION, PARSER_VERSION as ADAPTIVE_PARSER_VERSION,
                                    parse_achievement as parse_adaptive, parse_date)
from .publications import PARSER_VERSION, parse_publication


def parse_achievement(fragments, hint="auto"):
    if hint == "publication":
        if sum(len(f["text"]) for f in fragments) > 2_000_000:
            raise ValueError("Achievement text exceeds 2 million characters")
        return parse_publication(fragments)
    parsed = parse_adaptive(fragments, hint)
    if hint == "auto" and parsed["document_type"] not in ("diploma", "certificate"):
        prefix = "\n".join(f["text"] for f in fragments)[:16000]
        if parsed["document_type"] == "publication" or re.search(
                r"\b(?:удк|udc|doi)\b|(?:аннотация|abstract)[\s.:]|ключевые\s+слова|key\s*words", prefix, re.I):
            return parse_publication(fragments)
    parsed["parser_version"] = PARSER_VERSION
    return parsed
