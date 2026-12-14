package main

import (
	"context"
	"encoding/json"
	"net/http"
	"strings"
	"time"
	"unicode/utf8"

	"github.com/google/uuid"
	"github.com/jackc/pgx/v5"
)

func loadCompetitionProposal(ctx context.Context, tx pgx.Tx, id string) (competitionProposal, error) {
	var p competitionProposal
	var fields, tree, items, documents, issues, sources []byte
	err := tx.QueryRow(ctx, `SELECT id::text,competition_version_id::text,parser_version,fields,requirements,requirement_items,required_documents,issues,sources FROM competition_extractions WHERE id=$1`, id).Scan(&p.ID, &p.VersionID, &p.ParserVersion, &fields, &tree, &items, &documents, &issues, &sources)
	if err != nil {
		return p, err
	}
	p.Fields = fields
	for _, item := range []struct {
		raw    []byte
		target any
	}{{tree, &p.Requirements}, {items, &p.RequirementItems}, {documents, &p.RequiredDocuments}, {issues, &p.Issues}, {sources, &p.Sources}} {
		if err = json.Unmarshal(item.raw, item.target); err != nil {
			return p, err
		}
	}
	return p, nil
}
func (a *App) competitionRequirements(w http.ResponseWriter, r *http.Request) {
	ctx, cancel := context.WithTimeout(r.Context(), 15*time.Second)
	defer cancel()
	tx, err := a.db.BeginTx(ctx, pgx.TxOptions{IsoLevel: pgx.RepeatableRead, AccessMode: pgx.ReadOnly})
	if err != nil {
		serverError(w, err)
		return
	}
	defer tx.Rollback(context.Background())
	s, err := loadCompetition(ctx, tx, r.PathValue("id"), r.URL.Query().Get("version"), currentUser(r))
	if err != nil {
		workflowFail(w, err)
		return
	}
	var proposalID string
	review := json.RawMessage("null")
	err = tx.QueryRow(ctx, `SELECT proposal_id::text,jsonb_build_object('metadataSources',metadata_sources,'resolutions',resolutions,'reason',reason,'documentsReviewed',documents_reviewed) FROM competition_rule_reviews WHERE version_id=$1`, s.Version.ID).Scan(&proposalID, &review)
	if missing(err) {
		err = tx.QueryRow(ctx, "SELECT id::text FROM competition_extractions WHERE competition_version_id=$1 AND parser_version=$2 ORDER BY created_at DESC,id DESC LIMIT 1", s.Version.ID, competitionParserVersion).Scan(&proposalID)
	}
	var proposal *competitionProposal
	if err == nil {
		p, e := loadCompetitionProposal(ctx, tx, proposalID)
		if e != nil {
			serverError(w, e)
			return
		}
		proposal = &p
	} else if !missing(err) {
		serverError(w, err)
		return
	}
	status, errorText := "not_queued", ""
	err = tx.QueryRow(ctx, `SELECT status,COALESCE(last_error,'') FROM processing_jobs WHERE kind='extract_competition' AND competition_version_id=$1 AND payload->>'parser_version'=$2 ORDER BY created_at DESC,id DESC LIMIT 1`, s.Version.ID, competitionParserVersion).Scan(&status, &errorText)
	if err != nil && !missing(err) {
		serverError(w, err)
		return
	}
	if proposal != nil {
		status = "succeeded"
		errorText = ""
	}
	writeJSON(w, 200, map[string]any{"proposal": proposal, "review": review, "status": status, "error": errorText})
}

func (a *App) retryCompetitionExtraction(w http.ResponseWriter, r *http.Request) {
	var req struct {
		BaseVersionID string `json:"baseVersionId"`
		Reason        string `json:"reason"`
	}
	if !decodeJSON(w, r, &req) {
		return
	}
	if strings.TrimSpace(req.Reason) == "" || len(req.Reason) > 2000 || strings.ContainsRune(req.Reason, 0) {
		fail(w, 400, "Укажите основание повтора до 2000 байт")
		return
	}
	ctx, cancel := context.WithTimeout(r.Context(), 15*time.Second)
	defer cancel()
	tx, err := a.db.Begin(ctx)
	if err != nil {
		serverError(w, err)
		return
	}
	defer tx.Rollback(context.Background())
	if _, err = tx.Exec(ctx, "SELECT pg_advisory_xact_lock(746634)"); err != nil {
		serverError(w, err)
		return
	}
	u := currentUser(r)
	s, err := loadCompetition(ctx, tx, r.PathValue("id"), "", u)
	if err != nil {
		workflowFail(w, err)
		return
	}
	if s.Archived || s.LatestID != req.BaseVersionID {
		fail(w, 409, "Редакция изменилась или конкурс в архиве")
		return
	}
	// A completed proposal is immutable. A deliberate reparse creates a fresh
	// draft instead of reusing the succeeded job and silently showing its cache.
	var hasProposal bool
	if err = tx.QueryRow(ctx, "SELECT EXISTS(SELECT 1 FROM competition_extractions WHERE competition_version_id=$1)", s.Version.ID).Scan(&hasProposal); err != nil {
		serverError(w, err)
		return
	}
	if hasProposal {
		files, loadErr := competitionFiles(ctx, tx, s.Version.ID)
		if loadErr != nil {
			serverError(w, loadErr)
			return
		}
		newID, createErr := insertCompetitionVersion(ctx, tx, u, s.ID, s.Version.Version+1, s.Version.Data, "Повторный разбор: "+strings.TrimSpace(req.Reason), files)
		if createErr != nil {
			workflowFail(w, createErr)
			return
		}
		if err = auditCompetition(ctx, tx, u, newID, "retry_extraction", req.Reason); err != nil {
			serverError(w, err)
			return
		}
		if err = tx.Commit(ctx); err != nil {
			serverError(w, err)
			return
		}
		w.WriteHeader(204)
		return
	}
	if err = queueCompetitionExtraction(ctx, tx, s.Version.ID); err != nil {
		workflowFail(w, err)
		return
	}
	_, err = tx.Exec(ctx, `UPDATE processing_jobs SET status='queued',attempts=0,finished_at=NULL,last_error=NULL,available_at=now()
  WHERE status='failed' AND ((kind='extract_competition' AND competition_version_id=$1 AND payload->>'parser_version'=$2 AND payload->>'extractor_version'=$3)
  OR(kind='extract_document' AND payload->>'extractor_version'=$3 AND document_id IN(SELECT document_id FROM competition_documents WHERE competition_version_id=$1)))`, s.Version.ID, competitionParserVersion, "document-text-v1:"+env("OCR_LANG", "rus+eng"))
	if err == nil {
		err = auditCompetition(ctx, tx, u, s.Version.ID, "retry_extraction", req.Reason)
	}
	if err != nil {
		serverError(w, err)
		return
	}
	if err = tx.Commit(ctx); err != nil {
		serverError(w, err)
		return
	}
	w.WriteHeader(204)
}

func competitionLocalTime(value, zone string) (time.Time, error) {
	location, err := time.LoadLocation(zone)
	if err != nil || zone == "Local" || zone == "" {
		return time.Time{}, workflowError{400, "Укажите явный часовой пояс, например Europe/Moscow или UTC"}
	}
	t, err := time.ParseInLocation("2006-01-02T15:04", value, location)
	if err != nil || t.Year() < 2000 || t.Year() > 2200 || t.Format("2006-01-02T15:04") != value {
		return t, workflowError{400, "Укажите точные дату и время срока"}
	}
	if t.Add(time.Hour).In(location).Format("2006-01-02T15:04") == value || t.Add(-time.Hour).In(location).Format("2006-01-02T15:04") == value {
		return t, workflowError{400, "Местное время неоднозначно: уточните срок в UTC"}
	}
	return t, nil
}

type competitionReviewRequest struct {
	BaseVersionID         string                        `json:"baseVersionId"`
	ProposalID            string                        `json:"proposalId"`
	Data                  competitionMetadata           `json:"data"`
	DeadlineLocal         string                        `json:"deadlineLocal"`
	DeadlineTimezone      string                        `json:"deadlineTimezone"`
	OpensLocal            string                        `json:"opensLocal"`
	EvaluationDate        string                        `json:"evaluationDate"`
	BibliometricAdvantage bool                          `json:"bibliometricAdvantage"`
	Requirements          requirementNode               `json:"requirements"`
	RequirementItems      []numberedRequirement         `json:"requirementItems"`
	RequiredDocuments     []requiredCompetitionDocument `json:"requiredDocuments"`
	MetadataSources       map[string]ruleSource         `json:"metadataSources"`
	Resolutions           []issueResolution             `json:"resolutions"`
	DocumentsReviewed     bool                          `json:"documentsReviewed"`
	Acknowledged          bool                          `json:"acknowledged"`
	Reason                string                        `json:"reason"`
}

func validateCompetitionResolutions(issues []competitionIssue, resolutions []issueResolution, nodes map[string]*requirementNode, docs []requiredCompetitionDocument, sources []extractionSource) error {
	if len(issues) != len(resolutions) {
		return workflowError{400, "Разберите каждое замечание извлечения"}
	}
	seen := map[string]bool{}
	for _, resolution := range resolutions {
		var issue *competitionIssue
		for i := range issues {
			if issues[i].ID == resolution.IssueID {
				issue = &issues[i]
			}
		}
		if issue == nil || seen[resolution.IssueID] || strings.TrimSpace(resolution.Reason) == "" || len(resolution.Reason) > 2000 || strings.ContainsRune(resolution.Reason, 0) {
			return workflowError{400, "У каждого замечания должны быть уникальное решение и основание"}
		}
		seen[resolution.IssueID] = true
		if !map[string]bool{"rule": true, "document": true, "verified": true, "informational": true, "superseded": true}[resolution.Decision] {
			return workflowError{400, "Неизвестное решение замечания"}
		}
		critical := map[string]bool{"unsupported_condition": true, "ambiguous_logic": true, "no_requirements_found": true, "publication_period_ambiguous": true, "mixed_metadata_conditions": true, "document_or_eligibility_ambiguous": true, "analysis_limit": true, "long_block": true, "grade_scale_missing": true, "ambiguous_direction_list": true}[issue.Code]
		if critical && resolution.Decision != "rule" && resolution.Decision != "document" && resolution.Decision != "superseded" {
			return workflowError{400, "Неразобранное обязательное условие нельзя просто исключить: сохраните правило, ручную проверку или требование документа"}
		}
		if resolution.Decision == "rule" || resolution.Decision == "superseded" {
			if len(resolution.RuleIDs) == 0 {
				return workflowError{400, "Свяжите решение с условием"}
			}
			matched := false
			for _, id := range resolution.RuleIDs {
				node := nodes[id]
				if node == nil || node.Source == nil || node.Required == nil || !*node.Required {
					return workflowError{400, "Решение должно ссылаться на обязательный критерий"}
				}
				if resolution.Decision == "superseded" {
					for _, source := range sources {
						if source.Role == "amendment" && source.DocumentID == node.Source.DocumentID {
							matched = true
						}
					}
				} else if issue.Source == nil || (node.Source.DocumentID == issue.Source.DocumentID && node.Source.ExtractionID == issue.Source.ExtractionID && node.Source.FragmentIndex == issue.Source.FragmentIndex) {
					matched = true
				}
			}
			if !matched {
				return workflowError{400, "Условие должно сохранять источник замечания; отмену подтверждает изменение условий"}
			}
		}
		if resolution.Decision == "document" {
			matched := false
			for _, id := range resolution.RuleIDs {
				for _, doc := range docs {
					if doc.ID == id && doc.Required && (issue.Source == nil || (doc.Source.DocumentID == issue.Source.DocumentID && doc.Source.ExtractionID == issue.Source.ExtractionID && doc.Source.FragmentIndex == issue.Source.FragmentIndex)) {
						matched = true
					}
				}
			}
			if !matched {
				return workflowError{400, "Свяжите замечание с обязательным документом и его источником"}
			}
		}
	}
	return nil
}

func (a *App) reviewCompetitionRules(w http.ResponseWriter, r *http.Request) {
	var req competitionReviewRequest
	if !decodeJSONLimit(w, r, &req, 2<<20) {
		return
	}
	if err := validateCompetitionMetadata(&req.Data); err != nil {
		workflowFail(w, err)
		return
	}
	if req.Data.Organizer == "" || req.Data.ThematicDescription == "" {
		fail(w, 400, "Укажите организатора и научную тематику")
		return
	}
	req.Reason = strings.TrimSpace(req.Reason)
	if !req.Acknowledged || !req.DocumentsReviewed || req.Reason == "" || len(req.Reason) > 2000 || strings.ContainsRune(req.Reason, 0) {
		fail(w, 400, "Подтвердите сверку всех источников, перечня документов и укажите основание проверки")
		return
	}
	deadline, err := competitionLocalTime(req.DeadlineLocal, req.DeadlineTimezone)
	if err != nil {
		workflowFail(w, err)
		return
	}
	var opens any
	if req.OpensLocal != "" {
		value, e := competitionLocalTime(req.OpensLocal, req.DeadlineTimezone)
		if e != nil {
			workflowFail(w, e)
			return
		}
		if value.After(deadline) {
			fail(w, 400, "Начало подачи позже окончания")
			return
		}
		opens = value
	}
	if _, err = academicDate(req.EvaluationDate); err != nil {
		workflowFail(w, err)
		return
	}
	if _, err = uuid.Parse(req.ProposalID); err != nil {
		fail(w, 400, "Выберите результат разбора")
		return
	}
	ctx, cancel := context.WithTimeout(r.Context(), 25*time.Second)
	defer cancel()
	tx, err := a.db.Begin(ctx)
	if err != nil {
		serverError(w, err)
		return
	}
	defer tx.Rollback(context.Background())
	if _, err = tx.Exec(ctx, "SELECT pg_advisory_xact_lock(746634)"); err != nil {
		serverError(w, err)
		return
	}
	u := currentUser(r)
	s, err := loadCompetition(ctx, tx, r.PathValue("id"), "", u)
	if err != nil {
		workflowFail(w, err)
		return
	}
	if s.Archived || s.LatestID != req.BaseVersionID {
		fail(w, 409, "Редакция изменилась или конкурс в архиве")
		return
	}
	proposal, err := loadCompetitionProposal(ctx, tx, req.ProposalID)
	if missing(err) {
		fail(w, 404, "Разбор не найден")
		return
	}
	if err != nil {
		serverError(w, err)
		return
	}
	if proposal.ParserVersion != competitionParserVersion {
		fail(w, 409, "Разбор выполнен прежней версией. Запустите повторную обработку редакции.")
		return
	}
	var owner string
	if err = tx.QueryRow(ctx, "SELECT competition_id::text FROM competition_versions WHERE id=$1", proposal.VersionID).Scan(&owner); err != nil {
		serverError(w, err)
		return
	}
	if owner != s.ID {
		fail(w, 400, "Разбор относится к другому конкурсу")
		return
	}
	proofs, err := buildSourceValidator(ctx, tx, s.Version.ID, proposal.Sources)
	if err != nil {
		workflowFail(w, err)
		return
	}
	if req.RequirementItems == nil {
		req.RequirementItems = proposal.RequirementItems
	}
	if err = validateNumberedRequirements(req.RequirementItems, proofs); err != nil {
		workflowFail(w, err)
		return
	}
	nodes, err := validateRequirementTree(&req.Requirements, proofs)
	if err != nil {
		workflowFail(w, err)
		return
	}
	hard := false
	for _, node := range nodes {
		hard = hard || (node.Required != nil && *node.Required)
	}
	if !hard {
		fail(w, 400, "Укажите обязательное правило либо явно подтверждённое отсутствие ограничений")
		return
	}
	if len(req.RequiredDocuments) > 50 {
		fail(w, 400, "Слишком много обязательных документов")
		return
	}
	seen := map[string]bool{}
	for i := range req.RequiredDocuments {
		doc := &req.RequiredDocuments[i]
		doc.Name = strings.TrimSpace(doc.Name)
		if doc.ID == "" || len(doc.ID) > 80 || seen[doc.ID] || doc.Name == "" || utf8.RuneCountInString(doc.Name) > 500 || strings.ContainsRune(doc.Name, 0) {
			fail(w, 400, "Проверьте названия и идентификаторы документов")
			return
		}
		seen[doc.ID] = true
		if err = proofs.validate(&doc.Source); err != nil {
			workflowFail(w, err)
			return
		}
	}
	requiredFields := []string{"title", "organizer", "thematicDescription", "deadlineAt"}
	if req.OpensLocal != "" {
		requiredFields = append(requiredFields, "opensAt")
	}
	if req.BibliometricAdvantage {
		requiredFields = append(requiredFields, "bibliometricAdvantage")
	}
	if len(req.RequiredDocuments) == 0 {
		requiredFields = append(requiredFields, "requiredDocuments")
	}
	for _, key := range requiredFields {
		source, ok := req.MetadataSources[key]
		if !ok {
			fail(w, 400, "Укажите источник поля: "+key)
			return
		}
		if err = proofs.validate(&source); err != nil {
			workflowFail(w, err)
			return
		}
		req.MetadataSources[key] = source
	}
	for key, source := range req.MetadataSources {
		if err = proofs.validate(&source); err != nil {
			workflowFail(w, err)
			return
		}
		req.MetadataSources[key] = source
		if !map[string]bool{"title": true, "organizer": true, "thematicDescription": true, "deadlineAt": true, "opensAt": true, "bibliometricAdvantage": true, "requiredDocuments": true}[key] {
			fail(w, 400, "Неизвестное поле происхождения")
			return
		}
	}
	if err = validateCompetitionResolutions(proposal.Issues, req.Resolutions, nodes, req.RequiredDocuments, proposal.Sources); err != nil {
		workflowFail(w, err)
		return
	}
	versionID := uuid.NewString()
	rules, _ := json.Marshal(req.Requirements)
	items, _ := json.Marshal(req.RequirementItems)
	documents, _ := json.Marshal(req.RequiredDocuments)
	metadataSources, _ := json.Marshal(req.MetadataSources)
	resolutions, _ := json.Marshal(req.Resolutions)
	if req.RequiredDocuments == nil {
		documents = []byte("[]")
	}
	if req.RequirementItems == nil {
		items = []byte("[]")
	}
	_, err = tx.Exec(ctx, `INSERT INTO competition_versions(id,competition_id,version,title,organizer,source_description,thematic_description,deadline_at,deadline_timezone,opens_at,evaluation_date,bibliometric_advantage,requirements,required_documents,unresolved_conditions,created_by,change_reason,requirement_items)
  VALUES($1,$2,$3,$4,$5,$6,$7,$8,$9,$10,$11,$12,$13,$14,'[]',$15,$16,$17)`, versionID, s.ID, s.Version.Version+1, req.Data.Title, req.Data.Organizer, nullString(req.Data.SourceDescription), req.Data.ThematicDescription, deadline, req.DeadlineTimezone, opens, req.EvaluationDate, req.BibliometricAdvantage, rules, documents, u.ID, req.Reason, items)
	if err == nil {
		_, err = tx.Exec(ctx, `INSERT INTO competition_documents(competition_version_id,document_id,role) SELECT $1,document_id,role FROM competition_documents WHERE competition_version_id=$2`, versionID, s.Version.ID)
	}
	if err == nil {
		_, err = tx.Exec(ctx, `INSERT INTO competition_rule_reviews(version_id,competition_id,source_version_id,proposal_id,metadata_sources,resolutions,documents_reviewed,reason,reviewed_by) VALUES($1,$2,$3,$4,$5,$6,true,$7,$8)`, versionID, s.ID, proposal.VersionID, proposal.ID, metadataSources, resolutions, req.Reason, u.ID)
	}
	if err == nil {
		_, err = tx.Exec(ctx, "UPDATE competition_versions SET status='needs_review',reviewed_by=$2,reviewed_at=now() WHERE id=$1", versionID, u.ID)
	}
	if err == nil {
		err = auditCompetition(ctx, tx, u, versionID, "rules_reviewed", req.Reason)
	}
	if err != nil {
		serverError(w, err)
		return
	}
	if err = tx.Commit(ctx); err != nil {
		serverError(w, err)
		return
	}
	writeJSON(w, 201, map[string]any{"id": s.ID, "versionId": versionID, "version": s.Version.Version + 1})
}

func (a *App) publishCompetitionRules(w http.ResponseWriter, r *http.Request) {
	var req struct {
		BaseVersionID string `json:"baseVersionId"`
		Action        string `json:"action"`
		Reason        string `json:"reason"`
		Acknowledged  bool   `json:"acknowledged"`
	}
	if !decodeJSON(w, r, &req) {
		return
	}
	if (req.Action != "publish" && req.Action != "withdraw") || !req.Acknowledged || strings.TrimSpace(req.Reason) == "" || len(req.Reason) > 2000 || strings.ContainsRune(req.Reason, 0) {
		fail(w, 400, "Подтвердите действие и укажите основание до 2000 байт")
		return
	}
	ctx, cancel := context.WithTimeout(r.Context(), 20*time.Second)
	defer cancel()
	tx, err := a.db.Begin(ctx)
	if err != nil {
		serverError(w, err)
		return
	}
	defer tx.Rollback(context.Background())
	if _, err = tx.Exec(ctx, "SELECT pg_advisory_xact_lock(746634)"); err != nil {
		serverError(w, err)
		return
	}
	u := currentUser(r)
	s, err := loadCompetition(ctx, tx, r.PathValue("id"), "", u)
	if err != nil {
		workflowFail(w, err)
		return
	}
	if s.Archived || s.LatestID != req.BaseVersionID {
		fail(w, 409, "Редакция изменилась или конкурс в архиве")
		return
	}
	target := s.Version.ID
	if req.Action == "publish" {
		var reviewed bool
		err = tx.QueryRow(ctx, "SELECT EXISTS(SELECT 1 FROM competition_rule_reviews WHERE version_id=$1)", target).Scan(&reviewed)
		if err != nil {
			serverError(w, err)
			return
		}
		if !reviewed || s.Version.Status != "needs_review" {
			fail(w, 409, "Сначала сохраните проверенные условия редакции")
			return
		}
		var proposalID string
		if err = tx.QueryRow(ctx, "SELECT proposal_id::text FROM competition_rule_reviews WHERE version_id=$1", target).Scan(&proposalID); err != nil {
			serverError(w, err)
			return
		}
		proposal, e := loadCompetitionProposal(ctx, tx, proposalID)
		if e != nil {
			serverError(w, e)
			return
		}
		proofs, e := buildSourceValidator(ctx, tx, target, proposal.Sources)
		if e != nil {
			workflowFail(w, e)
			return
		}
		var rules requirementNode
		if err = json.Unmarshal(s.Version.Requirements, &rules); err != nil {
			serverError(w, err)
			return
		}
		if _, err = validateRequirementTree(&rules, proofs); err != nil {
			workflowFail(w, err)
			return
		}
		if err = validateNumberedRequirements(s.Version.RequirementItems, proofs); err != nil {
			workflowFail(w, err)
			return
		}
		var unavailable bool
		err = tx.QueryRow(ctx, `SELECT EXISTS(SELECT 1 FROM competition_documents cd JOIN recommendation_documents d ON d.id=cd.document_id WHERE cd.competition_version_id=$1 AND d.storage_status<>'ready')`, target).Scan(&unavailable)
		if err != nil {
			serverError(w, err)
			return
		}
		if unavailable {
			fail(w, 409, "Источник недоступен")
			return
		}
		_, err = tx.Exec(ctx, "UPDATE competition_versions SET status='published',reviewed_by=$2,reviewed_at=now() WHERE id=$1", target, u.ID)
		if err == nil {
			_, err = tx.Exec(ctx, "UPDATE competitions SET published_version_id=$2 WHERE id=$1", s.ID, target)
		}
	} else {
		if s.PublishedID == "" {
			fail(w, 409, "Нет активной публикации")
			return
		}
		target = s.PublishedID
		_, err = tx.Exec(ctx, "UPDATE competitions SET published_version_id=NULL WHERE id=$1", s.ID)
		if err == nil {
			_, err = tx.Exec(ctx, "UPDATE competition_versions SET status='withdrawn',reviewed_by=$2,reviewed_at=now() WHERE id=$1", target, u.ID)
		}
	}
	if err == nil {
		err = auditCompetition(ctx, tx, u, target, req.Action, req.Reason)
	}
	if err == nil {
		_, err = tx.Exec(ctx, `UPDATE recommendation_runs SET stale_at=COALESCE(stale_at,now()),stale_reason=COALESCE(stale_reason,'Competition rules changed') WHERE competition_version_id IN(SELECT id FROM competition_versions WHERE competition_id=$1)`, s.ID)
	}
	if err != nil {
		serverError(w, err)
		return
	}
	if err = tx.Commit(ctx); err != nil {
		serverError(w, err)
		return
	}
	w.WriteHeader(204)
}
