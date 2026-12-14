class FakeLLM:
    model = "test-provider/model"

    def __init__(self, respond):
        self.respond = respond
        self.calls = []

    def complete(self, prompt, data, deadline):
        self.calls.append(data)
        return self.respond(data)


PUBLICATION = """Объяснимый подбор научных конкурсов
Иванов И.И., Петров П.П.
Опубликовано 15 апреля 2026 года
Университетская наука
https://doi.org/10.1234/ABC.2026.7
Предложена система подбора конкурсов."""


def publication_reply(data):
    fragments = data["fragments"]
    title = "Объяснимый подбор научных конкурсов"
    if not any(title in fragment["text"] for fragment in fragments):
        return {"documentType": "unknown", "kind": "other", "fields": {}}
    pairs = {
        "title": (title, title),
        "authors": (["Иванов И.И.", "Петров П.П."], "Иванов И.И., Петров П.П."),
        "publication_date": ("2026-04-15", "15 апреля 2026 года"),
        "venue": ("Университетская наука", "Университетская наука"),
        "doi": ("https://doi.org/10.1234/ABC.2026.7", "https://doi.org/10.1234/ABC.2026.7"),
    }
    return {
        "documentType": "publication", "kind": "publication",
        "fields": {name: {"value": value, "sources": [
            {"ref": next(f["ref"] for f in fragments if quote in f["text"]), "quote": quote}
        ]} for name, (value, quote) in pairs.items()},
    }


def competition_reply(data):
    part = data["fragments"][0]
    return {
        "fields": {}, "requiredDocuments": [],
        "items": [{
            "text": "Подтвердить не менее двух публикаций за последние два года.",
            "source": {"ref": part["ref"], "quote": "Не менее двух публикаций за последние два года."},
            "condition": {"attribute": "achievement_count", "operator": "gte", "value": 2, "required": True,
                          "selector": {"kind": "publication"}, "period": {"lastYears": 2}},
        }],
    }
