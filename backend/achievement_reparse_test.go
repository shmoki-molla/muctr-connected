package main

import (
	"bytes"
	"context"
	"encoding/json"
	"io"
	"net/http"
	"testing"
)

func testAchievementReparseAPI(t *testing.T, app *App, owner, other, admin *http.Client, base, doc string) {
	t.Helper()
	ctx := context.Background()
	path := base + "/api/achievement-documents/" + doc + "/reparse"
	request := func(client *http.Client, body string, want int) {
		t.Helper()
		r, _ := http.NewRequest("POST", path, bytes.NewBufferString(body))
		r.Header.Set("X-MUCTR-Request", "1")
		r.Header.Set("Content-Type", "application/json")
		res, err := client.Do(r)
		if err != nil {
			t.Fatal(err)
		}
		defer res.Body.Close()
		raw, _ := io.ReadAll(res.Body)
		if res.StatusCode != want {
			t.Fatalf("reparse wanted %d got %d: %s", want, res.StatusCode, raw)
		}
	}
	request(http.DefaultClient, `{"reason":"Повтор"}`, 401)
	request(other, `{"reason":"Повтор"}`, 404)
	request(owner, `{"reason":""}`, 400)
	request(owner, `{"reason":"Повтор"}`, 409)
	fragments := json.RawMessage(`[{"text":"УДК 004.8\nСТРУКТУРНЫЙ РАЗБОР СТАТЕЙ\nИ.И. Иванов\nАннотация: Предложен алгоритм.","locator":{"page":1}}]`)
	if _, err := app.db.Exec(ctx, `INSERT INTO document_extractions(document_id,extractor_version,text_content,fragments) VALUES($1,'document-text-v1:rus+eng','УДК 004.8',$2)`, doc, fragments); err != nil {
		t.Fatal(err)
	}
	request(owner, `{"reason":"Повтор после обновления"}`, 202)
	request(admin, `{"reason":"Проверка повторной постановки"}`, 202)
	var count int
	var status string
	if err := app.db.QueryRow(ctx, "SELECT count(*),min(status) FROM processing_jobs WHERE document_id=$1 AND kind='extract_achievement' AND payload->>'parser_version'=$2", doc, achievementParserVersion).Scan(&count, &status); err != nil || count != 1 || status != "queued" {
		t.Fatal("duplicate or absent parser job", err, count, status)
	}
	if _, err := app.db.Exec(ctx, "UPDATE processing_jobs SET status='failed',finished_at=now(),attempts=max_attempts WHERE document_id=$1 AND kind='extract_achievement'", doc); err != nil {
		t.Fatal(err)
	}
	request(owner, `{"reason":"После исправления ошибки"}`, 202)
	if err := app.db.QueryRow(ctx, "SELECT attempts,status FROM processing_jobs WHERE document_id=$1 AND kind='extract_achievement'", doc).Scan(&count, &status); err != nil || count != 0 || status != "queued" {
		t.Fatal("failed parser not reset", err)
	}
	if _, err := app.db.Exec(ctx, "UPDATE processing_jobs SET status='succeeded',finished_at=now() WHERE document_id=$1 AND kind='extract_achievement'", doc); err != nil {
		t.Fatal(err)
	}
	request(owner, `{"reason":"Успешное извлечение сохраняется"}`, 202)
	if err := app.db.QueryRow(ctx, "SELECT status FROM processing_jobs WHERE document_id=$1 AND kind='extract_achievement'", doc).Scan(&status); err != nil || status != "succeeded" {
		t.Fatal("successful result overwritten", err)
	}
}
