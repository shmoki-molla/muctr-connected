package main

import (
	"bytes"
	"context"
	"encoding/json"
	"io"
	"net/http"
	"net/http/cookiejar"
	"net/http/httptest"
	"net/url"
	"strings"
	"testing"

	"github.com/minio/minio-go/v7"
)

func testAchievementDeletionAPI(t *testing.T, app *App, owner, other, admin *http.Client, base string, upload func(*http.Client, string, []byte, map[string]string, int) []byte) {
	t.Helper()
	ctx := context.Background()
	request := func(client *http.Client, method, path string, body any, want int) []byte {
		t.Helper()
		var reader io.Reader
		if body != nil {
			data, _ := json.Marshal(body)
			reader = bytes.NewReader(data)
		}
		r, _ := http.NewRequest(method, base+path, reader)
		r.Header.Set("X-MUCTR-Request", "1")
		r.Header.Set("Content-Type", "application/json")
		res, err := client.Do(r)
		if err != nil {
			t.Fatal(err)
		}
		defer res.Body.Close()
		raw, _ := io.ReadAll(res.Body)
		if res.StatusCode != want {
			t.Fatalf("%s %s wanted %d got %d: %s", method, path, want, res.StatusCode, raw)
		}
		return raw
	}
	// Keep these drafts and review cases out of the academic-profile fixtures.
	jar, _ := cookiejar.New(nil)
	owner = &http.Client{Jar: jar}
	var user User
	if err := json.Unmarshal(request(owner, "POST", "/api/auth/register", map[string]any{"email": "delete.student@example.test", "password": "Password123!dev", "firstName": "Удаление", "lastName": "Тест", "enrollmentYear": 2024}, 201), &user); err != nil {
		t.Fatal(err)
	}
	var emptyFingerprint string
	if err := app.db.QueryRow(ctx, "SELECT student_achievement_fingerprint($1)", user.StudentID).Scan(&emptyFingerprint); err != nil {
		t.Fatal(err)
	}
	exec := func(query string, args ...any) {
		t.Helper()
		if _, err := app.db.Exec(ctx, query, args...); err != nil {
			t.Fatal(err)
		}
	}
	create := func(name string) string {
		t.Helper()
		var out struct{ ID string }
		if err := json.Unmarshal(upload(owner, name, []byte("%PDF-1.4\n1 0 obj<</Type /Catalog>>endobj\n%%EOF"), nil, 202), &out); err != nil {
			t.Fatal(err)
		}
		return out.ID
	}
	path := func(id string) string { return "/api/achievement-documents/" + id }
	reason := map[string]string{"reason": "Неудачная или лишняя загрузка"}
	stored := func(id string) (string, string) {
		t.Helper()
		var bucket, key string
		if err := app.db.QueryRow(ctx, "SELECT s3_bucket_name,s3_object_key FROM recommendation_documents WHERE id=$1", id).Scan(&bucket, &key); err != nil {
			t.Fatal(err)
		}
		return bucket, key
	}
	allowed := func(id string) bool {
		t.Helper()
		var list []struct {
			ID        string
			CanDelete bool
		}
		if err := json.Unmarshal(request(owner, "GET", "/api/achievement-documents", nil, 200), &list); err != nil {
			t.Fatal(err)
		}
		for _, item := range list {
			if item.ID == id {
				return item.CanDelete
			}
		}
		t.Fatalf("document %s missing", id)
		return false
	}
	id := create("failed-upload.pdf")
	bucket, key := stored(id)
	exec("UPDATE processing_jobs SET status='failed',finished_at=now(),last_error='Invalid PDF' WHERE document_id=$1", id)
	if !allowed(id) {
		t.Fatal("failed upload cannot be deleted")
	}
	request(http.DefaultClient, "DELETE", path(id), reason, 401)
	request(other, "DELETE", path(id), reason, 404)
	request(owner, "DELETE", path(id), map[string]string{"reason": ""}, 400)
	request(owner, "DELETE", path(id), reason, 204)
	if _, err := app.storage.StatObject(ctx, bucket, key, minio.StatObjectOptions{}); minio.ToErrorResponse(err).Code != "NoSuchKey" {
		t.Fatal("file remains in storage", err)
	}
	if bytes.Contains(request(owner, "GET", "/api/achievement-documents", nil, 200), []byte(id)) {
		t.Fatal("deleted upload remains visible")
	}
	request(owner, "GET", path(id)+"/download", nil, 404)
	request(owner, "GET", path(id)+"/card", nil, 404)
	request(owner, "POST", path(id)+"/reparse", reason, 409)
	request(owner, "DELETE", path(id), reason, 204)
	request(other, "DELETE", path(id), reason, 404)
	if _, err := app.db.Exec(ctx, "DELETE FROM achievement_document_deletions WHERE document_id=$1", id); err == nil {
		t.Fatal("deletion audit was mutable")
	}
	// Cancellation also works while a worker holds a lease.
	running := create("running-upload.pdf")
	exec("UPDATE processing_jobs SET status='running',attempts=1,locked_at=now(),locked_by='test-worker' WHERE document_id=$1", running)
	request(admin, "DELETE", path(running), reason, 204)
	var n int
	if err := app.db.QueryRow(ctx, "SELECT count(*) FROM processing_jobs WHERE document_id=$1 AND status='failed' AND locked_by IS NULL AND locked_at IS NULL", running).Scan(&n); err != nil || n != 1 {
		t.Fatal("worker not cancelled", err)
	}
	// An unsubmitted draft can be removed, while its immutable history is retained.
	draft := create("draft-upload.pdf")
	exec("UPDATE processing_jobs SET status='failed',finished_at=now() WHERE document_id=$1", draft)
	data := achievementData{Title: "Черновик для удаления", Kind: "publication", DocumentType: "publication", EventDate: "2026-04-15", Authors: []string{"Студент Тест"}, Venue: "Тестовый журнал"}
	request(owner, "POST", path(draft)+"/card", map[string]any{"reason": "Ручной черновик", "data": data}, 201)
	if !allowed(draft) {
		t.Fatal("unsubmitted draft cannot be deleted")
	}
	request(owner, "DELETE", path(draft), reason, 204)
	var afterDeletion string
	if err := app.db.QueryRow(ctx, "SELECT student_achievement_fingerprint($1)", user.StudentID).Scan(&afterDeletion); err != nil || afterDeletion != emptyFingerprint {
		t.Fatal("deleted drafts still affect portfolio completeness", err)
	}
	if err := app.db.QueryRow(ctx, "SELECT count(*) FROM achievement_versions v JOIN achievement_document_links l ON l.achievement_id=v.achievement_id WHERE l.document_id=$1", draft).Scan(&n); err != nil || n != 1 {
		t.Fatal("draft history was destroyed", err)
	}
	// No deleted draft should block a new upload as a duplicate.
	pending := create("pending-upload.pdf")
	exec("UPDATE processing_jobs SET status='failed',finished_at=now() WHERE document_id=$1", pending)
	request(owner, "POST", path(pending)+"/card", map[string]any{"reason": "Ручной черновик", "data": data}, 201)
	var card struct {
		Card       *achievementVersion
		Duplicates []duplicateCandidate
	}
	if err := json.Unmarshal(request(owner, "GET", path(pending)+"/card", nil, 200), &card); err != nil || card.Card == nil {
		t.Fatal(err)
	}
	for _, candidate := range card.Duplicates {
		if candidate.Title == data.Title {
			t.Fatal("deleted draft remained a duplicate")
		}
	}
	request(owner, "POST", path(pending)+"/actions", map[string]any{"versionId": card.Card.ID, "action": "submit"}, 204)
	if allowed(pending) {
		t.Fatal("review document exposed deletion button")
	}
	request(owner, "DELETE", path(pending), reason, 409)
	request(admin, "DELETE", path(pending), reason, 409)
	// Confirmed records can be removed only by an administrator; evidence survives.
	request(admin, "POST", path(pending)+"/actions", map[string]any{"versionId": card.Card.ID, "action": "confirm", "comment": "Проверено", "acknowledged": true}, 204)
	if allowed(pending) {
		t.Fatal("student can delete confirmed achievement")
	}
	request(owner, "DELETE", path(pending), reason, 409)
	var adminList []struct {
		ID        string
		CanDelete bool
	}
	if err := json.Unmarshal(request(admin, "GET", "/api/achievement-documents", nil, 200), &adminList); err != nil {
		t.Fatal(err)
	}
	adminCanDelete := false
	for _, item := range adminList {
		if item.ID == pending {
			adminCanDelete = item.CanDelete
		}
	}
	if !adminCanDelete {
		t.Fatal("administrator missing confirmed deletion button")
	}
	confirmedBucket, confirmedKey := stored(pending)
	request(admin, "DELETE", path(pending), reason, 204)
	request(admin, "DELETE", path(pending), reason, 204)
	request(admin, "GET", path(pending)+"/card", nil, 404)
	request(owner, "GET", path(pending)+"/download", nil, 404)
	if _, err := app.storage.StatObject(ctx, confirmedBucket, confirmedKey, minio.StatObjectOptions{}); err != nil {
		t.Fatal("confirmed evidence destroyed", err)
	}
	var retained bool
	if err := app.db.QueryRow(ctx, "SELECT retained_for_history FROM achievement_document_deletions WHERE document_id=$1", pending).Scan(&retained); err != nil || !retained {
		t.Fatal("history retention not audited", err)
	}
	if err := app.db.QueryRow(ctx, "SELECT count(*) FROM achievement_versions WHERE id=$1 AND status='confirmed'", card.Card.ID).Scan(&n); err != nil || n != 1 {
		t.Fatal("confirmation history lost", err)
	}
	// Storage failure hides the upload immediately; maintenance finishes the object later.
	retry := create("retry-delete.pdf")
	retryBucket, retryKey := stored(retry)
	realStorage := app.storage
	denied := httptest.NewServer(http.HandlerFunc(func(w http.ResponseWriter, r *http.Request) {
		w.Header().Set("Content-Type", "application/xml")
		w.WriteHeader(403)
		_, _ = io.WriteString(w, "<Error><Code>AccessDenied</Code><Message>Test failure</Message></Error>")
	}))
	defer denied.Close()
	endpoint, _ := url.Parse(denied.URL)
	fake, err := minio.New(endpoint.Host, &minio.Options{Secure: false, Region: "us-east-1"})
	if err != nil {
		t.Fatal(err)
	}
	app.storage = fake
	request(owner, "DELETE", path(retry), reason, 202)
	app.storage = realStorage
	var status string
	if err = app.db.QueryRow(ctx, "SELECT storage_status FROM recommendation_documents WHERE id=$1", retry).Scan(&status); err != nil || status != "deleting" {
		t.Fatal("failed cleanup was not recoverable", err)
	}
	if _, err = realStorage.StatObject(ctx, retryBucket, retryKey, minio.StatObjectOptions{}); err != nil {
		t.Fatal("test did not retain object for recovery", err)
	}
	app.reconcileAchievementDeletions(ctx)
	if _, err = realStorage.StatObject(ctx, retryBucket, retryKey, minio.StatObjectOptions{}); minio.ToErrorResponse(err).Code != "NoSuchKey" {
		t.Fatal("maintenance did not delete object", err)
	}
	if strings.Contains(string(request(owner, "GET", "/api/achievement-documents", nil, 200)), retry) {
		t.Fatal("retry deletion visible")
	}
}
