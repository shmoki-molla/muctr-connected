import json
import threading
import time
import urllib.request
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

import pytest

from worker.achievements import parse_achievement
from worker.competition_analysis import prepare_competition
from worker.llm import LLMClient, LLMError, MAX_RESPONSE_BYTES
from .llm_fixtures import FakeLLM, PUBLICATION, publication_reply


@pytest.fixture
def api():
    class Handler(BaseHTTPRequestHandler):
        def do_POST(self):
            payload = json.loads(self.rfile.read(int(self.headers["Content-Length"])))
            self.server.requests.append((self.path, self.headers["Authorization"], payload))
            code, headers, body = self.server.response
            self.send_response(code)
            for name, value in headers.items():
                self.send_header(name, value)
            self.end_headers()
            self.wfile.write(body)

        def log_message(self, *_):
            pass

    with ThreadingHTTPServer(("127.0.0.1", 0), Handler) as server:
        server.requests = []
        thread = threading.Thread(target=server.serve_forever)
        thread.start()
        try:
            yield server, f"http://127.0.0.1:{server.server_port}/v1"
        finally:
            server.shutdown()
            thread.join()


def completion(payload, reason="stop"):
    return json.dumps({"choices": [{"message": {"content": json.dumps(payload)}, "finish_reason": reason}]}).encode()


def test_provider_posts_auth_and_text_without_storage_identifiers(api):
    server, base = api
    server.response = (200, {}, completion({"fields": {}}))
    client = LLMClient(base + "/", "vendor/model-id", "test-token")
    assert client.complete("Проверь JSON", {"source": "Положение"}, time.monotonic() + 5) == {"fields": {}}
    path, auth, payload = server.requests[0]
    assert path == "/v1/chat/completions" and auth == "Bearer test-token"
    assert payload["model"] == "vendor/model-id" and payload["stream"] is False
    assert payload["messages"][0]["role"] == "system"
    assert json.loads(payload["messages"][1]["content"]) == {"source": "Положение"}
    assert "test-token" not in repr(payload)


def test_provider_uses_the_processing_deadline(api, monkeypatch):
    server, base = api
    server.response = (200, {}, completion({"fields": {}}))
    client = LLMClient(base, "vendor/model-id", "test-token")
    open_request = client.opener.open

    def observe_deadline(request, *, timeout):
        assert 60 < timeout <= 120
        return open_request(request, timeout=5)

    monkeypatch.setattr(client.opener, "open", observe_deadline)
    assert client.complete("prompt", {}, time.monotonic() + 120) == {"fields": {}}


def sse(*choices, done=True):
    events = [": keepalive\n\n"]
    for choice in choices:
        events.append("data: " + json.dumps({"choices": [choice]}) + "\n\n")
    if done:
        events.append("data: [DONE]\n\n")
    return "".join(events).encode()


def test_stream_collects_content_and_ignores_reasoning(api):
    server, base = api
    data = sse(
        {"delta": {"reasoning_content": "This text is outside the returned object."}},
        {"delta": {"content": '{"ready":'}},
        {"delta": {"content": "true}"}},
        {"delta": {}, "finish_reason": "stop"},
    )
    server.response = (200, {"Content-Type": "text/event-stream; charset=utf-8"}, data)
    client = LLMClient(base, "vendor/model-id", "token", stream=True)
    assert client.complete("prompt", {}, time.monotonic() + 5) == {"ready": True}
    assert server.requests[0][2]["stream"] is True


def test_model_response_may_wrap_a_complete_json_object_in_prose(api):
    server, base = api
    content = '<think>Working on {these inputs}.</think>\nHere is the result:\n```json\n{"ready":true}\n```\nDone.'
    data = sse({"delta": {"content": content}}, {"delta": {}, "finish_reason": "stop"})
    server.response = (200, {"Content-Type": "text/event-stream"}, data)
    assert LLMClient(base, "vendor/model-id", "token", stream=True).complete("prompt", {}, time.monotonic() + 5) == {"ready": True}


@pytest.mark.parametrize("with_finish", [False, True])
def test_incomplete_stream_is_an_error(api, with_finish):
    server, base = api
    chunks = [{"delta": {"content": "{}"}}]
    if with_finish:
        chunks.append({"delta": {}, "finish_reason": "length"})
    server.response = (200, {"Content-Type": "text/event-stream"}, sse(*chunks, done=with_finish))
    with pytest.raises(LLMError, match="незавершённый"):
        LLMClient(base, "vendor/model-id", "token", stream=True).complete("prompt", {}, time.monotonic() + 5)


@pytest.mark.parametrize(("code", "retry"), [(401, False), (429, True), (503, True)])
def test_provider_errors_do_not_expose_upstream_body(api, code, retry):
    server, base = api
    server.response = (code, {}, b"private input and secret")
    with pytest.raises(LLMError, match=f"HTTP {code}") as error:
        LLMClient(base, "vendor/model-id", "test-token").complete("prompt", {}, time.monotonic() + 5)
    assert error.value.retryable == retry
    assert "private" not in str(error.value)


def test_redirect_does_not_forward_request(api):
    server, base = api
    server.response = (307, {"Location": base + "/different"}, b"")
    with pytest.raises(LLMError, match="HTTP 307"):
        LLMClient(base, "vendor/model-id", "token").complete("prompt", {}, time.monotonic() + 5)
    assert len(server.requests) == 1


@pytest.mark.parametrize(
    "body", [b"invalid JSON", completion({}, "length"), b"0" * (MAX_RESPONSE_BYTES + 1)],
    ids=["invalid-json", "incomplete", "oversize"],
)
def test_invalid_or_incomplete_response_is_an_error(api, body):
    server, base = api
    server.response = (200, {}, body)
    with pytest.raises(LLMError):
        LLMClient(base, "vendor/model-id", "token").complete("prompt", {}, time.monotonic() + 5)


def test_missing_configuration_does_not_open_network(monkeypatch):
    monkeypatch.delenv("LLM_API_KEY", raising=False)
    monkeypatch.setattr(urllib.request.OpenerDirector, "open", lambda *_a, **_kw: pytest.fail("unexpected network call"))
    with pytest.raises(LLMError, match="LLM_API_KEY") as error:
        LLMClient.from_env().complete("prompt", {}, time.monotonic() + 5)
    assert not error.value.retryable


def test_achievement_fields_keep_quotes_and_require_full_dates():
    fragments = [{"text": line, "locator": {"block": str(i + 1)}} for i, line in enumerate(PUBLICATION.splitlines())]

    def reply(data):
        answer = publication_reply(data)
        answer["fields"]["publication_date"]["sources"][0]["quote"] = "2026"
        answer["fields"]["abstract"] = {"value": "Вымышленное поле", "sources": [{"ref": "p1", "quote": "нет в тексте"}]}
        return answer

    parsed = parse_achievement(fragments, "auto", FakeLLM(reply), 5)
    assert parsed["kind"] == "publication"
    assert "event_date" not in parsed["fields"] and "abstract" not in parsed["fields"]
    assert parsed["fields"]["doi"]["value"] == "10.1234/abc.2026.7"
    source = parsed["fields"]["authors"]["sources"][0]
    assert fragments[source["fragment_index"]]["text"][source["start"]:source["end"]] == source["quote"]


def test_author_list_can_use_one_source_with_different_whitespace():
    fragments = [{"text": line, "locator": {"block": str(i + 1)}} for i, line in enumerate(PUBLICATION.splitlines())]

    def reply(data):
        response = publication_reply(data)
        authors = response["fields"]["authors"]
        quote = authors["sources"][0]["quote"]
        authors["value"] = ", ".join(authors["value"])
        authors["source"] = {**authors.pop("sources")[0], "quote": quote.replace(", ", ",\n")}
        return response

    field = parse_achievement(fragments, "auto", FakeLLM(reply), 5)["fields"]["authors"]
    assert field["value"] == ["Иванов И.И.", "Петров П.П."]
    assert field["sources"][0]["quote"] == "Иванов И.И., Петров П.П."


def test_diploma_without_separate_title_uses_sourced_event_as_title():
    fragment = {"text": "Мероприятие: олимпиада по программированию", "locator": {"page": 1}}
    llm = FakeLLM(lambda _: {"documentType": "diploma", "kind": "olympiad", "fields": {
        "event": {"value": "Олимпиада по программированию", "sources": [{"ref": "p1", "quote": fragment["text"]}]},
    }})
    result = parse_achievement([fragment], "diploma", llm, 5)
    assert result["fields"]["title"] == result["fields"]["event"]


def test_competition_numbers_points_and_preserves_or_and_source_clauses():
    text = "2.3. Допускаются бакалавры второго курса или магистранты первого курса."
    source = {"role": "regulations", "documentId": "document", "extractionId": "extraction",
              "sha256": "digest", "fragments": [{"text": text, "locator": {"page": 2}}]}
    cite = {"ref": "p1", "quote": text}
    course = {"attribute": "course", "operator": "eq", "value": 2, "required": True}
    bachelor = {"attribute": "education_level", "operator": "eq", "value": "bachelor", "required": True}
    llm = FakeLLM(lambda _: {"items": [
        {"text": "Бакалавры второго курса или магистранты первого курса.", "sourceNumber": "2.3", "source": cite,
         "condition": {"op": "or", "children": [
             {"op": "and", "children": [course, bachelor]},
             {"op": "and", "children": [{**course, "value": 1}, {**bachelor, "value": "master"}]},
         ]}},
        {"text": "Условие без цитаты", "source": {"ref": "p9", "quote": "отсутствует"}},
        {"text": "Уточнить курс в учебном профиле.", "sourceNumber": "7.4", "source": cite},
    ], "fields": {}, "requiredDocuments": []})
    proposal = prepare_competition([source], llm, 5)
    first, second = proposal["requirementItems"]
    assert [first["number"], second["number"]] == ["1.1", "1.2"]
    assert first["sourceNumber"] == "2.3" and "sourceNumber" not in second
    assert first["source"]["locator"] == {"page": 2}
    group = proposal["requirements"]["children"][0]
    assert group["op"] == "or" and [child["op"] for child in group["children"]] == ["and", "and"]
    assert "criterion_mapping_failed" in {issue["code"] for issue in proposal["issues"]}
    assert set(llm.calls[0]["fragments"][0]) == {"ref", "role", "text"}
