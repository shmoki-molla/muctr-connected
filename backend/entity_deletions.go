package main

import (
	"context"
	"net/http"
	"strings"
	"time"

	"github.com/google/uuid"
	"github.com/jackc/pgx/v5"
)

func (a *App) deleteCompetition(w http.ResponseWriter, r *http.Request) {
	var req struct {
		BaseVersionID string `json:"baseVersionId"`
		Reason        string `json:"reason"`
	}
	if !decodeJSON(w, r, &req) {
		return
	}
	req.Reason = strings.TrimSpace(req.Reason)
	if req.Reason == "" || len(req.Reason) > 2000 || strings.ContainsRune(req.Reason, 0) {
		fail(w, 400, "Укажите причину удаления до 2000 байт")
		return
	}
	id := r.PathValue("id")
	if _, err := uuid.Parse(id); err != nil {
		fail(w, 404, "Конкурс не найден")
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
	var deleted bool
	if err = tx.QueryRow(ctx, "SELECT EXISTS(SELECT 1 FROM competition_deletions WHERE competition_id=$1)", id).Scan(&deleted); err != nil {
		serverError(w, err)
		return
	}
	if deleted {
		w.WriteHeader(204)
		return
	}
	s, err := loadCompetition(ctx, tx, id, "", currentUser(r))
	if err != nil {
		workflowFail(w, err)
		return
	}
	if s.LatestID != req.BaseVersionID {
		fail(w, 409, "Редакция изменилась. Обновите конкурс перед удалением.")
		return
	}
	_, err = tx.Exec(ctx, "INSERT INTO competition_deletions(competition_id,deleted_by,reason) VALUES($1,$2,$3)", id, currentUser(r).ID, req.Reason)
	if err == nil {
		_, err = tx.Exec(ctx, "UPDATE competitions SET published_version_id=NULL,archived_at=COALESCE(archived_at,now()) WHERE id=$1", id)
	}
	if err == nil {
		_, err = tx.Exec(ctx, `UPDATE processing_jobs SET status='failed',finished_at=now(),locked_by=NULL,locked_at=NULL,last_error='Competition deleted by administrator' WHERE competition_version_id IN(SELECT id FROM competition_versions WHERE competition_id=$1) AND status IN ('queued','running')`, id)
	}
	if err == nil {
		err = auditCompetition(ctx, tx, currentUser(r), s.Version.ID, "delete", req.Reason)
	}
	if err == nil {
		_, err = tx.Exec(ctx, `UPDATE recommendation_runs SET stale_at=COALESCE(stale_at,now()),stale_reason=COALESCE(stale_reason,'Competition deleted') WHERE competition_version_id IN(SELECT id FROM competition_versions WHERE competition_id=$1)`, id)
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

// Hide the entire confirmed achievement (including merged uploads) without erasing evidence.
func hideConfirmedAchievement(ctx context.Context, tx pgx.Tx, documentID string, u User, reason string) error {
	var root, status string
	err := tx.QueryRow(ctx, `SELECT COALESCE(a.merged_into_id,a.id)::text,v.status FROM achievement_document_links l
 JOIN achievements a ON a.id=l.achievement_id JOIN LATERAL(SELECT status FROM achievement_versions WHERE achievement_id=COALESCE(a.merged_into_id,a.id) ORDER BY version DESC LIMIT 1)v ON true WHERE l.document_id=$1`, documentID).Scan(&root, &status)
	if missing(err) {
		return workflowError{409, "Связанное достижение не найдено"}
	}
	if err != nil {
		return err
	}
	if u.Role != "admin" || status != "confirmed" {
		return workflowError{409, "Удалить проверенное достижение может администратор после подтверждения"}
	}
	rows, err := tx.Query(ctx, `SELECT d.id::text,d.student_id::text FROM recommendation_documents d JOIN achievement_document_links l ON l.document_id=d.id JOIN achievements a ON a.id=l.achievement_id WHERE COALESCE(a.merged_into_id,a.id)=$1 ORDER BY d.id`, root)
	if err != nil {
		return err
	}
	type doc struct{ id, student string }
	docs := []doc{}
	for rows.Next() {
		var d doc
		if err = rows.Scan(&d.id, &d.student); err != nil {
			rows.Close()
			return err
		}
		docs = append(docs, d)
	}
	err = rows.Err()
	rows.Close()
	if err != nil {
		return err
	}
	for _, d := range docs {
		if _, err = tx.Exec(ctx, `UPDATE processing_jobs SET status='failed',finished_at=now(),locked_at=NULL,locked_by=NULL,last_error='Confirmed achievement deleted by administrator' WHERE document_id=$1 AND status IN ('queued','running')`, d.id); err != nil {
			return err
		}
	}
	for _, d := range docs {
		if _, err = tx.Exec(ctx, `INSERT INTO achievement_document_deletions(document_id,student_id,deleted_by,reason,retained_for_history) VALUES($1,$2,$3,$4,true) ON CONFLICT(document_id) DO NOTHING`, d.id, d.student, u.ID, reason); err != nil {
			return err
		}
		if _, err = tx.Exec(ctx, "UPDATE recommendation_documents SET storage_status='missing' WHERE id=$1", d.id); err != nil {
			return err
		}
		// Catch parser jobs enqueued by a text worker while the first cancellation waited.
		if _, err = tx.Exec(ctx, `UPDATE processing_jobs SET status='failed',finished_at=now(),locked_at=NULL,locked_by=NULL,last_error='Confirmed achievement deleted by administrator' WHERE document_id=$1 AND status IN ('queued','running')`, d.id); err != nil {
			return err
		}
		if err = staleAchievementResults(ctx, tx, d.student); err != nil {
			return err
		}
	}
	return nil
}
