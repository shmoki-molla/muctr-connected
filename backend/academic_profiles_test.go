package main

import (
	"bytes"
	"context"
	"encoding/json"
	"io"
	"math"
	"mime/multipart"
	"net/http"
	"net/http/httptest"
	"os"
	"testing"
)

func TestAcademicValidation(t *testing.T) {
	grade, scale, course := 4.8, 5.0, 3
	base := academicData{ValidFrom: "2026-09-01", ValidTo: "2027-08-31", EducationLevel: "bachelor", StudyStatus: "enrolled", Course: &course, AverageGrade: &grade, GradeScaleMax: &scale, GradePeriodStart: "2025-09-01", GradePeriodEnd: "2026-06-30", GradeCalculationRule: "Среднее по выписке", Source: "Выписка", Completeness: []completenessEntry{}}
	tests := []struct {
		name   string
		change func(*academicData)
	}{
		{"reversed validity", func(d *academicData) { d.ValidTo = "2026-08-31" }},
		{"partial date", func(d *academicData) { d.ValidFrom = "2026" }},
		{"grade above scale", func(d *academicData) { v := 5.1; d.AverageGrade = &v }},
		{"missing scale", func(d *academicData) { d.GradeScaleMax = nil }},
		{"missing rule", func(d *academicData) { d.GradeCalculationRule = "" }},
		{"missing grade period", func(d *academicData) { d.GradePeriodStart = "" }},
		{"nonfinite grade", func(d *academicData) { v := math.NaN(); d.AverageGrade = &v }},
		{"unrepresentable precision", func(d *academicData) { v := 4.1234; d.AverageGrade = &v }},
		{"missing source", func(d *academicData) { d.Source = "" }},
		{"invalid course", func(d *academicData) { v := 7; d.Course = &v }},
		{"source NUL", func(d *academicData) { d.Source = "bad\x00source" }},
		{"complete without source", func(d *academicData) {
			d.Completeness = []completenessEntry{{Kind: "publication", PeriodStart: "2025-01-01", PeriodEnd: "2025-12-31", State: "complete"}}
		}},
		{"overlapping completeness", func(d *academicData) {
			d.Completeness = []completenessEntry{{Kind: "publication", PeriodStart: "2024-01-01", PeriodEnd: "2025-12-31", State: "partial", Source: "Опись"}, {Kind: "publication", PeriodStart: "2025-01-01", PeriodEnd: "2025-12-31", State: "unknown"}}
		}},
	}
	for _, test := range tests {
		t.Run(test.name, func(t *testing.T) {
			d := base
			test.change(&d)
			if err := validateAcademic(&d, true); err == nil {
				t.Fatal("invalid academic profile accepted")
			}
		})
	}
	d := base
	d.AverageGrade = nil
	if err := validateAcademic(&d, true); err != nil || d.GradeScaleMax != nil || d.GradePeriodStart != "" {
		t.Fatal("unknown grade not preserved as unknown")
	}
	d = base
	g, s := 98.75, 100.0
	d.AverageGrade = &g
	d.GradeScaleMax = &s
	if err := validateAcademic(&d, true); err != nil {
		t.Fatal("100-point scale should be supported", err)
	}
}

func testAcademicProfileAPI(t *testing.T, app *App, owner, other, admin *http.Client, student, otherStudent string) {
	t.Helper()
	ctx := context.Background()
	server := httptest.NewServer(app.routes())
	defer server.Close()
	req := func(client *http.Client, method, path string, body any, want int) []byte {
		t.Helper()
		var reader io.Reader
		if body != nil {
			raw, e := json.Marshal(body)
			if e != nil {
				t.Fatal(e)
			}
			reader = bytes.NewReader(raw)
		}
		r, e := http.NewRequest(method, server.URL+path, reader)
		if e != nil {
			t.Fatal(e)
		}
		r.Header.Set("Content-Type", "application/json")
		r.Header.Set("X-MUCTR-Request", "1")
		res, e := client.Do(r)
		if e != nil {
			t.Fatal(e)
		}
		defer res.Body.Close()
		raw, _ := io.ReadAll(res.Body)
		if res.StatusCode != want {
			t.Fatalf("%s %s expected %d got %d: %s", method, path, want, res.StatusCode, raw)
		}
		return raw
	}
	type response struct {
		Profiles     []academicVersion   `json:"profiles"`
		History      []academicVersion   `json:"history"`
		Effective    *academicVersion    `json:"effective"`
		Completeness []completenessEntry `json:"effectiveCompleteness"`
		Events       []json.RawMessage   `json:"events"`
	}
	get := func(asOf string) response {
		t.Helper()
		var out response
		if e := json.Unmarshal(req(owner, "GET", "/api/academic-profiles?asOf="+asOf, nil, 200), &out); e != nil {
			t.Fatal(e)
		}
		return out
	}
	req(http.DefaultClient, "GET", "/api/academic-profiles", nil, 401)
	req(owner, "GET", "/api/academic-profiles?student="+otherStudent, nil, 404)
	req(admin, "GET", "/api/academic-profiles", nil, 400)
	pdf := []byte("%PDF-1.4\nAcademic transcript\n%%EOF")
	upload := func(client *http.Client, path string, want int) string {
		t.Helper()
		var buf bytes.Buffer
		form := multipart.NewWriter(&buf)
		part, e := form.CreateFormFile("file", "transcript.pdf")
		if e != nil {
			t.Fatal(e)
		}
		_, _ = part.Write(pdf)
		_ = form.Close()
		r, _ := http.NewRequest("POST", server.URL+path, &buf)
		r.Header.Set("Content-Type", form.FormDataContentType())
		r.Header.Set("X-MUCTR-Request", "1")
		res, e := client.Do(r)
		if e != nil {
			t.Fatal(e)
		}
		defer res.Body.Close()
		raw, _ := io.ReadAll(res.Body)
		if res.StatusCode != want {
			t.Fatalf("upload %s expected %d got %d: %s", path, want, res.StatusCode, raw)
		}
		var out struct {
			ID string `json:"id"`
		}
		if want == 202 {
			if e = json.Unmarshal(raw, &out); e != nil {
				t.Fatal(e)
			}
		}
		return out.ID
	}
	ownDoc := upload(owner, "/api/academic-documents", 202)
	foreignDoc := upload(other, "/api/academic-documents", 202)
	upload(admin, "/api/academic-documents", 403)
	if !bytes.Equal(req(owner, "GET", "/api/academic-documents/"+ownDoc+"/download", nil, 200), pdf) {
		t.Fatal("academic file changed")
	}
	req(other, "GET", "/api/academic-documents/"+ownDoc+"/download", nil, 404)
	req(admin, "GET", "/api/academic-documents/"+ownDoc+"/download", nil, 200)
	req(owner, "GET", "/api/achievement-documents/"+ownDoc+"/download", nil, 404)
	var docs []struct {
		ID   string `json:"id"`
		Text string `json:"text"`
	}
	if e := json.Unmarshal(req(owner, "GET", "/api/academic-documents", nil, 200), &docs); e != nil || len(docs) != 1 || docs[0].ID != ownDoc {
		t.Fatal("academic document list isolation failed", e)
	}
	req(owner, "GET", "/api/academic-documents?student="+otherStudent, nil, 404)
	if _, e := app.db.Exec(ctx, `INSERT INTO document_extractions(document_id,extractor_version,text_content,fragments) VALUES($1,'preview-test','Учебная выписка','[{"text":"Учебная выписка","locator":{"page":1}}]')`, ownDoc); e != nil {
		t.Fatal(e)
	}
	if e := json.Unmarshal(req(owner, "GET", "/api/academic-documents", nil, 200), &docs); e != nil || docs[0].Text != "" {
		t.Fatal("document list should not include full text")
	}
	if e := json.Unmarshal(req(owner, "GET", "/api/academic-documents?document="+ownDoc, nil, 200), &docs); e != nil || len(docs) != 1 || docs[0].Text != "Учебная выписка" {
		t.Fatal("academic source preview missing")
	}
	if e := json.Unmarshal(req(other, "GET", "/api/academic-documents?document="+ownDoc, nil, 200), &docs); e != nil || len(docs) != 0 {
		t.Fatal("academic source preview leaked")
	}
	grade, scale, course := 4.8, 5.0, 3
	data := academicData{ValidFrom: "2026-09-01", ValidTo: "2027-08-31", EducationLevel: "bachelor", StudyStatus: "enrolled", Course: &course, AverageGrade: &grade, GradeScaleMax: &scale, GradePeriodStart: "2025-09-01", GradePeriodEnd: "2026-06-30", GradeCalculationRule: "Среднее арифметическое оценок выписки", DocumentIDs: []string{ownDoc}, Completeness: []completenessEntry{{Kind: "publication", PeriodStart: "2024-09-01", PeriodEnd: "2026-06-30", State: "complete", Source: "Проверенная опись публикаций"}}}
	save := func(client *http.Client, profile, base string, d academicData, want int) string {
		t.Helper()
		raw := req(client, "POST", "/api/academic-profiles", map[string]any{"studentId": student, "profileId": profile, "baseVersionId": base, "reason": "Уточнение периода", "data": d}, want)
		var out struct {
			ID string `json:"id"`
		}
		if want == 201 {
			if e := json.Unmarshal(raw, &out); e != nil {
				t.Fatal(e)
			}
		}
		return out.ID
	}
	act := func(client *http.Client, id, action, comment string, ack bool, want int) {
		t.Helper()
		req(client, "POST", "/api/academic-profiles/"+id+"/actions", map[string]any{"action": action, "comment": comment, "acknowledged": ack}, want)
	}
	bad := data
	bad.DocumentIDs = []string{foreignDoc}
	save(owner, "", "", bad, 400)
	save(other, "", "", data, 404)
	id1 := save(owner, "", "", data, 201)
	first := get("2026-11-12").Profiles[0]
	act(owner, id1, "submit", "", false, 400)
	data.Source = "Выписка об успеваемости и ручная проверка сотрудником"
	id2 := save(owner, first.ProfileID, id1, data, 201)
	save(owner, first.ProfileID, id1, data, 409)
	act(other, id2, "submit", "", false, 404)
	act(owner, id2, "submit", "", false, 204)
	save(owner, first.ProfileID, id2, data, 409)
	act(owner, id2, "confirm", "Проверено", true, 403)
	act(admin, id2, "confirm", "Проверено", false, 400)
	act(admin, id2, "return", "", false, 400)
	act(admin, id2, "return", "Уточнить источник", false, 204)
	id3 := save(owner, first.ProfileID, id2, data, 201)
	act(owner, id3, "submit", "", false, 204)
	act(admin, id3, "confirm", "Сведения и опись проверены", true, 204)
	current := get("2026-11-12")
	if current.Effective == nil || current.Effective.ID != id3 || !current.Effective.CompletenessCurrent || len(current.Completeness) != 1 || *current.Effective.Data.AverageGrade != 4.8 {
		t.Fatalf("confirmed profile missing: %+v", current)
	}
	if get("2026-08-31").Effective != nil || get("2027-09-01").Effective != nil {
		t.Fatal("profile leaked outside validity period")
	}
	for _, query := range []string{"UPDATE academic_profile_versions SET course=4 WHERE id=$1", "DELETE FROM academic_profile_evidence WHERE profile_version_id=$1", "UPDATE academic_profile_attestations SET achievement_fingerprint='changed' WHERE profile_version_id=$1", "DELETE FROM recommendation_audit_events WHERE profile_version_id=$1"} {
		if _, e := app.db.Exec(ctx, query, id3); !constraintError(e, "23514") {
			t.Fatalf("profile history mutation allowed: %v", e)
		}
	}
	overlapping := data
	overlapping.ValidFrom = "2026-10-01"
	overlapping.ValidTo = "2026-12-31"
	overlapID := save(owner, "", "", overlapping, 201)
	act(owner, overlapID, "submit", "", false, 204)
	act(admin, overlapID, "confirm", "Проверено", true, 409)
	act(admin, overlapID, "reject", "Пересечение с действующим периодом", false, 204)
	// A new achievement document invalidates completeness, not the verified grade/course.
	upload(owner, "/api/achievement-documents", 202)
	changed := get("2026-11-12")
	if changed.Effective == nil || changed.Effective.Status != "confirmed" || changed.Effective.CompletenessCurrent || len(changed.Completeness) != 0 || *changed.Effective.Data.Course != 3 {
		t.Fatal("inventory change did not invalidate only completeness")
	}
	id4 := save(owner, first.ProfileID, id3, data, 201)
	if get("2026-11-12").Effective != nil {
		t.Fatal("old confirmed version remained active after edit")
	}
	act(admin, id3, "revoke", "Старая версия", false, 409)
	act(owner, id4, "submit", "", false, 204)
	act(admin, id4, "confirm", "Проверено", true, 409)
	act(admin, id4, "return", "Есть неподтверждённые достижения", false, 204)
	partial := data
	partial.Completeness = append([]completenessEntry{}, data.Completeness...)
	partial.Completeness[0].State = "partial"
	id5 := save(owner, first.ProfileID, id4, partial, 201)
	act(owner, id5, "submit", "", false, 204)
	act(admin, id5, "confirm", "Учебные сведения проверены, опись частичная", true, 204)
	if get("2026-11-12").Completeness[0].State != "partial" {
		t.Fatal("partial scope misrepresented")
	}
	act(admin, id5, "revoke", "Отзыв источника", false, 204)
	if get("2026-11-12").Effective != nil {
		t.Fatal("revoked academic profile remained active")
	}
	future := data
	future.ValidFrom = "2027-09-01"
	future.ValidTo = "2028-08-31"
	future.AverageGrade = nil
	future.Completeness = []completenessEntry{}
	futureID := save(admin, "", "", future, 201)
	act(admin, futureID, "submit", "", false, 204)
	act(admin, futureID, "confirm", "Сведения на новый период проверены", true, 204)
	if get("2027-09-01").Effective == nil || get("2026-11-12").Effective != nil {
		t.Fatal("independent periods failed")
	}
	// Store a 100-point value and do not expose it before its grading period ends.
	past := future
	past.ValidFrom = "2026-01-01"
	past.ValidTo = "2026-06-30"
	hundred, mean := 100.0, 98.75
	past.AverageGrade = &mean
	past.GradeScaleMax = &hundred
	past.GradePeriodStart = "2026-01-01"
	past.GradePeriodEnd = "2026-06-30"
	past.GradeCalculationRule = "Среднее по 100-балльной шкале"
	pastID := save(owner, "", "", past, 201)
	act(owner, pastID, "submit", "", false, 204)
	act(admin, pastID, "confirm", "Выписка проверена", true, 204)
	if get("2026-05-01").Effective == nil || get("2026-05-01").Effective.Data.AverageGrade != nil {
		t.Fatal("future grade exposed before period ended")
	}
	if *get("2026-06-30").Effective.Data.AverageGrade != 98.75 || *get("2026-06-30").Effective.Data.GradeScaleMax != 100 {
		t.Fatal("100-point grade was not preserved")
	}
	raw := req(owner, "GET", "/api/academic-profiles?asOf=2027-09-01", nil, 200)
	migration, e := os.ReadFile("../database/08-academic-profiles.sql")
	if e != nil {
		t.Fatal(e)
	}
	if _, e = app.db.Exec(ctx, string(migration)); e != nil {
		t.Fatal(e)
	}
	if !bytes.Equal(raw, req(owner, "GET", "/api/academic-profiles?asOf=2027-09-01", nil, 200)) {
		t.Fatal("repeat academic migration changed data")
	}
}
