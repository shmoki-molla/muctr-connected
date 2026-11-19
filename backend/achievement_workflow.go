package main

import (
	"context"
	"encoding/json"
	"errors"
	"net/http"
	"regexp"
	"strings"
	"time"
	"unicode/utf8"

	"github.com/google/uuid"
	"github.com/jackc/pgx/v5"
)

type achievementData struct {
	Title          string   `json:"title"`
	EventDate      string   `json:"eventDate"`
	Kind           string   `json:"kind"`
	DocumentType   string   `json:"documentType"`
	Authors        []string `json:"authors"`
	DOI            string   `json:"doi"`
	Abstract       string   `json:"abstract"`
	Keywords       []string `json:"keywords"`
	UDC            string   `json:"udc"`
	Venue          string   `json:"venue"`
	VenueCategory  string   `json:"venueCategory"`
	Quartile       *int     `json:"quartile"`
	QuartileYear   *int     `json:"quartileYear"`
	QuartileSource string   `json:"quartileSource"`
	Recipient      string   `json:"recipient"`
	Event          string   `json:"event"`
	Organizer      string   `json:"organizer"`
	Level          string   `json:"level"`
	Result         string   `json:"result"`
}
type achievementVersion struct {
	ID            string          `json:"id"`
	AchievementID string          `json:"achievementId"`
	Version       int             `json:"version"`
	Status        string          `json:"status"`
	Comment       string          `json:"comment"`
	Reason        string          `json:"reason"`
	CreatedAt     time.Time       `json:"createdAt"`
	ReviewedAt    *time.Time      `json:"reviewedAt"`
	ReviewedBy    string          `json:"reviewedBy"`
	Data          achievementData `json:"data"`
}
type achievementState struct {
	DocumentID, StudentID, AchievementID string
	Card                                 *achievementVersion
}
type duplicateCandidate struct {
	AchievementID string `json:"achievementId"`
	VersionID     string `json:"versionId"`
	Title         string `json:"title"`
	Reason        string `json:"reason"`
	Resolved      bool   `json:"resolved"`
}
type workflowError struct {
	status  int
	message string
}

func (e workflowError) Error() string { return e.message }
func workflowFail(w http.ResponseWriter, err error) {
	var e workflowError
	if errors.As(err, &e) {
		fail(w, e.status, e.message)
	} else {
		serverError(w, err)
	}
}

const achievementVersionJSON = `jsonb_build_object('id',v.id,'achievementId',v.achievement_id,'version',v.version,'status',v.status,
 'comment',COALESCE(v.review_comment,''),'reason',v.change_reason,'createdAt',v.created_at,'reviewedAt',v.reviewed_at,'reviewedBy',COALESCE((SELECT email FROM auth_users WHERE id=v.reviewed_by),''),
 'data',jsonb_build_object('title',v.title,'eventDate',COALESCE(v.event_date::text,''),'kind',v.kind,
 'documentType',COALESCE(v.attributes->>'document_type',CASE WHEN v.kind='publication' THEN 'publication' ELSE 'other' END),
 'recipient',COALESCE(v.attributes->>'recipient',''),'event',COALESCE(v.attributes->>'event',''),
 'organizer',COALESCE(v.attributes->>'organizer',''),'level',COALESCE(v.attributes->>'level',''),'result',COALESCE(v.attributes->>'result',''),
 'authors',COALESCE(p.authors,'[]'),'doi',COALESCE(p.doi,''),'abstract',COALESCE(p.abstract,''),'keywords',COALESCE(p.keywords,'[]'),
 'udc',COALESCE(p.udc,''),'venue',COALESCE(p.venue,''),'venueCategory',COALESCE(p.venue_category,''),
 'quartile',p.quartile,'quartileYear',p.quartile_year,'quartileSource',COALESCE(p.quartile_source,'')))`

func loadAchievement(ctx context.Context, tx pgx.Tx, documentID string, u User) (achievementState, error) {
	s := achievementState{DocumentID: documentID}
	if _, err := uuid.Parse(documentID); err != nil {
		return s, workflowError{404, "Документ не найден"}
	}
	err := tx.QueryRow(ctx, `SELECT student_id::text FROM recommendation_documents WHERE id=$1 AND purpose='achievement' AND storage_status='ready'
 AND ($2::boolean OR student_id=$3::uuid)`, documentID, u.Role == "admin", u.StudentID).Scan(&s.StudentID)
	if missing(err) {
		return s, workflowError{404, "Документ не найден"}
	}
	if err != nil {
		return s, err
	}
	err = tx.QueryRow(ctx, `SELECT COALESCE(a.merged_into_id,a.id)::text FROM achievement_document_links l JOIN achievements a ON a.id=l.achievement_id WHERE l.document_id=$1`, documentID).Scan(&s.AchievementID)
	if missing(err) {
		return s, nil
	}
	if err != nil {
		return s, err
	}
	var raw []byte
	err = tx.QueryRow(ctx, `SELECT `+achievementVersionJSON+` FROM achievement_versions v LEFT JOIN publication_details p ON p.achievement_version_id=v.id WHERE v.achievement_id=$1 ORDER BY v.version DESC LIMIT 1`, s.AchievementID).Scan(&raw)
	if err != nil {
		return s, err
	}
	s.Card = &achievementVersion{}
	err = json.Unmarshal(raw, s.Card)
	return s, err
}

func findAchievementDuplicates(ctx context.Context, tx pgx.Tx, s achievementState) ([]duplicateCandidate, error) {
	items := []duplicateCandidate{}
	if s.Card == nil {
		return items, nil
	}
	rows, err := tx.Query(ctx, `SELECT a.id::text,v.id::text,v.title,
 CASE WHEN p.doi IS NOT NULL AND p.doi=$4 THEN 'doi' WHEN EXISTS(
 SELECT 1 FROM achievement_evidence ea JOIN recommendation_documents da ON da.id=ea.document_id
 JOIN achievement_evidence eb ON eb.achievement_version_id=v.id JOIN recommendation_documents db ON db.id=eb.document_id
 WHERE ea.achievement_version_id=$3 AND da.sha256 IS NOT NULL AND da.sha256=db.sha256) THEN 'file' ELSE 'facts' END,
 EXISTS(SELECT 1 FROM achievement_duplicate_decisions dd WHERE dd.version_a_id=LEAST(v.id,$3::uuid) AND dd.version_b_id=GREATEST(v.id,$3::uuid) AND dd.decision='distinct')
 FROM achievements a JOIN LATERAL(SELECT * FROM achievement_versions WHERE achievement_id=a.id ORDER BY version DESC LIMIT 1) v ON true
 LEFT JOIN publication_details p ON p.achievement_version_id=v.id
 WHERE a.student_id=$1 AND a.id<>$2 AND a.merged_into_id IS NULL AND v.status<>'revoked'
 AND NOT EXISTS(SELECT 1 FROM achievement_document_links dl JOIN achievement_document_deletions dd ON dd.document_id=dl.document_id WHERE dl.achievement_id=a.id) AND (
 (p.doi IS NOT NULL AND p.doi=$4 AND $4<>'') OR EXISTS(
 SELECT 1 FROM achievement_evidence ea JOIN recommendation_documents da ON da.id=ea.document_id
 JOIN achievement_evidence eb ON eb.achievement_version_id=v.id JOIN recommendation_documents db ON db.id=eb.document_id
 WHERE ea.achievement_version_id=$3 AND da.sha256 IS NOT NULL AND da.sha256=db.sha256)
 OR (v.kind=$5 AND lower(regexp_replace(trim(v.title),'[[:space:]]+',' ','g'))=lower(regexp_replace(trim($6::text),'[[:space:]]+',' ','g'))
 AND v.event_date=$7::date AND $7::date IS NOT NULL AND (v.kind='publication' OR (COALESCE(v.attributes->>'result','')=$8 AND $8<>''))))
 ORDER BY v.created_at,a.id`, s.StudentID, s.AchievementID, s.Card.ID, s.Card.Data.DOI, s.Card.Data.Kind, s.Card.Data.Title, nullString(s.Card.Data.EventDate), s.Card.Data.Result)
	if err != nil {
		return nil, err
	}
	defer rows.Close()
	for rows.Next() {
		var d duplicateCandidate
		if err = rows.Scan(&d.AchievementID, &d.VersionID, &d.Title, &d.Reason, &d.Resolved); err != nil {
			return nil, err
		}
		items = append(items, d)
	}
	return items, rows.Err()
}
func nullString(s string) any {
	if s == "" {
		return nil
	}
	return s
}

func validateAchievement(d *achievementData, complete bool) error {
	d.Title = strings.TrimSpace(d.Title)
	d.DOI = strings.ToLower(strings.TrimSpace(d.DOI))
	d.DOI = strings.TrimPrefix(strings.TrimPrefix(strings.TrimPrefix(d.DOI, "https://doi.org/"), "http://doi.org/"), "doi:")
	d.DOI = strings.TrimSpace(d.DOI)
	if d.Title == "" || utf8.RuneCountInString(d.Title) > 255 {
		return workflowError{400, "Название: от 1 до 255 символов"}
	}
	if strings.ContainsRune(d.Title, 0) {
		return workflowError{400, "Некорректное название"}
	}
	if !map[string]bool{"publication": true, "academic": true, "olympiad": true, "project": true, "social": true, "sport": true, "other": true}[d.Kind] {
		return workflowError{400, "Выберите вид достижения"}
	}
	if d.DocumentType != "publication" && d.DocumentType != "diploma" && d.DocumentType != "certificate" && d.DocumentType != "other" {
		return workflowError{400, "Выберите тип документа"}
	}
	if (d.Kind == "publication") != (d.DocumentType == "publication") {
		return workflowError{400, "Для публикации выберите соответствующий вид и тип документа"}
	}
	if d.EventDate != "" {
		dt, err := time.Parse("2006-01-02", d.EventDate)
		if err != nil || dt.Year() < 1900 || dt.Year() > time.Now().Year()+1 {
			return workflowError{400, "Проверьте дату достижения"}
		}
		if complete && dt.After(time.Now()) {
			return workflowError{400, "Дата достижения не может быть в будущем"}
		}
	}
	if d.DOI != "" && !regexp.MustCompile(`^10\.\d{4,9}/\S+$`).MatchString(d.DOI) {
		return workflowError{400, "Некорректный DOI"}
	}
	if len(d.Authors) > 100 || len(d.Keywords) > 100 {
		return workflowError{400, "Слишком много авторов или ключевых слов"}
	}
	for _, list := range []*[]string{&d.Authors, &d.Keywords} {
		clean := []string{}
		for _, value := range *list {
			value = strings.TrimSpace(value)
			if utf8.RuneCountInString(value) > 255 || strings.ContainsRune(value, 0) {
				return workflowError{400, "Элемент списка: не более 255 символов"}
			}
			if value != "" {
				clean = append(clean, value)
			}
		}
		*list = clean
	}
	for _, value := range []string{d.DOI, d.Abstract, d.Venue, d.VenueCategory, d.QuartileSource, d.Recipient, d.Event, d.Organizer, d.Level, d.Result, d.UDC} {
		if utf8.RuneCountInString(value) > 10000 || strings.ContainsRune(value, 0) {
			return workflowError{400, "Слишком длинное или некорректное поле"}
		}
	}
	if d.Quartile != nil {
		if *d.Quartile < 1 || *d.Quartile > 4 || d.QuartileYear == nil || *d.QuartileYear < 1900 || *d.QuartileYear > time.Now().Year()+1 || strings.TrimSpace(d.QuartileSource) == "" {
			return workflowError{400, "Укажите квартиль 1–4, год и источник"}
		}
	} else {
		d.QuartileYear = nil
		d.QuartileSource = ""
	}
	if complete {
		if d.EventDate == "" {
			return workflowError{400, "Укажите дату достижения"}
		}
		if d.Kind == "publication" && (len(d.Authors) == 0 || strings.TrimSpace(d.Venue) == "") {
			return workflowError{400, "Укажите авторов и издание"}
		}
		if (d.DocumentType == "diploma" || d.DocumentType == "certificate") && (strings.TrimSpace(d.Recipient) == "" || strings.TrimSpace(d.Event) == "" || strings.TrimSpace(d.Result) == "" || strings.TrimSpace(d.Level) == "") {
			return workflowError{400, "Укажите получателя, мероприятие, результат и уровень"}
		}
	}
	return nil
}

func auditAchievement(ctx context.Context, tx pgx.Tx, u User, versionID, action, reason string, details any) error {
	raw, err := json.Marshal(details)
	if err != nil {
		return err
	}
	_, err = tx.Exec(ctx, `INSERT INTO recommendation_audit_events(actor_id,achievement_version_id,action,reason,details) VALUES($1,$2,$3,$4,$5)`, u.ID, versionID, action, reason, raw)
	return err
}
func staleAchievementResults(ctx context.Context, tx pgx.Tx, studentID string) error {
	_, err := tx.Exec(ctx, `UPDATE recommendation_runs SET stale_at=COALESCE(stale_at,now()),stale_reason=COALESCE(stale_reason,'Achievement changed') WHERE id IN (SELECT run_id FROM recommendation_results WHERE student_id=$1)`, studentID)
	return err
}

func insertAchievementVersion(ctx context.Context, tx pgx.Tx, u User, s achievementState, d achievementData, reason string) (string, error) {
	id := uuid.NewString()
	num := 1
	aid := s.AchievementID
	if aid == "" {
		aid = uuid.NewString()
		if _, err := tx.Exec(ctx, "INSERT INTO achievements(id,student_id,kind) VALUES($1,$2,$3)", aid, s.StudentID, d.Kind); err != nil {
			return "", err
		}
		if _, err := tx.Exec(ctx, "INSERT INTO achievement_document_links(document_id,student_id,achievement_id) VALUES($1,$2,$3)", s.DocumentID, s.StudentID, aid); err != nil {
			return "", err
		}
	} else {
		num = s.Card.Version + 1
	}
	attrs, _ := json.Marshal(map[string]string{"document_type": d.DocumentType, "recipient": d.Recipient, "event": d.Event, "organizer": d.Organizer, "level": d.Level, "result": d.Result})
	provenance, _ := json.Marshal(map[string]string{"method": "manual", "document_id": s.DocumentID, "actor_id": u.ID})
	_, err := tx.Exec(ctx, `INSERT INTO achievement_versions(id,achievement_id,student_id,version,title,event_date,kind,attributes,provenance,created_by,change_reason) VALUES($1,$2,$3,$4,$5,$6,$7,$8,$9,$10,$11)`, id, aid, s.StudentID, num, d.Title, nullString(d.EventDate), d.Kind, attrs, provenance, u.ID, reason)
	if err != nil {
		return "", err
	}
	if d.Kind == "publication" {
		authors, _ := json.Marshal(d.Authors)
		keywords, _ := json.Marshal(d.Keywords)
		_, err = tx.Exec(ctx, `INSERT INTO publication_details(achievement_version_id,authors,doi,abstract,keywords,udc,venue,venue_category,quartile,quartile_year,quartile_source) VALUES($1,$2,$3,$4,$5,$6,$7,$8,$9,$10,$11)`, id, authors, nullString(d.DOI), nullString(d.Abstract), keywords, nullString(d.UDC), nullString(d.Venue), nullString(d.VenueCategory), d.Quartile, d.QuartileYear, nullString(d.QuartileSource))
		if err != nil {
			return "", err
		}
	}
	if s.Card != nil {
		_, err = tx.Exec(ctx, `INSERT INTO achievement_evidence(achievement_version_id,student_id,document_id,source_fragments) SELECT $1,student_id,document_id,source_fragments FROM achievement_evidence WHERE achievement_version_id=$2`, id, s.Card.ID)
	} else {
		_, err = tx.Exec(ctx, `INSERT INTO achievement_evidence(achievement_version_id,student_id,document_id) VALUES($1,$2,$3)`, id, s.StudentID, s.DocumentID)
	}
	if err != nil {
		return "", err
	}
	if err = auditAchievement(ctx, tx, u, id, "version_created", reason, map[string]any{"previousVersionId": func() string {
		if s.Card != nil {
			return s.Card.ID
		}
		return ""
	}()}); err != nil {
		return "", err
	}
	return id, staleAchievementResults(ctx, tx, s.StudentID)
}

func (a *App) achievementCard(w http.ResponseWriter, r *http.Request) {
	ctx, cancel := context.WithTimeout(r.Context(), 10*time.Second)
	defer cancel()
	tx, err := a.db.BeginTx(ctx, pgx.TxOptions{IsoLevel: pgx.RepeatableRead, AccessMode: pgx.ReadOnly})
	if err != nil {
		serverError(w, err)
		return
	}
	defer tx.Rollback(context.Background())
	s, err := loadAchievement(ctx, tx, r.PathValue("id"), currentUser(r))
	if err != nil {
		workflowFail(w, err)
		return
	}
	history := []achievementVersion{}
	duplicates := []duplicateCandidate{}
	if s.Card != nil {
		rows, e := tx.Query(ctx, `SELECT `+achievementVersionJSON+` FROM achievement_versions v LEFT JOIN publication_details p ON p.achievement_version_id=v.id WHERE v.achievement_id=$1 OR v.achievement_id IN (SELECT id FROM achievements WHERE merged_into_id=$1) ORDER BY v.created_at DESC,v.version DESC`, s.AchievementID)
		if e != nil {
			serverError(w, e)
			return
		}
		for rows.Next() {
			var raw []byte
			var v achievementVersion
			if e = rows.Scan(&raw); e == nil {
				e = json.Unmarshal(raw, &v)
			}
			if e != nil {
				break
			}
			history = append(history, v)
		}
		rows.Close()
		if e == nil {
			e = rows.Err()
		}
		if e != nil {
			serverError(w, e)
			return
		}
		duplicates, err = findAchievementDuplicates(ctx, tx, s)
		if err != nil {
			serverError(w, err)
			return
		}
	}
	events := json.RawMessage("[]")
	evidence := json.RawMessage("[]")
	if s.Card != nil {
		err = tx.QueryRow(ctx, `SELECT COALESCE(jsonb_agg(jsonb_build_object('action',e.action,'reason',e.reason,'at',e.created_at,'actor',u.email,'versionId',v.id,'version',v.version,'details',e.details) ORDER BY e.created_at,e.id),'[]'::jsonb)
 FROM recommendation_audit_events e JOIN auth_users u ON u.id=e.actor_id JOIN achievement_versions v ON v.id=e.achievement_version_id
 WHERE v.achievement_id=$1 OR v.achievement_id IN (SELECT id FROM achievements WHERE merged_into_id=$1)`, s.AchievementID).Scan(&events)
		if err == nil {
			err = tx.QueryRow(ctx, `SELECT COALESCE(jsonb_agg(jsonb_build_object('documentId',d.id,'name',d.original_filename,'sources',e.source_fragments) ORDER BY d.created_at,d.id),'[]'::jsonb)
 FROM achievement_evidence e JOIN recommendation_documents d ON d.id=e.document_id WHERE e.achievement_version_id=$1`, s.Card.ID).Scan(&evidence)
		}
		if err != nil {
			serverError(w, err)
			return
		}
	}
	writeJSON(w, 200, map[string]any{"card": s.Card, "history": history, "duplicates": duplicates, "events": events, "evidence": evidence})
}

func (a *App) saveAchievementCard(w http.ResponseWriter, r *http.Request) {
	var req struct {
		BaseVersionID string          `json:"baseVersionId"`
		Reason        string          `json:"reason"`
		Data          achievementData `json:"data"`
	}
	if !decodeJSON(w, r, &req) {
		return
	}
	if err := validateAchievement(&req.Data, false); err != nil {
		workflowFail(w, err)
		return
	}
	req.Reason = strings.TrimSpace(req.Reason)
	if req.Reason == "" || len(req.Reason) > 2000 || strings.ContainsRune(req.Reason, 0) {
		fail(w, 400, "Укажите причину изменения до 2000 байт")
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
	if _, err = tx.Exec(ctx, "SELECT pg_advisory_xact_lock(746633)"); err != nil {
		serverError(w, err)
		return
	}
	u := currentUser(r)
	s, err := loadAchievement(ctx, tx, r.PathValue("id"), u)
	if err != nil {
		workflowFail(w, err)
		return
	}
	if (s.Card == nil && req.BaseVersionID != "") || (s.Card != nil && (s.Card.ID != req.BaseVersionID || s.Card.Status == "pending_review")) {
		fail(w, 409, "Карточка изменилась или находится на проверке. Обновите данные.")
		return
	}
	var active bool
	err = tx.QueryRow(ctx, "SELECT EXISTS(SELECT 1 FROM processing_jobs WHERE document_id=$1 AND status IN ('queued','running'))", s.DocumentID).Scan(&active)
	if err != nil {
		serverError(w, err)
		return
	}
	if active {
		fail(w, 409, "Дождитесь окончания обработки документа")
		return
	}
	id, err := insertAchievementVersion(ctx, tx, u, s, req.Data, req.Reason)
	if err != nil {
		workflowFail(w, err)
		return
	}
	if err = tx.Commit(ctx); err != nil {
		serverError(w, err)
		return
	}
	writeJSON(w, 201, map[string]string{"versionId": id})
}

func (a *App) actOnAchievement(w http.ResponseWriter, r *http.Request) {
	var req struct {
		VersionID       string `json:"versionId"`
		Action          string `json:"action"`
		Comment         string `json:"comment"`
		Acknowledged    bool   `json:"acknowledged"`
		TargetVersionID string `json:"targetVersionId"`
	}
	if !decodeJSON(w, r, &req) {
		return
	}
	u := currentUser(r)
	if (req.Action == "submit" && u.Role != "student") || (req.Action != "submit" && u.Role != "admin") {
		fail(w, 403, "Недостаточно прав")
		return
	}
	if !map[string]bool{"submit": true, "confirm": true, "return": true, "reject": true, "revoke": true, "distinct": true, "merge": true}[req.Action] {
		fail(w, 400, "Неизвестное действие")
		return
	}
	req.Comment = strings.TrimSpace(req.Comment)
	if len(req.Comment) > 2000 || strings.ContainsRune(req.Comment, 0) || (req.Action != "submit" && req.Comment == "") {
		fail(w, 400, "Укажите комментарий до 2000 байт")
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
	if _, err = tx.Exec(ctx, "SELECT pg_advisory_xact_lock(746633)"); err != nil {
		serverError(w, err)
		return
	}
	s, err := loadAchievement(ctx, tx, r.PathValue("id"), u)
	if err != nil {
		workflowFail(w, err)
		return
	}
	if s.Card == nil || s.Card.ID != req.VersionID {
		fail(w, 409, "Версия изменилась. Обновите карточку.")
		return
	}
	if req.Action == "distinct" || req.Action == "merge" {
		err = resolveAchievementDuplicate(ctx, tx, u, s, req.TargetVersionID, req.Action, req.Comment)
	} else {
		status := map[string]string{"submit": "pending_review", "confirm": "confirmed", "return": "needs_changes", "reject": "rejected", "revoke": "revoked"}[req.Action]
		valid := (req.Action == "submit" && s.Card.Status == "draft") || ((req.Action == "confirm" || req.Action == "return" || req.Action == "reject") && s.Card.Status == "pending_review") || (req.Action == "revoke" && s.Card.Status == "confirmed")
		if !valid {
			err = workflowError{409, "Действие недоступно в текущем состоянии"}
		} else if req.Action == "submit" || req.Action == "confirm" {
			err = validateAchievement(&s.Card.Data, true)
		}
		if err == nil && req.Action == "confirm" {
			if !req.Acknowledged {
				err = workflowError{400, "Подтвердите проверку сведений и принадлежности документа"}
			} else {
				var candidates []duplicateCandidate
				candidates, err = findAchievementDuplicates(ctx, tx, s)
				for _, d := range candidates {
					if err == nil && !d.Resolved {
						err = workflowError{409, "Сначала разберите возможные дубли"}
					}
				}
			}
		}
		if err == nil {
			var reviewer any
			var reviewedAt any
			if req.Action != "submit" {
				reviewer = u.ID
				reviewedAt = time.Now()
			}
			_, err = tx.Exec(ctx, "UPDATE achievement_versions SET status=$2,reviewed_by=$3,reviewed_at=$4,review_comment=$5 WHERE id=$1", s.Card.ID, status, reviewer, reviewedAt, req.Comment)
		}
		if err == nil {
			err = auditAchievement(ctx, tx, u, s.Card.ID, req.Action, req.Comment, map[string]string{"from": s.Card.Status, "to": status})
		}
	}
	if err == nil {
		err = staleAchievementResults(ctx, tx, s.StudentID)
	}
	if err != nil {
		workflowFail(w, err)
		return
	}
	if err = tx.Commit(ctx); err != nil {
		serverError(w, err)
		return
	}
	w.WriteHeader(204)
}

func resolveAchievementDuplicate(ctx context.Context, tx pgx.Tx, u User, s achievementState, targetID, action, reason string) error {
	candidates, err := findAchievementDuplicates(ctx, tx, s)
	if err != nil {
		return err
	}
	var target *duplicateCandidate
	for i := range candidates {
		if candidates[i].VersionID == targetID {
			target = &candidates[i]
		}
	}
	if target == nil {
		return workflowError{409, "Дубль или его версия изменились"}
	}
	if target.Resolved {
		return workflowError{409, "Эти версии уже отмечены как разные достижения"}
	}
	_, err = tx.Exec(ctx, `INSERT INTO achievement_duplicate_decisions(version_a_id,version_b_id,student_id,decision,reviewed_by,reason)
 VALUES(LEAST($1::uuid,$2::uuid),GREATEST($1::uuid,$2::uuid),$3,$4,$5,$6)`, s.Card.ID, targetID, s.StudentID, map[string]string{"distinct": "distinct", "merge": "merged"}[action], u.ID, reason)
	if err != nil {
		return err
	}
	if action == "merge" {
		var raw []byte
		err = tx.QueryRow(ctx, `SELECT `+achievementVersionJSON+` FROM achievement_versions v LEFT JOIN publication_details p ON p.achievement_version_id=v.id WHERE v.id=$1`, targetID).Scan(&raw)
		if err != nil {
			return err
		}
		var targetVersion achievementVersion
		if err = json.Unmarshal(raw, &targetVersion); err != nil {
			return err
		}
		if targetVersion.Status == "pending_review" {
			return workflowError{409, "Верните целевую карточку с проверки перед объединением"}
		}
		targetState := achievementState{DocumentID: s.DocumentID, StudentID: s.StudentID, AchievementID: target.AchievementID, Card: &targetVersion}
		newID, e := insertAchievementVersion(ctx, tx, u, targetState, targetVersion.Data, "Объединение: "+reason)
		if e != nil {
			return e
		}
		_, err = tx.Exec(ctx, `INSERT INTO achievement_evidence(achievement_version_id,student_id,document_id,source_fragments)
 SELECT $1,student_id,document_id,source_fragments FROM achievement_evidence WHERE achievement_version_id=$2 ON CONFLICT DO NOTHING`, newID, s.Card.ID)
		if err != nil {
			return err
		}
		if s.Card.Status == "confirmed" {
			_, err = tx.Exec(ctx, "UPDATE achievement_versions SET status='revoked',reviewed_by=$2,reviewed_at=now(),review_comment=$3 WHERE id=$1", s.Card.ID, u.ID, "Объединение: "+reason)
			if err != nil {
				return err
			}
		}
		_, err = tx.Exec(ctx, "UPDATE achievements SET merged_into_id=$2 WHERE id=$1 OR merged_into_id=$1", s.AchievementID, target.AchievementID)
		if err != nil {
			return err
		}
	}
	return auditAchievement(ctx, tx, u, s.Card.ID, action, reason, map[string]string{"targetVersionId": targetID})
}
