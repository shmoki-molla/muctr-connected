package main

import (
	"bytes"
	"encoding/json"
	"io"
	"mime/multipart"
	"net/http"
	"net/http/httptest"
	"strings"
	"testing"
)

// Called from the isolated auth/portfolio integration test after users log in.
func testAchievementDocumentAPI(t *testing.T, app *App, owner, other, admin *http.Client) {
	t.Helper()
	server := httptest.NewServer(app.routes())
	defer server.Close()
	pdf := []byte("%PDF-1.4\n1 0 obj<</Type /Catalog>>endobj\n%%EOF")
	upload := func(client *http.Client, filename string, content []byte, fields map[string]string, want int) []byte {
		t.Helper()
		var body bytes.Buffer
		form := multipart.NewWriter(&body)
		for key, value := range fields {
			if err := form.WriteField(key, value); err != nil {
				t.Fatal(err)
			}
		}
		part, err := form.CreateFormFile("file", filename)
		if err != nil {
			t.Fatal(err)
		}
		_, _ = part.Write(content)
		_ = form.Close()
		req, _ := http.NewRequest("POST", server.URL+"/api/achievement-documents", &body)
		req.Header.Set("Content-Type", form.FormDataContentType())
		req.Header.Set("X-MUCTR-Request", "1")
		response, err := client.Do(req)
		if err != nil {
			t.Fatal(err)
		}
		defer response.Body.Close()
		data, _ := io.ReadAll(response.Body)
		if response.StatusCode != want {
			t.Fatalf("achievement upload expected %d got %d: %s", want, response.StatusCode, data)
		}
		return data
	}
	get := func(client *http.Client, path string, want int) []byte {
		t.Helper()
		response, err := client.Get(server.URL + path)
		if err != nil {
			t.Fatal(err)
		}
		defer response.Body.Close()
		data, _ := io.ReadAll(response.Body)
		if response.StatusCode != want {
			t.Fatalf("%s expected %d got %d: %s", path, want, response.StatusCode, data)
		}
		return data
	}
	upload(http.DefaultClient, "paper.pdf", pdf, nil, 401)
	upload(admin, "paper.pdf", pdf, nil, 403)
	upload(owner, "paper.pdf", pdf, map[string]string{"studentId": "forged"}, 400)
	upload(owner, "paper.pdf", pdf, map[string]string{"hint": "unsupported"}, 400)
	upload(owner, "paper.txt", []byte("text"), nil, 415)
	upload(owner, "paper.pdf", []byte("not a PDF"), nil, 415)
	upload(owner, strings.Repeat("a", 256)+".pdf", pdf, nil, 400)
	var uploaded struct{ ID string }
	if err := json.Unmarshal(upload(owner, "Publication.pdf", pdf, map[string]string{"hint": "publication"}, 202), &uploaded); err != nil || uploaded.ID == "" {
		t.Fatalf("invalid upload response: %v", err)
	}
	var maxAttempts int
	if err := app.db.QueryRow(t.Context(), "SELECT max_attempts FROM processing_jobs WHERE document_id=$1 AND kind='extract_document'", uploaded.ID).Scan(&maxAttempts); err != nil || maxAttempts != 1 {
		t.Fatal("expected a single text extraction attempt", err, maxAttempts)
	}
	for _, check := range []struct {
		client *http.Client
		count  int
	}{{owner, 1}, {other, 0}, {admin, 1}} {
		var items []struct {
			ID        string `json:"id"`
			JobStatus string `json:"jobStatus"`
		}
		if err := json.Unmarshal(get(check.client, "/api/achievement-documents", 200), &items); err != nil || len(items) != check.count {
			t.Fatalf("achievement list isolation failed: %v %s", err, string(get(check.client, "/api/achievement-documents", 200)))
		}
		if check.count == 1 && (items[0].ID != uploaded.ID || items[0].JobStatus != "queued") {
			t.Fatal("document was not queued for processing")
		}
	}
	path := "/api/achievement-documents/" + uploaded.ID + "/download"
	if !bytes.Equal(get(owner, path, 200), pdf) || !bytes.Equal(get(admin, path, 200), pdf) {
		t.Fatal("achievement document bytes changed")
	}
	get(other, path, 404)
	get(http.DefaultClient, path, 401)
	var second struct{ ID string }
	if err := json.Unmarshal(upload(owner, "Second-publication.pdf", pdf, nil, 202), &second); err != nil {
		t.Fatal(err)
	}
	testAchievementWorkflowAPI(t, app, owner, other, admin, server.URL, uploaded.ID, second.ID)
	testAchievementReparseAPI(t, app, owner, other, admin, server.URL, uploaded.ID)
	testAchievementDeletionAPI(t, app, owner, other, admin, server.URL, upload)
}
