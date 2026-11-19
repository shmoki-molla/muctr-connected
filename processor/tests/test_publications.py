import copy

import pytest

from worker import achievements, publications


def response(text, **values):
    predicted = {name: [] for name in publications.MODEL_FIELDS}
    for name, snippets in values.items():
        for quote in snippets:
            start = text.index(quote)
            predicted[name].append({"start": start, "end": start + len(quote), "text": quote, "mean_score": 0.95})
    return {"model_version": "gliner-article-int8-v2:test", "predicted": predicted,
            "context_characters": min(len(text), 16000), "truncated": len(text) > 16000}


def test_publication_offsets_cross_blocks_and_alternatives_are_preserved():
    fragments = [{"text": "Моя статья\nПервая часть", "locator": {"block": "p1"}},
                 {"text": "аннотации.\nДругой фрагмент.\n2025", "locator": {"block": "p2"}}]
    text = "\n\n".join(f["text"] for f in fragments)
    parsed = publications.parse_publication(fragments, lambda _: response(text, title=["Моя статья"],
                      abstract=["Первая часть\n\nаннотации.", "Другой фрагмент."], publication_year=["2025"]))
    abstract = parsed["fields"]["abstract"]
    assert abstract["value"] == "Первая часть аннотации."
    assert len(abstract["candidates"]) == 2
    assert {s["locator"]["block"] for s in abstract["sources"]} == {"p1", "p2"}
    for source in abstract["sources"]:
        original = fragments[source["fragment_index"]]["text"]
        assert original[source["start"]:source["end"]] == source["quote"]
    assert "event_date" not in parsed["fields"]
    assert {w["code"] for w in parsed["warnings"]} >= {"date_year_only", "model_alternatives", "ownership_requires_review"}


def test_only_publication_date_becomes_event_date():
    text = "Статья 15.04.2026 20.05.2026"
    fragments = [{"text": text, "locator": {"page": 1}}]
    result = response(text, title=["Статья"], received_date=["15.04.2026"], accepted_date=["20.05.2026"])
    assert "event_date" not in publications.parse_publication(fragments, lambda _: result)["fields"]
    result["predicted"]["publication_date"] = copy.deepcopy(result["predicted"]["accepted_date"])
    assert publications.parse_publication(fragments, lambda _: result)["fields"]["event_date"]["value"] == "2026-05-20"


@pytest.mark.parametrize("hint", ["diploma", "certificate"])
def test_explicit_diploma_certificate_do_not_call_model(monkeypatch, hint):
    def forbidden(*args):
        pytest.fail("Diploma/certificate must not use the publication model")
    monkeypatch.setattr(achievements, "parse_publication", forbidden)
    result = achievements.parse_achievement([{"text": "Диплом\nDOI: 10.1234/test", "locator": {"page": 1}, "method": "ocr"}], hint)
    assert result["document_type"] == hint
    assert result["parser_version"] == achievements.PARSER_VERSION


def test_auto_publication_uses_model_without_layout_template(monkeypatch):
    expected = object()
    monkeypatch.setattr(achievements, "parse_publication", lambda fragments: expected)
    assert achievements.parse_achievement([{"text": "Нестандартная вёрстка DOI: 10.1234/test", "locator": {"page": 4}}]) is expected


def test_missing_model_configuration_is_explicit(monkeypatch):
    monkeypatch.delenv("PUBLICATION_MODEL_TOKEN", raising=False)
    monkeypatch.delenv("PUBLICATION_MODEL_URL", raising=False)
    with pytest.raises(publications.PublicationModelUnavailable):
        achievements.parse_achievement([{"text": "Статья", "locator": {"page": 1}}], "publication")


@pytest.mark.parametrize("bad", ["quote", "nan", "offset"])
def test_invalid_model_evidence_is_rejected(bad):
    result = response("Статья", title=["Статья"])
    span = result["predicted"]["title"][0]
    if bad == "quote":
        span["text"] = "Выдуманный текст"
    elif bad == "nan":
        span["mean_score"] = float("nan")
    else:
        span["end"] = 999
    with pytest.raises(publications.PublicationModelUnavailable):
        publications.parse_publication([{"text": "Статья", "locator": {"page": 1}}], lambda _: result)


def test_long_text_warns_and_does_not_invent_metadata():
    text = "x" * 16001
    parsed = publications.parse_publication([{"text": text, "locator": {"page": 1}}], lambda _: response(text))
    assert not parsed["fields"]
    assert {"code": "model_context_limit"} in parsed["warnings"]
