package main

import (
	"context"
	"log"
	"net/http"
	"strings"
	"time"

	"github.com/google/uuid"
	"github.com/minio/minio-go/v7"
)

// Only isolated, never-submitted drafts can lose their original file.
const achievementDeletionProtected = `EXISTS(
 SELECT 1 FROM achievement_document_links l JOIN achievements a ON a.id=l.achievement_id WHERE l.document_id=d.id AND (
 a.merged_into_id IS NOT NULL OR EXISTS(SELECT 1 FROM achievements m WHERE m.merged_into_id=a.id)
 OR EXISTS(SELECT 1 FROM achievement_versions v WHERE v.achievement_id=a.id AND v.status<>'draft')
 OR EXISTS(SELECT 1 FROM achievement_document_links other WHERE other.achievement_id=a.id AND other.document_id<>d.id)))
 OR EXISTS(SELECT 1 FROM achievement_evidence e JOIN achievement_versions v ON v.id=e.achievement_version_id WHERE e.document_id=d.id AND (
 v.status<>'draft' OR EXISTS(SELECT 1 FROM achievement_document_links l WHERE l.achievement_id=v.achievement_id AND l.document_id<>d.id)))
 OR EXISTS(SELECT 1 FROM achievement_duplicate_decisions decisions JOIN achievement_versions v ON v.id IN (decisions.version_a_id,decisions.version_b_id)
 JOIN achievement_document_links l ON l.achievement_id=v.achievement_id WHERE l.document_id=d.id)`

func (a *App) deleteAchievementDocument(w http.ResponseWriter, r *http.Request) {
	id := r.PathValue("id")
	if _, err := uuid.Parse(id); err != nil {
		fail(w, 404, "Документ не найден")
		return
	}
	var req struct {
		Reason string `json:"reason"`
	}
	if !decodeJSON(w, r, &req) {
		return
	}
	req.Reason = strings.TrimSpace(req.Reason)
	if req.Reason == "" || len(req.Reason) > 2000 || strings.ContainsRune(req.Reason, 0) {
		fail(w, 400, "Укажите причину удаления до 2000 байт")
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
	if _, err = tx.Exec(ctx, "SELECT pg_advisory_xact_lock(746633)"); err != nil {
		serverError(w, err)
		return
	}
	u := currentUser(r)
	var student, bucket, key, status string
	var deleted, protected bool
	err = tx.QueryRow(ctx, `SELECT d.student_id::text,d.s3_bucket_name,d.s3_object_key,d.storage_status,
 EXISTS(SELECT 1 FROM achievement_document_deletions dd WHERE dd.document_id=d.id),(`+achievementDeletionProtected+`)
 FROM recommendation_documents d WHERE d.id=$1 AND d.purpose='achievement' AND ($2::boolean OR d.student_id=$3::uuid)`, id, u.Role == "admin", u.StudentID).Scan(&student, &bucket, &key, &status, &deleted, &protected)
	if missing(err) {
		fail(w, 404, "Документ не найден")
		return
	}
	if err != nil {
		serverError(w, err)
		return
	}
	if !deleted {
		if status == "pending" {
			fail(w, 409, "Загрузка ещё передаётся. Дождитесь её завершения.")
			return
		}
		if protected {
			if err = hideConfirmedAchievement(ctx, tx, id, u, req.Reason); err != nil {
				workflowFail(w, err)
				return
			}
			if err = tx.Commit(ctx); err != nil {
				serverError(w, err)
				return
			}
			w.WriteHeader(204)
			return
		}
		// Text workers lock job before document. Keep that order to avoid a deadlock.
		if _, err = tx.Exec(ctx, `UPDATE processing_jobs SET status='failed',finished_at=now(),locked_at=NULL,locked_by=NULL,last_error='Document deleted by user' WHERE document_id=$1 AND status IN ('queued','running')`, id); err != nil {
			serverError(w, err)
			return
		}
		_, err = tx.Exec(ctx, "INSERT INTO achievement_document_deletions(document_id,student_id,deleted_by,reason) VALUES($1,$2,$3,$4)", id, student, u.ID, req.Reason)
		if err == nil {
			_, err = tx.Exec(ctx, "UPDATE recommendation_documents SET storage_status='deleting' WHERE id=$1", id)
		}
		// Catch a parser job committed by a text worker while the first UPDATE waited.
		if err == nil {
			_, err = tx.Exec(ctx, `UPDATE processing_jobs SET status='failed',finished_at=now(),locked_at=NULL,locked_by=NULL,last_error='Document deleted by user' WHERE document_id=$1 AND status IN ('queued','running')`, id)
		}
		if err == nil {
			err = staleAchievementResults(ctx, tx, student)
		}
		if err != nil {
			serverError(w, err)
			return
		}
	}
	if err = tx.Commit(ctx); err != nil {
		serverError(w, err)
		return
	}
	if deleted && status == "missing" {
		w.WriteHeader(204)
		return
	}
	if err = a.finishAchievementDeletion(ctx, id, bucket, key); err != nil {
		log.Printf("achievement deletion cleanup %s: %v", id, err)
		writeJSON(w, 202, map[string]string{"status": "deleting"})
		return
	}
	w.WriteHeader(204)
}

func (a *App) finishAchievementDeletion(ctx context.Context, id, bucket, key string) error {
	if err := a.storage.RemoveObject(ctx, bucket, key, minio.RemoveObjectOptions{}); err != nil {
		return err
	}
	_, err := a.db.Exec(ctx, `UPDATE recommendation_documents SET storage_status='missing' WHERE id=$1 AND storage_status='deleting'
 AND EXISTS(SELECT 1 FROM achievement_document_deletions WHERE document_id=$1)`, id)
	return err
}

func (a *App) reconcileAchievementDeletions(ctx context.Context) {
	rows, err := a.db.Query(ctx, `SELECT d.id::text,d.s3_bucket_name,d.s3_object_key FROM recommendation_documents d
 JOIN achievement_document_deletions dd ON dd.document_id=d.id WHERE d.storage_status='deleting' ORDER BY dd.deleted_at LIMIT 100`)
	if err != nil {
		log.Printf("achievement deletion reconciliation: %v", err)
		return
	}
	type pending struct{ id, bucket, key string }
	items := []pending{}
	for rows.Next() {
		var item pending
		if err = rows.Scan(&item.id, &item.bucket, &item.key); err != nil {
			break
		}
		items = append(items, item)
	}
	if err == nil {
		err = rows.Err()
	}
	rows.Close()
	if err != nil {
		log.Printf("achievement deletion reconciliation: %v", err)
		return
	}
	for _, item := range items {
		if err = a.finishAchievementDeletion(ctx, item.id, item.bucket, item.key); err != nil {
			log.Printf("achievement deletion cleanup %s: %v", item.id, err)
		}
	}
}
