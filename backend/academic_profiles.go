package main

import (
	"context"
	"encoding/json"
	"math"
	"net/http"
	"strings"
	"time"
	"unicode/utf8"

	"github.com/google/uuid"
	"github.com/jackc/pgx/v5"
)

type completenessEntry struct {
	Kind        string `json:"kind"`
	PeriodStart string `json:"periodStart"`
	PeriodEnd   string `json:"periodEnd"`
	State       string `json:"state"`
	Source      string `json:"source"`
}
type academicData struct {
	ValidFrom            string              `json:"validFrom"`
	ValidTo              string              `json:"validTo"`
	EducationLevel       string              `json:"educationLevel"`
	EducationDirection   string              `json:"educationDirection"`
	StudyStatus          string              `json:"studyStatus"`
	Faculty              string              `json:"faculty"`
	GroupName            string              `json:"groupName"`
	Course               *int                `json:"course"`
	AverageGrade         *float64            `json:"averageGrade"`
	GradeScaleMax        *float64            `json:"gradeScaleMax"`
	GradePeriodStart     string              `json:"gradePeriodStart"`
	GradePeriodEnd       string              `json:"gradePeriodEnd"`
	GradeCalculationRule string              `json:"gradeCalculationRule"`
	Source               string              `json:"source"`
	DocumentIDs          []string            `json:"documentIds"`
	Completeness         []completenessEntry `json:"completeness"`
}
type academicVersion struct {
	ID                  string       `json:"id"`
	ProfileID           string       `json:"profileId"`
	StudentID           string       `json:"studentId"`
	Version             int          `json:"version"`
	Status              string       `json:"status"`
	Comment             string       `json:"comment"`
	Reason              string       `json:"reason"`
	CreatedAt           time.Time    `json:"createdAt"`
	ReviewedAt          *time.Time   `json:"reviewedAt"`
	ReviewedBy          string       `json:"reviewedBy"`
	CompletenessCurrent bool         `json:"completenessCurrent"`
	Data                academicData `json:"data"`
}

const academicVersionJSON = `jsonb_build_object('id',v.id,'profileId',v.profile_id,'studentId',v.student_id,'version',v.version,'status',v.status,
 'comment',COALESCE(v.review_comment,''),'reason',v.change_reason,'createdAt',v.created_at,'reviewedAt',v.reviewed_at,
 'reviewedBy',COALESCE((SELECT email FROM auth_users WHERE id=v.reviewed_by),''),
 'completenessCurrent',EXISTS(SELECT 1 FROM academic_profile_attestations t WHERE t.profile_version_id=v.id AND t.achievement_fingerprint=student_achievement_fingerprint(v.student_id)),
 'data',jsonb_build_object('validFrom',v.valid_from::text,'validTo',COALESCE(v.valid_to::text,''),'educationLevel',COALESCE(v.education_level,'unknown'),
 'educationDirection',COALESCE(v.education_direction,''),'studyStatus',COALESCE(v.study_status,'unknown'),'faculty',COALESCE(v.faculty,''),'groupName',COALESCE(v.group_name,''),
 'course',v.course,'averageGrade',v.average_grade,'gradeScaleMax',v.grade_scale_max,'gradePeriodStart',COALESCE(v.grade_period_start::text,''),
 'gradePeriodEnd',COALESCE(v.grade_period_end::text,''),'gradeCalculationRule',COALESCE(v.grade_calculation_rule,''),'source',COALESCE(v.provenance->>'source',''),
 'documentIds',COALESCE((SELECT jsonb_agg(document_id ORDER BY document_id) FROM academic_profile_evidence WHERE profile_version_id=v.id),'[]'::jsonb),'completeness',v.completeness))`

func academicStudent(u User, requested string) (string, error) {
	if u.Role == "student" {
		if u.StudentID == nil {
			return "", workflowError{403, "Профиль студента недоступен"}
		}
		if requested != "" && requested != *u.StudentID {
			return "", workflowError{404, "Студент не найден"}
		}
		return *u.StudentID, nil
	}
	if _, err := uuid.Parse(requested); err != nil {
		return "", workflowError{400, "Выберите студента"}
	}
	return requested, nil
}
func academicDate(value string) (time.Time, error) {
	d, err := time.Parse("2006-01-02", value)
	if err != nil || d.Year() < 1900 || d.Year() > 2200 {
		return time.Time{}, workflowError{400, "Проверьте даты: используйте полную дату ГГГГ-ММ-ДД"}
	}
	return d, nil
}
func validateAcademic(d *academicData, complete bool) error {
	start, err := academicDate(d.ValidFrom)
	if err != nil {
		return err
	}
	if d.ValidTo != "" {
		end, e := academicDate(d.ValidTo)
		if e != nil {
			return e
		}
		if end.Before(start) {
			return workflowError{400, "Конец периода раньше начала"}
		}
	}
	if d.EducationLevel == "" {
		d.EducationLevel = "unknown"
	}
	if d.StudyStatus == "" {
		d.StudyStatus = "unknown"
	}
	if !map[string]bool{"unknown": true, "bachelor": true, "specialist": true, "master": true, "postgraduate": true, "other": true}[d.EducationLevel] {
		return workflowError{400, "Неизвестный уровень образования"}
	}
	if !map[string]bool{"unknown": true, "enrolled": true, "academic_leave": true, "graduated": true, "expelled": true, "transferred": true}[d.StudyStatus] {
		return workflowError{400, "Неизвестный статус обучения"}
	}
	if d.Course != nil && (*d.Course < 1 || *d.Course > 6) {
		return workflowError{400, "Курс должен быть от 1 до 6"}
	}
	for _, p := range []*string{&d.EducationDirection, &d.Faculty, &d.GroupName, &d.GradeCalculationRule, &d.Source} {
		*p = strings.TrimSpace(*p)
		if utf8.RuneCountInString(*p) > 2000 || strings.ContainsRune(*p, 0) {
			return workflowError{400, "Поле содержит недопустимые символы или превышает 2000 символов"}
		}
	}
	if d.AverageGrade != nil {
		grade := *d.AverageGrade
		if math.IsNaN(grade) || math.IsInf(grade, 0) || d.GradeScaleMax == nil || math.IsNaN(*d.GradeScaleMax) || math.IsInf(*d.GradeScaleMax, 0) || *d.GradeScaleMax <= 0 || *d.GradeScaleMax > 100 || grade < 0 || grade > *d.GradeScaleMax {
			return workflowError{400, "Укажите балл в пределах выбранной шкалы (до 100)"}
		}
		if math.Abs(grade*1000-math.Round(grade*1000)) > 0.000001 || math.Abs(*d.GradeScaleMax*1000-math.Round(*d.GradeScaleMax*1000)) > 0.000001 {
			return workflowError{400, "Допустимо до трёх знаков после запятой"}
		}
		a, e := academicDate(d.GradePeriodStart)
		if e != nil {
			return e
		}
		b, e := academicDate(d.GradePeriodEnd)
		if e != nil {
			return e
		}
		if b.Before(a) || d.GradeCalculationRule == "" {
			return workflowError{400, "Укажите период и правило получения среднего балла"}
		}
		if complete && b.After(time.Now()) {
			return workflowError{400, "Период среднего балла ещё не завершён"}
		}
	} else {
		d.GradeScaleMax = nil
		d.GradePeriodStart = ""
		d.GradePeriodEnd = ""
		d.GradeCalculationRule = ""
	}
	if len(d.DocumentIDs) > 20 || len(d.Completeness) > 20 {
		return workflowError{400, "Допустимо до 20 документов и отметок полноты"}
	}
	seen := map[string]bool{}
	for _, id := range d.DocumentIDs {
		if _, e := uuid.Parse(id); e != nil || seen[id] {
			return workflowError{400, "Некорректный или повторный документ"}
		}
		seen[id] = true
	}
	if d.DocumentIDs == nil {
		d.DocumentIDs = []string{}
	}
	if d.Completeness == nil {
		d.Completeness = []completenessEntry{}
	}
	for i := range d.Completeness {
		entry := &d.Completeness[i]
		if !map[string]bool{"publication": true, "academic": true, "olympiad": true, "project": true, "social": true, "sport": true, "other": true}[entry.Kind] {
			return workflowError{400, "Неизвестный вид достижений в полноте"}
		}
		if !map[string]bool{"complete": true, "partial": true, "unknown": true}[entry.State] {
			return workflowError{400, "Неизвестное состояние полноты"}
		}
		a, e := academicDate(entry.PeriodStart)
		if e != nil {
			return e
		}
		b, e := academicDate(entry.PeriodEnd)
		if e != nil {
			return e
		}
		if b.Before(a) {
			return workflowError{400, "Проверьте период полноты"}
		}
		entry.Source = strings.TrimSpace(entry.Source)
		if utf8.RuneCountInString(entry.Source) > 2000 || strings.ContainsRune(entry.Source, 0) {
			return workflowError{400, "Некорректный источник полноты"}
		}
		if complete && entry.State != "unknown" && (entry.Source == "" || b.After(time.Now())) {
			return workflowError{400, "Для полноты укажите источник и завершённый период"}
		}
		for j := 0; j < i; j++ {
			other := d.Completeness[j]
			if other.Kind == entry.Kind && other.PeriodStart <= entry.PeriodEnd && entry.PeriodStart <= other.PeriodEnd {
				return workflowError{400, "Периоды полноты одного вида не должны пересекаться"}
			}
		}
	}
	if complete {
		if d.Source == "" {
			return workflowError{400, "Укажите источник учебных сведений"}
		}
		useful := d.Course != nil || d.AverageGrade != nil || d.EducationLevel != "unknown" || d.StudyStatus != "unknown" || d.EducationDirection != "" || d.GroupName != "" || d.Faculty != ""
		for _, entry := range d.Completeness {
			useful = useful || entry.State != "unknown"
		}
		if !useful {
			return workflowError{400, "Заполните хотя бы одно известное сведение"}
		}
	}
	return nil
}

func loadAcademicVersion(ctx context.Context, tx pgx.Tx, id string) (academicVersion, error) {
	var raw []byte
	var v academicVersion
	err := tx.QueryRow(ctx, `SELECT `+academicVersionJSON+` FROM academic_profile_versions v WHERE v.id=$1`, id).Scan(&raw)
	if err == nil {
		err = json.Unmarshal(raw, &v)
	}
	return v, err
}

func (a *App) academicProfiles(w http.ResponseWriter, r *http.Request) {
	student, err := academicStudent(currentUser(r), r.URL.Query().Get("student"))
	if err != nil {
		workflowFail(w, err)
		return
	}
	asOf := r.URL.Query().Get("asOf")
	if asOf == "" {
		asOf = time.Now().UTC().Format("2006-01-02")
	}
	if _, err = academicDate(asOf); err != nil {
		workflowFail(w, err)
		return
	}
	ctx, cancel := context.WithTimeout(r.Context(), 15*time.Second)
	defer cancel()
	tx, err := a.db.BeginTx(ctx, pgx.TxOptions{IsoLevel: pgx.RepeatableRead, AccessMode: pgx.ReadOnly})
	if err != nil {
		serverError(w, err)
		return
	}
	defer tx.Rollback(context.Background())
	var exists bool
	if err = tx.QueryRow(ctx, "SELECT EXISTS(SELECT 1 FROM students WHERE id=$1)", student).Scan(&exists); err != nil {
		serverError(w, err)
		return
	}
	if !exists {
		fail(w, 404, "Студент не найден")
		return
	}
	rows, err := tx.Query(ctx, `SELECT `+academicVersionJSON+` FROM academic_profile_versions v WHERE v.student_id=$1 ORDER BY v.version DESC`, student)
	if err != nil {
		serverError(w, err)
		return
	}
	history := []academicVersion{}
	latest := []academicVersion{}
	seen := map[string]bool{}
	for rows.Next() {
		var raw []byte
		var v academicVersion
		if err = rows.Scan(&raw); err == nil {
			err = json.Unmarshal(raw, &v)
		}
		if err != nil {
			break
		}
		history = append(history, v)
		if !seen[v.ProfileID] {
			seen[v.ProfileID] = true
			latest = append(latest, v)
		}
	}
	rows.Close()
	if err == nil {
		err = rows.Err()
	}
	if err != nil {
		serverError(w, err)
		return
	}
	var effective *academicVersion
	count := 0
	for i := range latest {
		v := &latest[i]
		if v.Status == "confirmed" && v.Data.ValidFrom <= asOf && (v.Data.ValidTo == "" || asOf <= v.Data.ValidTo) {
			count++
			effective = v
		}
	}
	if count > 1 {
		effective = nil
	}
	gradeUnavailable := false
	if effective != nil && effective.Data.AverageGrade != nil && effective.Data.GradePeriodEnd > asOf {
		copyOfEffective := *effective
		copyOfEffective.Data.AverageGrade = nil
		copyOfEffective.Data.GradeScaleMax = nil
		effective = &copyOfEffective
		gradeUnavailable = true
	}
	effectiveCompleteness := []completenessEntry{}
	if effective != nil && effective.CompletenessCurrent {
		effectiveCompleteness = effective.Data.Completeness
	}
	var events json.RawMessage
	err = tx.QueryRow(ctx, `SELECT COALESCE(jsonb_agg(jsonb_build_object('action',e.action,'reason',e.reason,'at',e.created_at,'actor',u.email,'version',v.version) ORDER BY e.created_at,e.id),'[]'::jsonb)
 FROM recommendation_audit_events e JOIN auth_users u ON u.id=e.actor_id JOIN academic_profile_versions v ON v.id=e.profile_version_id WHERE v.student_id=$1`, student).Scan(&events)
	if err != nil {
		serverError(w, err)
		return
	}
	writeJSON(w, 200, map[string]any{"studentId": student, "asOf": asOf, "profiles": latest, "history": history, "effective": effective, "effectiveCompleteness": effectiveCompleteness, "gradeUnavailable": gradeUnavailable, "ambiguous": count > 1, "events": events})
}

func (a *App) saveAcademicProfile(w http.ResponseWriter, r *http.Request) {
	var req struct {
		StudentID     string       `json:"studentId"`
		ProfileID     string       `json:"profileId"`
		BaseVersionID string       `json:"baseVersionId"`
		Reason        string       `json:"reason"`
		Data          academicData `json:"data"`
	}
	if !decodeJSON(w, r, &req) {
		return
	}
	u := currentUser(r)
	student, err := academicStudent(u, req.StudentID)
	if err != nil {
		workflowFail(w, err)
		return
	}
	if err = validateAcademic(&req.Data, false); err != nil {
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
	var exists bool
	if err = tx.QueryRow(ctx, "SELECT EXISTS(SELECT 1 FROM students WHERE id=$1)", student).Scan(&exists); err != nil {
		serverError(w, err)
		return
	}
	if !exists {
		fail(w, 404, "Студент не найден")
		return
	}
	if req.ProfileID == "" {
		if req.BaseVersionID != "" {
			fail(w, 409, "Обновите данные профиля")
			return
		}
		req.ProfileID = uuid.NewString()
		_, err = tx.Exec(ctx, "INSERT INTO academic_profiles(id,student_id) VALUES($1,$2)", req.ProfileID, student)
	} else {
		if _, e := uuid.Parse(req.ProfileID); e != nil {
			fail(w, 404, "Профиль не найден")
			return
		}
		var id, status string
		err = tx.QueryRow(ctx, "SELECT id::text,status FROM academic_profile_versions WHERE profile_id=$1 AND student_id=$2 ORDER BY version DESC LIMIT 1", req.ProfileID, student).Scan(&id, &status)
		if missing(err) {
			fail(w, 404, "Профиль не найден")
			return
		}
		if err == nil && (id != req.BaseVersionID || status == "pending_review") {
			fail(w, 409, "Версия изменилась или находится на проверке")
			return
		}
	}
	if err != nil {
		serverError(w, err)
		return
	}
	for _, id := range req.Data.DocumentIDs {
		var valid bool
		err = tx.QueryRow(ctx, "SELECT EXISTS(SELECT 1 FROM recommendation_documents WHERE id=$1 AND student_id=$2 AND purpose='academic_profile' AND storage_status='ready')", id, student).Scan(&valid)
		if err != nil {
			serverError(w, err)
			return
		}
		if !valid {
			fail(w, 400, "Источник недоступен или принадлежит другому студенту")
			return
		}
	}
	versionID := uuid.NewString()
	var number int
	err = tx.QueryRow(ctx, "SELECT COALESCE(MAX(version),0)+1 FROM academic_profile_versions WHERE student_id=$1", student).Scan(&number)
	if err != nil {
		serverError(w, err)
		return
	}
	completeness, _ := json.Marshal(req.Data.Completeness)
	provenance, _ := json.Marshal(map[string]string{"source": req.Data.Source, "method": "manual", "actorId": u.ID})
	d := req.Data
	_, err = tx.Exec(ctx, `INSERT INTO academic_profile_versions(id,student_id,profile_id,version,valid_from,valid_to,education_level,education_direction,study_status,faculty,group_name,course,
 average_grade,grade_scale_max,grade_period_start,grade_period_end,grade_calculation_rule,completeness,provenance,created_by,change_reason)
 VALUES($1,$2,$3,$4,$5,$6,$7,$8,$9,$10,$11,$12,$13,$14,$15,$16,$17,$18,$19,$20,$21)`, versionID, student, req.ProfileID, number, d.ValidFrom, nullString(d.ValidTo), d.EducationLevel, nullString(d.EducationDirection), d.StudyStatus, nullString(d.Faculty), nullString(d.GroupName), d.Course, d.AverageGrade, d.GradeScaleMax, nullString(d.GradePeriodStart), nullString(d.GradePeriodEnd), nullString(d.GradeCalculationRule), completeness, provenance, u.ID, req.Reason)
	if err != nil {
		serverError(w, err)
		return
	}
	for _, id := range d.DocumentIDs {
		if _, err = tx.Exec(ctx, "INSERT INTO academic_profile_evidence(profile_version_id,student_id,document_id) VALUES($1,$2,$3)", versionID, student, id); err != nil {
			serverError(w, err)
			return
		}
	}
	if err = academicAudit(ctx, tx, u, versionID, "version_created", req.Reason); err == nil {
		err = staleAcademicResults(ctx, tx, student)
	}
	if err != nil {
		serverError(w, err)
		return
	}
	if err = tx.Commit(ctx); err != nil {
		serverError(w, err)
		return
	}
	writeJSON(w, 201, map[string]any{"id": versionID, "profileId": req.ProfileID, "version": number})
}

func academicAudit(ctx context.Context, tx pgx.Tx, u User, id, action, reason string) error {
	_, err := tx.Exec(ctx, `INSERT INTO recommendation_audit_events(actor_id,profile_version_id,action,reason) VALUES($1,$2,$3,$4)`, u.ID, id, action, reason)
	return err
}
func staleAcademicResults(ctx context.Context, tx pgx.Tx, student string) error {
	_, err := tx.Exec(ctx, `UPDATE recommendation_runs SET stale_at=COALESCE(stale_at,now()),stale_reason=COALESCE(stale_reason,'Academic profile changed') WHERE id IN (SELECT run_id FROM recommendation_results WHERE student_id=$1)`, student)
	return err
}

func (a *App) actOnAcademicProfile(w http.ResponseWriter, r *http.Request) {
	id := r.PathValue("id")
	if _, err := uuid.Parse(id); err != nil {
		fail(w, 404, "Версия профиля не найдена")
		return
	}
	var req struct {
		Action       string `json:"action"`
		Comment      string `json:"comment"`
		Acknowledged bool   `json:"acknowledged"`
	}
	if !decodeJSON(w, r, &req) {
		return
	}
	u := currentUser(r)
	status := map[string]string{"submit": "pending_review", "confirm": "confirmed", "return": "needs_changes", "reject": "rejected", "revoke": "revoked"}[req.Action]
	if status == "" {
		fail(w, 400, "Неизвестное действие")
		return
	}
	if req.Action != "submit" && u.Role != "admin" {
		fail(w, 403, "Недостаточно прав")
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
	v, err := loadAcademicVersion(ctx, tx, id)
	if missing(err) {
		fail(w, 404, "Версия профиля не найдена")
		return
	}
	if err != nil {
		serverError(w, err)
		return
	}
	if _, err = academicStudent(u, v.StudentID); err != nil {
		workflowFail(w, err)
		return
	}
	var latest string
	err = tx.QueryRow(ctx, "SELECT id::text FROM academic_profile_versions WHERE profile_id=$1 ORDER BY version DESC LIMIT 1", v.ProfileID).Scan(&latest)
	if err != nil {
		serverError(w, err)
		return
	}
	if latest != id {
		fail(w, 409, "Версия профиля изменилась. Обновите данные.")
		return
	}
	valid := (req.Action == "submit" && v.Status == "draft") || ((req.Action == "confirm" || req.Action == "return" || req.Action == "reject") && v.Status == "pending_review") || (req.Action == "revoke" && v.Status == "confirmed")
	if !valid {
		fail(w, 409, "Действие недоступно в текущем состоянии")
		return
	}
	if req.Action == "submit" || req.Action == "confirm" {
		if err = validateAcademic(&v.Data, true); err != nil {
			workflowFail(w, err)
			return
		}
	}
	if req.Action == "confirm" {
		if !req.Acknowledged {
			fail(w, 400, "Подтвердите проверку сведений, источников и полноты")
			return
		}
		var overlap bool
		err = tx.QueryRow(ctx, `SELECT EXISTS(SELECT 1 FROM academic_profiles p JOIN LATERAL(SELECT * FROM academic_profile_versions WHERE profile_id=p.id ORDER BY version DESC LIMIT 1) v ON true
   WHERE p.student_id=$1 AND p.id<>$2 AND v.status='confirmed' AND daterange(v.valid_from,v.valid_to,'[]') && daterange($3::date,$4::date,'[]'))`, v.StudentID, v.ProfileID, v.Data.ValidFrom, nullString(v.Data.ValidTo)).Scan(&overlap)
		if err != nil {
			serverError(w, err)
			return
		}
		if overlap {
			fail(w, 409, "Период пересекается с другим подтверждённым профилем. Уточните периоды или отзовите прежний профиль.")
			return
		}
		hasComplete := false
		for _, entry := range v.Data.Completeness {
			hasComplete = hasComplete || entry.State == "complete"
		}
		if hasComplete {
			var unresolved bool
			err = tx.QueryRow(ctx, `SELECT EXISTS(SELECT 1 FROM recommendation_documents d
    LEFT JOIN achievement_document_links l ON l.document_id=d.id LEFT JOIN achievements a ON a.id=l.achievement_id
    LEFT JOIN LATERAL(SELECT status FROM achievement_versions WHERE achievement_id=COALESCE(a.merged_into_id,a.id) ORDER BY version DESC LIMIT 1)v ON true
    WHERE d.student_id=$1 AND d.purpose='achievement' AND NOT EXISTS(SELECT 1 FROM achievement_document_deletions dd WHERE dd.document_id=d.id) AND (d.storage_status<>'ready' OR v.status IS DISTINCT FROM 'confirmed'
    OR EXISTS(SELECT 1 FROM processing_jobs j WHERE j.document_id=d.id AND j.status IN ('queued','running'))))`, v.StudentID).Scan(&unresolved)
			if err != nil {
				serverError(w, err)
				return
			}
			if unresolved {
				fail(w, 409, "Нельзя подтвердить полную опись: есть необработанные или неподтверждённые достижения. Уточните их либо укажите частичную полноту.")
				return
			}
		}
	}
	var reviewer any
	var reviewedAt any
	if req.Action != "submit" {
		reviewer = u.ID
		reviewedAt = time.Now()
	}
	_, err = tx.Exec(ctx, "UPDATE academic_profile_versions SET status=$2,reviewed_by=$3,reviewed_at=$4,review_comment=$5 WHERE id=$1", id, status, reviewer, reviewedAt, req.Comment)
	if err == nil && req.Action == "confirm" {
		_, err = tx.Exec(ctx, "INSERT INTO academic_profile_attestations(profile_version_id,achievement_fingerprint,reviewed_by) VALUES($1,student_achievement_fingerprint($2),$3)", id, v.StudentID, u.ID)
	}
	if err == nil {
		err = academicAudit(ctx, tx, u, id, req.Action, req.Comment)
	}
	if err == nil {
		err = staleAcademicResults(ctx, tx, v.StudentID)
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
