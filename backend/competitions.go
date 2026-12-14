package main

import (
	"context"
	"crypto/sha256"
	"encoding/hex"
	"encoding/json"
	"errors"
	"io"
	"net/http"
	"path/filepath"
	"strings"
	"time"
	"unicode/utf8"

	"github.com/google/uuid"
	"github.com/jackc/pgx/v5"
	"github.com/minio/minio-go/v7"
)

type competitionMetadata struct {
	Title               string `json:"title"`
	Organizer           string `json:"organizer"`
	SourceDescription   string `json:"sourceDescription"`
	ThematicDescription string `json:"thematicDescription"`
}
type competitionVersion struct {
	OpensAt               *time.Time            `json:"opensAt"`
	EvaluationDate        *string               `json:"evaluationDate"`
	BibliometricAdvantage bool                  `json:"bibliometricAdvantage"`
	ID                    string                `json:"id"`
	CompetitionID         string                `json:"competitionId"`
	Version               int                   `json:"version"`
	Status                string                `json:"status"`
	Reason                string                `json:"reason"`
	CreatedAt             time.Time             `json:"createdAt"`
	Data                  competitionMetadata   `json:"data"`
	DeadlineAt            *time.Time            `json:"deadlineAt"`
	DeadlineTimezone      string                `json:"deadlineTimezone"`
	Requirements          json.RawMessage       `json:"requirements"`
	RequirementItems      []numberedRequirement `json:"requirementItems"`
	RequiredDocuments     json.RawMessage       `json:"requiredDocuments"`
	UnresolvedConditions  json.RawMessage       `json:"unresolvedConditions"`
}
type competitionState struct {
	ID          string
	Archived    bool
	PublishedID string
	LatestID    string
	Version     competitionVersion
}
type competitionFile struct {
	ID       string          `json:"id"`
	Name     string          `json:"name"`
	Role     string          `json:"role"`
	Size     int64           `json:"size"`
	SHA256   string          `json:"sha256"`
	Status   string          `json:"status"`
	Error    string          `json:"error"`
	Warnings json.RawMessage `json:"warnings"`
}

const competitionVersionJSON = `jsonb_build_object('id',v.id,'competitionId',v.competition_id,'version',v.version,'status',v.status,'reason',v.change_reason,'createdAt',v.created_at,
 'data',jsonb_build_object('title',v.title,'organizer',COALESCE(v.organizer,''),'sourceDescription',COALESCE(v.source_description,''),'thematicDescription',COALESCE(v.thematic_description,'')),
 'opensAt',v.opens_at,'evaluationDate',v.evaluation_date,'bibliometricAdvantage',v.bibliometric_advantage,'deadlineAt',v.deadline_at,'deadlineTimezone',COALESCE(v.deadline_timezone,''),'requirements',v.requirements,'requirementItems',v.requirement_items,'requiredDocuments',v.required_documents,'unresolvedConditions',v.unresolved_conditions)`

func validateCompetitionMetadata(d *competitionMetadata) error {
	for _, field := range []struct {
		value *string
		limit int
	}{{&d.Title, 255}, {&d.Organizer, 255}, {&d.SourceDescription, 2000}, {&d.ThematicDescription, 10000}} {
		*field.value = strings.TrimSpace(*field.value)
		if utf8.RuneCountInString(*field.value) > field.limit || strings.ContainsRune(*field.value, 0) {
			return workflowError{400, "Некорректное или слишком длинное поле конкурса"}
		}
	}
	if d.Title == "" {
		return workflowError{400, "Укажите название конкурса"}
	}
	return nil
}
func loadCompetition(ctx context.Context, tx pgx.Tx, id, version string, u User) (competitionState, error) {
	s := competitionState{ID: id}
	if _, err := uuid.Parse(id); err != nil {
		return s, workflowError{404, "Конкурс не найден"}
	}
	err := tx.QueryRow(ctx, "SELECT archived_at IS NOT NULL,COALESCE(published_version_id::text,'') FROM competitions WHERE id=$1 AND NOT EXISTS(SELECT 1 FROM competition_deletions WHERE competition_id=$1)", id).Scan(&s.Archived, &s.PublishedID)
	if missing(err) {
		return s, workflowError{404, "Конкурс не найден"}
	}
	if err != nil {
		return s, err
	}
	if u.Role != "admin" && (s.Archived || s.PublishedID == "" || (version != "" && version != s.PublishedID)) {
		return s, workflowError{404, "Конкурс не найден"}
	}
	if u.Role == "admin" {
		err = tx.QueryRow(ctx, "SELECT id::text FROM competition_versions WHERE competition_id=$1 ORDER BY version DESC LIMIT 1", id).Scan(&s.LatestID)
		if err != nil {
			return s, err
		}
		if version == "" {
			version = s.LatestID
		}
	} else {
		s.LatestID = s.PublishedID
		version = s.PublishedID
	}
	if _, err = uuid.Parse(version); err != nil {
		return s, workflowError{404, "Редакция не найдена"}
	}
	var raw []byte
	err = tx.QueryRow(ctx, `SELECT `+competitionVersionJSON+` FROM competition_versions v WHERE v.id=$1 AND v.competition_id=$2`, version, id).Scan(&raw)
	if missing(err) {
		return s, workflowError{404, "Редакция не найдена"}
	}
	if err != nil {
		return s, err
	}
	err = json.Unmarshal(raw, &s.Version)
	if err == nil && u.Role != "admin" && s.Version.Status != "published" {
		return s, workflowError{404, "Конкурс не найден"}
	}
	return s, err
}
func competitionFiles(ctx context.Context, tx pgx.Tx, versionID string) ([]competitionFile, error) {
	rows, err := tx.Query(ctx, `SELECT d.id::text,d.original_filename,cd.role,d.file_size,COALESCE(d.sha256,''),COALESCE(j.status,'not_queued'),COALESCE(j.last_error,''),COALESCE(e.warnings,'[]'::jsonb)
 FROM competition_documents cd JOIN recommendation_documents d ON d.id=cd.document_id
 LEFT JOIN LATERAL(SELECT status,last_error FROM processing_jobs WHERE document_id=d.id AND kind='extract_document' ORDER BY created_at DESC,id DESC LIMIT 1)j ON true
 LEFT JOIN LATERAL(SELECT warnings FROM document_extractions WHERE document_id=d.id ORDER BY created_at DESC,id DESC LIMIT 1)e ON true
 WHERE cd.competition_version_id=$1 ORDER BY CASE cd.role WHEN 'regulations' THEN 0 WHEN 'amendment' THEN 1 ELSE 2 END,d.created_at,d.id`, versionID)
	if err != nil {
		return nil, err
	}
	defer rows.Close()
	items := []competitionFile{}
	for rows.Next() {
		var d competitionFile
		if err = rows.Scan(&d.ID, &d.Name, &d.Role, &d.Size, &d.SHA256, &d.Status, &d.Error, &d.Warnings); err != nil {
			return nil, err
		}
		items = append(items, d)
	}
	return items, rows.Err()
}
func auditCompetition(ctx context.Context, tx pgx.Tx, u User, versionID, action, reason string) error {
	_, err := tx.Exec(ctx, `INSERT INTO recommendation_audit_events(actor_id,competition_version_id,action,reason) VALUES($1,$2,$3,$4)`, u.ID, versionID, action, reason)
	return err
}
func insertCompetitionVersion(ctx context.Context, tx pgx.Tx, u User, id string, number int, d competitionMetadata, reason string, files []competitionFile) (string, error) {
	if len(files) < 1 || len(files) > 20 {
		return "", workflowError{400, "Редакция должна содержать от 1 до 20 файлов"}
	}
	regulations := 0
	seen := map[string]bool{}
	for _, file := range files {
		if file.Role == "regulations" {
			regulations++
		}
		if seen[file.ID] {
			return "", workflowError{400, "Повторный документ"}
		}
		seen[file.ID] = true
	}
	if regulations != 1 {
		return "", workflowError{400, "Нужно ровно одно положение конкурса"}
	}
	versionID := uuid.NewString()
	_, err := tx.Exec(ctx, `INSERT INTO competition_versions(id,competition_id,version,title,organizer,source_description,thematic_description,created_by,change_reason,unresolved_conditions)
 VALUES($1,$2,$3,$4,$5,$6,$7,$8,$9,'[{"code":"requirements_not_reviewed"}]')`, versionID, id, number, d.Title, nullString(d.Organizer), nullString(d.SourceDescription), nullString(d.ThematicDescription), u.ID, reason)
	if err != nil {
		return "", err
	}
	for _, file := range files {
		if _, err = tx.Exec(ctx, "INSERT INTO competition_documents(competition_version_id,document_id,role) VALUES($1,$2,$3)", versionID, file.ID, file.Role); err != nil {
			return "", err
		}
	}
	if err = auditCompetition(ctx, tx, u, versionID, "version_created", reason); err != nil {
		return "", err
	}
	return versionID, queueCompetitionExtraction(ctx, tx, versionID)
}

func (a *App) competitions(w http.ResponseWriter, r *http.Request) {
	ctx, cancel := context.WithTimeout(r.Context(), 10*time.Second)
	defer cancel()
	admin := currentUser(r).Role == "admin"
	rows, err := a.db.Query(ctx, `SELECT c.id::text,`+competitionVersionJSON+`,c.archived_at IS NOT NULL,
 EXISTS(SELECT 1 FROM competition_documents cd JOIN processing_jobs j ON j.document_id=cd.document_id WHERE cd.competition_version_id=v.id AND (j.kind='extract_document' OR (j.kind='extract_competition' AND j.competition_version_id=v.id)) AND j.status IN ('queued','running'))
 FROM competitions c JOIN LATERAL(SELECT * FROM competition_versions WHERE competition_id=c.id AND ($1::boolean OR (id=c.published_version_id AND status='published')) ORDER BY version DESC LIMIT 1)v ON true
 WHERE NOT EXISTS(SELECT 1 FROM competition_deletions deleted WHERE deleted.competition_id=c.id) AND (c.archived_at IS NULL OR ($1::boolean AND $2::boolean)) ORDER BY c.created_at DESC,c.id LIMIT 100`, admin, r.URL.Query().Get("includeArchived") == "true")
	if err != nil {
		serverError(w, err)
		return
	}
	defer rows.Close()
	type item struct {
		ID         string             `json:"id"`
		Version    competitionVersion `json:"version"`
		Archived   bool               `json:"archived"`
		Processing bool               `json:"processing"`
	}
	items := []item{}
	for rows.Next() {
		var d item
		var raw []byte
		if err = rows.Scan(&d.ID, &raw, &d.Archived, &d.Processing); err == nil {
			err = json.Unmarshal(raw, &d.Version)
		}
		if err != nil {
			serverError(w, err)
			return
		}
		items = append(items, d)
	}
	if err = rows.Err(); err != nil {
		serverError(w, err)
		return
	}
	writeJSON(w, 200, items)
}
func (a *App) competitionDetail(w http.ResponseWriter, r *http.Request) {
	ctx, cancel := context.WithTimeout(r.Context(), 15*time.Second)
	defer cancel()
	tx, err := a.db.BeginTx(ctx, pgx.TxOptions{IsoLevel: pgx.RepeatableRead, AccessMode: pgx.ReadOnly})
	if err != nil {
		serverError(w, err)
		return
	}
	defer tx.Rollback(context.Background())
	u := currentUser(r)
	s, err := loadCompetition(ctx, tx, r.PathValue("id"), r.URL.Query().Get("version"), u)
	if err != nil {
		workflowFail(w, err)
		return
	}
	files, err := competitionFiles(ctx, tx, s.Version.ID)
	if err != nil {
		serverError(w, err)
		return
	}
	history := []competitionVersion{s.Version}
	events := json.RawMessage("[]")
	if u.Role == "admin" {
		rows, e := tx.Query(ctx, `SELECT `+competitionVersionJSON+` FROM competition_versions v WHERE v.competition_id=$1 ORDER BY version DESC`, s.ID)
		if e != nil {
			serverError(w, e)
			return
		}
		history = []competitionVersion{}
		for rows.Next() {
			var raw []byte
			var v competitionVersion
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
		err = tx.QueryRow(ctx, `SELECT COALESCE(jsonb_agg(jsonb_build_object('action',e.action,'reason',e.reason,'at',e.created_at,'actor',u.email,'version',v.version) ORDER BY e.created_at,e.id),'[]'::jsonb)
   FROM recommendation_audit_events e JOIN auth_users u ON u.id=e.actor_id JOIN competition_versions v ON v.id=e.competition_version_id WHERE v.competition_id=$1`, s.ID).Scan(&events)
		if err != nil {
			serverError(w, err)
			return
		}
	}
	writeJSON(w, 200, map[string]any{"id": s.ID, "version": s.Version, "latestVersionId": s.LatestID, "publishedVersionId": func() string {
		if u.Role == "admin" {
			return s.PublishedID
		}
		return s.Version.ID
	}(), "archived": s.Archived, "documents": files, "history": history, "events": events})
}

func (a *App) uploadCompetition(w http.ResponseWriter, r *http.Request) {
	r.Body = http.MaxBytesReader(w, r.Body, maxUploadBytes+(1<<20))
	if err := r.ParseMultipartForm(1 << 20); err != nil {
		if r.MultipartForm != nil {
			defer r.MultipartForm.RemoveAll()
		}
		var limit *http.MaxBytesError
		if errors.As(err, &limit) {
			fail(w, 413, "Файл слишком большой. Максимум 25 МБ")
		} else {
			fail(w, 400, "Не удалось прочитать форму")
		}
		return
	}
	defer r.MultipartForm.RemoveAll()
	rootID := r.PathValue("id")
	newCompetition := rootID == ""
	allowed := map[string]bool{"baseVersionId": true, "role": true, "reason": true}
	if newCompetition {
		allowed = map[string]bool{"title": true, "organizer": true, "sourceDescription": true, "thematicDescription": true}
	}
	for key, values := range r.MultipartForm.Value {
		if !allowed[key] || len(values) != 1 {
			fail(w, 400, "Неизвестные или повторяющиеся поля формы")
			return
		}
	}
	if len(r.MultipartForm.File) != 1 || len(r.MultipartForm.File["file"]) != 1 {
		fail(w, 400, "Выберите один файл")
		return
	}
	file, header, err := r.FormFile("file")
	if err != nil {
		fail(w, 400, "Выберите файл")
		return
	}
	defer file.Close()
	if header.Size <= 0 || header.Size > maxUploadBytes {
		fail(w, 413, "Размер файла должен быть от 1 байта до 25 МБ")
		return
	}
	name := safeFilename(header.Filename)
	if name == "" || utf8.RuneCountInString(name) > 255 {
		fail(w, 400, "Имя файла: до 255 символов")
		return
	}
	ext := strings.ToLower(filepath.Ext(name))
	if ext != ".pdf" && ext != ".docx" && ext != ".jpg" && ext != ".jpeg" && ext != ".png" {
		fail(w, 415, "Доступны PDF, DOCX, JPG и PNG")
		return
	}
	contentType, err := validateFile(file, header.Size, name)
	if err != nil {
		fail(w, 415, err.Error())
		return
	}
	hash := sha256.New()
	if _, err = io.Copy(hash, file); err != nil {
		serverError(w, err)
		return
	}
	if _, err = file.Seek(0, io.SeekStart); err != nil {
		serverError(w, err)
		return
	}
	digest := hex.EncodeToString(hash.Sum(nil))
	data := competitionMetadata{Title: r.FormValue("title"), Organizer: r.FormValue("organizer"), SourceDescription: r.FormValue("sourceDescription"), ThematicDescription: r.FormValue("thematicDescription")}
	role, reason := "regulations", "Загружено положение конкурса"
	if newCompetition {
		if strings.TrimSpace(data.Title) == "" {
			data.Title = name
		}
		if strings.TrimSpace(data.SourceDescription) == "" {
			data.SourceDescription = name
		}
		if err = validateCompetitionMetadata(&data); err != nil {
			workflowFail(w, err)
			return
		}
	} else {
		role = r.FormValue("role")
		reason = strings.TrimSpace(r.FormValue("reason"))
		if !map[string]bool{"regulations": true, "appendix": true, "amendment": true, "application_template": true}[role] || reason == "" || len(reason) > 2000 || strings.ContainsRune(reason, 0) {
			fail(w, 400, "Укажите назначение файла и причину до 2000 байт")
			return
		}
		if _, err = uuid.Parse(rootID); err != nil {
			fail(w, 404, "Конкурс не найден")
			return
		}
		if _, err = uuid.Parse(r.FormValue("baseVersionId")); err != nil {
			fail(w, 409, "Обновите редакцию конкурса")
			return
		}
	}
	ctx, cancel := context.WithTimeout(r.Context(), 2*time.Minute)
	defer cancel()
	u := currentUser(r)
	documentID := uuid.NewString()
	key := "competition-documents/" + documentID + ext
	_, err = a.db.Exec(ctx, `INSERT INTO recommendation_documents(id,uploaded_by,purpose,original_filename,s3_bucket_name,s3_object_key,file_size,mime_type,sha256) VALUES($1,$2,'competition',$3,$4,$5,$6,$7,$8)`, documentID, u.ID, name, a.bucket, key, header.Size, contentType, digest)
	if err != nil {
		serverError(w, err)
		return
	}
	cleanup := true
	defer func() {
		if cleanup {
			a.cleanupPendingCompetitionDocument(documentID, key)
		}
	}()
	if _, err = a.storage.PutObject(ctx, a.bucket, key, file, header.Size, minio.PutObjectOptions{ContentType: contentType}); err != nil {
		serverError(w, err)
		return
	}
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
	files := []competitionFile{}
	number := 1
	if newCompetition {
		rootID = uuid.NewString()
		_, err = tx.Exec(ctx, "INSERT INTO competitions(id,created_by) VALUES($1,$2)", rootID, u.ID)
		if err != nil {
			serverError(w, err)
			return
		}
	} else {
		s, e := loadCompetition(ctx, tx, rootID, "", u)
		if e != nil {
			workflowFail(w, e)
			return
		}
		if s.Archived || s.LatestID != r.FormValue("baseVersionId") {
			fail(w, 409, "Конкурс в архиве или редакция изменилась. Обновите данные.")
			return
		}
		data = s.Version.Data
		number = s.Version.Version + 1
		previous, e := competitionFiles(ctx, tx, s.Version.ID)
		if e != nil {
			serverError(w, e)
			return
		}
		for _, source := range previous {
			if source.SHA256 == digest {
				fail(w, 409, "Этот файл уже прикреплён к редакции")
				return
			}
		}
		if role != "regulations" {
			files = previous
		} else {
			data.SourceDescription = name
			data.ThematicDescription = ""
		}
	}
	files = append(files, competitionFile{ID: documentID, Name: name, Role: role, SHA256: digest})
	if len(files) > 20 {
		fail(w, 400, "Допустимо не более 20 документов в редакции")
		return
	}
	if _, err = tx.Exec(ctx, "UPDATE recommendation_documents SET storage_status='ready' WHERE id=$1", documentID); err != nil {
		serverError(w, err)
		return
	}
	versionID, err := insertCompetitionVersion(ctx, tx, u, rootID, number, data, reason, files)
	if err != nil {
		workflowFail(w, err)
		return
	}
	extractor := "document-text-v1:" + env("OCR_LANG", "rus+eng")
	payload, _ := json.Marshal(map[string]string{"extractor_version": extractor})
	_, err = tx.Exec(ctx, `INSERT INTO processing_jobs(kind,document_id,competition_version_id,idempotency_key,payload) VALUES('extract_document',$1,$2,$3,$4) ON CONFLICT(idempotency_key) DO NOTHING`, documentID, versionID, "extract_document:"+documentID+":"+extractor, payload)
	if err != nil {
		serverError(w, err)
		return
	}
	cleanup = false // A lost commit acknowledgement must not delete a possibly committed source.
	if err = tx.Commit(ctx); err != nil {
		fail(w, 503, "Не удалось подтвердить загрузку. Обновите каталог перед повторной попыткой.")
		return
	}
	writeJSON(w, 202, map[string]any{"id": rootID, "versionId": versionID, "version": number, "documentId": documentID, "status": "queued"})
}
func (a *App) cleanupPendingCompetitionDocument(id, key string) {
	ctx, cancel := context.WithTimeout(context.Background(), 15*time.Second)
	defer cancel()
	if err := a.storage.RemoveObject(ctx, a.bucket, key, minio.RemoveObjectOptions{}); err == nil {
		_, _ = a.db.Exec(ctx, "DELETE FROM recommendation_documents WHERE id=$1 AND storage_status='pending'", id)
	}
}

func (a *App) saveCompetitionVersion(w http.ResponseWriter, r *http.Request) {
	var req struct {
		BaseVersionID string              `json:"baseVersionId"`
		Reason        string              `json:"reason"`
		Data          competitionMetadata `json:"data"`
		DocumentIDs   *[]string           `json:"documentIds"`
	}
	if !decodeJSONLimit(w, r, &req, 64<<10) {
		return
	}
	if err := validateCompetitionMetadata(&req.Data); err != nil {
		workflowFail(w, err)
		return
	}
	req.Reason = strings.TrimSpace(req.Reason)
	if req.Reason == "" || len(req.Reason) > 2000 || strings.ContainsRune(req.Reason, 0) {
		fail(w, 400, "Укажите причину до 2000 байт")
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
		fail(w, 409, "Конкурс в архиве или редакция изменилась")
		return
	}
	files, err := competitionFiles(ctx, tx, s.Version.ID)
	if err != nil {
		serverError(w, err)
		return
	}
	if req.DocumentIDs != nil {
		selected := []competitionFile{}
		for _, id := range *req.DocumentIDs {
			found := false
			for _, file := range files {
				if file.ID == id {
					selected = append(selected, file)
					found = true
					break
				}
			}
			if !found {
				fail(w, 400, "Можно сохранить только документы текущей редакции")
				return
			}
		}
		files = selected
	}
	id, err := insertCompetitionVersion(ctx, tx, u, s.ID, s.Version.Version+1, req.Data, req.Reason, files)
	if err != nil {
		workflowFail(w, err)
		return
	}
	if err = tx.Commit(ctx); err != nil {
		serverError(w, err)
		return
	}
	writeJSON(w, 201, map[string]any{"id": s.ID, "versionId": id, "version": s.Version.Version + 1})
}

func (a *App) actOnCompetition(w http.ResponseWriter, r *http.Request) {
	var req struct {
		BaseVersionID string `json:"baseVersionId"`
		Action        string `json:"action"`
		Reason        string `json:"reason"`
	}
	if !decodeJSON(w, r, &req) {
		return
	}
	req.Reason = strings.TrimSpace(req.Reason)
	if (req.Action != "archive" && req.Action != "unarchive") || req.Reason == "" || len(req.Reason) > 2000 || strings.ContainsRune(req.Reason, 0) {
		fail(w, 400, "Укажите действие и причину до 2000 байт")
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
	if s.LatestID != req.BaseVersionID || (s.Archived == (req.Action == "archive")) {
		fail(w, 409, "Состояние конкурса изменилось. Обновите данные.")
		return
	}
	var archived any
	if req.Action == "archive" {
		archived = time.Now()
	}
	_, err = tx.Exec(ctx, "UPDATE competitions SET archived_at=$2 WHERE id=$1", s.ID, archived)
	if err == nil {
		err = auditCompetition(ctx, tx, u, s.Version.ID, req.Action, req.Reason)
	}
	if err == nil {
		_, err = tx.Exec(ctx, `UPDATE recommendation_runs SET stale_at=COALESCE(stale_at,now()),stale_reason=COALESCE(stale_reason,'Competition visibility changed') WHERE competition_version_id IN(SELECT id FROM competition_versions WHERE competition_id=$1)`, s.ID)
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

func (a *App) competitionSource(w http.ResponseWriter, r *http.Request) {
	ctx, cancel := context.WithTimeout(r.Context(), 2*time.Minute)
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
	documentID := r.PathValue("documentId")
	if _, err = uuid.Parse(documentID); err != nil {
		fail(w, 404, "Документ не найден")
		return
	}
	var bucket, key, name, contentType string
	err = tx.QueryRow(ctx, `SELECT d.s3_bucket_name,d.s3_object_key,d.original_filename,d.mime_type FROM competition_documents cd JOIN recommendation_documents d ON d.id=cd.document_id
 WHERE cd.competition_version_id=$1 AND d.id=$2 AND d.purpose='competition' AND d.storage_status='ready'`, s.Version.ID, documentID).Scan(&bucket, &key, &name, &contentType)
	if missing(err) {
		fail(w, 404, "Документ не найден")
		return
	}
	if err != nil {
		serverError(w, err)
		return
	}
	if strings.HasSuffix(r.URL.Path, "/download") {
		a.writeStoredDocument(ctx, w, bucket, key, name, contentType)
		return
	}
	var text, extractionID, extractor, status, errorText string
	var fragments, warnings json.RawMessage
	err = tx.QueryRow(ctx, `SELECT COALESCE(e.id::text,''),COALESCE(e.extractor_version,''),COALESCE(e.text_content,''),COALESCE(e.fragments,'[]'::jsonb),COALESCE(e.warnings,'[]'::jsonb),COALESCE(j.status,'not_queued'),COALESCE(j.last_error,'')
 FROM recommendation_documents d LEFT JOIN LATERAL(SELECT * FROM document_extractions WHERE document_id=d.id AND ($2='' OR id::text=$2) ORDER BY created_at DESC,id DESC LIMIT 1)e ON true
 LEFT JOIN LATERAL(SELECT status,last_error FROM processing_jobs WHERE document_id=d.id AND kind='extract_document' ORDER BY created_at DESC,id DESC LIMIT 1)j ON true WHERE d.id=$1`, documentID, r.URL.Query().Get("extraction")).Scan(&extractionID, &extractor, &text, &fragments, &warnings, &status, &errorText)
	if err != nil {
		serverError(w, err)
		return
	}
	writeJSON(w, 200, map[string]any{"documentId": documentID, "extractionId": extractionID, "extractorVersion": extractor, "text": text, "fragments": fragments, "warnings": warnings, "status": status, "error": errorText})
}
