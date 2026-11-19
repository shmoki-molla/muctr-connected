package main

import (
	"context"
	"encoding/json"
	"net/http"
	"time"
)

func (a *App) academicDocuments(w http.ResponseWriter, r *http.Request) {
	student, err := academicStudent(currentUser(r), r.URL.Query().Get("student"))
	if err != nil {
		workflowFail(w, err)
		return
	}
	ctx, cancel := context.WithTimeout(r.Context(), 10*time.Second)
	defer cancel()
	rows, err := a.db.Query(ctx, `SELECT d.id::text,d.original_filename,COALESCE(j.status,'queued'),COALESCE(j.last_error,''),
 CASE WHEN d.id::text=$2 THEN COALESCE(e.text_content,'') ELSE '' END,
 CASE WHEN d.id::text=$2 THEN COALESCE(e.fragments,'[]'::jsonb) ELSE '[]'::jsonb END,COALESCE(e.warnings,'[]'::jsonb)
 FROM recommendation_documents d
 LEFT JOIN LATERAL(SELECT status,last_error FROM processing_jobs WHERE document_id=d.id AND kind='extract_document' ORDER BY created_at DESC,id DESC LIMIT 1)j ON true
 LEFT JOIN LATERAL(SELECT text_content,fragments,warnings FROM document_extractions WHERE document_id=d.id ORDER BY created_at DESC,id DESC LIMIT 1)e ON true
 WHERE d.student_id=$1 AND d.purpose='academic_profile' AND d.storage_status='ready' AND ($2='' OR d.id::text=$2) ORDER BY d.created_at DESC,d.id LIMIT 100`, student, r.URL.Query().Get("document"))
	if err != nil {
		serverError(w, err)
		return
	}
	defer rows.Close()
	type document struct {
		ID        string          `json:"id"`
		Name      string          `json:"name"`
		Status    string          `json:"status"`
		Error     string          `json:"error"`
		Text      string          `json:"text"`
		Fragments json.RawMessage `json:"fragments"`
		Warnings  json.RawMessage `json:"warnings"`
	}
	items := []document{}
	for rows.Next() {
		var d document
		if err = rows.Scan(&d.ID, &d.Name, &d.Status, &d.Error, &d.Text, &d.Fragments, &d.Warnings); err != nil {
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
