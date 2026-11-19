package main

import (
	"bytes"
	"context"
	"encoding/json"
	"io"
	"mime/multipart"
	"net/http"
	"net/http/httptest"
	"os"
	"strings"
	"testing"

	"github.com/google/uuid"
	"github.com/minio/minio-go/v7"
)

func TestCompetitionMetadataValidation(t *testing.T) {
	for _, data := range []competitionMetadata{{}, {Title: "  "}, {Title: "bad\x00title"}, {Title: strings.Repeat("a", 256)}, {Title: "Конкурс", Organizer: strings.Repeat("a", 256)}, {Title: "Конкурс", ThematicDescription: strings.Repeat("a", 10001)}} {
		if err := validateCompetitionMetadata(&data); err == nil {
			t.Fatal("invalid metadata accepted")
		}
	}
	data := competitionMetadata{Title: "  Конкурс  ", Organizer: "  Университет  "}
	if err := validateCompetitionMetadata(&data); err != nil || data.Title != "Конкурс" || data.Organizer != "Университет" {
		t.Fatal("metadata normalization failed", err)
	}
}

func testCompetitionAPI(t *testing.T, app *App, student, admin *http.Client) {
	t.Helper()
	ctx := context.Background()
	server := httptest.NewServer(app.routes())
	defer server.Close()
	req := func(client *http.Client, method, path string, body any, want int) []byte {
		t.Helper()
		var reader io.Reader
		if body != nil {
			raw, err := json.Marshal(body)
			if err != nil {
				t.Fatal(err)
			}
			reader = bytes.NewReader(raw)
		}
		r, err := http.NewRequest(method, server.URL+path, reader)
		if err != nil {
			t.Fatal(err)
		}
		r.Header.Set("Content-Type", "application/json")
		r.Header.Set("X-MUCTR-Request", "1")
		res, err := client.Do(r)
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
	type uploaded struct {
		ID         string `json:"id"`
		VersionID  string `json:"versionId"`
		DocumentID string `json:"documentId"`
	}
	upload := func(client *http.Client, path, name string, content []byte, fields map[string]string, want int) uploaded {
		t.Helper()
		var buf bytes.Buffer
		form := multipart.NewWriter(&buf)
		for key, value := range fields {
			if err := form.WriteField(key, value); err != nil {
				t.Fatal(err)
			}
		}
		part, err := form.CreateFormFile("file", name)
		if err != nil {
			t.Fatal(err)
		}
		_, _ = part.Write(content)
		_ = form.Close()
		r, _ := http.NewRequest("POST", server.URL+path, &buf)
		r.Header.Set("Content-Type", form.FormDataContentType())
		r.Header.Set("X-MUCTR-Request", "1")
		res, err := client.Do(r)
		if err != nil {
			t.Fatal(err)
		}
		defer res.Body.Close()
		raw, _ := io.ReadAll(res.Body)
		if res.StatusCode != want {
			t.Fatalf("upload %s expected %d got %d: %s", path, want, res.StatusCode, raw)
		}
		var result uploaded
		if want == 202 {
			if err = json.Unmarshal(raw, &result); err != nil {
				t.Fatal(err)
			}
		}
		return result
	}
	type detail struct {
		ID          string               `json:"id"`
		Version     competitionVersion   `json:"version"`
		LatestID    string               `json:"latestVersionId"`
		PublishedID string               `json:"publishedVersionId"`
		Archived    bool                 `json:"archived"`
		Documents   []competitionFile    `json:"documents"`
		History     []competitionVersion `json:"history"`
		Events      []json.RawMessage    `json:"events"`
	}
	get := func(id, version string) detail {
		t.Helper()
		var d detail
		if err := json.Unmarshal(req(admin, "GET", "/api/competitions/"+id+"?version="+version, nil, 200), &d); err != nil {
			t.Fatal(err)
		}
		return d
	}
	sourcePath := func(id, version, document, suffix string) string {
		return "/api/competitions/" + id + "/documents/" + document + "/" + suffix + "?version=" + version
	}
	pdf := []byte("%PDF-1.4\nFirst competition regulations\n%%EOF")
	req(http.DefaultClient, "GET", "/api/competitions", nil, 401)
	upload(http.DefaultClient, "/api/competitions", "rules.pdf", pdf, nil, 401)
	upload(student, "/api/competitions", "rules.pdf", pdf, nil, 403)
	upload(admin, "/api/competitions", "rules.exe", []byte("MZbad"), nil, 415)
	upload(admin, "/api/competitions", "rules.pdf", []byte("not a pdf"), nil, 415)
	upload(admin, "/api/competitions", "rules.pdf", pdf, map[string]string{"studentId": "forged"}, 400)
	first := upload(admin, "/api/competitions", "rules.pdf", pdf, map[string]string{"title": "Научный конкурс", "organizer": "Университет"}, 202)
	d1 := get(first.ID, "")
	if d1.Version.Status != "draft" || len(d1.Documents) != 1 || d1.Documents[0].Role != "regulations" || len(d1.Documents[0].SHA256) != 64 || d1.Documents[0].Status != "queued" {
		t.Fatal("initial competition was not queued with regulations")
	}
	var hasOwner bool
	var queuedVersion string
	err := app.db.QueryRow(ctx, `SELECT d.student_id IS NOT NULL,j.competition_version_id::text FROM recommendation_documents d JOIN processing_jobs j ON j.document_id=d.id WHERE d.id=$1`, first.DocumentID).Scan(&hasOwner, &queuedVersion)
	if err != nil || hasOwner || queuedVersion != first.VersionID {
		t.Fatal("incorrect competition source/job ownership", err)
	}
	req(student, "GET", "/api/competitions/"+first.ID, nil, 404)
	req(student, "GET", sourcePath(first.ID, first.VersionID, first.DocumentID, "download"), nil, 404)
	req(student, "GET", sourcePath(first.ID, first.VersionID, first.DocumentID, "text"), nil, 404)
	var studentCatalog []json.RawMessage
	if err = json.Unmarshal(req(student, "GET", "/api/competitions", nil, 200), &studentCatalog); err != nil || len(studentCatalog) != 0 {
		t.Fatal("draft competition leaked")
	}
	duplicateFields := map[string]string{"baseVersionId": first.VersionID, "role": "appendix", "reason": "Повтор"}
	upload(admin, "/api/competitions/"+first.ID+"/documents", "duplicate.pdf", pdf, duplicateFields, 409)
	var pending int
	if err = app.db.QueryRow(ctx, "SELECT count(*) FROM recommendation_documents WHERE purpose='competition' AND storage_status='pending'").Scan(&pending); err != nil || pending != 0 {
		t.Fatal("failed append left metadata")
	}
	objects := 0
	for object := range app.storage.ListObjects(ctx, app.bucket, minio.ListObjectsOptions{Prefix: "competition-documents/", Recursive: true}) {
		if object.Err != nil {
			t.Fatal(object.Err)
		}
		objects++
	}
	if objects != 1 {
		t.Fatal("failed append left object")
	}
	appendix := upload(admin, "/api/competitions/"+first.ID+"/documents", "appendix.pdf", []byte("%PDF-1.4\nAppendix\n%%EOF"), duplicateFields, 202)
	if len(get(first.ID, "").Documents) != 2 || len(get(first.ID, first.VersionID).Documents) != 1 {
		t.Fatal("appendix changed old snapshot")
	}
	upload(admin, "/api/competitions/"+first.ID+"/documents", "stale.pdf", []byte("%PDF-1.4\nstale\n%%EOF"), duplicateFields, 409)
	replacement := upload(admin, "/api/competitions/"+first.ID+"/documents", "new-rules.pdf", []byte("%PDF-1.4\nNew regulations\n%%EOF"), map[string]string{"baseVersionId": appendix.VersionID, "role": "regulations", "reason": "Новая редакция положения"}, 202)
	d3 := get(first.ID, "")
	if len(d3.Documents) != 1 || d3.Documents[0].ID != replacement.DocumentID || len(d3.History) != 3 {
		t.Fatal("new regulations retained superseded attachments")
	}
	if !bytes.Equal(req(admin, "GET", sourcePath(first.ID, first.VersionID, first.DocumentID, "download"), nil, 200), pdf) {
		t.Fatal("old original changed")
	}
	req(admin, "GET", sourcePath(first.ID, "", first.DocumentID, "download"), nil, 404)
	_, err = app.db.Exec(ctx, `INSERT INTO document_extractions(document_id,extractor_version,text_content,fragments) VALUES($1,'test-source-v1','Условия нового конкурса','[{"text":"Условия нового конкурса","locator":{"page":1}}]')`, replacement.DocumentID)
	if err != nil {
		t.Fatal(err)
	}
	var text struct {
		Text         string `json:"text"`
		ExtractionID string `json:"extractionId"`
	}
	if err = json.Unmarshal(req(admin, "GET", sourcePath(first.ID, replacement.VersionID, replacement.DocumentID, "text"), nil, 200), &text); err != nil || text.Text != "Условия нового конкурса" || text.ExtractionID == "" {
		t.Fatal("source text/provenance missing", err)
	}
	data := competitionMetadata{Title: "Уточнённое название", Organizer: "Университет", SourceDescription: "Положение", ThematicDescription: "Научная тематика"}
	save := func(base string, ids []string, want int) uploaded {
		t.Helper()
		raw := req(admin, "POST", "/api/competitions/"+first.ID+"/versions", map[string]any{"baseVersionId": base, "reason": "Уточнение карточки", "data": data, "documentIds": ids}, want)
		var v uploaded
		if want == 201 {
			if err = json.Unmarshal(raw, &v); err != nil {
				t.Fatal(err)
			}
		}
		return v
	}
	metadata := save(replacement.VersionID, []string{replacement.DocumentID}, 201)
	save(replacement.VersionID, []string{replacement.DocumentID}, 409)
	if get(first.ID, replacement.VersionID).Version.Data.Title != "Научный конкурс" || get(first.ID, "").Version.Data.Title != data.Title {
		t.Fatal("metadata edits overwrote history")
	}
	other := upload(admin, "/api/competitions", "other.pdf", []byte("%PDF-1.4\nOther contest\n%%EOF"), nil, 202)
	largeMetadata := competitionMetadata{Title: "Другой конкурс", ThematicDescription: strings.Repeat("Т", 10000)}
	req(admin, "POST", "/api/competitions/"+other.ID+"/versions", map[string]any{"baseVersionId": other.VersionID, "reason": "Длинное описание тематики", "data": largeMetadata}, 201)
	save(metadata.VersionID, []string{other.DocumentID}, 400)
	save(metadata.VersionID, []string{}, 400)
	save(metadata.VersionID, []string{replacement.DocumentID, replacement.DocumentID}, 400)
	req(admin, "GET", sourcePath(first.ID, metadata.VersionID, other.DocumentID, "download"), nil, 404)
	req(student, "POST", "/api/competitions/"+first.ID+"/versions", map[string]any{}, 403)
	amendment := upload(admin, "/api/competitions/"+first.ID+"/documents", "amendment.pdf", []byte("%PDF-1.4\nAmended conditions\n%%EOF"), map[string]string{"baseVersionId": metadata.VersionID, "role": "amendment", "reason": "Изменились условия"}, 202)
	selected := save(amendment.VersionID, []string{replacement.DocumentID}, 201)
	if len(get(first.ID, amendment.VersionID).Documents) != 2 || len(get(first.ID, "").Documents) != 1 {
		t.Fatal("file selection changed old snapshot")
	}
	archive := func(base, action string, want int) {
		t.Helper()
		req(admin, "POST", "/api/competitions/"+first.ID+"/actions", map[string]string{"baseVersionId": base, "action": action, "reason": "Проверка архива"}, want)
	}
	archive(amendment.VersionID, "archive", 409)
	archive(selected.VersionID, "archive", 204)
	if !get(first.ID, "").Archived {
		t.Fatal("archive failed")
	}
	save(selected.VersionID, []string{replacement.DocumentID}, 409)
	upload(admin, "/api/competitions/"+first.ID+"/documents", "archived.pdf", []byte("%PDF-1.4\narchived\n%%EOF"), map[string]string{"baseVersionId": selected.VersionID, "role": "appendix", "reason": "Архив"}, 409)
	var adminCatalog []struct {
		ID string `json:"id"`
	}
	if err = json.Unmarshal(req(admin, "GET", "/api/competitions", nil, 200), &adminCatalog); err != nil || len(adminCatalog) != 1 {
		t.Fatal("archive was not filtered")
	}
	if err = json.Unmarshal(req(admin, "GET", "/api/competitions?includeArchived=true", nil, 200), &adminCatalog); err != nil || len(adminCatalog) != 2 {
		t.Fatal("archive filter missing")
	}
	archive(selected.VersionID, "unarchive", 204)
	// A reviewed publication is a database fixture: publishing is intentionally not an API of step 7.
	publishedID := uuid.NewString()
	var adminID string
	if err = app.db.QueryRow(ctx, "SELECT created_by::text FROM competitions WHERE id=$1", first.ID).Scan(&adminID); err != nil {
		t.Fatal(err)
	}
	_, err = app.db.Exec(ctx, `INSERT INTO competition_versions(id,competition_id,version,title,created_by,deadline_at,evaluation_date,requirements,unresolved_conditions,change_reason)
 VALUES($1,$2,7,'Опубликованный конкурс',$3,now()+interval '30 days',CURRENT_DATE,'{"op":"and","children":[{"attribute":"course","operator":">=","value":1}]}','[]','Publication fixture')`, publishedID, first.ID, adminID)
	if err != nil {
		t.Fatal(err)
	}
	if _, err = app.db.Exec(ctx, "INSERT INTO competition_documents(competition_version_id,document_id,role) VALUES($1,$2,'regulations')", publishedID, replacement.DocumentID); err != nil {
		t.Fatal(err)
	}
	if _, err = app.db.Exec(ctx, "UPDATE competition_versions SET status='needs_review' WHERE id=$1", publishedID); err != nil {
		t.Fatal(err)
	}
	if _, err = app.db.Exec(ctx, "UPDATE competition_versions SET status='published',reviewed_by=$2,reviewed_at=now() WHERE id=$1", publishedID, adminID); err != nil {
		t.Fatal(err)
	}
	if _, err = app.db.Exec(ctx, "UPDATE competitions SET published_version_id=$2 WHERE id=$1", first.ID, publishedID); err != nil {
		t.Fatal(err)
	}
	var public detail
	if err = json.Unmarshal(req(student, "GET", "/api/competitions/"+first.ID, nil, 200), &public); err != nil || public.Version.ID != publishedID || len(public.History) != 1 || len(public.Events) != 0 {
		t.Fatal("public visibility or draft history leaked", err)
	}
	req(student, "GET", sourcePath(first.ID, publishedID, replacement.DocumentID, "download"), nil, 200)
	req(student, "GET", sourcePath(first.ID, publishedID, replacement.DocumentID, "text"), nil, 200)
	req(student, "GET", "/api/competitions/"+first.ID+"?version="+first.VersionID, nil, 404)
	unpublished := save(publishedID, []string{replacement.DocumentID}, 201)
	req(student, "GET", "/api/competitions/"+first.ID+"?version="+unpublished.VersionID, nil, 404)
	if err = json.Unmarshal(req(student, "GET", "/api/competitions/"+first.ID, nil, 200), &public); err != nil || public.Version.ID != publishedID || public.LatestID != publishedID {
		t.Fatal("draft replaced active publication")
	}
	for _, check := range []struct {
		query string
		args  []any
	}{{"UPDATE competition_versions SET title='changed' WHERE id=$1", []any{first.VersionID}}, {"DELETE FROM competition_documents WHERE competition_version_id=$1", []any{first.VersionID}}, {"UPDATE competitions SET published_version_id=$2 WHERE id=$1", []any{first.ID, unpublished.VersionID}}, {"UPDATE competitions SET published_version_id=$2 WHERE id=$1", []any{other.ID, publishedID}}} {
		if _, err = app.db.Exec(ctx, check.query, check.args...); !constraintError(err, "23514") {
			t.Fatalf("competition history/publication guard failed: %v", err)
		}
	}
	archive(unpublished.VersionID, "archive", 204)
	req(student, "GET", "/api/competitions/"+first.ID, nil, 404)
	req(student, "GET", sourcePath(first.ID, publishedID, replacement.DocumentID, "text"), nil, 404)
	archive(unpublished.VersionID, "unarchive", 204)
	raw := req(admin, "GET", "/api/competitions/"+first.ID, nil, 200)
	migration, err := os.ReadFile("../database/09-competition-documents.sql")
	if err != nil {
		t.Fatal(err)
	}
	if _, err = app.db.Exec(ctx, string(migration)); err != nil {
		t.Fatal(err)
	}
	if !bytes.Equal(raw, req(admin, "GET", "/api/competitions/"+first.ID, nil, 200)) {
		t.Fatal("repeat competition migration changed data")
	}
	// Delete hides published and draft revisions, preserves audit, and is idempotent.
	deletePath := "/api/competitions/" + first.ID
	deleteBody := map[string]string{"baseVersionId": get(first.ID, "").LatestID, "reason": "Удаление тестового конкурса"}
	req(student, "DELETE", deletePath, deleteBody, 403)
	req(admin, "DELETE", deletePath, map[string]string{"baseVersionId": publishedID, "reason": ""}, 400)
	req(admin, "DELETE", deletePath, map[string]string{"baseVersionId": uuid.NewString(), "reason": "Устаревшая редакция"}, 409)
	req(admin, "DELETE", deletePath, deleteBody, 204)
	req(admin, "DELETE", deletePath, deleteBody, 204)
	req(admin, "GET", deletePath, nil, 404)
	req(student, "GET", deletePath, nil, 404)
	req(admin, "GET", sourcePath(first.ID, publishedID, replacement.DocumentID, "download"), nil, 404)
	if bytes.Contains(req(admin, "GET", "/api/competitions?includeArchived=true", nil, 200), []byte(first.ID)) {
		t.Fatal("deleted competition remains visible")
	}
	var preserved int
	if err = app.db.QueryRow(ctx, "SELECT count(*) FROM competition_versions WHERE competition_id=$1", first.ID).Scan(&preserved); err != nil || preserved < 7 {
		t.Fatal("competition history destroyed", err)
	}
	if _, err = app.db.Exec(ctx, "DELETE FROM competition_deletions WHERE competition_id=$1", first.ID); err == nil {
		t.Fatal("deletion audit mutable")
	}

}
