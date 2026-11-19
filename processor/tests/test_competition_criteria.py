import json
import pytest
from competition_model.criteria import parse, parse_checked, tree, merge, to_leaf


def leaf(attribute, values, operator="in", scale=None, kind=None):
    return {"attribute": attribute, "operator": operator, "values": values, "grade_scale": scale, "achievement_kind": kind}


def parse_one(branches):
    return parse(json.dumps({"requirements": [{"text": "Условия", "source_ids": ["S001"], "alternatives": branches}]}), ["S001"])


def test_or_of_and_preserves_level_course_pairing():
    items = parse_one([[leaf("education_level", ["bachelor"]), leaf("course", ["2", "4"], "between")],
                       [leaf("education_level", ["master"]), leaf("course", ["1", "2"], "between")]])
    root = tree(items, {})
    choice = root["children"][0]
    assert choice["op"] == "or"
    assert [n["op"] for n in choice["children"]] == ["and", "and"]
    branches = [[(n["attribute"], n["value"]) for n in b["children"]] for b in choice["children"]]
    assert branches == [[("education_level", ["bachelor"]), ("course", [2, 4])],
                        [("education_level", ["master"]), ("course", [1, 2])]]


def test_numeric_and_enum_values_become_editor_types():
    assert to_leaf(leaf("average_grade", ["4,3"], "gte", scale=5))["value"] == 4.3
    assert to_leaf(leaf("achievement_count", ["2"], "gte", kind="publication"))["selector"] == {"kind": "publication"}
    assert to_leaf(leaf("achievement_count", ["2"], "gte", kind="any"))["selector"] == {"kind": "any"}
    assert to_leaf(leaf("study_status", ["enrolled", "graduated"]))["value"] == ["enrolled", "graduated"]
    assert to_leaf(leaf("education_direction", ["09.03.01"], "contains"))["value"] == "09.03.01"


def test_unrelated_attributes_and_invalid_limits_are_rejected():
    for invalid in [leaf("age", ["25"], "lte"), leaf("course", ["19"], "lte"),
                    leaf("average_grade", ["6"], "gte", scale=5), leaf("education_level", ["wrong"])]:
        with pytest.raises(ValueError):
            to_leaf(invalid)


def test_missing_scale_is_not_invented_and_distinct_rules_not_merged():
    assert to_leaf(leaf("average_grade", ["4.3"], "gte"))["gradeScale"] is None
    a = parse_one([[leaf("course", ["2"], "eq")]])[0]
    b = parse_one([[leaf("course", ["3"], "eq")]])[0]
    assert len(merge([a, a, b])) == 2


def test_invalid_record_does_not_break_good_records_or_weaken_or():
    good = {"text": "Второй курс", "source_ids": ["S001"], "alternatives": [[leaf("course", ["2"], "eq")]]}
    bad = {"text": "Возраст 30 лет", "source_ids": ["S001"], "alternatives": [[leaf("study_status", ["30"], "lte")]]}
    accepted, rejected = parse_checked(json.dumps({"requirements": [good, bad]}), ["S001"])
    assert len(accepted) == 1 and accepted[0]["typed"][0][0]["value"] == 2
    assert len(rejected) == 1
    # Dropping an invalid leaf from a conjunction could broaden admission.
    mixed = {**good, "alternatives": [[leaf("course", ["2"], "eq"), leaf("age", ["30"], "lte")]]}
    assert parse_checked(json.dumps({"requirements": [mixed]}), ["S001"])[0] == []


def test_age_cannot_be_disguised_as_a_valid_status():
    item = {"text": "Возраст до 30 лет", "source_ids": ["S001"],
            "alternatives": [[leaf("study_status", ["enrolled"])]]}
    accepted, rejected = parse_checked(json.dumps({"requirements": [item]}), ["S001"], {"S001": "Студенты. Возраст до 30 лет."})
    assert accepted == [] and rejected


def test_direction_list_becomes_editable_or_of_single_values():
    items = parse_one([[leaf("education_direction", ["09.03.01", "09.03.02"]) ]])
    choice = tree(items, {})["children"][0]
    assert choice["op"] == "or"
    assert [(n["operator"], n["value"]) for n in choice["children"]] == [("eq", "09.03.01"), ("eq", "09.03.02")]


def test_example_values_cannot_replace_source_programs_and_ranges():
    sources = {"S001": "Студенты бакалавриата (1–4 курсы) или специалитета (1–5 курсы)."}
    def check(branches):
        raw = json.dumps({"requirements": [{"text": sources["S001"], "source_ids": ["S001"], "alternatives": branches}]})
        return parse_checked(raw, ["S001"], sources)
    wrong = [[leaf("education_level", ["bachelor"]), leaf("course", ["3"], "eq")],
             [leaf("education_level", ["master"]), leaf("course", ["1"], "eq")]]
    assert check(wrong)[0] == []
    swapped = [[leaf("education_level", ["bachelor"]), leaf("course", ["1", "5"], "between")]]
    assert check(swapped)[0] == []
    correct = [[leaf("education_level", ["bachelor"]), leaf("course", ["1", "4"], "between")],
               [leaf("education_level", ["specialist"]), leaf("course", ["1", "5"], "between")]]
    assert len(check(correct)[0]) == 1


def test_model_program_strings_normalize_only_against_source():
    text = "Студенты бакалавриата (1–4 курсы) или специалитета (1–5 курсы)."
    item = {"text": text, "source_ids": ["S001"], "alternatives": [[leaf("course", ["бакалавриат 1–4", "специалитет 1–5"], "eq")]]}
    good, rejected = parse_checked(json.dumps({"requirements": [item]}), ["S001"], {"S001": text})
    assert len(good) == 1 and not rejected
    branches = tree(good, {})["children"][0]["children"]
    assert [b["children"][1]["value"] for b in branches] == [[1, 4], [1, 5]]
    item["alternatives"][0][0]["values"] = ["бакалавриат 1–5", "магистратура 1–2"]
    assert parse_checked(json.dumps({"requirements": [item]}), ["S001"], {"S001": text})[0] == []


def test_programs_recover_from_mixed_malformed_model_record():
    source = "Студенты бакалавриата (1–4 курсы) или специалитета (1–5 курсы)."
    item = {"text": "2. Требования к участникам", "source_ids": ["S001"], "alternatives": [
        [leaf("course", ["бакалавриат 1–4 курсы"], "eq"), leaf("course", ["специалитет 1–5 курсы"], "eq")],
        [leaf("study_status", ["academic_leave", "expelled"], "eq")]]}
    accepted, _ = parse_checked(json.dumps({"requirements": [item]}), ["S001"], {"S001": source})
    assert len(accepted) == 1
    root = tree(accepted, {})
    assert root["children"][0]["op"] == "or"
    assert [b["children"][1]["value"] for b in root["children"][0]["children"]] == [[1, 4], [1, 5]]
    assert all(r["attribute"] != "study_status" for branch in accepted[0]["typed"] for r in branch)
