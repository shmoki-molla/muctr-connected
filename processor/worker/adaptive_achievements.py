"""Bibliographic structure and label parsing with immutable source quotations."""
import re
import unicodedata
from collections import defaultdict
from .achievements_v1 import LABELS, parse_date as legacy_date

PARSER_VERSION = "achievement-adaptive-v2"
LEGACY_PARSER_VERSION = "achievement-rules-v1"
REFERENCES = re.compile(r"^(?:\d+[.)]?\s*)?(?:список\s+(?:использованной\s+)?литературы|библиографический\s+список|references|bibliography)\b", re.I)
ABSTRACT = re.compile(r"^(аннотация|abstract|резюме|summary)\b\s*[.:：–—-]?\s*(.*)$", re.I)
KEYWORDS = re.compile(r"^(ключевые\s+слова|ключевые\s+термины|key\s*words)\b\s*[.:：–—-]?\s*(.*)$", re.I)
INTRO = re.compile(r"^(?:\d+[.)]?\s*)?(?:введение|introduction|постановка\s+задачи|материалы\s+и\s+методы|materials\s+and\s+methods)\b", re.I)
CITATION = re.compile(r"^(?:для\s+цитирования|for\s+citation|how\s+to\s+cite)\b", re.I)
AFFILIATION = re.compile(r"университет|институт|university|institute|кафедр|department|@|orcid|copyright|©", re.I)
JOURNAL = re.compile(r"^(.{3,180}?)\.\s*((?:19|20)\d{2})\s*[.;,]?\s*(?:(?:№|no\.?|vol\.?|т\.)\s*\d+.*)$", re.I)
PERSON = re.compile(r"(?:(?:[А-ЯЁA-Z]\.\s*){1,3}[А-ЯЁA-Z][а-яёa-zА-ЯЁA-Z'’\-]+|[А-ЯЁA-Z][а-яёa-z'’\-]+\s+(?:[А-ЯЁA-Z]\.\s*){1,3}|[А-ЯЁ][а-яё]+\s+[А-ЯЁ][а-яё]+\s+[А-ЯЁ][а-яё]+)$")


def normalize(text):
    text = unicodedata.normalize("NFKC", text)
    text = re.sub(r"(?<=[А-ЯЁA-Z0-9])[\x02\u00ad\ufffe](?=\d)", "-", text)
    text = re.sub(r"[\x00-\x08\x0b\x0c\x0e-\x1f\u00ad\ufffe\uffff\u200b\ufeff]", "", text)
    return re.sub(r"[ \t\xa0]+", " ", text).strip()


def parse_date(value):
    value = re.sub(r'[«»"“”]', '', normalize(value))
    return legacy_date(re.sub(r"\s*([./-])\s*", r"\1", value))


def join_text(parts):
    text = "\n".join(parts)
    text = re.sub(r"([а-яёa-z])[-‐]\n(?=[а-яёa-z])", r"\1", text)
    text = re.sub(r"-\n(?=\d)", "-", text)
    return re.sub(r"\s+", " ", text).strip()


def people(text):
    parts = re.split(r"\s*[,;]\s*|\s+(?:and|и)\s+", text)
    values = [re.sub(r"[\d*†‡]+$", "", part).strip() for part in parts]
    return values if values and all(PERSON.fullmatch(part) for part in values) else None


def parse_achievement(fragments, hint="auto"):
    if hint not in ("auto", "publication", "diploma", "certificate"):
        raise ValueError("Unsupported achievement type hint")
    if sum(len(f["text"]) for f in fragments) > 2_000_000:
        raise ValueError("Achievement text exceeds 2 million characters")
    lines, repeated = [], defaultdict(set)
    for index, fragment in enumerate(fragments):
        blank = True
        for raw in fragment["text"].splitlines():
            text = normalize(raw)
            if text:
                lines.append({"text": text, "raw": raw.strip(), "locator": fragment["locator"], "fragment_index": index, "blank": blank})
                repeated[text.casefold()].add(index)
            blank = not bool(text)
    fields, warnings, ambiguous = {}, [], set()

    def evidence(items):
        return [{"quote": line["raw"], "locator": line["locator"], "fragment_index": line["fragment_index"], "method": "adaptive_rules"} for line in items]

    def put(name, candidates, heuristic=None, prefer_russian=False):
        if name in fields or name in ambiguous or not candidates:
            return
        if prefer_russian:
            russian = [(value, src) for value, src in candidates if re.search(r"[А-Яа-яЁё]", str(value))]
            if russian and len(russian) < len(candidates):
                warnings.append({"code": "alternate_language_section", "field": name})
                candidates = russian
        unique = {}
        for value, src in candidates:
            key = str(value).casefold()
            if key not in unique:
                unique[key] = {"value": value, "sources": evidence(src)}
            else:
                unique[key]["sources"].extend(evidence(src))
        if len(unique) == 1:
            fields[name] = next(iter(unique.values()))
            if heuristic:
                fields[name]["heuristic"] = heuristic
        elif unique:
            ambiguous.add(name)
            warnings.append({"code": "ambiguous_field", "field": name, "candidates": list(unique.values())})

    def running(line):
        text = line["text"]
        protected = ABSTRACT.match(text) or KEYWORDS.match(text) or re.match(r"^(?:УДК|UDC|DOI|дата|date)\b", text, re.I) or people(text)
        return bool(re.fullmatch(r"\d{1,4}", text) or (len(text) < 200 and len(repeated[text.casefold()]) > 1 and not protected))

    header = []
    for line in lines:
        if REFERENCES.match(line["text"]):
            break
        header.append(line)
    content = [line for line in header if not running(line)]
    first_abstract = next((i for i, line in enumerate(content) if ABSTRACT.match(line["text"])), len(content))
    front, keyword_done = [], False
    for line in content:
        text = line["text"]
        if INTRO.match(text) or CITATION.match(text):
            break
        if len(front) >= 150:
            warnings.append({"code": "front_matter_limit"})
            break
        if keyword_done and line["blank"] and len(text) > 300 and not ABSTRACT.match(text):
            break
        front.append(line)
        keyword_done = keyword_done or bool(KEYWORDS.match(text))
    prefix = content[:min(first_abstract, 60)]
    for name, label in LABELS.items():
        candidates = []
        pool = front if name == "event_date" else prefix
        for index, line in enumerate(pool):
            match = re.match(r"^" + label + r"\s*[:：–—-]\s*(.+)$", line["text"], re.I)
            if not match and name in ("event_date", "recipient", "authors"):
                match = re.match(r"^" + label + r"\s+(.+)$", line["text"], re.I)
            values = [(match[1].strip(), [line])] if match else []
            if re.fullmatch(label + r"\s*[:：–—-]?", line["text"], re.I):
                for delta in ((-1, 1) if name == "event_date" else (1,)):
                    if not 0 <= index + delta < len(pool):
                        continue
                    neighbor = pool[index + delta]
                    same = neighbor["fragment_index"] == line["fragment_index"]
                    # Adjacent paragraphs or cells in the same table row, never another page.
                    a, b = str(line["locator"].get("block", "")), str(neighbor["locator"].get("block", ""))
                    nearby = abs(neighbor["fragment_index"] - line["fragment_index"]) == 1 and ((a.isdigit() and b.isdigit()) or ("/r" in a and a.rsplit('c', 1)[0] == b.rsplit('c', 1)[0]))
                    if (same or nearby) and not any(re.match(r"^" + other + r"\s*[:：]", neighbor["text"], re.I) for other in LABELS.values()):
                        values.append((neighbor["text"], [line, neighbor]))
            for value, src in values:
                if name == "event_date":
                    parsed = parse_date(value)
                    if not parsed:
                        if match:
                            warnings.append({"code": "invalid_or_incomplete_date", "source": evidence(src)[0]})
                        continue
                    value = parsed
                elif name == "authors":
                    value = people(value) or [p.strip() for p in re.split(r";", value) if p.strip()]
                candidates.append((value, src))
        put(name, candidates, prefer_russian=name in ("title", "authors"))

    put("doi", [(m[0].rstrip(".,;:)]}").lower(), [line]) for line in prefix for m in re.finditer(r"10\.\d{4,9}/[^\s<>\"]+", line["text"], re.I)])
    put("udc", [(m[1].strip(), [line]) for line in prefix if (m := re.match(r"^(?:УДК|UDC)\s*[:：]?\s*(\d[\d\s.:;+\-\[\]()/=\"']*)$", line["text"], re.I))])
    groups, group = [], []
    for line in prefix:
        names = people(line["text"])
        if names:
            group.append((line, names))
        elif group:
            groups.append(group)
            group = []
    if group:
        groups.append(group)
    put("authors", [([p for _, names in g for p in names], [line for line, _ in g]) for g in groups], "author_name_structure", True)

    def title_line(line):
        text = line["text"]
        return bool(3 <= len(text) <= 255 and re.search(r"[A-Za-zА-Яа-яЁё]", text) and not people(text) and not AFFILIATION.search(text) and not JOURNAL.match(text) and not ABSTRACT.match(text) and not KEYWORDS.match(text) and not re.match(r"^(?:УДК|UDC|DOI|ISSN|название|авторы?|дата|издание)\b", text, re.I))

    titles = []
    for group in groups:
        index, selected = prefix.index(group[0][0]), []
        for line in reversed(prefix[max(0, index - 6):index]):
            if not title_line(line) or (selected and selected[-1]["blank"]):
                break
            selected.append(line)
        selected.reverse()
        if not selected:
            start = prefix.index(group[-1][0]) + 1
            for line in prefix[start:start + 5]:
                if not title_line(line):
                    break
                selected.append(line)
        value = join_text([line["text"] for line in selected])
        if 12 <= len(value) <= 255:
            titles.append((value, selected))
    put("title", titles, "title_adjacent_to_authors", True)
    if "title" not in fields and "title" not in ambiguous:
        selected = []
        for line in prefix:
            if title_line(line) and line["text"].isupper():
                selected.append(line)
            elif selected:
                break
        value = join_text([line["text"] for line in selected])
        if 12 <= len(value) <= 255:
            put("title", [(value, selected)], "uppercase_front_matter")

    for field, marker, maximum in (("abstract", ABSTRACT, 10000), ("keywords", KEYWORDS, 2000)):
        candidates = []
        for start, line in enumerate(front):
            match = marker.match(line["text"])
            if not match:
                continue
            parts, src = ([match[2]] if match[2] else []), [line]
            for position, nxt in enumerate(front[start + 1:], start + 1):
                text = nxt["text"]
                if ABSTRACT.match(text) or KEYWORDS.match(text) or CITATION.match(text) or INTRO.match(text) or REFERENCES.match(text) or people(text) or AFFILIATION.search(text) or JOURNAL.match(text):
                    break
                if any(re.match(r"^" + label + r"\s*[:：]", text, re.I) for label in LABELS.values()):
                    break
                if field == "keywords" and ((text.isupper() and len(text) > 12) or (nxt["blank"] and len(text) > 180) or (parts and parts[-1].rstrip().endswith('.'))):
                    break
                if field == "keywords" and position + 1 < len(front) and people(front[position + 1]["text"]):
                    break
                closing_marker = any(KEYWORDS.match(item["text"]) or ABSTRACT.match(item["text"]) for item in front[position:])
                if field == "abstract" and not closing_marker and nxt["fragment_index"] != src[-1]["fragment_index"] and "block" in nxt["locator"] and src[-1]["text"].endswith('.') and nxt["blank"]:
                    break
                parts.append(text)
                src.append(nxt)
            value = join_text(parts)
            if not value:
                continue
            if len(value) > maximum:
                warnings.append({"code": "section_too_long", "field": field, "source": evidence([line])[0]})
                continue
            if field == "keywords":
                value = [item.strip(" .") for item in re.split(r"[;,]", value) if item.strip(" .")]
            candidates.append((value, src))
        put(field, candidates, "section_boundaries", True)

    venues, years = [], []
    for line in header[:60]:
        if ABSTRACT.match(line["text"]):
            break
        match = JOURNAL.match(line["text"])
        if match:
            venues.append((match[1].strip(), [line]))
            years.append((match[2], [line]))
    put("venue", venues, "journal_header")
    put("publication_year", years, "journal_header")
    signals, start_text = [], "\n".join(line["text"] for line in content[:20])
    if re.search(r"^диплом(?:\s+(?:I{1,3}|[123])\s+степени)?\s*$", start_text, re.I | re.M):
        signals.append("diploma")
    if re.search(r"^(?:сертификат|certificate)(?:\s+участника)?\s*$", start_text, re.I | re.M):
        signals.append("certificate")
    if ("abstract" in fields and any(k in fields for k in ("doi", "udc", "authors", "title"))) or all(k in fields for k in ("udc", "authors", "title")):
        signals.append("publication")
    document_type = hint if hint != "auto" else (signals[0] if len(signals) == 1 else None)
    if hint != "auto" and any(signal != hint for signal in signals):
        warnings.append({"code": "type_hint_conflict", "detected": signals})
    if document_type is None:
        warnings.append({"code": "unknown_or_ambiguous_type", "detected": signals})
    if document_type in ("diploma", "certificate") and "title" not in fields and "event" in fields:
        fields["title"] = fields["event"]
    if document_type != "publication":
        for key in ("title", "authors"):
            if key in fields and fields[key].get("heuristic"):
                del fields[key]
    for required in ("title", "event_date"):
        if required not in fields:
            warnings.append({"code": "missing_field", "field": required})
    if document_type == "publication" and "abstract" not in fields:
        warnings.append({"code": "missing_field", "field": "abstract"})
    if "publication_year" in fields and "event_date" not in fields:
        warnings.append({"code": "date_year_only"})
    if any(re.search(r"[\x02\u00ad\ufffe\uffff]|[а-яёa-z][-‐]\r?\n[а-яёa-z]", fragment["text"]) for fragment in fragments):
        warnings.append({"code": "text_normalized"})
    warnings.append({"code": "ownership_requires_review"})
    return {"parser_version": PARSER_VERSION, "document_type": document_type, "kind": "publication" if document_type == "publication" else ("other" if document_type else None), "fields": fields, "warnings": warnings}
