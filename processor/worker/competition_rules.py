"""Source-grounded baseline NLP. Unsupported requirements remain explicit unknown gates."""

import re

from .achievements import parse_date

COMPETITION_PARSER_VERSION = "competition-rules-v1"
NUMBERS = {"одной": 1, "одну": 1, "один": 1, "двух": 2, "две": 2, "два": 2, "трех": 3, "трёх": 3, "три": 3, "четырех": 4, "четырёх": 4, "четыре": 4, "пяти": 5, "пять": 5, "десяти": 10}
NUMBER = r"(?:\d+|" + "|".join(NUMBERS) + r")"
DATE = r"(?:\d{1,2}[./]\d{1,2}[./]\d{4}|\d{1,2}\s+(?:января|февраля|марта|апреля|мая|июня|июля|августа|сентября|октября|ноября|декабря)\s+\d{4})"


def number(value):
    return int(value) if value.isdigit() else NUMBERS[value.lower()]


def parse_competition(sources):
    if not sources or sum(len(item["text"]) for item in sources) > 2_000_000:
        raise ValueError("Competition text must be nonempty and at most 2 million characters")
    fields, issues, rules, documents = {}, [], [], []
    candidates = {}

    def issue(code, proof=None, rule_ids=None, field=None):
        entry = {"id": f"issue-{len(issues) + 1}", "code": code}
        if proof:
            entry["source"] = proof
        if rule_ids:
            entry["ruleIds"] = rule_ids
        if field:
            entry["field"] = field
        issues.append(entry)

    def candidate(name, value, proof):
        candidates.setdefault(name, []).append({"value": value, "source": proof})

    def leaf(attribute, operator, value, proof, **extra):
        result = {"id": f"rule-{len(rules) + 1}", "attribute": attribute, "operator": operator,
                  "value": value, "required": True, "source": proof, **extra}
        rules.append(result)
        return result

    def unknown(text, proof, code="unsupported_condition"):
        rule = leaf("manual_check", "unknown", text[:1800], proof)
        issue(code, proof, [rule["id"]])
        return rule

    def criteria(text, proof):
        low = text.lower()
        if re.search(r"за исключением|кроме|не допуска|не могут|и/или|возраст|гражданств|инвалидност|трудоустро|не имеющ|отсутстви", low):
            return [unknown(text, proof)]
        if re.search(r"\bкурс", low) and (re.search(r"не ниже|не менее|не выше|не более|начиная|старше|младше|с\s+\d\s*[-–—]?\s*(?:го\s*)?курс", low) or re.search(r"\d\s*[,/]\s*\d", low)):
            return [unknown(text, proof)]
        if re.search(r"\s(?:или|либо)\s", low):
            alternatives = re.split(r"\s+(?:или|либо)\s+", text, flags=re.I)
            before = len(rules)
            before_issues = len(issues)
            children = [criteria(part, proof) for part in alternatives]
            if all(children) and not any(c["attribute"] == "manual_check" for branch in children for c in branch if "attribute" in c):
                return [{"id": f"group-{before + 1}", "op": "or", "children": [branch[0] if len(branch) == 1 else {"id": f"and-{before}-{i}", "op": "and", "children": branch} for i, branch in enumerate(children)]}]
            # No ambiguous OR is silently converted into a conjunction.
            del rules[before:]
            del issues[before_issues:]
            return [unknown(text, proof, "ambiguous_logic")]
        result = []
        match = re.search(r"(?:от\s*)?(\d)\s*(?:[-–—]|до)\s*(\d)\s*[-–—]?\s*(?:го\s*)?курс", low)
        if match:
            result.append(leaf("course", "between", [int(match[1]), int(match[2])], proof))
        else:
            match = re.search(r"(?:курс(?:а|ов|е)?\s*[:：]?\s*(\d)|\b(\d)\s*[-–—]?\s*(?:го\s*)?курс)", low)
            if match:
                result.append(leaf("course", "eq", int(match[1] or match[2]), proof))
        match = re.search(r"средни[йм]\s+балл\w*\s*(?:[:：]\s*)?(не ниже|не менее|от|не выше|не более|до|>=|<=|≥|≤)\s*(\d+(?:[,.]\d+)?)", low)
        if match:
            scale = re.search(r"(?:по\s*)?(\d+)\s*[-–—]?\s*балльн", low)
            rule = leaf("average_grade", "lte" if match[1] in ("не выше", "не более", "до", "<=", "≤") else "gte", float(match[2].replace(",", ".")), proof, gradeScale=int(scale[1]) if scale else None)
            result.append(rule)
            if not scale:
                issue("grade_scale_missing", proof, [rule["id"]])
        match = re.search(r"(не менее|минимум|не более|от)\s+(" + NUMBER + r")\s+(?:подтвержд[её]нных\s+|научных\s+)*(публикаци\w*|стат(?:ей|ьи|ья))", low)
        if match:
            selector = {"kind": "publication"}
            for token, category in ((r"\bвак\b", "ВАК"), (r"\bscopus\b", "Scopus"), (r"\bринц\b", "РИНЦ")):
                if re.search(token, low):
                    selector["venueCategory"] = category
            rule = leaf("achievement_count", "lte" if match[1] == "не более" else "gte", number(match[2]), proof, selector=selector)
            period = re.search(r"(?:за\s+)?последни[ех]\s+(" + NUMBER + r")\s+(?:года?|лет)", low)
            absolute = re.search(r"с\s+(" + DATE + r")\s+(?:по|до)\s+(" + DATE + r")", low)
            if period:
                rule["period"] = {"lastYears": number(period[1])}
            elif absolute:
                rule["period"] = {"start": parse_date(absolute[1]), "end": parse_date(absolute[2])}
            elif re.search(r"за\s+\d{4}|период|учебн.*год", low):
                issue("publication_period_ambiguous", proof, [rule["id"]])
            result.append(rule)
        level_values = [value for pattern, value in ((r"бакалавр", "bachelor"), (r"магистр|магистратур", "master"), (r"специалитет", "specialist"), (r"аспирант", "postgraduate")) if re.search(pattern, low)]
        if level_values:
            result.append(leaf("education_level", "in", level_values, proof))
        codes = re.findall(r"\b\d{2}\.\d{2}\.\d{2}\b", low)
        if codes and re.search(r"направлен|подготовк", low):
            if len(codes) == 1:
                result.append(leaf("education_direction", "contains", codes[0], proof))
            else:
                result.append(unknown(text, proof, "ambiguous_direction_list"))
        if re.search(r"ограничения\s+(?:для\s+участников\s+)?(?:отсутствуют|не предусмотрены)", low):
            result.append(leaf("unrestricted", "eq", True, proof))
        if not result:
            return []
        # Clauses that contain recognized and unknown restrictions remain blocked by an unknown gate.
        if re.search(r"стипенди|оценок\s+удовлетвор|задолжен|победител|стаж|обязательн.*опыт|квартил|индекс.*хирш|h[ -]?index", low) or sum(bool(re.search(pattern, low)) for pattern in (r"\bвак\b", r"\bscopus\b", r"\bринц\b")) > 1:
            result.append(unknown(text, proof))
        return result

    root_children = []
    processed = 0
    for document in sources:
        document_proof = None
        in_documents = False
        if document["role"] == "application_template":
            # Blank form fields are not eligibility requirements.
            if document["fragments"]:
                f = document["fragments"][0]
                proof = {"documentId": document["documentId"], "extractionId": document["extractionId"], "fragmentIndex": 0, "quote": f["text"][:3000], "method": "extracted", "locator": f["locator"]}
                issue("template_requires_review", proof)
            for warning in document.get("warnings", []):
                issue("source_" + warning["code"])
            continue
        limited = False
        for index, fragment in enumerate(document["fragments"]):
            for raw in fragment["text"].splitlines():
                text = raw.strip()
                if not text:
                    continue
                proof = {"documentId": document["documentId"], "extractionId": document["extractionId"], "fragmentIndex": index, "quote": text[:3000], "method": "extracted", "locator": fragment["locator"]}
                document_proof = document_proof or proof
                processed += 1
                if processed > 500 or len(rules) >= 80:
                    root_children.append(unknown("Оставшаяся часть документов требует ручной проверки", proof, "analysis_limit"))
                    limited = True
                    break
                if len(text) > 4000:
                    root_children.append(unknown("Длинный блок требует ручного разбора", proof, "long_block"))
                    continue
                low = text.lower()
                found_metadata = False
                for name, label in (("title", r"(?:название\s+конкурса|конкурс)"), ("organizer", r"организатор"), ("thematicDescription", r"(?:тематика(?:\s+конкурса)?|научные\s+направления)")):
                    match = re.match(r"^" + label + r"\s*[:：]\s*(.+)$", text, re.I)
                    if match:
                        candidate(name, match[1].strip(), proof)
                        found_metadata = True
                if re.search(r"срок.*(?:подач|при[её]м)|при[её]м\s+заявок|подать\s+заявк|заявки\s+(?:принимаются|до)", low):
                    dates = re.findall(DATE, low)
                    if len(dates) == 1 and parse_date(dates[0]):
                        candidate("deadlineDate", parse_date(dates[0]), proof)
                        clock = re.search(r"\b(\d{1,2}):([0-5]\d)\b", low)
                        if clock and int(clock[1]) < 24:
                            candidate("deadlineTime", f"{int(clock[1]):02}:{clock[2]}", proof)
                        if re.search(r"московск|\bмск\b", low):
                            candidate("deadlineTimezone", "Europe/Moscow", proof)
                        elif re.search(r"\butc\b", low):
                            candidate("deadlineTimezone", "UTC", proof)
                    else:
                        issue("deadline_ambiguous", proof, field="deadlineAt")
                    found_metadata = True
                if re.search(r"преимущество.*квартил|квартил.*преимущество", low):
                    candidate("bibliometricAdvantage", True, proof)
                    found_metadata = True
                if re.search(r"(?:перечень|комплект|необходимые|обязательные)\s+документ|для участия.*предостав|к заявке.*прилага", low):
                    in_documents = True
                    if text.rstrip().endswith(":"):
                        continue
                elif re.match(r"^(?:порядок\s+(?:отбора|оценки)|критерии|требования\s+к\s+участникам|сроки)\b", low):
                    in_documents = False
                if in_documents and re.search(r"заявк|анкет|согласи|выписк|паспорт|публикаци|письм|портфолио|справк", low):
                    if re.search(r"не менее|не ниже|\d\s*[-–—]\s*\d.*курс", low):
                        root_children.append(unknown(text, proof, "document_or_eligibility_ambiguous"))
                    documents.append({"id": f"document-{len(documents) + 1}", "name": re.sub(r"^[\d.()\s•\-–]+", "", text)[:500], "required": not bool(re.search(r"при наличии|необязательн|рекомендуется", low)), "source": proof})
                    continue
                parsed = criteria(text, proof) if not found_metadata else []
                if parsed:
                    root_children.extend(parsed)
                elif found_metadata:
                    if re.search(r"курс|средни.*балл|не менее|долж|допуска", low):
                        root_children.append(unknown(text, proof, "mixed_metadata_conditions"))
                elif re.fullmatch(r"[\d.\s]+", text) or re.fullmatch(r"(?:положение|общие положения|требования к участникам|критерии отбора|введение)", low):
                    pass
                elif re.search(r"долж|обязан|допуска|требован|не младше|возраст|граждан|задолжен|необходим", low):
                    root_children.append(unknown(text, proof))
                else:
                    issue("unclassified_text", proof)
            if limited:
                break
        if document["role"] == "amendment":
            issue("amendment_requires_review", document_proof)
        for warning in document.get("warnings", []):
            issue("source_" + warning["code"], document_proof)
    for name, options in candidates.items():
        unique = {str(option["value"]): option for option in options}
        if len(unique) == 1:
            fields[name] = next(iter(unique.values()))
        else:
            fields[name] = {"value": None, "candidates": list(unique.values())}
            issue("conflicting_field", options[0]["source"], field=name)
    first_proof = next((node.get("source") for node in rules if node.get("source")), None)
    if first_proof is None:
        for source in sources:
            for index, fragment in enumerate(source["fragments"]):
                if fragment["text"].strip():
                    first_proof = {"documentId": source["documentId"], "extractionId": source["extractionId"], "fragmentIndex": index, "quote": fragment["text"][:3000], "method": "extracted", "locator": fragment["locator"]}
                    break
            if first_proof:
                break
    if not root_children:
        if first_proof:
            root_children.append(unknown("Обязательные условия не выделены. Нужна ручная проверка", first_proof, "no_requirements_found"))
        else:
            issue("no_text")
    for name in ("title", "organizer", "thematicDescription", "deadlineDate", "deadlineTime", "deadlineTimezone"):
        if name not in fields:
            issue("missing_field", first_proof, field=name)
    if not documents:
        issue("documents_not_found", first_proof)
    return {"fields": fields, "requirements": {"id": "root", "op": "and", "children": root_children},
            "requiredDocuments": documents, "issues": issues,
            "sources": [{key: item[key] for key in ("documentId", "extractionId", "role", "sha256")} for item in sources]}
