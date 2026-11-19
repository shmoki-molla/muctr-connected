import pytest

from worker.adaptive_achievements import parse_achievement, parse_date


def parse(text, hint="auto"):
    return parse_achievement([{"text": text, "locator": {"page": 1}, "method": "pdf_text"}], hint)


PUBLICATION = """УДК 004.891.2
Название статьи: Объяснимый подбор научных конкурсов
Авторы: Иванов И.И.; Петров П.П.
Дата публикации: 15 апреля 2026 года
Издание: Университетская наука
DOI: https://doi.org/10.1234/ABC.2026.7.
Аннотация. Предложена система подбора конкурсов.
Она использует подтверждённые публикации.
Ключевые слова: конкурсы; рекомендации; портфолио
Введение
Основной текст статьи.
Список литературы
DOI: 10.9999/someone-else
"""


def test_publication_fields_have_exact_source_locators():
    result = parse(PUBLICATION)
    assert result["document_type"] == "publication"
    fields = result["fields"]
    assert fields["doi"]["value"] == "10.1234/abc.2026.7"
    assert fields["event_date"]["value"] == "2026-04-15"
    assert fields["authors"]["value"] == ["Иванов И.И.", "Петров П.П."]
    assert fields["keywords"]["value"] == ["конкурсы", "рекомендации", "портфолио"]
    assert "Основной текст" not in fields["abstract"]["value"]
    for field in fields.values():
        assert field["sources"]
        for source in field["sources"]:
            assert source["quote"] in PUBLICATION
            assert source["locator"] == {"page": 1}


@pytest.mark.parametrize("value,expected", [("15.04.2026", "2026-04-15"), ("2026-04-15", "2026-04-15"), ("15 апреля 2026 г.", "2026-04-15"), ("31.02.2026", None), ("2026", None), ("15 апреля", None)])
def test_dates_are_not_completed_by_guessing(value, expected):
    assert parse_date(value) == expected


def test_multiple_dois_and_conflicting_dates_are_unknown():
    result = parse(PUBLICATION.replace("Аннотация.", "DOI: 10.2222/another\nДата публикации: 16.04.2026\nАннотация."))
    assert "doi" not in result["fields"]
    assert "event_date" not in result["fields"]
    assert {w.get("field") for w in result["warnings"] if w["code"] == "ambiguous_field"} >= {"doi", "event_date"}


def test_diploma_and_certificate_extract_only_marked_facts():
    for kind, marker in [("diploma", "ДИПЛОМ"), ("certificate", "СЕРТИФИКАТ")]:
        result = parse(f"{marker}\nПолучатель: Иванов Иван Иванович\nМероприятие: Научная олимпиада\nДата: 02.05.2026\nУровень: Всероссийский\nРезультат: Победитель\nОрганизатор: Университет")
        assert result["document_type"] == kind
        assert result["kind"] == "other"
        assert result["fields"]["title"]["value"] == "Научная олимпиада"
        assert result["fields"]["recipient"]["value"] == "Иванов Иван Иванович"
        assert result["fields"]["event_date"]["value"] == "2026-05-02"


def test_unknown_document_does_not_become_publication_from_reference():
    result = parse("Неизвестный документ\nСписок литературы\nDOI: 10.1234/ref\nАннотация: чужая статья")
    assert result["kind"] is None
    assert "doi" not in result["fields"]


def test_explicit_type_hint_is_retained_with_conflict_warning():
    result = parse("СЕРТИФИКАТ\nНазвание: Участие в мероприятии", "publication")
    assert result["kind"] == "publication"
    assert any(w["code"] == "type_hint_conflict" for w in result["warnings"])
    assert any(w["code"] == "ownership_requires_review" for w in result["warnings"])


def test_russian_abstract_is_preferred_to_english_variant():
    result = parse(PUBLICATION.replace("Введение", "Abstract. A scientific competition recommendation system.\nKeywords: science; competition\nВведение"))
    assert result["fields"]["abstract"]["value"].startswith("Предложена")
    assert result["fields"]["keywords"]["value"] == ["конкурсы", "рекомендации", "портфолио"]


def test_uppercase_title_is_a_visible_heuristic_and_missing_date_is_null():
    result = parse("УДК 004.8\nМЕТОДЫ ПОДБОРА КОНКУРСОВ\nАннотация: Представлено исследование.\nКлючевые слова: наука")
    assert result["fields"]["title"]["heuristic"] == "uppercase_front_matter"
    assert "event_date" not in result["fields"]
