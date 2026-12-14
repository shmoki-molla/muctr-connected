package main

import (
	"context"
	"encoding/json"
	"fmt"
	"math"
	"regexp"
	"strings"
	_ "time/tzdata"
	"unicode/utf8"

	"github.com/google/uuid"
	"github.com/jackc/pgx/v5"
)

const competitionParserVersion = "competition-llm-v1"

var competitionSourceNumber = regexp.MustCompile("^([0-9]{1,4}\\.){0,7}[0-9]{1,4}$")

type ruleSource struct {
	DocumentID    string          `json:"documentId"`
	ExtractionID  string          `json:"extractionId"`
	FragmentIndex int             `json:"fragmentIndex"`
	Quote         string          `json:"quote"`
	Method        string          `json:"method"`
	Locator       json.RawMessage `json:"locator,omitempty"`
}
type rulePeriod struct {
	Start     string `json:"start,omitempty"`
	End       string `json:"end,omitempty"`
	LastYears int    `json:"lastYears,omitempty"`
}
type achievementSelector struct {
	Kind          string `json:"kind"`
	VenueCategory string `json:"venueCategory,omitempty"`
	QuartileMax   *int   `json:"quartileMax,omitempty"`
}
type requirementNode struct {
	ID         string               `json:"id"`
	Op         string               `json:"op,omitempty"`
	Children   []requirementNode    `json:"children,omitempty"`
	Attribute  string               `json:"attribute,omitempty"`
	Operator   string               `json:"operator,omitempty"`
	Value      json.RawMessage      `json:"value,omitempty"`
	Required   *bool                `json:"required,omitempty"`
	GradeScale *float64             `json:"gradeScale,omitempty"`
	Period     *rulePeriod          `json:"period,omitempty"`
	Selector   *achievementSelector `json:"selector,omitempty"`
	Source     *ruleSource          `json:"source,omitempty"`
}
type requiredCompetitionDocument struct {
	ID       string     `json:"id"`
	Name     string     `json:"name"`
	Required bool       `json:"required"`
	Source   ruleSource `json:"source"`
}
type numberedRequirement struct {
	ID           string     `json:"id"`
	Number       string     `json:"number"`
	SourceNumber string     `json:"sourceNumber,omitempty"`
	Text         string     `json:"text"`
	Source       ruleSource `json:"source"`
}
type extractionSource struct {
	DocumentID   string `json:"documentId"`
	ExtractionID string `json:"extractionId"`
	Role         string `json:"role"`
	SHA256       string `json:"sha256"`
}
type competitionIssue struct {
	ID      string      `json:"id"`
	Code    string      `json:"code"`
	Field   string      `json:"field,omitempty"`
	Source  *ruleSource `json:"source,omitempty"`
	RuleIDs []string    `json:"ruleIds,omitempty"`
}
type competitionProposal struct {
	ID                string                        `json:"id"`
	VersionID         string                        `json:"versionId"`
	ParserVersion     string                        `json:"parserVersion"`
	Fields            json.RawMessage               `json:"fields"`
	Requirements      requirementNode               `json:"requirements"`
	RequirementItems  []numberedRequirement         `json:"requirementItems"`
	RequiredDocuments []requiredCompetitionDocument `json:"requiredDocuments"`
	Issues            []competitionIssue            `json:"issues"`
	Sources           []extractionSource            `json:"sources"`
}
type issueResolution struct {
	IssueID  string   `json:"issueId"`
	Decision string   `json:"decision"`
	Reason   string   `json:"reason"`
	RuleIDs  []string `json:"ruleIds"`
}
type ruleFragment struct {
	Text    string          `json:"text"`
	Locator json.RawMessage `json:"locator"`
}
type sourceValidator struct {
	Fragments map[string][]ruleFragment
	Documents map[string]string
}

func queueCompetitionExtraction(ctx context.Context, tx pgx.Tx, versionID string) error {
	extractor := "document-text-v1:" + env("OCR_LANG", "rus+eng")
	files, err := competitionFiles(ctx, tx, versionID)
	if err != nil {
		return err
	}
	if len(files) == 0 {
		return workflowError{400, "Нет документов для разбора"}
	}
	primary := ""
	payload, _ := json.Marshal(map[string]string{"extractor_version": extractor})
	for _, file := range files {
		if file.Role == "regulations" {
			primary = file.ID
		}
		_, err = tx.Exec(ctx, `INSERT INTO processing_jobs(kind,document_id,competition_version_id,idempotency_key,payload)
  SELECT 'extract_document',$1,$2,$3,$4 WHERE NOT EXISTS(SELECT 1 FROM document_extractions WHERE document_id=$1 AND extractor_version=$5)
  ON CONFLICT(idempotency_key) DO NOTHING`, file.ID, versionID, "extract_document:"+file.ID+":"+extractor, payload, extractor)
		if err != nil {
			return err
		}
	}
	if primary == "" {
		return workflowError{400, "Нет положения конкурса"}
	}
	payload, _ = json.Marshal(map[string]string{"extractor_version": extractor, "parser_version": competitionParserVersion})
	_, err = tx.Exec(ctx, `INSERT INTO processing_jobs(kind,document_id,competition_version_id,idempotency_key,payload) VALUES('extract_competition',$1,$2,$3,$4) ON CONFLICT(idempotency_key) DO NOTHING`, primary, versionID, "extract_competition:"+versionID+":"+competitionParserVersion+":"+extractor, payload)
	return err
}

func buildSourceValidator(ctx context.Context, tx pgx.Tx, versionID string, sources []extractionSource) (*sourceValidator, error) {
	files, err := competitionFiles(ctx, tx, versionID)
	if err != nil {
		return nil, err
	}
	if len(files) != len(sources) || len(files) == 0 {
		return nil, workflowError{409, "Набор источников изменился. Выполните новый разбор."}
	}
	validator := &sourceValidator{Fragments: map[string][]ruleFragment{}, Documents: map[string]string{}}
	seen := map[string]bool{}
	for _, source := range sources {
		if _, e := uuid.Parse(source.ExtractionID); e != nil {
			return nil, workflowError{400, "Некорректный источник извлечения"}
		}
		valid := false
		for _, file := range files {
			if file.ID == source.DocumentID && file.Role == source.Role && file.SHA256 == source.SHA256 {
				valid = true
			}
		}
		if !valid || seen[source.DocumentID] {
			return nil, workflowError{409, "Источник не соответствует редакции"}
		}
		seen[source.DocumentID] = true
		var raw []byte
		err = tx.QueryRow(ctx, `SELECT e.fragments FROM document_extractions e JOIN recommendation_documents d ON d.id=e.document_id WHERE e.id=$1 AND e.document_id=$2 AND d.storage_status='ready'`, source.ExtractionID, source.DocumentID).Scan(&raw)
		if missing(err) {
			return nil, workflowError{409, "Исходное извлечение недоступно"}
		}
		if err != nil {
			return nil, err
		}
		var fragments []ruleFragment
		if err = json.Unmarshal(raw, &fragments); err != nil {
			return nil, err
		}
		validator.Fragments[source.ExtractionID] = fragments
		validator.Documents[source.ExtractionID] = source.DocumentID
	}
	return validator, nil
}
func (v *sourceValidator) validate(source *ruleSource) error {
	if source == nil {
		return workflowError{400, "Каждому условию нужен источник"}
	}
	fragments, ok := v.Fragments[source.ExtractionID]
	if !ok || v.Documents[source.ExtractionID] != source.DocumentID || source.FragmentIndex < 0 || source.FragmentIndex >= len(fragments) {
		return workflowError{400, "Источник не принадлежит редакции или указан неверный фрагмент"}
	}
	if strings.TrimSpace(source.Quote) == "" || utf8.RuneCountInString(source.Quote) > 4000 || strings.ContainsRune(source.Quote, 0) {
		return workflowError{400, "Укажите цитату источника до 4000 символов"}
	}
	if source.Method != "extracted" && source.Method != "manual" {
		return workflowError{400, "Укажите способ получения цитаты"}
	}
	if source.Method == "extracted" && !strings.Contains(fragments[source.FragmentIndex].Text, source.Quote) {
		return workflowError{400, "Цитата не совпадает с распознанным текстом. Для сверки с оригиналом выберите ручное уточнение."}
	}
	source.Locator = fragments[source.FragmentIndex].Locator
	return nil
}

func validateNumberedRequirements(items []numberedRequirement, proofs *sourceValidator) error {
	if len(items) > 100 {
		return workflowError{400, "Допустимо не более 100 пунктов требований"}
	}
	seen := map[string]bool{}
	for i := range items {
		item := &items[i]
		item.Text = strings.TrimSpace(item.Text)
		item.SourceNumber = strings.TrimSpace(item.SourceNumber)
		if item.ID == "" || len(item.ID) > 80 || strings.ContainsRune(item.ID, 0) || seen[item.ID] {
			return workflowError{400, "У пунктов требований должны быть уникальные идентификаторы"}
		}
		if item.Text == "" || utf8.RuneCountInString(item.Text) > 1200 || strings.ContainsRune(item.Text, 0) {
			return workflowError{400, "Укажите текст пункта до 1200 символов"}
		}
		if item.SourceNumber != "" && !competitionSourceNumber.MatchString(item.SourceNumber) {
			return workflowError{400, "Укажите номер пункта источника в формате 1.2"}
		}
		if err := proofs.validate(&item.Source); err != nil {
			return err
		}
		item.Number = fmt.Sprintf("1.%d", i+1)
		seen[item.ID] = true
	}
	return nil
}

func validateRequirementTree(root *requirementNode, proofs *sourceValidator) (map[string]*requirementNode, error) {
	nodes := map[string]*requirementNode{}
	count := 0
	var visit func(*requirementNode, int) error
	visit = func(n *requirementNode, depth int) error {
		count++
		if count > 200 || depth > 8 || n.ID == "" || len(n.ID) > 80 || strings.ContainsRune(n.ID, 0) || nodes[n.ID] != nil {
			return workflowError{400, "Проверьте размер дерева и уникальность идентификаторов"}
		}
		nodes[n.ID] = n
		if n.Op != "" {
			if n.Op != "and" && n.Op != "or" || len(n.Children) == 0 || len(n.Children) > 100 || n.Attribute != "" || n.Source != nil || n.Required != nil || len(n.Value) > 0 || n.Period != nil || n.Selector != nil || n.GradeScale != nil || n.Operator != "" {
				return workflowError{400, "Группа должна содержать только оператор И/ИЛИ и непустые дочерние условия"}
			}
			for i := range n.Children {
				if err := visit(&n.Children[i], depth+1); err != nil {
					return err
				}
			}
			return validateNumericConjunction(n)
		}
		if len(n.Children) > 0 || n.Required == nil {
			return workflowError{400, "Укажите обязательность критерия"}
		}
		if proofs != nil {
			if err := proofs.validate(n.Source); err != nil {
				return err
			}
		} else if n.Source == nil {
			return workflowError{400, "У критерия нет источника"}
		}
		if n.Attribute != "average_grade" && n.GradeScale != nil {
			return workflowError{400, "Шкала допустима только для среднего балла"}
		}
		if n.Attribute != "achievement_count" && (n.Period != nil || n.Selector != nil) {
			return workflowError{400, "Период и вид достижений допустимы только для счётчика"}
		}
		switch n.Attribute {
		case "course", "average_grade", "achievement_count":
			if !map[string]bool{"eq": true, "gte": true, "lte": true, "between": true}[n.Operator] {
				return workflowError{400, "Неизвестная числовая операция"}
			}
			vals := []float64{}
			if n.Operator == "between" {
				var values []any
				if err := json.Unmarshal(n.Value, &values); err != nil || len(values) != 2 {
					return workflowError{400, "Укажите две границы диапазона"}
				}
				for _, raw := range values {
					value, ok := raw.(float64)
					if !ok {
						return workflowError{400, "Границы должны быть числами"}
					}
					vals = append(vals, value)
				}
			} else {
				var raw any
				if err := json.Unmarshal(n.Value, &raw); err != nil {
					return workflowError{400, "Укажите число"}
				}
				value, ok := raw.(float64)
				if !ok {
					return workflowError{400, "Укажите число"}
				}
				vals = []float64{value}
			}
			upper := 10000.0
			if n.Attribute == "course" {
				upper = 6
			}
			if n.Attribute == "average_grade" {
				if n.GradeScale == nil || math.IsNaN(*n.GradeScale) || *n.GradeScale <= 0 || *n.GradeScale > 100 {
					return workflowError{400, "Для среднего балла нужна шкала до 100"}
				}
				upper = *n.GradeScale
			}
			for _, val := range vals {
				if math.IsNaN(val) || math.IsInf(val, 0) || val < 0 || val > upper || (n.Attribute != "average_grade" && math.Trunc(val) != val) || (n.Attribute == "course" && val < 1) {
					return workflowError{400, "Числовое условие вне допустимого диапазона"}
				}
			}
			if len(vals) == 2 && vals[0] > vals[1] {
				return workflowError{400, "Границы диапазона перепутаны"}
			}
			if n.Attribute == "achievement_count" {
				if n.Selector == nil || !map[string]bool{"any": true, "publication": true, "academic": true, "olympiad": true, "project": true, "social": true, "sport": true, "other": true}[n.Selector.Kind] || len(n.Selector.VenueCategory) > 255 || strings.ContainsRune(n.Selector.VenueCategory, 0) {
					return workflowError{400, "Выберите вид достижений"}
				}
				if n.Selector.QuartileMax != nil && (*n.Selector.QuartileMax < 1 || *n.Selector.QuartileMax > 4 || n.Selector.Kind != "publication") {
					return workflowError{400, "Проверьте квартиль публикаций"}
				}
				if n.Selector.VenueCategory != "" && n.Selector.Kind != "publication" {
					return workflowError{400, "Категория издания применима к публикациям"}
				}
				if p := n.Period; p != nil {
					if p.LastYears < 0 {
						return workflowError{400, "Отрицательный период недопустим"}
					}
					if p.LastYears > 0 {
						if p.LastYears > 20 || p.Start != "" || p.End != "" {
							return workflowError{400, "Проверьте относительный период"}
						}
					} else {
						a, e := academicDate(p.Start)
						if e != nil {
							return e
						}
						b, e := academicDate(p.End)
						if e != nil {
							return e
						}
						if a.After(b) {
							return workflowError{400, "Период достижения задан неверно"}
						}
					}
				}
			}
		case "education_level", "study_status", "education_direction":
			values := []string{}
			if n.Operator == "in" {
				if err := json.Unmarshal(n.Value, &values); err != nil || len(values) == 0 || len(values) > 20 {
					return workflowError{400, "Укажите допустимые значения"}
				}
			} else if n.Operator == "eq" || (n.Operator == "contains" && n.Attribute == "education_direction") {
				var s string
				if err := json.Unmarshal(n.Value, &s); err != nil {
					return workflowError{400, "Укажите текстовое значение"}
				}
				values = []string{s}
			} else {
				return workflowError{400, "Неизвестная текстовая операция"}
			}
			for _, s := range values {
				if strings.TrimSpace(s) == "" || utf8.RuneCountInString(s) > 255 || strings.ContainsRune(s, 0) {
					return workflowError{400, "Некорректное значение"}
				}
				if n.Attribute == "education_level" && !map[string]bool{"bachelor": true, "specialist": true, "master": true, "postgraduate": true, "other": true}[s] {
					return workflowError{400, "Неизвестный уровень образования"}
				}
				if n.Attribute == "study_status" && !map[string]bool{"enrolled": true, "academic_leave": true, "graduated": true, "expelled": true, "transferred": true}[s] {
					return workflowError{400, "Неизвестный статус обучения"}
				}
			}
		case "manual_check":
			var text string
			if err := json.Unmarshal(n.Value, &text); err != nil || strings.TrimSpace(text) == "" || utf8.RuneCountInString(text) > 10000 || strings.ContainsRune(text, 0) || n.Operator != "unknown" || !*n.Required {
				return workflowError{400, "Ручная проверка должна оставаться обязательным неизвестным условием"}
			}
		case "unrestricted":
			var value bool
			if json.Unmarshal(n.Value, &value) != nil || !value || n.Operator != "eq" || !*n.Required {
				return workflowError{400, "Отсутствие ограничений должно быть явно подтверждено источником"}
			}
		default:
			return workflowError{400, "Неподдерживаемый критерий: сохраните его как ручную проверку"}
		}
		return nil
	}
	if err := visit(root, 0); err != nil {
		return nil, err
	}
	return nodes, nil
}

func validateNumericConjunction(n *requirementNode) error {
	if n.Op != "and" {
		return nil
	}
	type bounds struct{ lo, hi float64 }
	ranges := map[string]bounds{}
	var walk func(*requirementNode) error
	walk = func(node *requirementNode) error {
		if node.Op == "and" {
			for i := range node.Children {
				if err := walk(&node.Children[i]); err != nil {
					return err
				}
			}
			return nil
		}
		if node.Op != "" || node.Required == nil || !*node.Required || !map[string]bool{"course": true, "average_grade": true, "achievement_count": true}[node.Attribute] {
			return nil
		}
		raw, _ := json.Marshal([]any{node.Attribute, node.GradeScale, node.Selector, node.Period})
		key := string(raw)
		b, ok := ranges[key]
		if !ok {
			b = bounds{0, math.Inf(1)}
		}
		var val float64
		_ = json.Unmarshal(node.Value, &val)
		switch node.Operator {
		case "gte":
			b.lo = math.Max(b.lo, val)
		case "lte":
			b.hi = math.Min(b.hi, val)
		case "eq":
			b.lo = math.Max(b.lo, val)
			b.hi = math.Min(b.hi, val)
		case "between":
			var vals []float64
			_ = json.Unmarshal(node.Value, &vals)
			if len(vals) == 2 {
				b.lo = math.Max(b.lo, vals[0])
				b.hi = math.Min(b.hi, vals[1])
			}
		}
		if b.lo > b.hi {
			return workflowError{400, "Условия И содержат противоречащие числовые ограничения"}
		}
		ranges[key] = b
		return nil
	}
	return walk(n)
}
