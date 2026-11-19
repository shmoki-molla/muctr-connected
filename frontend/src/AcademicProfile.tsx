import { useEffect, useRef, useState, type FormEvent } from 'react';
import { api, downloadAcademicDocument, type Student } from './api/driveApi';
import { achievementStatuses } from './AchievementCard';

type Completeness = { kind: string; periodStart: string; periodEnd: string; state: string; source: string };
type ProfileData = { validFrom: string; validTo: string; educationLevel: string; educationDirection: string; studyStatus: string; faculty: string; groupName: string; course: number | null; averageGrade: number | null; gradeScaleMax: number | null; gradePeriodStart: string; gradePeriodEnd: string; gradeCalculationRule: string; source: string; documentIds: string[]; completeness: Completeness[] };
type Version = { id: string; profileId: string; studentId: string; version: number; status: string; comment: string; reason: string; createdAt: string; reviewedAt: string | null; reviewedBy: string; completenessCurrent: boolean; data: ProfileData };
type Response = { asOf: string; profiles: Version[]; history: Version[]; effective: Version | null; ambiguous: boolean; gradeUnavailable: boolean; effectiveCompleteness: Completeness[]; events: { at: string; actor: string; action: string; version: number; reason: string }[] };
type SourceDocument = { id: string; name: string; status: string; error: string; text: string; fragments: { text: string; locator: { page?: number; block?: string } }[]; warnings: { code: string }[] };
const levels: Record<string, string> = { unknown: 'Неизвестно', bachelor: 'Бакалавриат', specialist: 'Специалитет', master: 'Магистратура', postgraduate: 'Аспирантура', other: 'Другое' };
const studyStatuses: Record<string, string> = { unknown: 'Неизвестно', enrolled: 'Обучается', academic_leave: 'Академический отпуск', graduated: 'Выпущен', expelled: 'Отчислен', transferred: 'Переведён' };
const kinds: Record<string, string> = { publication: 'Публикации', academic: 'Учебные достижения', olympiad: 'Олимпиады', project: 'Проекты', social: 'Общественная деятельность', sport: 'Спорт', other: 'Другие достижения' };
const completenessStates: Record<string, string> = { unknown: 'Неизвестно', partial: 'Частичные сведения', complete: 'Полная опись' };
function today() { const date = new Date(); return `${date.getFullYear()}-${String(date.getMonth() + 1).padStart(2, '0')}-${String(date.getDate()).padStart(2, '0')}`; }

function ProfileValues({ version }: { version: Version }) {
 const d = version.data;
 return <><dl className="achievement-values">
  <div><dt>Период действия</dt><dd>{d.validFrom} — {d.validTo || 'без указанного окончания'}</dd></div>
  <div><dt>Уровень / статус</dt><dd>{levels[d.educationLevel]} · {studyStatuses[d.studyStatus]}</dd></div>
  <div><dt>Направление</dt><dd>{d.educationDirection || 'Неизвестно'}</dd></div>
  <div><dt>Факультет / группа</dt><dd>{d.faculty || 'Неизвестно'} · {d.groupName || 'Неизвестно'}</dd></div>
  <div><dt>Курс</dt><dd>{d.course ?? 'Неизвестно'}</dd></div>
  <div><dt>Средний балл</dt><dd>{d.averageGrade === null ? 'Неизвестно' : `${d.averageGrade} из ${d.gradeScaleMax} · ${d.gradePeriodStart} — ${d.gradePeriodEnd}`}</dd></div>
  {d.averageGrade !== null && <div><dt>Правило расчёта</dt><dd>{d.gradeCalculationRule}</dd></div>}
  <div><dt>Источник</dt><dd>{d.source || 'Не указан'}</dd></div>
 </dl>
 {!!d.completeness.length && <><h3>Заявленная полнота портфолио</h3>{d.completeness.map((entry, index) => <p key={index}>{kinds[entry.kind]} · {entry.periodStart} — {entry.periodEnd} · {completenessStates[entry.state]}<br /><small>{entry.source || 'Источник не указан'}</small></p>)}
  {version.status === 'confirmed' && !version.completenessCurrent && <div className="alert-error">Состав достижений изменился либо отсутствует актуальная проверка описи. Полнота считается неизвестной до новой проверки. Учебные сведения сохраняют свой статус.</div>}
  {version.status !== 'confirmed' && <p className="muted">Эта отметка полноты ещё не действует как подтверждённая.</p>}
 </>}
 </>;
}

function Editor({ version, documents, busy, onSave, onCancel }: { version: Version | null; documents: SourceDocument[]; busy: boolean; onSave: (data: ProfileData, reason: string) => Promise<void>; onCancel: () => void }) {
 const d = version?.data;
 const [hasGrade, setHasGrade] = useState(d?.averageGrade !== null && d?.averageGrade !== undefined);
 const [completeness, setCompleteness] = useState<Completeness[]>(d?.completeness.map(entry => ({ ...entry })) || []);
 const [ids, setIds] = useState<string[]>(d?.documentIds || []);
 function field(name: string, label: string, value: string | number | null | undefined, type = 'text', required = false) { return <label>{label}<input name={name} type={type} required={required} step={type === 'number' ? '0.001' : undefined} defaultValue={value ?? ''} maxLength={1000} /></label>; }
 function changeEntry(index: number, name: keyof Completeness, value: string) { setCompleteness(entries => entries.map((entry, i) => i === index ? { ...entry, [name]: value } : entry)); }
 async function save(event: FormEvent<HTMLFormElement>) {
  event.preventDefault(); const form = new FormData(event.currentTarget); const value = (name: string) => String(form.get(name) || '').trim();
  await onSave({ validFrom: value('validFrom'), validTo: value('validTo'), educationLevel: value('educationLevel'), educationDirection: value('educationDirection'), studyStatus: value('studyStatus'), faculty: value('faculty'), groupName: value('groupName'), course: value('course') ? Number(value('course')) : null, averageGrade: hasGrade ? Number(value('averageGrade')) : null, gradeScaleMax: hasGrade ? Number(value('gradeScaleMax')) : null, gradePeriodStart: value('gradePeriodStart'), gradePeriodEnd: value('gradePeriodEnd'), gradeCalculationRule: value('gradeCalculationRule'), source: value('source'), documentIds: ids, completeness }, value('reason'));
 }
 return <form onSubmit={save} className="academic-editor"><fieldset disabled={busy}>
  <h2>{version ? 'Новая версия учебных сведений' : 'Новый период учебных сведений'}</h2>
  <div className="form-row">{field('validFrom', 'Действует с', d?.validFrom || today(), 'date', true)}{field('validTo', 'Действует по · необязательно', d?.validTo, 'date')}</div>
  <div className="form-row"><label>Уровень образования<select name="educationLevel" defaultValue={d?.educationLevel || 'unknown'}>{Object.entries(levels).map(([value, name]) => <option value={value} key={value}>{name}</option>)}</select></label><label>Статус обучения<select name="studyStatus" defaultValue={d?.studyStatus || 'unknown'}>{Object.entries(studyStatuses).map(([value, name]) => <option value={value} key={value}>{name}</option>)}</select></label></div>
  {field('educationDirection', 'Направление и код подготовки', d?.educationDirection)}
  <div className="form-row">{field('faculty', 'Факультет', d?.faculty)}{field('groupName', 'Группа', d?.groupName)}</div>
  <label>Курс<select name="course" defaultValue={d?.course || ''}><option value="">Неизвестно</option>{[1, 2, 3, 4, 5, 6].map(n => <option key={n} value={n}>{n}</option>)}</select></label>
  <label className="achievement-checkbox"><input type="checkbox" checked={hasGrade} onChange={e => setHasGrade(e.target.checked)} />Средний балл известен</label>
  {hasGrade && <><div className="form-row">{field('averageGrade', 'Средний балл', d?.averageGrade, 'number', true)}{field('gradeScaleMax', 'Максимум шкалы', d?.gradeScaleMax || 5, 'number', true)}</div><div className="form-row">{field('gradePeriodStart', 'Начало периода оценок', d?.gradePeriodStart, 'date', true)}{field('gradePeriodEnd', 'Конец периода оценок', d?.gradePeriodEnd, 'date', true)}</div><label>Правило получения среднего балла<textarea name="gradeCalculationRule" rows={2} required maxLength={1000} defaultValue={d?.gradeCalculationRule} placeholder="Какие аттестации учтены, как получено значение" /></label></>}
  <label>Источник учебных сведений<textarea name="source" rows={3} maxLength={1000} defaultValue={d?.source} placeholder="Документ, его дата и реквизиты либо основание ручной проверки" /></label>
  <h3>Подтверждающие документы</h3>{documents.length ? documents.map(doc => <label className="achievement-checkbox" key={doc.id}><input type="checkbox" checked={ids.includes(doc.id)} onChange={e => setIds(old => e.target.checked ? [...old, doc.id] : old.filter(id => id !== doc.id))} />{doc.name}</label>) : <p className="muted">Документов нет. Можно указать текстовый источник, который проверит сотрудник.</p>}
  <h3>Полнота сведений о достижениях</h3><p className="muted">Полная опись означает, что все достижения указанного вида за период внесены и проверены. Пустой список означает неизвестную полноту.</p>
  {completeness.map((entry, index) => <section className="achievement-history" key={index}><div className="form-row"><label>Вид<select value={entry.kind} onChange={e => changeEntry(index, 'kind', e.target.value)}>{Object.entries(kinds).map(([value, name]) => <option key={value} value={value}>{name}</option>)}</select></label><label>Состояние<select value={entry.state} onChange={e => changeEntry(index, 'state', e.target.value)}>{Object.entries(completenessStates).map(([value, name]) => <option key={value} value={value}>{name}</option>)}</select></label></div><div className="form-row"><label>Начало периода<input type="date" required value={entry.periodStart} onChange={e => changeEntry(index, 'periodStart', e.target.value)} /></label><label>Конец периода<input type="date" required value={entry.periodEnd} onChange={e => changeEntry(index, 'periodEnd', e.target.value)} /></label></div><label>Источник и основание описи<textarea rows={2} maxLength={500} value={entry.source} onChange={e => changeEntry(index, 'source', e.target.value)} /></label><button type="button" className="text-button danger" onClick={() => setCompleteness(old => old.filter((_, i) => i !== index))}>Удалить отметку</button></section>)}
  <button type="button" className="secondary" disabled={completeness.length >= 20} onClick={() => setCompleteness(old => [...old, { kind: 'publication', periodStart: '', periodEnd: '', state: 'unknown', source: '' }])}>Добавить период полноты</button>
  <label>Причина изменения<textarea name="reason" rows={2} maxLength={1000} required /></label>
 </fieldset><div className="row-actions"><button className="primary" disabled={busy}>Сохранить черновик</button><button type="button" className="secondary" disabled={busy} onClick={onCancel}>Отмена</button></div></form>;
}

export default function AcademicProfile({ admin, studentId, students }: { admin: boolean; studentId: string | null; students: Student[] }) {
 const lastQuery = useRef('');
 const [selected, setSelected] = useState(studentId || ''); const [asOf, setAsOf] = useState(today());
 const [response, setResponse] = useState<Response | null>(null); const [documents, setDocuments] = useState<SourceDocument[]>([]);
 const [revision, setRevision] = useState(0); const [loading, setLoading] = useState(false); const [busy, setBusy] = useState(false); const [error, setError] = useState('');
 const [editor, setEditor] = useState<{ version: Version | null } | null>(null); const [comment, setComment] = useState(''); const [ack, setAck] = useState(false); const [preview, setPreview] = useState<SourceDocument | null>(null);
 useEffect(() => { if (admin && !selected && students.length) setSelected(students[0].id); }, [admin, selected, students]);
 useEffect(() => {
  if (!selected) return; const controller = new AbortController(); let timer: number | undefined;
  const key = selected + '|' + asOf; if (lastQuery.current !== key) { setLoading(true); setError(''); lastQuery.current = key; }
  const query = new URLSearchParams({ student: selected, asOf });
  Promise.all([api<Response>('/api/academic-profiles?' + query, { signal: controller.signal }), api<SourceDocument[]>('/api/academic-documents?student=' + selected, { signal: controller.signal })]).then(([profiles, docs]) => {
   if (controller.signal.aborted) return; setResponse(profiles); setDocuments(docs); setLoading(false);
   if (docs.some(doc => doc.status === 'queued' || doc.status === 'running')) timer = window.setTimeout(() => setRevision(v => v + 1), 4000);
  }).catch(err => { if (!controller.signal.aborted) { setError(err.message); setLoading(false); } });
  return () => { controller.abort(); window.clearTimeout(timer); };
 }, [selected, asOf, revision]);
 function refresh() { setError(''); setRevision(v => v + 1); }
 async function save(data: ProfileData, reason: string) {
  setBusy(true); setError('');
  try { await api('/api/academic-profiles', { method: 'POST', body: JSON.stringify({ studentId: selected, profileId: editor?.version?.profileId || '', baseVersionId: editor?.version?.id || '', reason, data }) }); setEditor(null); refresh(); }
  catch (err) { setError(err instanceof Error ? err.message : 'Не удалось сохранить профиль'); }
  finally { setBusy(false); }
 }
 async function action(version: Version, name: string) {
  setBusy(true); setError('');
  try { await api('/api/academic-profiles/' + version.id + '/actions', { method: 'POST', body: JSON.stringify({ action: name, comment, acknowledged: ack }) }); setComment(''); setAck(false); refresh(); }
  catch (err) { setError(err instanceof Error ? err.message : 'Не удалось выполнить действие'); }
  finally { setBusy(false); }
 }
 async function upload(event: FormEvent<HTMLFormElement>) {
  event.preventDefault(); const form = event.currentTarget; const data = new FormData(form); const file = data.get('file');
  if (!(file instanceof File) || !file.size || file.size > 25 * 1024 * 1024) { setError('Выберите файл от 1 байта до 25 МБ'); return; }
  setBusy(true); setError(''); try { await api('/api/academic-documents', { method: 'POST', body: data }); form.reset(); refresh(); } catch (err) { setError(err instanceof Error ? err.message : 'Не удалось загрузить'); } finally { setBusy(false); }
 }
 async function readDocument(doc: SourceDocument) {
  setBusy(true); setError(''); try { const docs = await api<SourceDocument[]>('/api/academic-documents?' + new URLSearchParams({ student: selected, document: doc.id })); setPreview(docs[0] || null); } catch (err) { setError(err instanceof Error ? err.message : 'Не удалось получить текст'); } finally { setBusy(false); }
 }
 return <section aria-label="Учебный профиль">
  <p className="muted">Сведения действуют в заданном периоде и проходят проверку сотрудником. Курс и средний балл не вычисляются из года поступления или загруженных учебных работ.</p>
  <div className="form-row">{admin && <label>Студент<select value={selected} disabled={busy} onChange={e => { setSelected(e.target.value); setEditor(null); setPreview(null); }}>{students.map(student => <option value={student.id} key={student.id}>{student.fullName}</option>)}</select></label>}<label>Сведения на дату<input type="date" value={asOf} disabled={busy} onChange={e => { setAsOf(e.target.value || today()); setEditor(null); }} /></label></div>
  {error && <div className="alert-error" role="alert">{error}</div>}
  {!selected ? <p>Выберите студента</p> : <>
   <div className="row-actions"><button className="secondary" disabled={busy} onClick={refresh}>Обновить</button><button className="primary" disabled={busy || loading} onClick={() => setEditor({ version: null })}>Новый период</button></div>
   {loading ? <p role="status">Загрузка…</p> : response && <>
    <section className="panel form-panel academic-section"><h2>Подтверждённые сведения на {asOf}</h2>{response.gradeUnavailable && <p className="muted">На выбранную дату период оценок ещё не завершён: средний балл считается неизвестным.</p>}{response.ambiguous ? <div className="alert-error">Найдены пересекающиеся подтверждённые периоды. Требуется проверка сотрудником.</div> : response.effective ? <ProfileValues version={response.effective} /> : <p>Подтверждённых сведений на эту дату нет. Неизвестные значения не считаются нулевыми.</p>}</section>
    {response.profiles.map(version => <section className="panel form-panel academic-section" key={version.profileId}><h2>Версия {version.version} · {achievementStatuses[version.status]}</h2>{version.comment && <p className="notice">Комментарий: {version.comment}</p>}<ProfileValues version={version} />
     {version.status !== 'pending_review' && <button className="secondary" disabled={busy} onClick={() => setEditor({ version })}>Создать исправленную версию</button>}
     {version.status === 'draft' && <button className="primary" disabled={busy} onClick={() => action(version, 'submit')}>Отправить на проверку</button>}
     {admin && version.status === 'pending_review' && <div className="row-actions"><button className="primary" disabled={busy || !ack || !comment.trim()} onClick={() => action(version, 'confirm')}>Подтвердить</button><button className="secondary" disabled={busy || !comment.trim()} onClick={() => action(version, 'return')}>Вернуть на исправление</button><button className="secondary" disabled={busy || !comment.trim()} onClick={() => action(version, 'reject')}>Отклонить</button></div>}
     {admin && version.status === 'confirmed' && <button className="secondary" disabled={busy || !comment.trim()} onClick={() => action(version, 'revoke')}>Отозвать подтверждение</button>}
    </section>)}
    {admin && <section className="panel form-panel academic-section"><label>Комментарий и основание решения<textarea value={comment} onChange={e => setComment(e.target.value)} rows={3} maxLength={1000} /></label><label className="achievement-checkbox"><input type="checkbox" checked={ack} onChange={e => setAck(e.target.checked)} />Проверены учебные сведения, источники и заявленные периоды полноты</label></section>}
    {editor && <section className="panel form-panel academic-section"><Editor key={editor.version?.id || 'new'} version={editor.version} documents={documents} busy={busy} onSave={save} onCancel={() => setEditor(null)} /></section>}
    <details className="academic-section"><summary>История версий · {response.history.length}</summary>{response.history.map(version => <section className="achievement-history" key={version.id}><h3>Версия {version.version} · {achievementStatuses[version.status]}</h3><p>{new Date(version.createdAt).toLocaleString('ru-RU')} · {version.reason}</p>{version.reviewedBy && <p>Проверил: {version.reviewedBy} · {version.comment}</p>}<details><summary>Сведения версии</summary><ProfileValues version={version} />{version.data.documentIds.map(id => <p key={id}><button className="text-button" onClick={async () => { try { await downloadAcademicDocument(id, documents.find(doc => doc.id === id)?.name || 'подтверждение'); } catch (err) { setError(err instanceof Error ? err.message : 'Не удалось скачать'); } }}>Скачать источник: {documents.find(doc => doc.id === id)?.name || id}</button></p>)}</details></section>)}</details>
    <details className="academic-section"><summary>Решения и изменения · {response.events.length}</summary>{response.events.map((event, index) => <p key={index}>{new Date(event.at).toLocaleString('ru-RU')} · {event.actor} · {({ version_created: 'Создана версия', submit: 'Отправлено на проверку', confirm: 'Подтверждено', return: 'Возвращено', reject: 'Отклонено', revoke: 'Подтверждение отозвано' } as Record<string, string>)[event.action] || event.action} · версия {event.version} · {event.reason}</p>)}</details>
   </>}
   <section className="panel form-panel academic-section"><h2>Учебные подтверждения</h2>{!admin && <form onSubmit={upload}><label>Выписка, справка или другой источник<input name="file" type="file" required accept=".pdf,.docx,.jpg,.jpeg,.png" /></label><button className="primary" disabled={busy}>Загрузить документ</button></form>}<p className="muted">PDF/DOCX/JPG/PNG до 25 МБ. Документы распознаются для чтения; значения в профиль вносятся отдельно. Показаны последние 100 файлов.</p>
    {documents.map(doc => <article className="achievement-history" key={doc.id}><h3>{doc.name}</h3><p>{doc.status === 'succeeded' ? 'Текст обработан' : doc.status === 'failed' ? 'Не удалось обработать текст' : 'Обработка…'}</p>{doc.error && <p>{doc.error}</p>}<div className="row-actions"><button className="secondary" disabled={busy} onClick={() => readDocument(doc)}>Прочитать текст</button><button className="text-button" onClick={async () => { try { await downloadAcademicDocument(doc.id, doc.name); } catch (err) { setError(err instanceof Error ? err.message : 'Не удалось скачать'); } }}>Скачать оригинал</button></div></article>)}
    {preview && <section className="academic-preview"><h3>{preview.name}</h3><button className="text-button" onClick={() => setPreview(null)}>Скрыть текст</button>{preview.warnings.length > 0 && <p>При распознавании обнаружены пропуски или неоднозначности. Сверьте текст с оригиналом.</p>}{preview.fragments.length > 200 && <p>Показаны первые 200 фрагментов. Для остальных сведений используйте оригинал.</p>}{preview.fragments.length ? preview.fragments.slice(0, 200).map((fragment, index) => <details key={index}><summary>{fragment.locator.page ? `Страница ${fragment.locator.page}` : `Блок ${fragment.locator.block || index + 1}`}</summary><p>{fragment.text}</p></details>) : <p>Текст пока отсутствует. Используйте оригинал документа.</p>}</section>}
   </section>
  </>}
 </section>;
}
