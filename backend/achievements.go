package main

import (
	"context"
	"crypto/sha256"
	"encoding/hex"
	"encoding/json"
	"errors"
	"io"
	"log"
	"mime"
	"net/http"
	"path/filepath"
	"strconv"
	"strings"
	"time"
	"unicode/utf8"

	"github.com/google/uuid"
	"github.com/minio/minio-go/v7"
)

func (a *App) uploadAchievementDocument(w http.ResponseWriter, r *http.Request) {
	a.uploadRecommendationDocument(w, r, "achievement")
}

func (a *App) uploadAcademicDocument(w http.ResponseWriter, r *http.Request) {
	a.uploadRecommendationDocument(w, r, "academic_profile")
}

func (a *App) uploadRecommendationDocument(w http.ResponseWriter, r *http.Request, purpose string) {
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
	for key, values := range r.MultipartForm.Value {
		if key != "hint" || purpose != "achievement" || len(values) != 1 {
			fail(w, 400, "Неизвестные или повторяющиеся поля формы")
			return
		}
	}
	hint := r.FormValue("hint")
	if hint == "" {
		hint = "auto"
	}
	if hint != "auto" && hint != "publication" && hint != "diploma" && hint != "certificate" {
		fail(w, 400, "Неизвестный тип документа")
		return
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
		fail(w, 400, "Имя файла: не более 255 символов")
		return
	}
	ext := strings.ToLower(filepath.Ext(name))
	if ext != ".pdf" && ext != ".docx" && ext != ".png" && ext != ".jpg" && ext != ".jpeg" {
		fail(w, 415, "Для распознавания доступны PDF, DOCX, JPG и PNG")
		return
	}
	contentType, err := validateFile(file, header.Size, name)
	if err != nil {
		fail(w, 415, err.Error())
		return
	}
	checksum := sha256.New()
	if _, err = io.Copy(checksum, file); err != nil {
		serverError(w, err)
		return
	}
	if _, err = file.Seek(0, io.SeekStart); err != nil {
		serverError(w, err)
		return
	}
	digest := hex.EncodeToString(checksum.Sum(nil))
	u := currentUser(r)
	id := uuid.NewString()
	key := "achievement-documents/" + *u.StudentID + "/" + id + ext
	if purpose == "academic_profile" {
		key = "academic-documents/" + *u.StudentID + "/" + id + ext
	}
	ctx, cancel := context.WithTimeout(r.Context(), 2*time.Minute)
	defer cancel()
	_, err = a.db.Exec(ctx, `INSERT INTO recommendation_documents(id,uploaded_by,student_id,purpose,original_filename,s3_bucket_name,s3_object_key,file_size,mime_type,sha256)
 VALUES($1,$2,$3,$10,$4,$5,$6,$7,$8,$9)`, id, u.ID, *u.StudentID, name, a.bucket, key, header.Size, contentType, digest, purpose)
	if err != nil {
		serverError(w, err)
		return
	}
	if _, err = a.storage.PutObject(ctx, a.bucket, key, file, header.Size, minio.PutObjectOptions{ContentType: contentType}); err != nil {
		cleanup, done := context.WithTimeout(context.Background(), 15*time.Second)
		defer done()
		if e := a.storage.RemoveObject(cleanup, a.bucket, key, minio.RemoveObjectOptions{}); e == nil {
			_, _ = a.db.Exec(cleanup, "DELETE FROM recommendation_documents WHERE id=$1 AND storage_status='pending'", id)
		}
		serverError(w, err)
		return
	}
	tx, err := a.db.Begin(ctx)
	if err != nil {
		serverError(w, err)
		return
	}
	defer tx.Rollback(context.Background())
	if _, err = tx.Exec(ctx, "UPDATE recommendation_documents SET storage_status='ready' WHERE id=$1", id); err != nil {
		serverError(w, err)
		return
	}
	version := "document-text-v1:" + env("OCR_LANG", "rus+eng")
	payload, _ := json.Marshal(map[string]string{"extractor_version": version, "achievement_hint": hint})
	maxAttempts := 3
	if purpose == "achievement" {
		maxAttempts = 1
	}
	_, err = tx.Exec(ctx, `INSERT INTO processing_jobs(kind,document_id,idempotency_key,payload,max_attempts) VALUES('extract_document',$1,$2,$3,$4)`, id, "extract_document:"+id+":"+version, payload, maxAttempts)
	if err != nil {
		serverError(w, err)
		return
	}
	if err = tx.Commit(ctx); err != nil {
		serverError(w, err)
		return
	}
	writeJSON(w, 202, map[string]string{"id": id, "status": "queued"})
}

func (a *App) achievementDocuments(w http.ResponseWriter, r *http.Request) {
	u := currentUser(r)
	ctx, cancel := context.WithTimeout(r.Context(), 10*time.Second)
	defer cancel()
	rows, err := a.db.Query(ctx, `SELECT d.id::text,d.original_filename,s.last_name||' '||s.first_name,
 COALESCE(j.status,'failed'),COALESCE(j.last_error,''),COALESCE(i.outcome,''),COALESCE(v.title,''),
 COALESCE(v.kind,''),COALESCE(v.status,''),COALESCE(v.event_date::text,''),
 COALESCE(i.parsed_fields,'{}'::jsonb),COALESCE(i.warnings,'[]'::jsonb),(NOT (`+achievementDeletionProtected+`) OR ($1::boolean AND COALESCE(v.status='confirmed',false)))
 FROM recommendation_documents d JOIN students s ON s.id=d.student_id
 LEFT JOIN LATERAL (SELECT * FROM processing_jobs WHERE document_id=d.id AND kind IN ('extract_document','extract_achievement') ORDER BY created_at DESC,id DESC LIMIT 1) j ON true
 LEFT JOIN LATERAL (SELECT * FROM achievement_imports WHERE document_id=d.id ORDER BY created_at DESC,id DESC LIMIT 1) i ON true
 LEFT JOIN achievement_document_links l ON l.document_id=d.id LEFT JOIN achievements a ON a.id=l.achievement_id
 LEFT JOIN LATERAL(SELECT * FROM achievement_versions WHERE achievement_id=COALESCE(a.merged_into_id,a.id) ORDER BY version DESC LIMIT 1) v ON true
 WHERE d.purpose='achievement' AND d.storage_status='ready' AND ($1::boolean OR d.student_id=$2::uuid)
 ORDER BY d.created_at DESC,d.id LIMIT 100`, u.Role == "admin", u.StudentID)
	if err != nil {
		serverError(w, err)
		return
	}
	defer rows.Close()
	type item struct {
		CanDelete bool            `json:"canDelete"`
		ID        string          `json:"id"`
		Name      string          `json:"name"`
		Owner     string          `json:"owner"`
		Job       string          `json:"jobStatus"`
		Error     string          `json:"error"`
		Outcome   string          `json:"outcome"`
		Title     string          `json:"title"`
		Kind      string          `json:"kind"`
		Status    string          `json:"status"`
		Date      string          `json:"eventDate"`
		Fields    json.RawMessage `json:"fields"`
		Warnings  json.RawMessage `json:"warnings"`
	}
	items := []item{}
	for rows.Next() {
		var d item
		if err = rows.Scan(&d.ID, &d.Name, &d.Owner, &d.Job, &d.Error, &d.Outcome, &d.Title, &d.Kind, &d.Status, &d.Date, &d.Fields, &d.Warnings, &d.CanDelete); err != nil {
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

func (a *App) downloadAchievementDocument(w http.ResponseWriter, r *http.Request) {
	a.downloadRecommendationDocument(w, r, "achievement")
}
func (a *App) downloadAcademicDocument(w http.ResponseWriter, r *http.Request) {
	a.downloadRecommendationDocument(w, r, "academic_profile")
}
func (a *App) downloadRecommendationDocument(w http.ResponseWriter, r *http.Request, purpose string) {
	id, err := uuid.Parse(r.PathValue("id"))
	if err != nil {
		fail(w, 404, "Документ не найден")
		return
	}
	u := currentUser(r)
	ctx, cancel := context.WithTimeout(r.Context(), 2*time.Minute)
	defer cancel()
	var bucket, key, name, contentType string
	err = a.db.QueryRow(ctx, `SELECT s3_bucket_name,s3_object_key,original_filename,mime_type FROM recommendation_documents
 WHERE id=$1 AND purpose=$4 AND storage_status='ready' AND ($2::boolean OR student_id=$3::uuid)`, id.String(), u.Role == "admin", u.StudentID, purpose).Scan(&bucket, &key, &name, &contentType)
	if missing(err) {
		fail(w, 404, "Документ не найден")
		return
	}
	if err != nil {
		serverError(w, err)
		return
	}
	a.writeStoredDocument(ctx, w, bucket, key, name, contentType)
}

func (a *App) writeStoredDocument(ctx context.Context, w http.ResponseWriter, bucket, key, name, contentType string) {
	object, err := a.storage.GetObject(ctx, bucket, key, minio.GetObjectOptions{})
	if err != nil {
		serverError(w, err)
		return
	}
	defer object.Close()
	info, err := object.Stat()
	if err != nil {
		if minio.ToErrorResponse(err).Code == "NoSuchKey" {
			fail(w, 404, "Файл отсутствует в хранилище")
		} else {
			serverError(w, err)
		}
		return
	}
	w.Header().Set("Content-Type", contentType)
	w.Header().Set("Content-Disposition", mime.FormatMediaType("attachment", map[string]string{"filename": name}))
	w.Header().Set("Content-Length", strconv.FormatInt(info.Size, 10))
	if _, err = io.Copy(w, object); err != nil {
		log.Printf("document download interrupted: %v", err)
	}
}
