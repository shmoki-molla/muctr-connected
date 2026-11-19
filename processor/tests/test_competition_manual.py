from worker.competition_manual import prepare_competition


def test_recognizable_conditions_are_not_inferred_or_split_into_issues():
    text = "Конкурс: Наука\nСрок подачи 15.12.2026\nСредний балл не ниже 4.5\nНе менее двух публикаций"
    source = {"documentId": "document", "extractionId": "extraction", "sha256": "a" * 64,
              "role": "regulations", "text": text, "fragments": [{"text": line, "locator": {"block": i}} for i, line in enumerate(text.splitlines())]}
    parsed = prepare_competition([source])
    assert parsed["fields"] == {}
    assert parsed["requiredDocuments"] == []
    assert len(parsed["issues"]) == 1
    gate = parsed["requirements"]["children"]
    assert len(gate) == 1 and gate[0]["attribute"] == "manual_check" and gate[0]["operator"] == "unknown"
    assert gate[0]["source"]["quote"] in text
    assert parsed["sources"][0]["extractionId"] == "extraction"


def test_empty_extraction_has_no_fabricated_quote_or_requirement():
    parsed = prepare_competition([{"documentId": "d", "extractionId": "e", "sha256": "a" * 64,
                                   "role": "regulations", "text": "", "fragments": []}])
    assert parsed["requirements"]["children"] == []
    assert parsed["issues"] == [{"id": "manual-review", "code": "no_text"}]
