import pytest

from worker.competition_rules import parse_competition


def source(text, role="regulations", number=1):
    return {"documentId": f"doc-{number}", "extractionId": f"extract-{number}", "sha256": "a" * 64,
            "role": role, "text": text, "fragments": [{"text": line, "locator": {"block": i + 1}} for i, line in enumerate(text.splitlines())], "warnings": []}


TEXT = """Конкурс: Научный старт
Организатор: Университет
Тематика: Химия и химическая технология
Срок подачи заявок до 15.12.2026 18:00 по московскому времени
Студенты 2–4 курсов бакалавриата
Средний балл не ниже 4,5 по 5-балльной шкале
Не менее двух научных публикаций ВАК за последние три года
Обязательные документы:
1. Заявка
2. Согласие на обработку данных
3. Справка об обучении"""


def test_fields_rules_documents_and_exact_provenance():
    original = source(TEXT)
    result = parse_competition([original])
    assert result["fields"]["deadlineDate"]["value"] == "2026-12-15"
    assert result["fields"]["deadlineTime"]["value"] == "18:00"
    assert result["fields"]["deadlineTimezone"]["value"] == "Europe/Moscow"
    rules = result["requirements"]["children"]
    assert next(r for r in rules if r["attribute"] == "course")["value"] == [2, 4]
    assert next(r for r in rules if r["attribute"] == "average_grade")["gradeScale"] == 5
    publication = next(r for r in rules if r["attribute"] == "achievement_count")
    assert publication["value"] == 2 and publication["period"] == {"lastYears": 3}
    assert publication["selector"] == {"kind": "publication", "venueCategory": "ВАК"}
    assert len(result["requiredDocuments"]) == 3
    for item in rules + result["requiredDocuments"]:
        proof = item["source"]
        assert proof["quote"] in original["fragments"][proof["fragmentIndex"]]["text"]


def test_no_invented_time_timezone_grade_scale_or_document_list():
    result = parse_competition([source("Приём заявок до 15.12.2026\nСредний балл не ниже 4,5")])
    assert "deadlineTime" not in result["fields"] and "deadlineTimezone" not in result["fields"]
    assert result["requirements"]["children"][0]["gradeScale"] is None
    assert {"grade_scale_missing", "documents_not_found"} <= {i["code"] for i in result["issues"]}


def test_or_and_unknown_conditions_never_silently_pass():
    parsed = parse_competition([source("Курс 2 или курс 3\nНе допускаются студенты с задолженностями")])
    rules = parsed["requirements"]["children"]
    assert rules[0]["op"] == "or" and [c["value"] for c in rules[0]["children"]] == [2, 3]
    assert rules[1]["attribute"] == "manual_check" and rules[1]["required"]
    mixed = parse_competition([source("Курс 2 или гражданство РФ")])
    assert mixed["requirements"]["children"][0]["attribute"] == "manual_check"
    assert any(i["code"] in ("ambiguous_logic", "unsupported_condition") for i in mixed["issues"])


def test_amendments_keep_conflicting_deadlines_and_rules():
    result = parse_competition([source("Приём заявок до 15.12.2026\nКурс 2"), source("Приём заявок до 20.12.2026\nКурс 3", "amendment", 2)])
    assert result["fields"]["deadlineDate"]["value"] is None
    assert len(result["requirements"]["children"]) == 2
    assert {"conflicting_field", "amendment_requires_review"} <= {i["code"] for i in result["issues"]}


def test_template_is_informational_and_limits_are_explicit():
    result = parse_competition([source("Курс 2"), source("Курс 6", "application_template", 2)])
    assert len(result["requirements"]["children"]) == 1
    limited = parse_competition([source("\n".join(["Курс 2"] * 600))])
    assert any(i["code"] == "analysis_limit" for i in limited["issues"])
    assert limited["requirements"]["children"][-1]["attribute"] == "manual_check"
    with pytest.raises(ValueError):
        parse_competition([source("x" * 2_000_001)])


@pytest.mark.parametrize("text", ["Не ниже 3 курса", "Студенты 2, 3 курсов", "Не менее двух публикаций ВАК и Scopus", "Не менее двух публикаций с квартилем Q1"])
def test_partially_supported_constraints_remain_unknown(text):
    result = parse_competition([source(text)])
    assert any(rule.get("attribute") == "manual_check" for rule in result["requirements"]["children"])
