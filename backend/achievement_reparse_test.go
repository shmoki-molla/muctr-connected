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
	if _, err := app.db.Exec(ctx, `UPDATE processing_jobs SET status='queued',finished_at=NULL,attempts=0,last_error=NULL
 WHERE document_id=$1 AND kind='extract_document'`, doc); err != nil {
		t.Fatal(err)
	}
	request(owner, `{"reason":"Повтор"}`, 409)
	if _, err := app.db.Exec(ctx, `UPDATE processing_jobs SET status='failed',finished_at=now(),attempts=max_attempts,last_error='OCR failed'
 WHERE document_id=$1 AND kind='extract_document'`, doc); err != nil {
		t.Fatal(err)
	}
	request(owner, `{"reason":"Повтор извлечения текста"}`, 202)
	var reset bool
	if err := app.db.QueryRow(ctx, `SELECT status='queued' AND attempts=0 AND max_attempts=1 AND last_error IS NULL AND finished_at IS NULL
 FROM processing_jobs WHERE document_id=$1 AND kind='extract_document'`, doc).Scan(&reset); err != nil || !reset {
		t.Fatal("failed text extraction not reset", err)
	}
	fragments := json.RawMessage(`[{"text":"УДК 004.8\nСТРУКТУРНЫЙ РАЗБОР СТАТЕЙ\nИ.И. Иванов\nАннотация: Предложен алгоритм.","locator":{"page":1}}]`)
	if _, err := app.db.Exec(ctx, `INSERT INTO document_extractions(document_id,extractor_version,text_content,fragments) VALUES($1,'document-text-v1:rus+eng','УДК 004.8',$2)`, doc, fragments); err != nil {
		t.Fatal(err)
	}
	if _, err := app.db.Exec(ctx, `UPDATE processing_jobs SET status='succeeded',finished_at=now()
 WHERE document_id=$1 AND kind='extract_document'`, doc); err != nil {
		t.Fatal(err)
	}
	request(owner, `{"reason":"Повтор после обновления"}`, 202)
	request(admin, `{"reason":"Проверка повторной постановки"}`, 202)
	var count int
	var status string
	var maxAttempts int
	if err := app.db.QueryRow(ctx, "SELECT count(*),min(status),max(max_attempts) FROM processing_jobs WHERE document_id=$1 AND kind='extract_achievement' AND payload->>'parser_version'=$2", doc, achievementParserVersion).Scan(&count, &status, &maxAttempts); err != nil || count != 1 || status != "queued" || maxAttempts != 1 {
		t.Fatal("expected one queued parser job with one attempt", err, count, status, maxAttempts)
	}
	if _, err := app.db.Exec(ctx, "UPDATE processing_jobs SET status='failed',finished_at=now(),attempts=3,max_attempts=3 WHERE document_id=$1 AND kind='extract_achievement'", doc); err != nil {
		t.Fatal(err)
	}
	request(owner, `{"reason":"После исправления ошибки"}`, 202)
	if err := app.db.QueryRow(ctx, `SELECT status='queued' AND attempts=0 AND max_attempts=1 AND finished_at IS NULL AND available_at<=now()
 FROM processing_jobs WHERE document_id=$1 AND kind='extract_achievement'`, doc).Scan(&reset); err != nil || !reset {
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
