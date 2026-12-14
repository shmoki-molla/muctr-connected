package main

import (
	"context"
	"encoding/json"
	"net/http"
	"strings"
	"time"

	"github.com/google/uuid"
)

const achievementParserVersion = "achievement-llm-v1"

// Reuse immutable text when available. A new parser proposal never overwrites a student's card.
func (a *App) reparseAchievementDocument(w http.ResponseWriter, r *http.Request) {
	var req struct {
		Reason string `json:"reason"`
	}
	if !decodeJSON(w, r, &req) {
		return
	}
	req.Reason = strings.TrimSpace(req.Reason)
	if req.Reason == "" || len(req.Reason) > 2000 || strings.ContainsRune(req.Reason, 0) {
		fail(w, 400, "Укажите основание повторного разбора до 2000 байт")
		return
	}
	id := r.PathValue("id")
	if _, err := uuid.Parse(id); err != nil {
		fail(w, 404, "Документ не найден")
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
	var ready bool
	err = tx.QueryRow(ctx, `SELECT storage_status='ready' FROM recommendation_documents WHERE id=$1 AND purpose='achievement' AND ($2::boolean OR student_id=$3::uuid)`, id, u.Role == "admin", u.StudentID).Scan(&ready)
	if missing(err) {
		fail(w, 404, "Документ не найден")
		return
	}
	if err != nil {
		serverError(w, err)
		return
	}
	if !ready {
		fail(w, 409, "Документ ещё не готов")
		return
	}
	var extraction, hint string
	err = tx.QueryRow(ctx, `SELECT e.id::text,COALESCE((SELECT payload->>'achievement_hint' FROM processing_jobs WHERE document_id=$1 AND kind='extract_document' ORDER BY created_at,id LIMIT 1),'auto') FROM document_extractions e WHERE document_id=$1 ORDER BY created_at DESC,id DESC LIMIT 1`, id).Scan(&extraction, &hint)
	if missing(err) {
		version := "document-text-v1:" + env("OCR_LANG", "rus+eng")
		payload, _ := json.Marshal(map[string]string{"extractor_version": version, "achievement_hint": "auto"})
		result, retryErr := tx.Exec(ctx, `INSERT INTO processing_jobs(kind,document_id,idempotency_key,payload,max_attempts)
 SELECT 'extract_document',d.id,COALESCE(j.idempotency_key,$2),COALESCE(j.payload,$3::jsonb),1
 FROM recommendation_documents d LEFT JOIN LATERAL (
   SELECT idempotency_key,payload FROM processing_jobs WHERE document_id=d.id AND kind='extract_document' ORDER BY created_at DESC,id DESC LIMIT 1
 ) j ON true WHERE d.id=$1
 ON CONFLICT(idempotency_key) DO UPDATE SET status='queued',attempts=0,max_attempts=1,last_error=NULL,finished_at=NULL,available_at=now()
 WHERE processing_jobs.status='failed'`, id, "extract_document:"+id+":"+version, payload)
		if retryErr != nil {
			serverError(w, retryErr)
			return
		}
		if result.RowsAffected() == 0 {
			fail(w, 409, "Дождитесь извлечения текста из документа.")
			return
		}
	} else if err != nil {
		serverError(w, err)
		return
	} else {
		payload, _ := json.Marshal(map[string]any{"parser_version": achievementParserVersion, "extraction_id": extraction, "achievement_hint": hint, "requested_by": u.ID, "reason": req.Reason})
		_, err = tx.Exec(ctx, `INSERT INTO processing_jobs(kind,document_id,idempotency_key,payload,max_attempts) VALUES('extract_achievement',$1,$2,$3,1)
 ON CONFLICT(idempotency_key) DO UPDATE SET status='queued',attempts=0,max_attempts=1,last_error=NULL,finished_at=NULL,available_at=now(),payload=EXCLUDED.payload
 WHERE processing_jobs.status='failed'`, id, "extract_achievement:"+id+":"+achievementParserVersion, payload)
		if err != nil {
			serverError(w, err)
			return
		}
	}
	if err = tx.Commit(ctx); err != nil {
		serverError(w, err)
		return
	}
	writeJSON(w, 202, map[string]string{"id": id, "status": "accepted"})
}
