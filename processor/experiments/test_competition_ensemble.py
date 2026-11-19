from pathlib import Path
import sys

sys.path.insert(0, str(Path(__file__).resolve().parent))
from merge_competition_models import guards, candidates, cluster, signature


def record(text, subject="участник", conditions=None):
    return {"text": text, "subject": subject, "conditions": conditions, "source_ids": ["S001"]}


def test_numbers_and_bounds_are_not_silently_merged():
    assert "different_numbers" in guards(record("25 лет"), record("26 лет"))
    assert "different_numbers" in guards(record("Стипендия 15000 в месяц"), record("Стипендия 15000 на 12 месяцев"))
    assert "different_qualifiers" in guards(record("Не менее 25 лет"), record("Не более 25 лет"))
    assert "different_qualifiers" in guards(record("До 25 лет включительно"), record("До 25 лет"))
    assert "different_qualifiers" in guards(record("Участие допускается"), record("Участие не допускается"))


def test_same_source_is_not_enough_and_distinct_subjects_are_preserved():
    a = record("Нужен паспорт", "школьник")
    b = record("Премия победителю", "студент")
    assert candidates([a, b]) == []
    assert signature(a) == signature({**a, "subject": "студент"})  # Legacy metadata is no longer used by the text-only probe.


def test_normalized_exact_duplicates_are_detected():
    a = record("Не менее 8 баллов")
    b = record("НЕ МЕНЕЕ  8 баллов")
    assert signature(a) == signature(b)
    assert len(candidates([a, b])) == 1


def test_clause_labels_are_not_confused_with_limits():
    a = record("5.2. Не менее 75 баллов", "5.2")
    b = record("Не менее 75 баллов", "участник")
    assert guards(a, b) == []


def test_duplicate_chain_does_not_merge_unchecked_endpoints():
    items = [record(str(i)) for i in range(3)]
    assert cluster(items, {(0, 1), (1, 2)}) == [[0, 1], [2]]
    assert cluster(items, {(0, 1), (1, 2), (0, 2)}) == [[0, 1, 2]]
