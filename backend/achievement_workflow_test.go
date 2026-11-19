package main

import (
	"bytes"
	"context"
	"encoding/json"
	"io"
	"net/http"
	"os"
	"testing"
)

func TestAchievementValidation(t *testing.T) {
	base := achievementData{Title: "Статья", Kind: "publication", DocumentType: "publication", Authors: []string{"Автор"}, Venue: "Журнал", EventDate: "2026-04-15"}
	tests := []struct {
		name   string
		change func(*achievementData)
	}{
		{"unknown kind", func(d *achievementData) { d.Kind = "publication|academic" }},
		{"invalid calendar date", func(d *achievementData) { d.EventDate = "2026-02-31" }},
		{"incomplete date", func(d *achievementData) { d.EventDate = "2026" }},
		{"invalid DOI", func(d *achievementData) { d.DOI = "not-a-doi" }},
		{"quartile lacks source", func(d *achievementData) { q := 1; d.Quartile = &q }},
		{"type mismatch", func(d *achievementData) { d.DocumentType = "certificate" }},
		{"empty authors", func(d *achievementData) { d.Authors = nil }},
		{"NUL title", func(d *achievementData) { d.Title = "bad\x00title" }},
	}
	for _, test := range tests {
		t.Run(test.name, func(t *testing.T) {
			d := base
			test.change(&d)
			if err := validateAchievement(&d, true); err == nil {
				t.Fatal("invalid achievement accepted")
			}
		})
	}
	d := base
	d.DOI = "doi: 10.1234/ABC"
	if err := validateAchievement(&d, true); err != nil || d.DOI != "10.1234/abc" {
		t.Fatalf("DOI normalization failed: %s %v", d.DOI, err)
	}
}

func testAchievementWorkflowAPI(t *testing.T, app *App, owner, other, admin *http.Client, base, firstDoc, secondDoc string) {
	t.Helper()
	ctx := context.Background()
	if _, err := app.db.Exec(ctx, "UPDATE processing_jobs SET status='failed',finished_at=now(),locked_at=NULL,locked_by=NULL WHERE document_id IN ($1,$2)", firstDoc, secondDoc); err != nil {
		t.Fatal(err)
	}
	request := func(client *http.Client, method, path string, body any, want int) []byte {
		t.Helper()
		var reader io.Reader
		if body != nil {
			raw, err := json.Marshal(body)
			if err != nil {
				t.Fatal(err)
			}
			reader = bytes.NewReader(raw)
		}
		req, err := http.NewRequest(method, base+path, reader)
		if err != nil {
			t.Fatal(err)
		}
		req.Header.Set("Content-Type", "application/json")
		req.Header.Set("X-MUCTR-Request", "1")
		res, err := client.Do(req)
		if err != nil {
			t.Fatal(err)
		}
		defer res.Body.Close()
		raw, _ := io.ReadAll(res.Body)
		if res.StatusCode != want {
			t.Fatalf("%s %s expected %d got %d: %s", method, path, want, res.StatusCode, raw)
		}
		return raw
	}
	type response struct {
		Card       *achievementVersion  `json:"card"`
		History    []achievementVersion `json:"history"`
		Duplicates []duplicateCandidate `json:"duplicates"`
		Evidence   []json.RawMessage    `json:"evidence"`
		Events     []json.RawMessage    `json:"events"`
	}
	get := func(doc string) response {
		t.Helper()
		var out response
		if err := json.Unmarshal(request(owner, "GET", "/api/achievement-documents/"+doc+"/card", nil, 200), &out); err != nil {
			t.Fatal(err)
		}
		return out
	}
	data := achievementData{Title: "Научная публикация", Kind: "publication", DocumentType: "publication", Authors: []string{"Студент Тест"}, Venue: "Тестовый журнал", DOI: "10.1234/workflow", Keywords: []string{}}
	save := func(doc, baseVersion string, d achievementData, want int) {
		t.Helper()
		request(owner, "POST", "/api/achievement-documents/"+doc+"/card", map[string]any{"baseVersionId": baseVersion, "reason": "Уточнение сведений", "data": d}, want)
	}
	act := func(client *http.Client, doc, version, action, comment, target string, ack bool, want int) {
		t.Helper()
		request(client, "POST", "/api/achievement-documents/"+doc+"/actions", map[string]any{"versionId": version, "action": action, "comment": comment, "targetVersionId": target, "acknowledged": ack}, want)
	}
	request(other, "GET", "/api/achievement-documents/"+firstDoc+"/card", nil, 404)
	request(other, "POST", "/api/achievement-documents/"+firstDoc+"/card", map[string]any{"reason": "Попытка", "data": data}, 404)
	save(firstDoc, "", data, 201)
	v1 := get(firstDoc).Card
	if v1 == nil || v1.Status != "draft" {
		t.Fatal("manual card missing")
	}
	act(owner, firstDoc, v1.ID, "submit", "", "", false, 400) // Incomplete date.
	data.EventDate = "2026-04-15"
	save(firstDoc, v1.ID, data, 201)
	v2 := get(firstDoc).Card
	save(firstDoc, v1.ID, data, 409)
	act(owner, firstDoc, v2.ID, "submit", "", "", false, 204)
	save(firstDoc, v2.ID, data, 409)
	act(owner, firstDoc, v2.ID, "confirm", "Проверено", "", true, 403)
	act(admin, firstDoc, v2.ID, "confirm", "Проверено", "", false, 400)
	act(admin, firstDoc, v2.ID, "return", "", "", false, 400)
	act(admin, firstDoc, v2.ID, "return", "Исправить сведения", "", false, 204)
	if get(firstDoc).Card.Status != "needs_changes" {
		t.Fatal("return failed")
	}
	save(firstDoc, v2.ID, data, 201)
	v3 := get(firstDoc).Card
	act(owner, firstDoc, v3.ID, "submit", "", "", false, 204)
	act(admin, firstDoc, v3.ID, "confirm", "Документ и авторство проверены", "", true, 204)
	for _, q := range []string{"UPDATE achievement_versions SET title='changed' WHERE id=$1", "UPDATE publication_details SET doi='10.9999/changed' WHERE achievement_version_id=$1", "DELETE FROM recommendation_audit_events WHERE achievement_version_id=$1"} {
		if _, err := app.db.Exec(ctx, q, v3.ID); !constraintError(err, "23514") {
			t.Fatalf("history mutation allowed: %v", err)
		}
	}
	save(firstDoc, v3.ID, data, 201)
	v4 := get(firstDoc).Card
	if v4.Status != "draft" || len(get(firstDoc).History) != 4 {
		t.Fatal("new version not preserved")
	}
	act(admin, firstDoc, v3.ID, "revoke", "Старая версия", "", false, 409)
	act(owner, firstDoc, v4.ID, "submit", "", "", false, 204)
	act(admin, firstDoc, v4.ID, "reject", "Основание отклонения", "", false, 204)
	save(firstDoc, v4.ID, data, 201)
	v5 := get(firstDoc).Card
	act(owner, firstDoc, v5.ID, "submit", "", "", false, 204)
	act(admin, firstDoc, v5.ID, "confirm", "Проверено", "", true, 204)
	act(admin, firstDoc, v5.ID, "revoke", "Источник отозван", "", false, 204)
	if get(firstDoc).Card.Status != "revoked" {
		t.Fatal("revocation failed")
	}
	save(firstDoc, v5.ID, data, 201)
	v6 := get(firstDoc).Card
	act(owner, firstDoc, v6.ID, "submit", "", "", false, 204)
	act(admin, firstDoc, v6.ID, "confirm", "Проверено повторно", "", true, 204)
	data.DOI = "10.5555/different"
	data.Title = "Другое заявленное название"
	save(secondDoc, "", data, 201)
	duplicate := get(secondDoc).Card
	if len(get(secondDoc).Duplicates) != 1 {
		t.Fatal("DOI duplicate not detected")
	}
	if get(secondDoc).Duplicates[0].Reason != "file" {
		t.Fatal("identical upload was not detected by SHA-256")
	}
	act(owner, secondDoc, duplicate.ID, "submit", "", "", false, 204)
	act(admin, secondDoc, duplicate.ID, "confirm", "Проверено", "", true, 409)
	act(owner, secondDoc, duplicate.ID, "distinct", "Разные", "", false, 403)
	act(admin, secondDoc, duplicate.ID, "distinct", "Проверены как разные результаты", v6.ID, false, 204)
	act(admin, secondDoc, duplicate.ID, "confirm", "Проверено", "", true, 204)
	if _, err := app.db.Exec(ctx, "UPDATE achievement_duplicate_decisions SET reason='changed'"); !constraintError(err, "23514") {
		t.Fatal("duplicate decision history mutable")
	}
	// A changed version requires a new duplicate decision.
	data.DOI = "10.1234/workflow"
	data.Title = "Научная публикация"
	save(secondDoc, duplicate.ID, data, 201)
	newDuplicate := get(secondDoc).Card
	if get(secondDoc).Duplicates[0].Reason != "doi" {
		t.Fatal("DOI duplicate not detected")
	}
	act(owner, secondDoc, newDuplicate.ID, "submit", "", "", false, 204)
	act(admin, secondDoc, newDuplicate.ID, "confirm", "Проверено", "", true, 409)
	act(admin, secondDoc, newDuplicate.ID, "merge", "Один результат подтверждён двумя файлами", v6.ID, false, 204)
	merged := get(firstDoc)
	viaAlias := get(secondDoc)
	if merged.Card.Status != "draft" || merged.Card.AchievementID != viaAlias.Card.AchievementID || len(merged.Evidence) != 2 || len(merged.History) != 9 {
		t.Fatalf("merge lost history/evidence: %+v history=%d evidence=%d", merged.Card, len(merged.History), len(merged.Evidence))
	}
	if len(merged.Events) < 10 {
		t.Fatal("review event history missing")
	}
	act(owner, firstDoc, merged.Card.ID, "submit", "", "", false, 204)
	act(admin, firstDoc, merged.Card.ID, "confirm", "Объединённые подтверждения проверены", "", true, 204)
	migration, err := os.ReadFile("../database/07-achievement-workflow.sql")
	if err != nil {
		t.Fatal(err)
	}
	if _, err = app.db.Exec(ctx, string(migration)); err != nil {
		t.Fatal(err)
	}
	if get(firstDoc).Card.ID != merged.Card.ID {
		t.Fatal("repeat migration changed card")
	}
}
