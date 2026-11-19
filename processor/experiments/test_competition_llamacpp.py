import json
from pathlib import Path
import subprocess
import sys
import pytest
from unittest.mock import patch

sys.path[:0] = [str(Path(__file__).resolve().parents[1]), str(Path(__file__).resolve().parent)]
from competition_model.llama_runtime import available_gpu, offloaded_layers, full_gpu_offload
from probe_competition_llamacpp import id_schema, decode_answer
from probe_competition_qwen import validate_response


def test_device_detection_accepts_gpu_and_rejects_cpu_only():
    for output, expected in [("Available devices:\n Vulkan0: NVIDIA RTX", True), ("Available devices:\n", False)]:
        with patch("competition_model.llama_runtime.subprocess.run", return_value=subprocess.CompletedProcess([], 0, output, "")):
            assert available_gpu(Path("llama-server.exe"))[0] == expected
    with patch("competition_model.llama_runtime.subprocess.run", side_effect=FileNotFoundError):
        assert available_gpu(Path("missing.exe"))[0] is False


def test_actual_offload_confirmation_is_required():
    assert offloaded_layers("load_tensors: offloaded 25/25 layers to GPU") == 25
    assert offloaded_layers("GPU found but offloaded 0/25 layers to GPU") == 0
    assert offloaded_layers("Vulkan0: RTX 3060") == 0


def test_gpu_only_requires_all_layers():
    assert full_gpu_offload("offloaded 25/25 layers to GPU")
    assert not full_gpu_offload("offloaded 10/25 layers to GPU")
    assert not full_gpu_offload("offloaded 0/25 layers to GPU")
    assert not full_gpu_offload("Vulkan0: RTX 3060")


def test_source_schema_enumerates_real_lines_only():
    schema = id_schema({"age": "What age?"}, ["S001", "S002"])
    source = schema["properties"]["age"]["properties"]["source_ids"]
    assert source["items"]["enum"] == ["S001", "S002"]
    assert schema["additionalProperties"] is False


def test_generated_quotes_and_null_strings_are_checked():
    raw = json.dumps({"age": {"value": "null", "quotes": ["not in the source"]}})
    _, issues = validate_response(raw, {"age": "What age?"}, "Age 18")
    assert {i["code"] for i in issues} == {"quote_not_in_source", "literal_null_string"}
    raw = json.dumps({"age": {"value": "What age?", "quotes": ["Age 18"]}})
    assert validate_response(raw, {"age": "What age?"}, "Age 18")[1][0]["code"] == "question_echo"


def test_missing_final_after_reasoning_is_recorded_without_crash():
    assert decode_answer("", {"age": "What age?"}, "Age 18", {"S001": "Age 18"}) == (None, [{"code": "empty_final_answer"}])
    assert decode_answer('{"age":', {"age": "What age?"}, "Age 18", {})[1] == [{"code": "invalid_json"}]


def test_invalid_source_id_does_not_abort_remaining_fields():
    raw = json.dumps({"age": {"value": "18", "source_ids": ["S999"]}})
    assert decode_answer(raw, {"age": "What age?"}, "Age 18", {"S001": "Age 18"})[1] == [{"code": "invalid_source_ids", "field": "age"}]


@pytest.mark.parametrize("review_rounds", [1, 2])
def test_second_pass_receives_original_source_and_draft_without_replacing_first_pass(tmp_path, monkeypatch, review_rounds):
    import probe_competition_llamacpp as probe

    model = tmp_path / "model.gguf"
    model.write_bytes(b"unchanged weights")
    prompt = tmp_path / "review.txt"
    prompt.write_text("Check source", encoding="utf-8")
    output = tmp_path / "results"
    document = tmp_path / "source.docx"
    document.write_bytes(b"document")
    calls = []

    class Server:
        def __init__(self, *args, **kwargs):
            self.info = {"device": "gpu"}

        def __enter__(self):
            return self

        def __exit__(self, *args):
            pass

        def extract(self, messages, schema, *args, **kwargs):
            calls.append(messages)
            review = messages[0]["content"] == "Check source"
            key = next(iter(schema["properties"]))
            value = ("corrected" if len(calls) == 2 else "final") if review else "draft"
            return json.dumps({key: {"value": value,
                                     "source_ids": ["S001"]}}), {"finish_reason": "stop"}

    monkeypatch.setattr(probe, "LocalLlamaServer", Server)
    monkeypatch.setattr(probe, "extract_docx", lambda path: "Original source\nOther condition")
    monkeypatch.setattr(probe, "TASKS", {"metadata": {"title": "Title?"}})
    monkeypatch.setattr(sys, "argv", ["probe", str(document), "--model", str(model),
        "--output", str(output), "--one-field", "--source-ids", "--prompt-style", "question",
        "--review-prompt-file", str(prompt), "--review-rounds", str(review_rounds)])
    probe.main()
    assert len(calls) == 1 + review_rounds
    assert "[S001] Original source\n[S002] Other condition" in calls[1][-1]["content"]
    assert '"value": "draft"' in calls[1][-1]["content"]
    assert len(calls[1]) == 2  # Independent review, not continuation of extraction history.
    report = json.loads((output / "report.json").read_text(encoding="utf-8"))
    assert report["tasks"]["metadata--title"]["result"]["title"]["value"] == "draft"
    assert report["review"]["tasks"]["metadata--title"]["result"]["title"]["value"] == "corrected"
    if review_rounds == 2:
        assert '"value": "corrected"' in calls[2][-1]["content"]
        assert '"value": "draft"' not in calls[2][-1]["content"]
        assert "[S002] Other condition" in calls[2][-1]["content"]
        assert report["review_2"]["tasks"]["metadata--title"]["result"]["title"]["value"] == "final"
    assert report["model_unchanged"] is True
