import json
import os
import urllib.request
import urllib.error

from .competition_manual import prepare_competition as prepare_manual


class CompetitionModelUnavailable(RuntimeError):
    pass


def prepare_competition(sources):
    url = os.getenv("COMPETITION_MODEL_URL", "").rstrip("/")
    if not url:
        return prepare_manual(sources)
    token = os.getenv("COMPETITION_MODEL_TOKEN", "")
    if len(token) < 32:
        raise CompetitionModelUnavailable("Сервис моделей не настроен. Запустите Start-CompetitionModel.ps1 -Background и обновите Docker Compose.")
    request = urllib.request.Request(url + "/extract", data=json.dumps({"sources": sources}, ensure_ascii=False).encode("utf-8"),
        headers={"Authorization": "Bearer " + token, "Content-Type": "application/json"})
    try:
        with urllib.request.build_opener(urllib.request.ProxyHandler({})).open(request, timeout=510) as response:
            body = response.read(8_000_001)
    except urllib.error.HTTPError as exc:
        message = "Сервис моделей занят; повторите обработку позже." if exc.code == 503 else "Сервис моделей вернул ошибку. Проверьте журнал competition-service и повторите обработку."
        raise CompetitionModelUnavailable(message) from exc
    except (urllib.error.URLError, TimeoutError, OSError) as exc:
        raise CompetitionModelUnavailable("Нет соединения с локальным сервисом моделей. Запустите Start-CompetitionModel.ps1 -Background и повторите обработку.") from exc
    if len(body) > 8_000_000:
        raise RuntimeError("Competition response exceeds size limit")
    result = json.loads(body)
    if not isinstance(result, dict) or not all(k in result for k in ("fields", "requirements", "requiredDocuments", "issues", "sources")):
        raise RuntimeError("Invalid competition model response")
    return result
