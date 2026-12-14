import { useEffect, useState } from 'react';
import { api } from './api/driveApi';

type Proof = { documentId: string; extractionId: string; fragmentIndex: number; quote: string; method: string };
type Rule = { id: string; op?: string; children?: Rule[]; attribute?: string; operator?: string; value?: unknown; required?: boolean; gradeScale?: number | null; selector?: { kind: string; venueCategory?: string; quartileMax?: number }; period?: { lastYears?: number; start?: string; end?: string }; source?: Proof };
type Checklist = { id: string; name: string; required: boolean; source?: Proof };
type NumberedRequirement = { id: string; number?: string; text: string; sourceNumber?: string; source?: Proof };
type Metadata = { title: string; organizer: string; thematicDescription: string; sourceDescription: string };
export type RulesVersion = { id: string; data: Metadata; status: string; requirements: Rule; requirementItems: NumberedRequirement[]; requiredDocuments: Checklist[]; deadlineAt: string | null; deadlineTimezone: string; opensAt: string | null; evaluationDate: string | null; bibliometricAdvantage: boolean };
type Proposal = { id: string; fields: Record<string, { value: unknown; source?: Proof }>; requirements: Rule; requirementItems: NumberedRequirement[]; requiredDocuments: Checklist[]; sources: { documentId: string; extractionId: string }[]; issues: { id: string; code: string; field?: string; ruleIds?: string[]; source?: Proof }[] };
type Resolution = { issueId: string; decision: string; reason: string; ruleIds: string[] };
type Review = { metadataSources: Record<string, Proof>; resolutions: Resolution[]; reason: string };
type Extraction = { fragments: { text: string; locator: { page?: number; block?: number | string } }[] };
type Context = { root: string; version: string; proposal: Proposal; files: { id: string; name: string }[] };
const attributes: Record<string, string> = { course: 'Курс', average_grade: 'Средний балл', achievement_count: 'Количество достижений', education_level: 'Уровень образования', study_status: 'Статус обучения', education_direction: 'Направление подготовки', manual_check: 'Требуется ручная проверка', unrestricted: 'Ограничения отсутствуют' };
const enums: Record<string, Record<string, string>> = { education_level: { bachelor: 'Бакалавриат', specialist: 'Специалитет', master: 'Магистратура', postgraduate: 'Аспирантура', other: 'Другое' }, study_status: { enrolled: 'Обучается', academic_leave: 'Академический отпуск', graduated: 'Выпускник', expelled: 'Отчислен', transferred: 'Переведён' } };
const issueLabels: Record<string, string> = { criterion_mapping_failed: 'Некоторые критерии не удалось преобразовать. Проверьте полноту по оригиналу', model_review_required: 'Требования извлечены автоматически. Проверьте полноту, формулировки и источники', automatic_extraction_disabled: 'Автоматическое заполнение отключено; условия требуют проверки', unsupported_condition: 'Условие требует ручного разбора', ambiguous_logic: 'Неясна связь И / ИЛИ', grade_scale_missing: 'Не указана шкала среднего балла', missing_field: 'Поле не найдено', conflicting_field: 'Источники расходятся', deadline_ambiguous: 'Срок неоднозначен', documents_not_found: 'Не выделен перечень документов', unclassified_text: 'Неразобранный фрагмент', amendment_requires_review: 'Сверьте изменение условий', template_requires_review: 'Сверьте форму заявки', no_requirements_found: 'Условия не выделены', publication_period_ambiguous: 'Период публикаций неоднозначен', mixed_metadata_conditions: 'Условие внутри описания', document_or_eligibility_ambiguous: 'Документ или условие допуска', ambiguous_direction_list: 'Уточните направления подготовки', analysis_limit: 'Часть текста требует ручного разбора', long_block: 'Длинный блок требует ручного разбора', split_requirements_review: 'Документы обработаны по частям. Сверьте связи между пунктами', no_text: 'В одном из источников отсутствует распознанный текст' };
const fieldLabels: Record<string, string> = { title: 'Название', organizer: 'Организатор', thematicDescription: 'Научная тематика', deadlineAt: 'Срок подачи', opensAt: 'Начало подачи', requiredDocuments: 'Отсутствие дополнительных документов', bibliometricAdvantage: 'Преимущество по библиометрии' };
const uid = () => crypto.randomUUID();
const emptyRule = (): Rule => ({ id: uid(), attribute: 'manual_check', operator: 'unknown', value: '', required: true });
function leaves(rule: Rule): Rule[] { return rule.op ? (rule.children || []).flatMap(leaves) : [rule]; }
function localTime(value: string | null, zone: string) { if (!value) return ''; try { const parts = Object.fromEntries(new Intl.DateTimeFormat('sv-SE', { timeZone: zone || 'UTC', year: 'numeric', month: '2-digit', day: '2-digit', hour: '2-digit', minute: '2-digit', hourCycle: 'h23' }).formatToParts(new Date(value)).map(p => [p.type, p.value])); return `${parts.year}-${parts.month}-${parts.day}T${parts.hour}:${parts.minute}`; } catch { return ''; } }

function SourcePicker({ value, onChange, context }: { value?: Proof; onChange: (proof: Proof) => void; context: Context }) {
 const [open, setOpen] = useState(false); const [document, setDocument] = useState(value?.documentId || context.proposal.sources[0]?.documentId || ''); const [data, setData] = useState<Extraction | null>(null); const [error, setError] = useState('');
 const source = context.proposal.sources.find(s => s.documentId === document);
 useEffect(() => { if (!open || !source) return; const controller = new AbortController(); setData(null); setError(''); api<Extraction>(`/api/competitions/${context.root}/documents/${source.documentId}/text?` + new URLSearchParams({ version: context.version, extraction: source.extractionId }), { signal: controller.signal }).then(setData).catch(e => { if (!controller.signal.aborted) setError(e.message); }); return () => controller.abort(); }, [open, source, context.root, context.version]);
 function pick(index: number) { if (!data || !source) return; onChange({ documentId: source.documentId, extractionId: source.extractionId, fragmentIndex: index, quote: data.fragments[index].text.slice(0, 3000), method: 'extracted' }); }
 return <div className="rule-source"><p className="muted">{value ? `${context.files.find(f => f.id === value.documentId)?.name || 'Источник'} · фрагмент ${value.fragmentIndex + 1} · ${value.method === 'manual' ? 'ручное уточнение' : 'распознанный текст'}` : 'Источник не выбран'}</p>{value && <blockquote>{value.quote}</blockquote>}<button type="button" className="text-button" onClick={() => setOpen(!open)}>{open ? 'Скрыть источник' : 'Выбрать или уточнить источник'}</button>{open && <><label>Документ<select value={document} onChange={e => setDocument(e.target.value)}>{context.proposal.sources.map(s => <option key={s.documentId} value={s.documentId}>{context.files.find(f => f.id === s.documentId)?.name || 'Документ'}</option>)}</select></label>{error && <p role="alert">{error}</p>}{data && <label>Фрагмент<select value={value?.documentId === document ? value.fragmentIndex : ''} onChange={e => pick(Number(e.target.value))}><option value="" disabled>Выберите фрагмент</option>{data.fragments.map((f, i) => <option key={i} value={i}>{i + 1} · {f.locator.page ? `Страница ${f.locator.page}` : 'Блок'} · {f.text.slice(0, 100)}</option>)}</select></label>}{value && <><label>Цитата<textarea rows={3} maxLength={4000} value={value.quote} onChange={e => onChange({ ...value, quote: e.target.value, method: 'manual' })} /></label><p className="muted">Исправленную цитату сверяйте со скачанным оригиналом. Ручное уточнение сохраняется в истории.</p></>}</>}</div>;
}

function RuleEditor({ rule, onChange, context, depth = 0 }: { rule: Rule; onChange: (rule: Rule) => void; context: Context; depth?: number }) {
 const patch = (value: Partial<Rule>) => onChange({ ...rule, ...value });
 if (rule.op) return <fieldset className="rule-group"><label>Связь условий<select value={rule.op} onChange={e => patch({ op: e.target.value })}><option value="and">Выполнены все (И)</option><option value="or">Выполнено хотя бы одно (ИЛИ)</option></select></label>{(rule.children || []).map((child, i) => <div key={child.id}><RuleEditor rule={child} context={context} depth={depth + 1} onChange={next => patch({ children: rule.children!.map((r, j) => i === j ? next : r) })} /><button type="button" className="text-button" onClick={() => patch({ children: rule.children!.filter((_, j) => i !== j) })}>Удалить условие или группу</button></div>)}<div className="row-actions"><button type="button" className="secondary" onClick={() => patch({ children: [...(rule.children || []), emptyRule()] })}>Добавить условие</button>{depth < 7 && <button type="button" className="secondary" onClick={() => patch({ children: [...(rule.children || []), { id: uid(), op: 'or', children: [emptyRule()] }] })}>Добавить группу</button>}</div></fieldset>;
 const attr = rule.attribute || 'manual_check'; const numeric = ['course', 'average_grade', 'achievement_count'].includes(attr);
 return <fieldset className="rule-leaf"><label>Критерий<select value={attr} onChange={e => { const a = e.target.value; onChange({ id: rule.id, source: rule.source, attribute: a, operator: a === 'manual_check' ? 'unknown' : a === 'unrestricted' ? 'eq' : enums[a] ? 'in' : a === 'education_direction' ? 'contains' : 'gte', value: a === 'unrestricted' ? true : enums[a] ? [] : ['course', 'average_grade', 'achievement_count'].includes(a) ? 1 : '', required: true, ...(a === 'achievement_count' ? { selector: { kind: 'publication' } } : {}) }); }}>{Object.entries(attributes).map(([key, label]) => <option key={key} value={key}>{label}</option>)}</select></label>
  {!['manual_check', 'unrestricted'].includes(attr) && <label className="achievement-checkbox"><input type="checkbox" checked={!!rule.required} onChange={e => patch({ required: e.target.checked })} />Обязательное условие допуска</label>}
  {numeric && <><label>Сравнение<select value={rule.operator} onChange={e => patch({ operator: e.target.value, value: e.target.value === 'between' ? [0, 0] : 0 })}>{Object.entries({ eq: 'Равно', gte: 'Не менее', lte: 'Не более', between: 'В диапазоне включительно' }).map(([k, v]) => <option key={k} value={k}>{v}</option>)}</select></label>{rule.operator === 'between' ? [0, 1].map(i => <label key={i}>{i ? 'До' : 'От'}<input type="number" step={attr === 'average_grade' ? 'any' : 1} value={(rule.value as number[])[i]} onChange={e => { const values = [...rule.value as number[]]; values[i] = Number(e.target.value); patch({ value: values }); }} /></label>) : <label>Значение<input type="number" step={attr === 'average_grade' ? 'any' : 1} value={Number(rule.value)} onChange={e => patch({ value: Number(e.target.value) })} /></label>}{attr === 'average_grade' && <label>Максимум шкалы<input type="number" min={1} max={100} value={rule.gradeScale ?? ''} onChange={e => patch({ gradeScale: e.target.value ? Number(e.target.value) : null })} /></label>}</>}
  {enums[attr] && <div>{Object.entries(enums[attr]).map(([key, label]) => <label key={key} className="achievement-checkbox"><input type="checkbox" checked={(Array.isArray(rule.value) ? rule.value : [rule.value]).includes(key)} onChange={e => { const old = Array.isArray(rule.value) ? rule.value : [rule.value]; patch({ operator: 'in', value: e.target.checked ? [...old, key] : old.filter(v => v !== key) }); }} />{label}</label>)}</div>}
  {attr === 'education_direction' && <><label>Сравнение<select value={rule.operator} onChange={e => patch({ operator: e.target.value, value: '' })}><option value="contains">Содержит код или текст</option><option value="eq">Полное совпадение</option></select></label><label>Код или название<input value={String(rule.value)} onChange={e => patch({ value: e.target.value })} /></label></>}
  {attr === 'manual_check' && <label>Что нужно проверить<textarea value={String(rule.value)} maxLength={10000} onChange={e => patch({ value: e.target.value })} /><span className="muted">Такой пункт остаётся обязательным и не считается автоматически выполненным.</span></label>}
  {attr === 'unrestricted' && <p>Подтвердите по источнику, что ограничений для участников нет.</p>}
  {attr === 'achievement_count' && <><label>Вид достижения<select value={rule.selector?.kind || 'publication'} onChange={e => patch({ selector: { kind: e.target.value } })}>{Object.entries({ any: 'Все виды', publication: 'Публикация', academic: 'Учебное', olympiad: 'Олимпиада', project: 'Проект', social: 'Общественное', sport: 'Спорт', other: 'Другое' }).map(([k, v]) => <option key={k} value={k}>{v}</option>)}</select></label>{rule.selector?.kind === 'publication' && <><label>Категория издания (пусто — любая)<input value={rule.selector.venueCategory || ''} onChange={e => patch({ selector: { ...rule.selector!, venueCategory: e.target.value } })} /></label><label>Максимальный квартиль (пусто — любой)<input type="number" min={1} max={4} value={rule.selector.quartileMax || ''} onChange={e => patch({ selector: { ...rule.selector!, quartileMax: e.target.value ? Number(e.target.value) : undefined } })} /></label></>}<label>Период<select value={!rule.period ? 'all' : rule.period.lastYears ? 'relative' : 'fixed'} onChange={e => patch({ period: e.target.value === 'all' ? undefined : e.target.value === 'relative' ? { lastYears: 3 } : { start: '', end: '' } })}><option value="all">За всё время</option><option value="relative">Последние N лет на дату оценки</option><option value="fixed">Фиксированный период</option></select></label>{rule.period?.lastYears ? <label>Число лет<input type="number" min={1} max={20} value={rule.period.lastYears} onChange={e => patch({ period: { lastYears: Number(e.target.value) } })} /></label> : rule.period && <>{(['start', 'end'] as const).map(key => <label key={key}>{key === 'start' ? 'Начало' : 'Конец'}<input type="date" value={rule.period?.[key] || ''} onChange={e => patch({ period: { ...rule.period, [key]: e.target.value } })} /></label>)}</>}</>}
  <SourcePicker value={rule.source} onChange={source => patch({ source })} context={context} />
 </fieldset>;
}

function ReadRule({ rule }: { rule: Rule }) { if (rule.op) return <div className="rule-group"><strong>{rule.op === 'and' ? 'Все условия' : 'Любое из условий'}</strong>{rule.children?.map(r => <ReadRule key={r.id} rule={r} />)}</div>; const value = enums[rule.attribute || ''] ? (Array.isArray(rule.value) ? rule.value : [rule.value]).map(v => enums[rule.attribute!][String(v)] || String(v)).join(', ') : Array.isArray(rule.value) ? rule.value.join(' — ') : String(rule.value); return <div className="rule-leaf"><p>{attributes[rule.attribute || '']} · {({ eq: 'равно', gte: 'не менее', lte: 'не более', between: 'от / до', in: 'одно из', contains: 'содержит', unknown: 'нужна сверка' } as Record<string, string>)[rule.operator || '']} {value} · {rule.required ? 'обязательно' : 'дополнительный критерий'}</p>{rule.gradeScale && <p>Шкала: {rule.gradeScale}</p>}{rule.selector && <p>Вид: {rule.selector.kind} · {rule.selector.venueCategory || 'любая категория'}{rule.selector.quartileMax ? ` · квартиль до Q${rule.selector.quartileMax}` : ''}</p>}{rule.period && <p>Период: {rule.period.lastYears ? `последние ${rule.period.lastYears} лет на дату оценки` : `${rule.period.start} — ${rule.period.end}`}</p>}{rule.source && <blockquote>{rule.source.quote}</blockquote>}</div>; }


function ReadRequirementItems({ items }: { items: NumberedRequirement[] }) {
 return <ol className="competition-points" role="list">
   {items.map(item => <li key={item.id}>
    <strong>{item.number}.</strong> {item.text}
    {item.sourceNumber && <small className="muted"> · п. {item.sourceNumber} источника</small>}
   </li>)}
 </ol>;
}

function RequirementItemsEditor({ items, context, onChange }: { items: NumberedRequirement[]; context: Context; onChange: (items: NumberedRequirement[]) => void }) {
 function update(id: string, patch: Partial<NumberedRequirement>) {
  onChange(items.map(item => item.id === id ? { ...item, ...patch } : item));
 }
 return <section>
  <h3>Требования по пунктам</h3>
  {items.map((item, index) => <fieldset className="rule-leaf" key={item.id}>
   <legend>Пункт 1.{index + 1}</legend>
   <label>Текст требования<textarea required rows={3} maxLength={1200} value={item.text} onChange={event => update(item.id, { text: event.target.value })} /></label>
   <label>Номер в положении, если указан<input maxLength={39} value={item.sourceNumber ?? ''} onChange={event => update(item.id, { sourceNumber: event.target.value })} /></label>
   <SourcePicker context={context} value={item.source} onChange={source => update(item.id, { source })} />
   <button type="button" className="text-button" onClick={() => onChange(items.filter(point => point.id !== item.id))}>Удалить пункт</button>
  </fieldset>)}
  <button type="button" className="secondary" disabled={items.length >= 100} onClick={() => onChange([...items, { id: uid(), text: '' }])}>Добавить пункт</button>
 </section>;
}

export default function CompetitionRules({ root, version, latest, archived, published, files, admin, onSaved }: { root: string; version: RulesVersion; latest: boolean; archived: boolean; published: boolean; files: { id: string; name: string }[]; admin: boolean; onSaved: () => void }) {
 const [result, setResult] = useState<{ proposal: Proposal | null; review: Review | null; status: string; error: string } | null>(null); const [error, setError] = useState(''); const [busy, setBusy] = useState(false); const [tick, setTick] = useState(0);
 useEffect(() => { if (!admin) return; const controller = new AbortController(); let timer: number; api<typeof result>(`/api/competitions/${root}/requirements?version=${version.id}`, { signal: controller.signal }).then(data => { if (controller.signal.aborted) return; setResult(data); if (data && ['queued', 'running'].includes(data.status)) timer = window.setTimeout(() => setTick(t => t + 1), 4000); }).catch(e => { if (!controller.signal.aborted) setError(e.message); }); return () => { controller.abort(); window.clearTimeout(timer); }; }, [admin, root, version.id, tick]);
 async function action(path: string, data: object) { setBusy(true); setError(''); try { await api(`/api/competitions/${root}/${path}`, { method: 'POST', body: JSON.stringify(data) }); onSaved(); setTick(t => t + 1); } catch (e) { setError(e instanceof Error ? e.message : 'Ошибка сохранения'); } finally { setBusy(false); } }
 const items = version.requirementItems ?? [];
 return <section className="panel form-panel competition-section">
  <h2>{admin ? 'Требования и публикация' : 'Требования конкурса'}</h2>
  {error && <div className="alert-error" role="alert">{error}</div>}
  {admin ? <>
   {!result ? <p>Загрузка разбора…</p> : result.proposal
    ? <RulesReview key={result.proposal.id + version.id} proposal={result.proposal} review={result.review} version={version}
       context={{ root, version: version.id, proposal: result.proposal, files }} disabled={!latest || archived || busy} save={data => action('review', data)} />
    : <p>{result.status === 'failed' ? `Разбор не выполнен: ${result.error}` : result.status === 'not_queued'
      ? 'Разбор ещё не назначен. Для этой редакции запустите повтор обработки.'
      : 'Документы обрабатываются. Результат появится автоматически.'}</p>}
   {latest && !archived && <>
    <form onSubmit={event => { event.preventDefault(); const form = new FormData(event.currentTarget); void action('extract', { baseVersionId: version.id, reason: form.get('reason') }); }}>
     <label>Основание повторной обработки<input name="reason" required maxLength={1000} /></label>
     <button className="secondary" disabled={busy}>Повторить обработку</button>
    </form>
    <form onSubmit={event => { event.preventDefault(); const form = new FormData(event.currentTarget); void action('publication', { baseVersionId: version.id, action: form.get('action'), reason: form.get('reason'), acknowledged: form.get('ack') === 'on' }); }}>
     <label>Действие<select name="action"><option value="publish" disabled={version.status !== 'needs_review'}>Опубликовать проверенную редакцию</option>{published && <option value="withdraw">Отозвать активную публикацию</option>}</select></label>
     <label>Основание<input name="reason" required maxLength={1000} /></label>
     <label className="achievement-checkbox"><input name="ack" type="checkbox" required />Подтверждаю изменение публикации</label>
     <button className="primary" disabled={busy || (version.status !== 'needs_review' && !published)}>Применить</button>
    </form>
   </>}
  </> : <>
   <p>Срок подачи: {version.deadlineAt ? new Date(version.deadlineAt).toLocaleString('ru-RU', { timeZone: version.deadlineTimezone || 'UTC' }) : 'Не указан'} · {version.deadlineTimezone}</p>
   <p>Дата оценки: {version.evaluationDate}</p>
   {items.length > 0 && <ReadRequirementItems items={items} />}
   {version.requirements?.id && (items.length
    ? <details><summary>Условия допуска</summary><ReadRule rule={version.requirements} /></details>
    : <ReadRule rule={version.requirements} />)}
   {version.requiredDocuments.map(doc => <p key={doc.id}>{doc.required ? 'Обязательно' : 'При наличии'} · {doc.name}</p>)}
  </>}
 </section>;
}

function RulesReview({ proposal, review, version, context, disabled, save }: { proposal: Proposal; review: Review | null; version: RulesVersion; context: Context; disabled: boolean; save: (data: object) => Promise<void> }) {
 const field = (key: string) => proposal.fields[key]?.value;
 const [data, setData] = useState<Metadata>(review ? version.data : { ...version.data, ...Object.fromEntries(['title', 'organizer', 'thematicDescription'].filter(k => typeof field(k) === 'string').map(k => [k, field(k)])) });
 const [tree, setTree] = useState<Rule>(structuredClone(review ? version.requirements : proposal.requirements)); const [docs, setDocs] = useState<Checklist[]>(structuredClone(review ? version.requiredDocuments : proposal.requiredDocuments));
 const [items, setItems] = useState<NumberedRequirement[]>(structuredClone((review ? version.requirementItems : proposal.requirementItems) ?? []));
 const [sources, setSources] = useState<Record<string, Proof>>(() => {
  if (review) return review.metadataSources;
  const entries = [
   ['title', proposal.fields.title?.source], ['organizer', proposal.fields.organizer?.source],
   ['thematicDescription', proposal.fields.thematicDescription?.source],
   ['deadlineAt', proposal.fields.deadlineDate?.source ?? proposal.fields.deadlineTime?.source],
   ['opensAt', proposal.fields.opensDate?.source ?? proposal.fields.opensTime?.source],
   ['bibliometricAdvantage', proposal.fields.bibliometricAdvantage?.source],
  ] as const;
  const selected: Record<string, Proof> = {};
  for (const [name, proof] of entries) if (proof) selected[name] = proof;
  return selected;
 });
 const [deadline, setDeadline] = useState(review ? localTime(version.deadlineAt, version.deadlineTimezone)
  : field('deadlineDate') && field('deadlineTime') ? `${field('deadlineDate')}T${field('deadlineTime')}` : '');
 const [zone, setZone] = useState(review ? version.deadlineTimezone : String(field('deadlineTimezone') || ''));
 const [opens, setOpens] = useState(review ? localTime(version.opensAt, version.deadlineTimezone)
  : field('opensDate') && field('opensTime') ? `${field('opensDate')}T${field('opensTime')}` : '');
 const [date, setDate] = useState(review ? version.evaluationDate || '' : String(field('evaluationDate') || ''));
 const [biblio, setBiblio] = useState(review ? version.bibliometricAdvantage : field('bibliometricAdvantage') === true);
 const [resolutions, setResolutions] = useState<Resolution[]>(review?.resolutions || proposal.issues.map(i => ({ issueId: i.id, decision: i.ruleIds?.length ? 'rule' : 'verified', ruleIds: i.ruleIds || [], reason: '' }))); const [reason, setReason] = useState(''); const [ack, setAck] = useState(false);
 const allLeaves = leaves(tree); const proofKeys = ['title', 'organizer', 'thematicDescription', 'deadlineAt', ...(opens ? ['opensAt'] : []), ...(biblio ? ['bibliometricAdvantage'] : []), ...(!docs.length ? ['requiredDocuments'] : [])];
 return <form onSubmit={event => {
  event.preventDefault();
  void save({
   baseVersionId: version.id, proposalId: proposal.id, data, deadlineLocal: deadline, deadlineTimezone: zone,
   opensLocal: opens, evaluationDate: date, bibliometricAdvantage: biblio, requirements: tree,
   requirementItems: items, requiredDocuments: docs,
   metadataSources: Object.fromEntries(proofKeys.filter(key => sources[key]).map(key => [key, sources[key]])),
   resolutions, reason, documentsReviewed: ack, acknowledged: ack,
  });
 }}>
  <fieldset disabled={disabled}>
   <p className="muted">Сверьте требования и цитаты с оригиналом. Проверьте связи И/ИЛИ перед подтверждением.</p>
   {(['title', 'organizer', 'thematicDescription'] as const).map(key => <label key={key}>{fieldLabels[key]}
    <textarea required maxLength={key === 'thematicDescription' ? 10000 : 255} rows={key === 'thematicDescription' ? 3 : 1}
     value={data[key]} onChange={event => setData({ ...data, [key]: event.target.value })} />
   </label>)}
   <label>Окончание подачи, местное время<input type="datetime-local" required value={deadline} onChange={event => setDeadline(event.target.value)} /></label>
   <label>Часовой пояс<input required value={zone} placeholder="Europe/Moscow или UTC" onChange={event => setZone(event.target.value)} /></label>
   <label>Начало подачи, если задано<input type="datetime-local" value={opens} onChange={event => setOpens(event.target.value)} /></label>
   <label>Дата оценки условий и относительных периодов<input type="date" required value={date} onChange={event => setDate(event.target.value)} /></label>
   <label className="achievement-checkbox"><input type="checkbox" checked={biblio} onChange={event => setBiblio(event.target.checked)} />В положении предусмотрено преимущество по библиометрии</label>
   <details>
    <summary>Источники полей</summary>
    {proofKeys.map(key => <div key={key}>
     <h4>{fieldLabels[key]}</h4>
     <SourcePicker context={context} value={sources[key]} onChange={source => setSources({ ...sources, [key]: source })} />
    </div>)}
   </details>
   <RequirementItemsEditor items={items} context={context} onChange={setItems} />
   <h3>Условия допуска</h3>
   <RuleEditor rule={tree} onChange={setTree} context={context} />
   <h3>Документы для заявки</h3>
   {docs.map(doc => {
    const update = (patch: Partial<Checklist>) => setDocs(docs.map(entry => entry.id === doc.id ? { ...entry, ...patch } : entry));
    return <fieldset key={doc.id}>
     <label>Название<input required maxLength={500} value={doc.name} onChange={event => update({ name: event.target.value })} /></label>
     <label className="achievement-checkbox"><input type="checkbox" checked={doc.required} onChange={event => update({ required: event.target.checked })} />Обязателен</label>
     <SourcePicker context={context} value={doc.source} onChange={source => update({ source })} />
     <button type="button" className="text-button" onClick={() => setDocs(docs.filter(entry => entry.id !== doc.id))}>Удалить документ</button>
    </fieldset>;
   })}
   <button type="button" className="secondary" onClick={() => setDocs([...docs, { id: uid(), name: '', required: true }])}>Добавить документ</button>
   <h3>Замечания извлечения · {proposal.issues.length}</h3>
   {proposal.issues.map((issue, index) => {
    const resolution = resolutions[index];
    const update = (patch: Partial<Resolution>) => setResolutions(resolutions.map((entry, i) => i === index ? { ...entry, ...patch } : entry));
    const links = resolution.decision === 'document'
     ? docs.filter(doc => doc.required).map(doc => ({ id: doc.id, label: doc.name }))
     : allLeaves.filter(rule => rule.required).map((rule, i) => ({ id: rule.id, label: `${i + 1}. ${attributes[rule.attribute || '']} · ${String(rule.value).slice(0, 80)}` }));
    return <details key={issue.id}>
     <summary>{index + 1}. {issueLabels[issue.code] || 'Проверьте качество распознавания'}{issue.field ? ` · ${fieldLabels[issue.field] || 'поле'}` : ''}{resolution.reason ? ' · решение заполнено' : ''}</summary>
     {issue.source && <blockquote>{issue.source.quote}</blockquote>}
     <label>Решение<select value={resolution.decision} onChange={event => update({ decision: event.target.value, ruleIds: [] })}>
      {Object.entries({ rule: 'Сохранено в обязательном условии', document: 'Учтено в обязательном документе', verified: 'Проверено по оригиналу', informational: 'Информационный фрагмент', superseded: 'Заменено изменением условий' }).map(([key, value]) => <option key={key} value={key}>{value}</option>)}
     </select></label>
     {['rule', 'superseded', 'document'].includes(resolution.decision) && <label>Связанные пункты
      <select multiple value={resolution.ruleIds} onChange={event => update({ ruleIds: Array.from(event.target.selectedOptions, option => option.value) })}>
       {links.map(item => <option key={item.id} value={item.id}>{item.label}</option>)}
      </select>
     </label>}
     <label>Основание решения<textarea required maxLength={1000} value={resolution.reason} onChange={event => update({ reason: event.target.value })} /></label>
    </details>;
   })}
   <label>Основание проверки редакции<textarea required maxLength={1000} value={reason} onChange={event => setReason(event.target.value)} /></label>
   <label className="achievement-checkbox"><input type="checkbox" required checked={ack} onChange={event => setAck(event.target.checked)} />Сверены все документы, условия, сроки, часовой пояс и комплект заявки</label>
   <button className="primary">Сохранить проверенные условия в новой редакции</button>
  </fieldset>
 </form>;
}
