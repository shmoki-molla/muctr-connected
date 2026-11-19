"""Conservative, source-grounded achievement parsing. No automatic confirmation."""

import re
from datetime import date

PARSER_VERSION = "achievement-rules-v1"
MONTHS = {name: number for number, name in enumerate(
    ("января", "февраля", "марта", "апреля", "мая", "июня", "июля", "августа", "сентября", "октября", "ноября", "декабря"), 1)}
LABELS = {
    "title": r"(?:название(?:\s+(?:статьи|публикации|работы))?|title)",
    "authors": r"(?:авторы?|authors?)",
    "recipient": r"(?:получатель|награжд[её]н(?:а)?|награждается|выдан(?:\s+кому)?|recipient|awarded\s+to)",
    "event": r"(?:мероприятие|название\s+мероприятия|event)",
    "organizer": r"(?:организатор|organizer)",
    "level": r"(?:уровень|level)",
    "result": r"(?:результат|result)",
    "venue": r"(?:издание|журнал|источник\s+публикации|journal)",
    "venue_category": r"(?:категория\s+издания|venue\s+category)",
    "event_date": r"(?:дата(?:\s+(?:публикации|выхода|проведения|события|выдачи))?|publication\s+date|date)",
}
BOUNDARY = re.compile(r"^(?:аннотация|abstract|ключевые\s+слова|keywords|введение|introduction|список\s+литературы|библиографический\s+список|references)\b", re.I)
REFERENCES = re.compile(r"^(?:список\s+литературы|библиографический\s+список|references)\b", re.I)


def parse_date(value):
    value = value.lower().strip().rstrip(". ")
    match = re.fullmatch(r"(\d{4})-(\d{2})-(\d{2})", value)
    if match:
        parts = tuple(map(int, match.groups()))
    else:
        match = re.fullmatch(r"(\d{1,2})[./](\d{1,2})[./](\d{4})(?:\s*г(?:ода|\.)?)?", value)
        if match:
            day, month, year = map(int, match.groups())
            parts = (year, month, day)
        else:
            match = re.fullmatch(r"(\d{1,2})\s+(" + "|".join(MONTHS) + r")\s+(\d{4})(?:\s*г(?:ода|\.)?)?", value)
            if not match:
                return None
            parts = (int(match[3]), MONTHS[match[2]], int(match[1]))
    try:
        return date(*parts).isoformat()
    except ValueError:
        return None


def parse_achievement(fragments, hint="auto"):
    if hint not in ("auto", "publication", "diploma", "certificate"):
        raise ValueError("Unsupported achievement type hint")
    lines = []
    for index, fragment in enumerate(fragments):
        for line in fragment["text"].splitlines():
            if line.strip():
                lines.append({"text": line.strip(), "locator": fragment["locator"], "fragment_index": index})
    # Bibliographies must not supply the uploaded work's DOI/authors/metadata.
    header = []
    for line in lines:
        if REFERENCES.match(line["text"]):
            break
        header.append(line)
    fields, warnings = {}, []

    def source(line):
        return {"quote": line["text"], "locator": line["locator"], "fragment_index": line["fragment_index"], "method": "rules"}

    def put(name, candidates):
        unique = {}
        for value, evidence in candidates:
            unique.setdefault(str(value), (value, []))[1].append(source(evidence))
        if len(unique) == 1:
            value, sources = next(iter(unique.values()))
            fields[name] = {"value": value, "sources": sources}
        elif len(unique) > 1:
            warnings.append({"code": "ambiguous_field", "field": name, "candidates": [
                {"value": value, "sources": sources} for value, sources in unique.values()
            ]})

    for name, label in LABELS.items():
        candidates = []
        for line in header:
            match = re.match(r"^" + label + r"\s*[:：]\s*(.+)$", line["text"], re.I)
            if match:
                value = match[1].strip()
                if name == "event_date":
                    parsed = parse_date(value)
                    if not parsed:
                        warnings.append({"code": "invalid_or_incomplete_date", "source": source(line)})
                        continue
                    value = parsed
                candidates.append((value, line))
        put(name, candidates)

    # Only front matter supplies publication metadata; body references can contain unrelated DOIs.
    front = []
    for line in header:
        front.append(line)
        if re.match(r"^(?:введение|introduction)\b", line["text"], re.I):
            break
    put("doi", [(match[0].rstrip(".,;:)]}").lower(), line) for line in front
                for match in re.finditer(r"10\.\d{4,9}/[^\s<>\"]+", line["text"], re.I)])
    put("udc", [(match[1].strip(), line) for line in front
                if (match := re.match(r"^(?:УДК|UDC)\s*[:：]?\s*([\d][\d\s.:+\-\[\]()/=\"']*)$", line["text"], re.I))])

    for field, marker in (("abstract", r"аннотация|abstract"), ("keywords", r"ключевые\s+слова|keywords")):
        candidates = []
        index = 0
        while index < len(front):
            line = front[index]
            match = re.match(r"^(?:" + marker + r")\s*[.:：]?\s*(.*)$", line["text"], re.I)
            if not match:
                index += 1
                continue
            parts = [match[1]] if match[1] else []
            evidence = [line]
            index += 1
            while index < len(front) and not BOUNDARY.match(front[index]["text"]) and (field != "keywords" or not parts):
                if any(re.match(r"^" + label + r"\s*[:：]", front[index]["text"], re.I) for label in LABELS.values()):
                    break
                parts.append(front[index]["text"])
                evidence.append(front[index])
                index += 1
                if field == "keywords":
                    break
            value = " ".join(parts).strip()
            if not value:
                continue
            if len(value) > (10000 if field == "abstract" else 2000):
                warnings.append({"code": "section_too_long", "field": field, "source": source(line)})
                continue
            if field == "keywords":
                value = [item.strip(" .") for item in re.split(r"[;,]", value) if item.strip(" .")]
            candidates.append((value, evidence))
        # Prefer the Russian section when the document supplies Russian and English versions.
        russian = [(value, evidence) for value, evidence in candidates
                   if re.match(r"^(?:аннотация|ключевые\s+слова)\b", evidence[0]["text"], re.I)]
        if russian and len(russian) < len(candidates):
            warnings.append({"code": "alternate_language_section", "field": field})
            candidates = russian
        values = {str(value): (value, evidence) for value, evidence in candidates}
        if len(values) == 1:
            value, evidence = next(iter(values.values()))
            fields[field] = {"value": value, "sources": [source(line) for line in evidence]}
        elif values:
            warnings.append({"code": "ambiguous_field", "field": field, "candidates": [
                {"value": value, "sources": [source(line) for line in evidence]} for value, evidence in values.values()
            ]})

    signals = []
    text_start = "\n".join(line["text"] for line in header[:20])
    if re.search(r"\bдиплом\b", text_start, re.I):
        signals.append("diploma")
    if re.search(r"\b(?:сертификат|certificate)\b", text_start, re.I):
        signals.append("certificate")
    if "abstract" in fields and ("doi" in fields or "udc" in fields or "authors" in fields):
        signals.append("publication")
    document_type = hint if hint != "auto" else (signals[0] if len(signals) == 1 else None)
    if hint != "auto" and any(signal != hint for signal in signals):
        warnings.append({"code": "type_hint_conflict", "detected": signals})
    if document_type is None:
        warnings.append({"code": "unknown_or_ambiguous_type", "detected": signals})

    # A clear uppercase front-matter title is a labelled heuristic, not a guessed first line.
    if "title" not in fields and document_type == "publication":
        for line in header[:15]:
            text = line["text"]
            if BOUNDARY.match(text):
                break
            if 12 <= len(text) <= 255 and text.isupper() and not re.match(r"^(?:УДК|UDC|DOI)\b", text) and not re.search(r"\b[А-ЯA-Z]\.[А-ЯA-Z]\.", text):
                fields["title"] = {"value": text, "sources": [source(line)], "heuristic": "uppercase_front_matter"}
                break
    if "title" not in fields and document_type in ("diploma", "certificate") and "event" in fields:
        fields["title"] = fields["event"]
    if "authors" in fields:
        fields["authors"]["value"] = [name.strip() for name in re.split(r";", fields["authors"]["value"]) if name.strip()]
    for required in ("title", "event_date"):
        if required not in fields:
            warnings.append({"code": "missing_field", "field": required})
    if document_type == "publication" and "abstract" not in fields:
        warnings.append({"code": "missing_field", "field": "abstract"})
    warnings.append({"code": "ownership_requires_review"})
    return {"parser_version": PARSER_VERSION, "document_type": document_type,
            "kind": "publication" if document_type == "publication" else ("other" if document_type else None),
            "fields": fields, "warnings": warnings}
