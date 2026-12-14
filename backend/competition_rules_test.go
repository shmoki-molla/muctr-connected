package main

import (
	"bytes"
	"context"
	"encoding/json"
	"io"
	"net/http"
	"net/http/httptest"
	"testing"

	"github.com/google/uuid"
)

func TestRequirementValidation(t *testing.T) {
	proof := &ruleSource{DocumentID: uuid.NewString(), ExtractionID: uuid.NewString(), Quote: "Курс 2", Method: "extracted"}
	required := true
	leaf := func(id, op, value string) requirementNode {
		return requirementNode{ID: id, Attribute: "course", Operator: op, Value: json.RawMessage(value), Required: &required, Source: proof}
	}
	for _, tc := range []struct {
		name  string
		root  requirementNode
		valid bool
	}{
		{"range", leaf("r", "between", "[2,4]"), true},
		{"fractional course", leaf("r", "eq", "2.5"), false},
		{"null course", leaf("r", "eq", "null"), false},
		{"reversed range", leaf("r", "between", "[4,2]"), false},
		{"contradictory AND", requirementNode{ID: "root", Op: "and", Children: []requirementNode{leaf("a", "gte", "4"), leaf("b", "lte", "2")}}, false},
		{"alternatives", requirementNode{ID: "root", Op: "or", Children: []requirementNode{leaf("a", "eq", "4"), leaf("b", "eq", "2")}}, true},
		{"duplicate id", requirementNode{ID: "root", Op: "and", Children: []requirementNode{leaf("a", "eq", "2"), leaf("a", "eq", "2")}}, false},
		{"empty group", requirementNode{ID: "root", Op: "and"}, false},
	} {
		t.Run(tc.name, func(t *testing.T) {
			_, err := validateRequirementTree(&tc.root, nil)
			if (err == nil) != tc.valid {
				t.Fatalf("valid=%v: %v", tc.valid, err)
			}
		})
	}
	grade := leaf("grade", "gte", "4.5")
	grade.Attribute = "average_grade"
	if _, err := validateRequirementTree(&grade, nil); err == nil {
		t.Fatal("missing scale accepted")
	}
	scale := 5.0
	grade.GradeScale = &scale
	if _, err := validateRequirementTree(&grade, nil); err != nil {
		t.Fatal(err)
	}
	count := leaf("count", "gte", "2")
	count.Attribute = "achievement_count"
	count.Selector = &achievementSelector{Kind: "publication"}
	count.Operator = "between"
	count.Value = json.RawMessage(`[null,2]`)
	if _, err := validateRequirementTree(&count, nil); err == nil {
		t.Fatal("null bound accepted")
	}
	count.Operator = "gte"
	count.Value = json.RawMessage(`2`)
	count.Period = &rulePeriod{Start: "2025-01-01", End: "2026-01-01", LastYears: -1}
	if _, err := validateRequirementTree(&count, nil); err == nil {
		t.Fatal("negative period accepted")
	}
	manual := leaf("manual", "unknown", `"Проверить задолженности"`)
	manual.Attribute = "manual_check"
	if _, err := validateRequirementTree(&manual, nil); err != nil {
		t.Fatal(err)
	}
	optional := false
	manual.Required = &optional
	if _, err := validateRequirementTree(&manual, nil); err == nil {
		t.Fatal("optional unknown accepted")
	}
	validator := &sourceValidator{Fragments: map[string][]ruleFragment{proof.ExtractionID: {{Text: "Курс 2", Locator: json.RawMessage(`{"page":1}`)}}}, Documents: map[string]string{proof.ExtractionID: proof.DocumentID}}
	if err := validator.validate(proof); err != nil {
		t.Fatal(err)
	}
	proof.Quote = "Курс 3"
	if err := validator.validate(proof); err == nil {
		t.Fatal("fabricated extracted quote accepted")
	}
	proof.Method = "manual"
	if err := validator.validate(proof); err != nil {
		t.Fatal(err)
	}
	proof.DocumentID = uuid.NewString()
	if err := validator.validate(proof); err == nil {
		t.Fatal("cross-document source accepted")
	}
}

func TestCompetitionExplicitDeadline(t *testing.T) {
	for _, tc := range []struct {
		value, zone string
		valid       bool
	}{{"2026-12-15T18:00", "Europe/Moscow", true}, {"2026-12-15T18:00", "UTC", true}, {"2026-12-15T18:00", "", false}, {"2026-12-15", "Europe/Moscow", false}, {"2026-10-25T02:30", "Europe/Berlin", false}, {"2026-03-29T02:30", "Europe/Berlin", false}} {
		_, err := competitionLocalTime(tc.value, tc.zone)
		if (err == nil) != tc.valid {
			t.Fatalf("%+v: %v", tc, err)
		}
	}
}

func testCompetitionRulesAPI(t *testing.T, app *App, student, admin *http.Client) {
	t.Helper()
	ctx := context.Background()
	server := httptest.NewServer(app.routes())
	defer server.Close()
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
		r, _ := http.NewRequest(method, server.URL+path, reader)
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
	exec := func(query string, args ...any) {
		t.Helper()
		if _, err := app.db.Exec(ctx, query, args...); err != nil {
			t.Fatal(err)
		}
	}
	var adminID string
	if err := app.db.QueryRow(ctx, "SELECT id::text FROM auth_users WHERE role='admin' LIMIT 1").Scan(&adminID); err != nil {
		t.Fatal(err)
	}
	root, version, doc, extraction, proposal := uuid.NewString(), uuid.NewString(), uuid.NewString(), uuid.NewString(), uuid.NewString()
	exec(`INSERT INTO recommendation_documents(id,uploaded_by,purpose,original_filename,s3_bucket_name,s3_object_key,file_size,mime_type,sha256,storage_status) VALUES($1::uuid,$2,'competition','rules.docx',$3,$1::text,100,'application/octet-stream',repeat('a',64),'ready')`, doc, adminID, app.bucket)
	exec("INSERT INTO competitions(id,created_by) VALUES($1,$2)", root, adminID)
	exec("INSERT INTO competition_versions(id,competition_id,version,title,created_by) VALUES($1,$2,1,'Raw draft',$3)", version, root, adminID)
	exec("INSERT INTO competition_documents(competition_version_id,document_id,role) VALUES($1,$2,'regulations')", version, doc)
	quote := "Конкурс: Химия. Организатор: Университет. Тематика: Химия. Срок: 15.12.2026 18:00 МСК. Курс 2–4. Отсутствие задолженностей. Документы не требуются."
	fragments, _ := json.Marshal([]ruleFragment{{Text: quote, Locator: json.RawMessage(`{"page":1}`)}})
	exec("INSERT INTO document_extractions(id,document_id,extractor_version,text_content,fragments) VALUES($1,$2,$3,$4,$5)", extraction, doc, "document-text-v1:rus+eng", quote, fragments)
	source := ruleSource{DocumentID: doc, ExtractionID: extraction, FragmentIndex: 0, Quote: quote, Method: "extracted"}
	required := true
	tree := requirementNode{ID: "root", Op: "and", Children: []requirementNode{{ID: "course", Attribute: "course", Operator: "between", Value: json.RawMessage(`[2,4]`), Required: &required, Source: &source}, {ID: "manual", Attribute: "manual_check", Operator: "unknown", Value: json.RawMessage(`"Проверить отсутствие задолженностей"`), Required: &required, Source: &source}}}
	rules, _ := json.Marshal(tree)
	issues := []competitionIssue{{ID: "issue-1", Code: "unsupported_condition", Source: &source, RuleIDs: []string{"manual"}}}
	rawIssues, _ := json.Marshal(issues)
	rawSources, _ := json.Marshal([]extractionSource{{DocumentID: doc, ExtractionID: extraction, Role: "regulations", SHA256: "aaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaa"}})
	items := []numberedRequirement{
		{ID: "point-course", Number: "1.1", Text: "Курс 2–4", Source: source},
		{ID: "point-debt", Number: "1.2", Text: "Отсутствие задолженностей", Source: source},
	}
	rawItems, _ := json.Marshal(items)
	exec(`INSERT INTO competition_extractions(id,competition_version_id,parser_version,extractor_version,fields,requirements,required_documents,issues,sources,requirement_items) VALUES($1,$2,$3,$4,'{}',$5,'[]',$6,$7,$8)`, proposal, version, competitionParserVersion, "document-text-v1:rus+eng", rules, rawIssues, rawSources, rawItems)
	path := "/api/competitions/" + root
	request(student, "GET", path, nil, 404)
	request(student, "GET", path+"/requirements", nil, 403)
	draftProposal := request(admin, "GET", path+"/requirements", nil, 200)
	if !bytes.Contains(draftProposal, []byte("point-course")) {
		t.Fatal("automatic points missing from review")
	}
	action := map[string]any{"baseVersionId": version, "action": "publish", "reason": "Сверено", "acknowledged": true}
	request(admin, "POST", path+"/publication", action, 409)
	request(student, "POST", path+"/publication", action, 403)
	req := competitionReviewRequest{BaseVersionID: version, ProposalID: proposal, Data: competitionMetadata{Title: "Конкурс химии", Organizer: "Университет", ThematicDescription: "Химия"}, DeadlineLocal: "2026-12-15T18:00", DeadlineTimezone: "Europe/Moscow", EvaluationDate: "2026-12-15", Requirements: tree, RequiredDocuments: []requiredCompetitionDocument{}, MetadataSources: map[string]ruleSource{"title": source, "organizer": source, "thematicDescription": source, "deadlineAt": source, "requiredDocuments": source}, Resolutions: []issueResolution{{IssueID: "issue-1", Decision: "rule", RuleIDs: []string{"manual"}, Reason: "Сохранено для ручной проверки"}}, DocumentsReviewed: true, Acknowledged: true, Reason: "Проверены оригиналы"}
	items[0].Text = "Допускаются студенты 2–4 курса"
	items[0].Number = "99"
	req.RequirementItems = items
	bad := req
	bad.Resolutions = nil
	request(admin, "POST", path+"/review", bad, 400)
	bad = req
	bad.Resolutions = []issueResolution{{IssueID: "issue-1", Decision: "informational", Reason: "Игнорировать"}}
	request(admin, "POST", path+"/review", bad, 400)
	bad = req
	bad.DeadlineTimezone = ""
	request(admin, "POST", path+"/review", bad, 400)
	wrong := source
	wrong.Quote = "Подменённая цитата"
	bad = req
	bad.RequirementItems = []numberedRequirement{{ID: "wrong", Text: "Курс", Source: wrong}}
	request(admin, "POST", path+"/review", bad, 400)
	bad = req
	bad.Requirements = requirementNode{ID: "bad", Attribute: "course", Operator: "eq", Value: json.RawMessage("2"), Required: &required, Source: &wrong}
	request(admin, "POST", path+"/review", bad, 400)
	request(student, "POST", path+"/review", req, 403)
	raw := request(admin, "POST", path+"/review", req, 201)
	var saved struct {
		VersionID string `json:"versionId"`
	}
	if err := json.Unmarshal(raw, &saved); err != nil || saved.VersionID == "" {
		t.Fatal("review not saved", err)
	}
	request(student, "GET", path, nil, 404)
	request(admin, "POST", path+"/review", req, 409)
	detail := request(admin, "GET", path+"/requirements", nil, 200)
	if !bytes.Contains(detail, []byte("metadataSources")) {
		t.Fatal("review provenance lost")
	}
	action["baseVersionId"] = saved.VersionID
	request(admin, "POST", path+"/publication", action, 204)
	visible := request(student, "GET", path, nil, 200)
	if !bytes.Contains(visible, []byte("manual_check")) {
		t.Fatal("unknown requirement lost")
	}
	var published struct {
		Version competitionVersion `json:"version"`
	}
	if err := json.Unmarshal(visible, &published); err != nil {
		t.Fatal(err)
	}
	points := published.Version.RequirementItems
	if len(points) != 2 || points[0].Number != "1.1" || points[1].Number != "1.2" || points[0].Text != items[0].Text || points[0].Source.ExtractionID != extraction {
		t.Fatalf("numbered points not preserved in the published edition: %+v", points)
	}
	request(admin, "POST", path+"/publication", action, 409)
	request(student, "GET", path+"/documents/"+doc+"/text?version="+saved.VersionID+"&extraction="+extraction, nil, 200)
	// A new draft must not replace the published edition.
	raw = request(admin, "POST", path+"/versions", map[string]any{"baseVersionId": saved.VersionID, "data": req.Data, "documentIds": []string{doc}, "reason": "Новая карточка"}, 201)
	var draft struct {
		VersionID string `json:"versionId"`
	}
	_ = json.Unmarshal(raw, &draft)
	visible = request(student, "GET", path, nil, 200)
	if !bytes.Contains(visible, []byte(saved.VersionID)) {
		t.Fatal("draft replaced published edition")
	}
	action["baseVersionId"] = draft.VersionID
	action["action"] = "withdraw"
	request(admin, "POST", path+"/publication", action, 204)
	request(student, "GET", path, nil, 404)
	var n int
	if err := app.db.QueryRow(ctx, "SELECT count(*) FROM competition_rule_reviews WHERE version_id=$1", saved.VersionID).Scan(&n); err != nil || n != 1 {
		t.Fatal("review history missing", err)
	}
	if _, err := app.db.Exec(ctx, "UPDATE competition_extractions SET fields='{}' WHERE id=$1", proposal); err == nil {
		t.Fatal("proposal mutated")
	}
	if _, err := app.db.Exec(ctx, "DELETE FROM competition_rule_reviews WHERE version_id=$1", saved.VersionID); err == nil {
		t.Fatal("review deleted")
	}
	// Explicit retry recovers failed jobs without adding a second parser proposal.
	exec("UPDATE processing_jobs SET status='failed',finished_at=now() WHERE competition_version_id=$1", draft.VersionID)
	request(admin, "POST", path+"/extract", map[string]string{"baseVersionId": draft.VersionID, "reason": "После восстановления источника"}, 204)
	if err := app.db.QueryRow(ctx, "SELECT count(*) FROM processing_jobs WHERE competition_version_id=$1 AND kind='extract_competition' AND status='queued' AND attempts=0", draft.VersionID).Scan(&n); err != nil || n != 1 {
		t.Fatal("retry did not recover parser", err)
	}
	// A completed empty result must not be returned forever by explicit retry.
	exec(`INSERT INTO competition_extractions(id,competition_version_id,parser_version,extractor_version,fields,requirements,required_documents,issues,sources)
 SELECT $1,$2,parser_version,extractor_version,'{}','{"id":"root","op":"and","children":[]}','[]','[]',sources FROM competition_extractions WHERE id=$3`, uuid.NewString(), draft.VersionID, proposal)
	request(admin, "POST", path+"/extract", map[string]string{"baseVersionId": draft.VersionID, "reason": "Повтор после пустого результата"}, 204)
	var nextVersion string
	if err := app.db.QueryRow(ctx, "SELECT id::text FROM competition_versions WHERE competition_id=$1 ORDER BY version DESC LIMIT 1", root).Scan(&nextVersion); err != nil {
		t.Fatal(err)
	}
	if nextVersion == draft.VersionID {
		t.Fatal("completed proposal was reused instead of a new draft")
	}
	if err := app.db.QueryRow(ctx, "SELECT count(*) FROM processing_jobs WHERE competition_version_id=$1 AND kind='extract_competition' AND status='queued'", nextVersion).Scan(&n); err != nil || n != 1 {
		t.Fatal("new parser run not queued", err)
	}
	if err := app.db.QueryRow(ctx, "SELECT count(*) FROM competition_extractions WHERE competition_version_id=$1", draft.VersionID).Scan(&n); err != nil || n != 1 {
		t.Fatal("old proposal history lost", err)
	}
}
