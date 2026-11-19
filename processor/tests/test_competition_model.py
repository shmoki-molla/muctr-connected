import json
from pathlib import Path
import sys

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from competition_model.pipeline import prepare_sources, proposal, Ensemble


def source(fragments):
    return {"documentId": "doc", "extractionId": "ext", "sha256": "a" * 64,
            "role": "regulations", "text": "\n".join(f["text"] for f in fragments), "fragments": fragments}


def test_worker_cells_are_reassembled_and_proofs_remain_valid():
    fragments = [{"text": t, "locator": {"block": loc}} for t, loc in [
        ("3. Этапы", "1"), ("Этап", "2/r1c1/1"), ("Срок", "2/r1c2/1"),
        ("Заявка", "2/r2c1/1"), ("до 5 мая", "2/r2c2/1")]]
    blocks, chunks, proofs = prepare_sources([source(fragments)])
    assert blocks[1]["text"] == "Этап | Срок"
    assert blocks[2]["text"] == "Заявка | до 5 мая"
    assert blocks[2]["table_header"] == 1
    assert {s for c in chunks for s in c["core_ids"]} == set(proofs)
    for proof in proofs.values():
        assert proof["quote"] in fragments[proof["fragmentIndex"]]["text"]


def test_pdf_pages_and_multiple_documents_are_not_lost_or_crosslinked():
    a = source([{"text": "Условие А\nОговорка Б", "locator": {"page": 1}}])
    b = {**source([{"text": "Исключение В", "locator": {"page": 2}}]), "documentId": "other"}
    blocks, chunks, proofs = prepare_sources([a, b])
    assert len(blocks) == 3 and len(proofs) == 3
    assert proofs[blocks[-1]["id"]]["documentId"] == "other"
    assert len(chunks) == 2


def test_proposal_uses_typed_criteria_without_manual_placeholders():
    s = source([{"text": "Студенты третьего курса", "locator": {"block": 1}}])
    _, _, proofs = prepare_sources([s])
    item = {"text": "Студенты третьего курса", "source_ids": list(proofs),
            "typed": [[{"attribute": "course", "operator": "eq", "value": 3, "required": True}]]}
    parsed = proposal([item], proofs, [s])
    node = parsed["requirements"]["children"][0]
    assert node["attribute"] == "course" and node["operator"] == "eq" and node["value"] == 3
    assert node["source"]["quote"] == s["fragments"][0]["text"]
    assert parsed["issues"][0]["code"] == "model_review_required"


@pytest.mark.parametrize("truncated", ["never", "once", "always"])
def test_both_models_run_and_every_variant_survives(tmp_path, monkeypatch, truncated):
    import competition_model.pipeline as pipeline
    for file in ["models/Qwen3.5-2B-Q4_K_M.gguf", "models/LFM3-1.7B-Q4_K_M.gguf", ".tools/llama.cpp/b12329/installation.json"]:
        target = tmp_path / file
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_bytes(b"unchanged")
    loads = []
    calls = []

    class Server:
        def __init__(self, model, *args, **kwargs):
            assert kwargs["device"] == "gpu"
            loads.append(model.name)
            self.info = {"device": "gpu"}
        def __enter__(self):
            return self
        def __exit__(self, *args):
            pass
        def extract(self, messages, schema, *args, **kwargs):
            calls.append(messages)
            if truncated == "always" or (truncated == "once" and len(calls) == 1):
                return '{"requirements":[', {"finish_reason": "length"}
            if "relation" in schema["properties"]:
                return json.dumps({"relation": "duplicate", "reason": "same"}), {"finish_reason": "stop"}
            sid = schema["properties"]["requirements"]["items"]["properties"]["source_ids"]["items"]["enum"][0]
            return json.dumps({"requirements": [{"text": "Третий курс", "source_ids": [sid], "alternatives": [[{"attribute": "course", "operator": "eq", "values": ["3"], "grade_scale": None, "achievement_kind": None}]]}]}), {"finish_reason": "stop"}

    monkeypatch.setattr(pipeline, "LocalLlamaServer", Server)
    engine = Ensemble(tmp_path, tmp_path / "audit")
    result = engine.predict([source([{"text": "Нужен отзыв", "locator": {"block": 1}}])], "request")
    assert len(loads) == 2 and "LFM3" in loads[1]
    merged = json.loads((tmp_path / "audit/request/requirements.json").read_text(encoding="utf-8"))
    report = json.loads((tmp_path / "audit/request/report.json").read_text(encoding="utf-8"))
    if truncated == "always":
        assert result["requirements"]["children"] == [] and merged == []
        assert not report["analysis_complete"]
        assert "analysis_limit" in [issue["code"] for issue in result["issues"]]
    else:
        assert len(result["requirements"]["children"]) == 1
        assert len(merged[0]["variants"]) == 2
        assert report["analysis_complete"]
    if truncated != "never":
        assert json.loads((tmp_path / "audit/request/0-C00001.json").read_text(encoding="utf-8"))["stats"]["finish_reason"] == "length"


def test_network_failure_has_actionable_message_without_secret(monkeypatch):
    import urllib.error
    from worker import competition_client
    monkeypatch.setenv("COMPETITION_MODEL_URL", "http://host.docker.internal:8092")
    monkeypatch.setenv("COMPETITION_MODEL_TOKEN", "test-private-token-" * 3)
    class Offline:
        def open(self, *args, **kwargs):
            raise urllib.error.URLError("connection refused")
    monkeypatch.setattr(competition_client.urllib.request, "build_opener", lambda *args: Offline())
    with pytest.raises(competition_client.CompetitionModelUnavailable) as error:
        competition_client.prepare_competition([])
    assert "Start-CompetitionModel.ps1" in str(error.value)
    assert "test-private-token" not in str(error.value)
