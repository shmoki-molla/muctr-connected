"""Typed competition criteria and lossless AND/OR conversion for the site."""
import json
import math
import re

ATTRIBUTES = ["course", "average_grade", "achievement_count", "education_level", "study_status", "education_direction"]
KINDS = ["any", "publication", "academic", "olympiad", "project", "social", "sport", "other"]
LEVELS = ["bachelor", "specialist", "master", "postgraduate", "other"]
STATUSES = ["enrolled", "academic_leave", "graduated", "expelled", "transferred"]


def schema(ids):
    leaf = {"type": "object", "properties": {
        "attribute": {"type": "string", "enum": ATTRIBUTES},
        "operator": {"type": "string", "enum": ["eq", "gte", "lte", "between", "in", "contains"]},
        "values": {"type": "array", "items": {"type": "string"}, "minItems": 1},
        "grade_scale": {"type": ["number", "null"]},
        "achievement_kind": {"type": ["string", "null"], "enum": [None, *KINDS]}},
        "required": ["attribute", "operator", "values", "grade_scale", "achievement_kind"], "additionalProperties": False}
    # Keep the generation grammar small; attribute-specific semantics are checked by to_leaf.
    item = {"type": "object", "properties": {
        "text": {"type": "string"},
        "source_ids": {"type": "array", "items": {"type": "string", "enum": ids}},
        "alternatives": {"type": "array", "items": {"type": "array", "items": leaf, "minItems": 1}, "minItems": 1}},
        "required": ["text", "source_ids", "alternatives"], "additionalProperties": False}
    return {"type": "object", "properties": {"requirements": {"type": "array", "items": item}},
            "required": ["requirements"], "additionalProperties": False}


def to_leaf(rule):
    attribute, operator, values = rule["attribute"], rule["operator"], rule["values"]
    if attribute not in ATTRIBUTES or not isinstance(values, list) or not 1 <= len(values) <= 20 or any(not isinstance(x, str) or not x.strip() for x in values):
        raise ValueError("Invalid criterion")
    node = {"attribute": attribute, "operator": operator, "required": True}
    if attribute in ("course", "average_grade", "achievement_count"):
        if operator not in ("eq", "gte", "lte", "between") or len(values) != (2 if operator == "between" else 1):
            raise ValueError("Invalid numeric comparison")
        nums = [float(v.replace(",", ".")) for v in values]
        upper = 6 if attribute == "course" else 100 if attribute == "average_grade" else 10000
        if any(not math.isfinite(v) or v < (1 if attribute == "course" else 0) or v > upper or (attribute != "average_grade" and not v.is_integer()) for v in nums):
            raise ValueError("Invalid numeric bounds")
        if operator == "between" and nums[0] > nums[1]:
            raise ValueError("Reversed numeric bounds")
        if attribute != "average_grade":
            nums = [int(v) for v in nums]
        node["value"] = nums if operator == "between" else nums[0]
        if attribute == "average_grade":
            scale = rule.get("grade_scale")
            if scale is not None and (isinstance(scale, bool) or not isinstance(scale, (int, float)) or not math.isfinite(scale) or not 0 < scale <= 100 or any(v > scale for v in nums)):
                raise ValueError("Invalid grade scale")
            node["gradeScale"] = scale
        if attribute == "achievement_count":
            kind = rule.get("achievement_kind")
            if kind not in KINDS:
                raise ValueError("Invalid achievement type")
            node["selector"] = {"kind": kind}
    else:
        allowed = LEVELS if attribute == "education_level" else STATUSES if attribute == "study_status" else None
        if operator not in (("eq", "in", "contains") if attribute == "education_direction" else ("eq", "in")):
            raise ValueError("Invalid text comparison")
        if operator != "in" and len(values) != 1:
            raise ValueError("One value required")
        if any(len(v) > 255 or "\0" in v or (allowed is not None and v not in allowed) for v in values):
            raise ValueError("Invalid text value")
        node["value"] = values if operator == "in" else values[0]
    return node


def parse(raw, ids):
    data = json.loads(raw)
    if not isinstance(data, dict) or set(data) != {"requirements"} or not isinstance(data["requirements"], list):
        raise ValueError("Invalid response")
    result = []
    for item in data["requirements"]:
        if set(item) != {"text", "source_ids", "alternatives"} or not isinstance(item["text"], str) or not item["text"].strip():
            raise ValueError("Invalid requirement")
        if not isinstance(item["source_ids"], list) or any(s not in ids for s in item["source_ids"]):
            raise ValueError("Invalid source")
        alternatives = item["alternatives"]
        if not isinstance(alternatives, list) or not 1 <= len(alternatives) <= 12:
            raise ValueError("Invalid alternatives")
        typed = []
        for branch in alternatives:
            if not isinstance(branch, list) or not 1 <= len(branch) <= 12:
                raise ValueError("Invalid conjunction")
            typed.append([to_leaf(rule) for rule in branch])
        result.append({**item, "typed": typed})
    return result


def canonical(item):
    return tuple(sorted(set(tuple(sorted(set(json.dumps(leaf, sort_keys=True, ensure_ascii=False) for leaf in branch))) for branch in item["typed"])))


def check_grounding(item, sources):
    anchors = {
        "course": r"курс", "average_grade": r"средн|успеваем|gpa",
        "achievement_count": r"достижен|публикац|стат[ьей]|патент|диплом|проект|медал|побед",
        "education_level": r"бакалав|специал|магистр|аспиран|образован|колледж|школь|спо",
        "study_status": r"обуча|студент|учащ|статус|отпуск|выпуск|окончи|отчисл|перев[её]д",
        "education_direction": r"направлен|специальност|профил|\d{2}\.\d{2}\.\d{2}"}
    status_evidence = {"enrolled": r"обуча|студент|учащ", "academic_leave": r"академическ\w*\s+отпуск",
                       "graduated": r"выпуск|окончи|завершил", "expelled": r"отчисл", "transferred": r"перев[её]д|перевод"}
    level_evidence = {"bachelor": r"бакалавр", "specialist": r"специалитет|специалист", "master": r"магистр",
                      "postgraduate": r"аспиран|адъюнкт", "other": r"школь|колледж|средн\w*\s+профессиональн|\bспо\b"}
    evidence = " ".join(sources[s] for s in item["source_ids"]).casefold()
    for branch in item["typed"]:
        levels = [value for rule in branch if rule["attribute"] == "education_level"
                  for value in (rule["value"] if isinstance(rule["value"], list) else [rule["value"]])]
        for rule in branch:
            if not re.search(anchors[rule["attribute"]], item["text"].casefold()):
                raise ValueError("Text does not describe this criterion")
            if rule["attribute"] == "study_status":
                values = rule["value"] if isinstance(rule["value"], list) else [rule["value"]]
                if any(not re.search(status_evidence[v], evidence) for v in values):
                    raise ValueError("Study status has no source evidence")
            if rule["attribute"] == "education_level":
                values = rule["value"] if isinstance(rule["value"], list) else [rule["value"]]
                if any(not re.search(level_evidence[v], evidence) for v in values):
                    raise ValueError("Education level has no source evidence")
            if rule["attribute"] == "course":
                scope = evidence
                if len(levels) == 1:
                    marks = sorted((m.start(), level) for level, pattern in level_evidence.items() for m in re.finditer(pattern, evidence))
                    scoped = []
                    for index, (start, level) in enumerate(marks):
                        if level == levels[0]:
                            end = marks[index+1][0] if index+1 < len(marks) else len(evidence)
                            scoped.append(evidence[start:end])
                    if scoped:
                        scope = " ".join(scoped)
                pattern = r"(?:с\s+)?(\d+)\s*(?:[-–—]|по)\s*(\d+)\s*курс"
                ranges = {(int(m[1]), int(m[2])) for m in re.finditer(pattern, scope)}
                remainder = re.sub(pattern, "", scope)
                singles = {int(m[1]) for m in re.finditer(r"\b(\d+)\s*курс", remainder)}
                if ranges or singles:
                    value = rule["value"]
                    if rule["operator"] == "between" and tuple(value) not in ranges:
                        raise ValueError("Course range differs from the source program")
                    if rule["operator"] == "eq" and value not in singles:
                        raise ValueError("Exact course is not stated in the source")


def normalize_program_values(item, sources):
    """Normalize model values like 'бакалавриат 1–4', only if backed by source.

    Does not repair invented numbers or guess programs from bare course numbers.
    """
    rules = [rule for branch in item.get("alternatives", []) for rule in branch]
    if not rules or not any(rule.get("attribute") == "course" for rule in rules):
        return None
    values = [v for rule in rules if rule.get("attribute") == "course" for v in rule.get("values", []) if isinstance(v, str)]
    pattern = r"(бакалавр\w*|специалитет\w*|специалист\w*|магистр\w*|аспиран\w*)\s*\(?\s*(\d+)\s*[-–—]\s*(\d+)"
    programs = []
    for value in values:
        for m in re.finditer(pattern, value.casefold()):
            word, low, high = m.groups()
            level = "bachelor" if word.startswith("бакалавр") else "specialist" if word.startswith("специал") else "master" if word.startswith("магистр") else "postgraduate"
            program = (level, low, high)
            if program not in programs:
                programs.append(program)
    if not programs:
        return None
    evidence = " ".join(sources.get(s, "") for s in item.get("source_ids", [])).casefold()
    source_programs = set()
    for m in re.finditer(pattern, evidence):
        word, low, high = m.groups()
        level = "bachelor" if word.startswith("бакалавр") else "specialist" if word.startswith("специал") else "master" if word.startswith("магистр") else "postgraduate"
        source_programs.add((level, low, high))
    if any(program not in source_programs for program in programs):
        return None
    if len(programs) > 1 and not re.search(r"\bили\b|\bлибо\b", evidence):
        return None
    alternatives = []
    for level, low, high in programs:
        alternatives.append([
            {"attribute": "education_level", "operator": "in", "values": [level], "grade_scale": None, "achievement_kind": None},
            {"attribute": "course", "operator": "between", "values": [low, high], "grade_scale": None, "achievement_kind": None}])
    labels = {"bachelor": "бакалавриат", "specialist": "специалитет", "master": "магистратура", "postgraduate": "аспирантура"}
    text = " или ".join(f"{labels[level]}: {low}–{high} курсы" for level, low, high in programs)
    normalized = {"text": text, "source_ids": item["source_ids"], "alternatives": alternatives}
    typed = parse(json.dumps({"requirements": [normalized]}), list(sources))
    check_grounding(typed[0], sources)
    typed[0]["normalization"] = "source_verified_programs"
    return typed


def parse_checked(raw, ids, sources=None):
    raw = raw.strip()
    if raw.startswith("```") and raw.endswith("```"):
        raw = raw.split("\n", 1)[1].rsplit("```", 1)[0].strip()
    data = json.loads(raw)
    if not isinstance(data, dict) or not isinstance(data.get("requirements"), list):
        raise ValueError("Invalid response")
    accepted, rejected = [], []
    for index, item in enumerate(data["requirements"]):
        try:
            parsed = parse(json.dumps({"requirements": [item]}), ids)
            if sources is not None:
                for record in parsed:
                    check_grounding(record, sources)
            accepted.extend(parsed)
        except (ValueError, TypeError, KeyError) as exc:
            if sources is not None:
                try:
                    normalized = normalize_program_values(item, sources)
                    if normalized:
                        accepted.extend(normalized)
                        continue
                except (ValueError, TypeError, KeyError):
                    pass
            # Never weaken an OR branch by dropping just one invalid leaf.
            rejected.append({"index": index, "reason": str(exc), "record": item})
    return accepted, rejected


def merge(items):
    merged = {}
    for item in items:
        key = canonical(item)
        if key not in merged:
            merged[key] = {**item, "source_ids": [], "variants": []}
        target = merged[key]
        target["source_ids"] = list(dict.fromkeys(target["source_ids"] + item["source_ids"]))
        target["variants"].append(item)
    return list(merged.values())


def tree(items, proofs):
    sequence = 0
    def identify(node):
        nonlocal sequence
        sequence += 1
        return {"id": f"criterion-{sequence}", **node}
    children = []
    for item in items:
        proof = next((proofs[s] for s in item["source_ids"] if s in proofs), None)
        branches = []
        for branch in item["typed"]:
            leaves = []
            for rule in branch:
                if rule["attribute"] == "education_direction" and rule["operator"] == "in":
                    choices = [identify({**rule, "operator": "eq", "value": value,
                                         **({"source": proof} if proof else {})}) for value in rule["value"]]
                    leaves.append(choices[0] if len(choices) == 1 else identify({"op": "or", "children": choices}))
                else:
                    leaves.append(identify({**rule, **({"source": proof} if proof else {})}))
            branches.append(leaves[0] if len(leaves) == 1 else identify({"op": "and", "children": leaves}))
        children.append(branches[0] if len(branches) == 1 else identify({"op": "or", "children": branches}))
    if sequence > 198 or len(children) > 100:
        raise ValueError("Too many criteria for the editor")
    return {"id": "root", "op": "and", "children": children}
