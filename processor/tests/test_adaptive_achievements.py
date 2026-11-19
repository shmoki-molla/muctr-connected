import pytest

from worker.adaptive_achievements import parse_achievement, parse_date, PARSER_VERSION
from worker.achievements_v1 import parse_achievement as legacy_parse


def parse(text, hint="auto"):
    return parse_achievement([{"text": text, "locator": {"page": 1}, "method": "pdf_text"}], hint)


ARTICLE = """Журнал студенческой науки. 2023. № 4
32
УДК 681.51;004.02
АДАПТИВНЫЙ ПОИСК НАУЧНЫХ РАБОТ
ПО ПОДТВЕРЖДЁННЫМ ПРИЗНАКАМ
А.А. Иванов1, Б.Б. Петров2
Технический университет
Аннотация. Рассмотрены методы по\ufffeиска научных работ.
Показано восста-
новление слов и перенос раздела.
Ключевые слова: поиск научных работ, анализ тек-
ста, подтверждённые признаки
ADAPTIVE RESEARCH PAPER MATCHING
A.A. Ivanov, B.B. Petrov
Technical University
Abstract. We consider paper matching.
Keywords: matching, text analysis
Для цитирования: статья // Журнал студенческой науки. 2023.
Введение
Не относится к аннотации.
Список литературы
DOI: 10.1234/unrelated"""


def test_compound_udc_multiline_title_authors_and_wrapped_sections():
    result = parse(ARTICLE)
    fields = result["fields"]
    assert result["parser_version"] == PARSER_VERSION
    assert result["document_type"] == "publication"
    assert fields["udc"]["value"] == "681.51;004.02"
    assert fields["title"]["value"] == "АДАПТИВНЫЙ ПОИСК НАУЧНЫХ РАБОТ ПО ПОДТВЕРЖДЁННЫМ ПРИЗНАКАМ"
    assert fields["authors"]["value"] == ["А.А. Иванов", "Б.Б. Петров"]
    assert "поиска" in fields["abstract"]["value"] and "восстановление" in fields["abstract"]["value"]
    assert "Введение" not in fields["abstract"]["value"]
    assert fields["keywords"]["value"] == ["поиск научных работ", "анализ текста", "подтверждённые признаки"]
    assert fields["publication_year"]["value"] == "2023"
    assert "event_date" not in fields and "doi" not in fields
    for field in fields.values():
        assert all(s["quote"] in ARTICLE for s in field["sources"])
    assert legacy_parse([{"text": ARTICLE, "locator": {"page": 1}}])["document_type"] is None


def test_abstract_crosses_pages_and_excludes_running_headers():
    fragments = [
        {"text": "Журнал науки. 2023. № 4\n12\nУДК 004.8\nПОИСК ПОДХОДЯЩИХ КОНКУРСОВ\nИ.И. Иванов\nАннотация. Предложен способ\nподбора работ для научных", "locator": {"page": 1}},
        {"text": "Журнал науки. 2023. № 4\n13\nконкурсов с проверкой условий.\nКлючевые слова: наука, отбор\nВведение\nОсновной текст.", "locator": {"page": 2}},
    ]
    fields = parse_achievement(fragments)["fields"]
    assert fields["abstract"]["value"] == "Предложен способ подбора работ для научных конкурсов с проверкой условий."
    assert {s["locator"]["page"] for s in fields["abstract"]["sources"]} == {1, 2}


@pytest.mark.parametrize("text", [
    "УДК 004.8\nПоиск подходящих научных конкурсов\nИванов И.И.; Петров П.П.\nАннотация: Предложен алгоритм.\nКлючевые слова: поиск; конкурсы",
    "И.И. Иванов\nПоиск подходящих научных конкурсов\nАннотация\nПредложен алгоритм.\nКлючевые слова\nпоиск; конкурсы",
    "Название\nПоиск подходящих научных конкурсов\nАвторы\nИванов Иван Иванович\nАннотация — Предложен алгоритм.\nКлючевые слова — поиск; конкурсы",
])
def test_title_case_author_order_and_labels_without_colons(text):
    result = parse(text)
    assert result["document_type"] == "publication"
    assert result["fields"]["title"]["value"] == "Поиск подходящих научных конкурсов"
    assert result["fields"]["authors"]["value"]
    assert result["fields"]["abstract"]["value"] == "Предложен алгоритм."


@pytest.mark.parametrize("text", ["15.05.2026\nДата", "Дата\n15 мая 2026 года", "Дата выдачи — 15.05.2026", "Дата 15.05.2026"])
def test_diploma_date_above_below_or_beside_label(text):
    result = parse("ДИПЛОМ\nМероприятие: Научный конкурс\n" + text)
    assert result["fields"]["event_date"]["value"] == "2026-05-15"


def test_dates_in_adjacent_docx_cells_and_cross_page_isolation():
    fragments = [{"text": "ДИПЛОМ", "locator": {"block": "1"}}, {"text": "Дата", "locator": {"block": "2/r1c1/1"}}, {"text": "15.05.2026", "locator": {"block": "2/r1c2/1"}}]
    assert parse_achievement(fragments)["fields"]["event_date"]["value"] == "2026-05-15"
    fragments = [{"text": "ДИПЛОМ\nДата", "locator": {"page": 1}}, {"text": "15.05.2026", "locator": {"page": 2}}]
    assert "event_date" not in parse_achievement(fragments)["fields"]


def test_ambiguous_dates_and_editorial_dates_do_not_become_publication_dates():
    result = parse("ДИПЛОМ\n15.05.2026\nДата\n16.05.2026")
    assert "event_date" not in result["fields"]
    result = parse(ARTICLE.replace("Введение", "Статья поступила 01.01.2023, принята 02.02.2023\nВведение"))
    assert "event_date" not in result["fields"]
    assert parse_date('«15» мая 2026 г.') == "2026-05-15"


def test_unmarked_body_dates_and_mentions_do_not_classify_or_set_date():
    result = parse("Памятка студенту\nДокумент описывает диплом и сертификат.\nПример: 15.05.2026\nБиблиографический список\nАннотация: Чужая статья\nDOI: 10.1234/reference")
    assert result["document_type"] is None
    assert not any(k in result["fields"] for k in ("doi", "event_date", "abstract"))


def test_ambiguous_authors_or_dois_are_not_resolved_arbitrarily():
    text = "УДК 004.8\nМЕТОДЫ ПОИСКА НАУЧНЫХ РАБОТ\nИ.И. Иванов\nУниверситет\nП.П. Петров\nDOI: 10.1234/one\nDOI: 10.1234/two\nАннотация: Исследован поиск."
    result = parse(text)
    assert "authors" not in result["fields"] and "doi" not in result["fields"]


def test_linux_pdf_control_characters_are_normalized_with_original_evidence():
    text = ARTICLE.replace('по\ufffeиска', 'по\x02иска').replace('ПО ПОДТВЕРЖДЁННЫМ ПРИЗНАКАМ', 'В СИСТЕМЕ ГАММА\x023')
    result = parse(text)
    assert 'поиска' in result['fields']['abstract']['value']
    assert 'ГАММА-3' in result['fields']['title']['value']
    assert all('\x02' not in str(field['value']) for field in result['fields'].values())
    assert any(w['code'] == 'text_normalized' for w in result['warnings'])
    assert any('\x02' in s['quote'] for field in result['fields'].values() for s in field['sources'])


def test_docx_multiple_abstract_paragraphs_and_title_case_translation_boundary():
    fragments = [{"text": line, "locator": {"block": str(i + 1)}} for i, line in enumerate([
        'УДК 004.8', 'ПОИСК ПОДХОДЯЩИХ КОНКУРСОВ', 'И.И. Иванов',
        'Аннотация. Предложен алгоритм.', 'Второй абзац аннотации с описанием метода.',
        'Ключевые слова: отбор, конкурсы', 'Matching suitable research competitions', 'I.I. Ivanov',
        'Abstract. A matching algorithm.', 'Keywords: matching, competitions', 'Основной текст ' + 'подробности ' * 50,
    ])]
    fields = parse_achievement(fragments)['fields']
    assert fields['abstract']['value'].endswith('описанием метода.')
    assert fields['keywords']['value'] == ['отбор', 'конкурсы']
