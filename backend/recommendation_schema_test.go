package main

import (
	"context"
	"os"
	"strings"
	"testing"

	"github.com/google/uuid"
	"github.com/jackc/pgx/v5/pgxpool"
)

// Exercises the schema on dedicated PostgreSQL, never the development database.
func TestRecommendationSchemaIntegration(t *testing.T) {
	dsn := os.Getenv("TEST_DATABASE_URL")
	if dsn == "" {
		t.Skip("requires dedicated portfolio_test database (compose.test.yml)")
	}
	ctx := context.Background()
	config, err := pgxpool.ParseConfig(dsn)
	if err != nil {
		t.Fatal(err)
	}
	if config.ConnConfig.Database != "portfolio_test" {
		t.Fatal("schema tests require dedicated portfolio_test database")
	}
	base, err := pgxpool.NewWithConfig(ctx, config)
	if err != nil {
		t.Fatal(err)
	}
	defer base.Close()
	schema := "recommendation_test_" + strings.ReplaceAll(uuid.NewString(), "-", "")
	if _, err = base.Exec(ctx, `CREATE EXTENSION IF NOT EXISTS pgcrypto; CREATE EXTENSION IF NOT EXISTS "uuid-ossp"; CREATE SCHEMA `+schema); err != nil {
		t.Fatal(err)
	}
	defer base.Exec(ctx, "DROP SCHEMA "+schema+" CASCADE")
	config.ConnConfig.RuntimeParams["search_path"] = schema + ",public"
	db, err := pgxpool.NewWithConfig(ctx, config)
	if err != nil {
		t.Fatal(err)
	}
	defer db.Close()
	apply := func(file string) {
		t.Helper()
		data, err := os.ReadFile("../database/" + file)
		if err != nil {
			t.Fatal(err)
		}
		if _, err = db.Exec(ctx, string(data)); err != nil {
			t.Fatalf("%s: %v", file, err)
		}
	}
	for _, file := range []string{"init-db.sql", "02-auth.sql", "04-portfolio-upload.sql", "03-dev-auth-seed.sql"} {
		apply(file)
	}
	// Compare full row contents, not just counts, of every original table.
	snapshot := func(tables []string) string {
		t.Helper()
		var result strings.Builder
		for _, table := range tables {
			var data string
			query := "SELECT COALESCE(jsonb_agg(row_data ORDER BY row_data::text),'[]'::jsonb)::text FROM (SELECT to_jsonb(t) row_data FROM " + table + " t) rows"
			if err := db.QueryRow(ctx, query).Scan(&data); err != nil {
				t.Fatal(err)
			}
			result.WriteString(table + ":" + data + "\n")
		}
		return result.String()
	}
	oldTables := []string{"faculties", "disciplines", "work_types", "students", "student_group_history", "portfolio_entries", "auth_users", "auth_sessions"}
	before := snapshot(oldTables)
	apply("05-recommendations.sql")
	if snapshot(oldTables) != before {
		t.Fatal("recommendation migration modified original data")
	}

	var admin string
	if err = db.QueryRow(ctx, "SELECT id::text FROM auth_users WHERE role='admin'").Scan(&admin); err != nil {
		t.Fatal(err)
	}
	student := "f47ac10b-58cc-4372-a567-0e02b2c3d479"
	other := "a1b2c3d4-e5f6-a7b8-c9d0-e1f2a3b4c5d6"
	doc, achievement, version, profile, competition, cv, model, run, result := uuid.NewString(), uuid.NewString(), uuid.NewString(), uuid.NewString(), uuid.NewString(), uuid.NewString(), uuid.NewString(), uuid.NewString(), uuid.NewString()
	exec := func(query string, args ...any) {
		t.Helper()
		if _, err := db.Exec(ctx, query, args...); err != nil {
			t.Fatal(err)
		}
	}
	exec(`INSERT INTO recommendation_documents(id,uploaded_by,student_id,purpose,original_filename,s3_bucket_name,s3_object_key,file_size,mime_type)
	 VALUES($1,$2,$3,'achievement','paper.pdf','test','paper',100,'application/pdf')`, doc, admin, student)
	exec(`INSERT INTO achievements(id,student_id,kind) VALUES($1,$2,'publication')`, achievement, student)
	exec(`INSERT INTO achievement_versions(id,achievement_id,student_id,version,title,event_date,status,created_by,reviewed_by,reviewed_at,change_reason)
	 VALUES($1,$2,$3,1,'Publication','2026-04-15','confirmed',$4,$4,now(),'initial')`, version, achievement, student, admin)
	exec(`INSERT INTO publication_details(achievement_version_id,doi,quartile,quartile_year,quartile_source) VALUES($1,'10.1234/test',1,2026,'test source')`, version)
	exec(`INSERT INTO achievement_evidence(achievement_version_id,student_id,document_id) VALUES($1,$2,$3)`, version, student, doc)
	exec(`INSERT INTO academic_profile_versions(id,student_id,version,valid_from,course,average_grade,grade_scale_max,grade_period_start,grade_period_end,grade_calculation_rule,created_by)
	 VALUES($1,$2,1,'2026-09-01',3,4.8,5,'2025-09-01','2026-08-31','confirmed transcript average',$3)`, profile, student, admin)
	exec(`INSERT INTO competitions(id,created_by) VALUES($1,$2)`, competition, admin)
	exec(`INSERT INTO competition_versions(id,competition_id,version,title,created_by) VALUES($1,$2,1,'Competition',$3)`, cv, competition, admin)
	exec(`INSERT INTO recommendation_models(id,version,preprocessing_version,vocabulary_version,parameters) VALUES($1,'test-v1','test-v1','test-v1','{}')`, model)
	exec(`INSERT INTO recommendation_runs(id,competition_version_id,model_id,evaluation_date,requested_by) VALUES($1,$2,$3,'2026-11-12',$4)`, run, cv, model, admin)
	exec(`INSERT INTO recommendation_results(id,run_id,student_id,profile_version_id,eligibility,criteria_results,input_snapshot,rating_kind,thematic_score,final_score)
	 VALUES($1,$2,$3,$4,'eligible','[]','{}','thematic',0.8,0.8)`, result, run, student, profile)
	exec(`INSERT INTO recommendation_result_publications(result_id,student_id,achievement_version_id,position,thematic_score) VALUES($1,$2,$3,1,0.8)`, result, student, version)
	exec(`INSERT INTO processing_jobs(kind,document_id,idempotency_key) VALUES('extract_document',$1,'test-document-v1')`, doc)

	for _, test := range []struct {
		name, query, code string
		args              []any
	}{
		{"foreign student evidence", `UPDATE achievement_evidence SET student_id=$1 WHERE achievement_version_id=$2`, "23503", []any{other, version}},
		{"foreign student profile", `UPDATE recommendation_results SET student_id=$1 WHERE id=$2`, "23503", []any{other, result}},
		{"unreviewed confirmation", `UPDATE achievement_versions SET reviewed_by=NULL,reviewed_at=NULL WHERE id=$1`, "23514", []any{version}},
		{"missing quartile source", `UPDATE publication_details SET quartile_source=NULL WHERE achievement_version_id=$1`, "23514", []any{version}},
		{"unknown grade scale", `UPDATE academic_profile_versions SET grade_scale_max=NULL WHERE id=$1`, "23514", []any{profile}},
		{"unresolved published conditions", `UPDATE competition_versions SET status='published',reviewed_by=$1,reviewed_at=now(),deadline_at=now(),evaluation_date=CURRENT_DATE,requirements='{"op":"and","children":[]}',unresolved_conditions='["ambiguous"]' WHERE id=$2`, "23514", []any{admin, cv}},
		{"ineligible ranked candidate", `UPDATE recommendation_results SET eligibility='ineligible' WHERE id=$1`, "23514", []any{result}},
		{"unknown scored as zero", `UPDATE recommendation_results SET rating_kind='none',thematic_score=NULL WHERE id=$1`, "23514", []any{result}},
		{"score out of bounds", `UPDATE recommendation_results SET thematic_score=1.2,final_score=1.2 WHERE id=$1`, "23514", []any{result}},
		{"duplicate processing", `INSERT INTO processing_jobs(kind,document_id,idempotency_key) VALUES('extract_document',$1,'test-document-v1')`, "23505", []any{doc}},
		{"unlocked running job", `UPDATE processing_jobs SET status='running'`, "23514", nil},
		{"retry overflow", `UPDATE processing_jobs SET attempts=4`, "23514", nil},
		{"delete referenced evidence", `DELETE FROM recommendation_documents WHERE id=$1`, "23503", []any{doc}},
	} {
		t.Run(test.name, func(t *testing.T) {
			_, err := db.Exec(ctx, test.query, test.args...)
			if !constraintError(err, test.code) {
				t.Fatalf("expected SQLSTATE %s, got %v", test.code, err)
			}
		})
	}
	newTables := []string{"recommendation_documents", "achievements", "achievement_versions", "publication_details", "achievement_evidence", "academic_profile_versions", "competitions", "competition_versions", "recommendation_models", "recommendation_runs", "recommendation_results", "recommendation_result_publications", "processing_jobs"}
	newBefore := snapshot(newTables)
	apply("05-recommendations.sql")
	if snapshot(newTables) != newBefore || snapshot(oldTables) != before {
		t.Fatal("reapplying migration changed stored data")
	}
	// Upgrade an existing academic row from the original foundation schema.
	for _, file := range []string{"06-achievement-imports.sql", "07-achievement-workflow.sql", "08-academic-profiles.sql"} {
		apply(file)
	}
	var profileFamily string
	var oldGrade float64
	if err = db.QueryRow(ctx, "SELECT profile_id::text,average_grade FROM academic_profile_versions WHERE id=$1", profile).Scan(&profileFamily, &oldGrade); err != nil || oldGrade != 4.8 || profileFamily == "" {
		t.Fatalf("legacy profile migration failed: %v", err)
	}
	apply("08-academic-profiles.sql")
	var repeatedFamily string
	if err = db.QueryRow(ctx, "SELECT profile_id::text FROM academic_profile_versions WHERE id=$1", profile).Scan(&repeatedFamily); err != nil || repeatedFamily != profileFamily || snapshot(oldTables) != before {
		t.Fatalf("academic migration is not repeatable: %v", err)
	}
	apply("09-competition-documents.sql")
	apply("10-competition-requirements.sql")
	apply("11-achievement-document-deletions.sql")
	apply("09-competition-documents.sql")
	apply("10-competition-requirements.sql")
	apply("11-achievement-document-deletions.sql")
	var legacyTitle string
	if err = db.QueryRow(ctx, "SELECT title FROM competition_versions WHERE id=$1", cv).Scan(&legacyTitle); err != nil || legacyTitle != "Competition" || snapshot(oldTables) != before {
		t.Fatalf("competition migration changed legacy data: %v", err)
	}
}
