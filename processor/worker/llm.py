"""Client for an OpenAI-compatible text provider. Provider errors can contain private text."""

import http.client
import json
import os
import time
import urllib.error
import urllib.parse
import urllib.request

MAX_RESPONSE_BYTES = 1 << 20


class LLMError(RuntimeError):
    def __init__(self, message, *, retryable=True):
        super().__init__(message)
        self.retryable = retryable


class NoRedirect(urllib.request.HTTPRedirectHandler):
    def redirect_request(self, req, fp, code, msg, headers, newurl):
        # A redirect must never forward the credential or document to another endpoint.
        return None


def bounded_reads(read, deadline):
    received = 0
    while True:
        if time.monotonic() >= deadline:
            raise TimeoutError
        chunk = read(MAX_RESPONSE_BYTES + 1 - received)
        if not chunk:
            return
        received += len(chunk)
        if received > MAX_RESPONSE_BYTES:
            raise LLMError("Ответ API провайдера LLM превысил допустимый размер.", retryable=False)
        yield chunk


def stream_choice(response, deadline):
    event, fragments = [], []
    finish = None
    refusal = False
    for line in bounded_reads(response.readline, deadline):
        line = line.rstrip(b"\r\n")
        if line.startswith(b"data:"):
            event.append(line[5:].removeprefix(b" "))
        if line or not event:
            continue
        data = b"\n".join(event)
        event.clear()
        if data == b"[DONE]":
            break
        envelope = json.loads(data)
        if envelope.get("error"):
            raise LLMError("Провайдер LLM прервал поток ответа.")
        choices = envelope.get("choices")
        if not choices:
            continue
        choice = choices[0]
        delta = choice.get("delta") or {}
        if delta.get("content") is not None:
            fragments.append(delta["content"])
        refusal = refusal or bool(delta.get("refusal"))
        finish = choice.get("finish_reason")
        if finish is not None:
            break
    else:
        raise LLMError("Провайдер LLM вернул незавершённый поток ответа.")
    return {"message": {"content": "".join(fragments), "refusal": refusal}, "finish_reason": finish}


def parse_model_object(content):
    content = content.strip()
    if content.startswith("<think>"):
        _, end, content = content.partition("</think>")
        if not end:
            raise ValueError("Unterminated thinking tag")
        content = content.strip()
    try:
        result = json.loads(content)
    except json.JSONDecodeError:
        # Accept a single complete JSON object wrapped in a fence or prose.
        start, end = content.find("{"), content.rfind("}")
        if start < 0 or end < start:
            raise
        result = json.loads(content[start:end + 1])
    if not isinstance(result, dict):
        raise ValueError("Expected a JSON object")
    return result


class LLMClient:
    def __init__(self, base_url, model, key, *, stream=False):
        self.base_url = base_url.strip().rstrip("/")
        self.model = model.strip()
        self.key = key.strip()
        self.stream = stream
        self.opener = urllib.request.build_opener(NoRedirect())

    @classmethod
    def from_env(cls):
        return cls(os.getenv("LLM_BASE_URL", ""), os.getenv("LLM_MODEL", ""), os.getenv("LLM_API_KEY", ""),
                   stream=os.getenv("LLM_STREAM", "false").strip().lower() in ("1", "true"))

    def complete(self, prompt, data, deadline):
        if not (self.base_url and self.model and self.key):
            raise LLMError("Настройте LLM_BASE_URL, LLM_MODEL и LLM_API_KEY в .env.", retryable=False)
        try:
            url = urllib.parse.urlsplit(self.base_url)
            valid = url.scheme in ("https", "http") and url.hostname and not (
                url.username is not None or url.password is not None or url.query or url.fragment
            )
            _ = url.port
        except ValueError:
            valid = False
        if not valid or not self.key.isascii() or not self.key.isprintable() or any(char.isspace() for char in self.key):
            raise LLMError("Проверьте адрес и ключ API провайдера LLM.", retryable=False)

        payload = {
            "model": self.model,
            "stream": self.stream,
            "messages": [
                {"role": "system", "content": prompt},
                {"role": "user", "content": json.dumps(data, ensure_ascii=False)},
            ],
        }
        endpoint = self.base_url
        if not url.path.endswith("/chat/completions"):
            endpoint += "/chat/completions"
        request = urllib.request.Request(
            endpoint, json.dumps(payload, ensure_ascii=False).encode("utf-8"),
            headers={"Authorization": f"Bearer {self.key}", "Content-Type": "application/json"},
            method="POST",
        )
        remaining = deadline - time.monotonic()
        if remaining <= 0:
            raise LLMError("Истекло время, отведённое на разбор документа.")
        try:
            with self.opener.open(request, timeout=remaining) as response:
                if response.headers.get_content_type() == "text/event-stream":
                    choice = stream_choice(response, deadline)
                else:
                    body = b"".join(bounded_reads(response.read1, deadline))
                    choice = json.loads(body)["choices"][0]
            message = choice["message"]
            if choice.get("finish_reason") == "content_filter" or message.get("refusal"):
                raise LLMError("Провайдер LLM отклонил обработку этого документа.", retryable=False)
            if choice.get("finish_reason") not in (None, "stop"):
                raise LLMError("Провайдер LLM вернул незавершённый ответ.")
            return parse_model_object(message["content"])
        except urllib.error.HTTPError as error:
            error.close()
            status = error.code
            retryable = status in (408, 429) or 500 <= status < 600
            message = f"API провайдера LLM ответил HTTP {status}."
            if status in (400, 401, 403, 404, 422):
                message += " Проверьте адрес, ключ, имя модели и ограничения провайдера."
            raise LLMError(message, retryable=retryable) from None
        except (OSError, http.client.HTTPException) as error:
            if isinstance(error, TimeoutError) or isinstance(getattr(error, "reason", None), TimeoutError):
                raise LLMError("API провайдера LLM не ответил за отведённое время.") from None
            raise LLMError("Не удалось получить ответ от API провайдера LLM.") from None
        except (KeyError, IndexError, TypeError, AttributeError, ValueError, RecursionError):
            pass
        raise LLMError("API провайдера LLM вернул некорректный JSON.")
