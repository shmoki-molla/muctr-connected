import { useEffect, useRef, useState, type FormEvent } from 'react';
import CompetitionRules, { type RulesVersion } from './CompetitionRules';
import { api, downloadCompetitionDocument } from './api/driveApi';

type Metadata = { title: string; organizer: string; sourceDescription: string; thematicDescription: string };
type Version = RulesVersion & { id: string; competitionId: string; version: number; status: string; reason: string; createdAt: string; data: Metadata; deadlineAt: string | null; deadlineTimezone: string };
type Source = { id: string; name: string; role: string; size: number; status: string; error: string; warnings: { code: string }[] };
type Item = { id: string; version: Version; archived: boolean; processing: boolean };
type Detail = { id: string; version: Version; latestVersionId: string; publishedVersionId: string; archived: boolean; documents: Source[]; history: Version[]; events: { at: string; actor: string; action: string; reason: string; version: number }[] };
type Text = { documentId: string; extractionId: string; text: string; fragments: { text: string; locator: { page?: number; block?: string } }[]; warnings: { code: string }[]; status: string; error: string };
const roles: Record<string, string> = { regulations: 'Положение', appendix: 'Приложение', amendment: 'Изменение условий', application_template: 'Форма заявки' };
const statuses: Record<string, string> = { draft: 'Черновик · условия не проверены', needs_review: 'Условия проверены · готовы к публикации', published: 'Опубликовано', withdrawn: 'Отозвано' };
const processingStatuses: Record<string, string> = { queued: 'В очереди обработки', running: 'Распознавание текста…', succeeded: 'Текст обработан', failed: 'Ошибка обработки текста', not_queued: 'Обработка не назначена' };

function MetadataFields({ data }: { data?: Metadata }) {
 return <><label>Название конкурса<input name="title" maxLength={255} required={!!data} defaultValue={data?.title} placeholder="При загрузке можно оставить пустым: используется имя файла" /></label><label>Организатор<input name="organizer" maxLength={255} defaultValue={data?.organizer} /></label><label>Источник объявления<textarea name="sourceDescription" rows={2} maxLength={1000} defaultValue={data?.sourceDescription} placeholder="Реквизиты положения или источник его получения" /></label><label>Научная тематика<textarea name="thematicDescription" rows={3} maxLength={4000} defaultValue={data?.thematicDescription} /></label></>;
}
function MetadataEditor({ detail, busy, onSave, onCancel }: { detail: Detail; busy: boolean; onSave: (data: Metadata, ids: string[], reason: string) => Promise<void>; onCancel: () => void }) {
 const [ids, setIds] = useState(detail.documents.map(document => document.id));
 async function submit(event: FormEvent<HTMLFormElement>) { event.preventDefault(); const data = new FormData(event.currentTarget); const value = (name: string) => String(data.get(name) || '').trim(); await onSave({ title: value('title'), organizer: value('organizer'), sourceDescription: value('sourceDescription'), thematicDescription: value('thematicDescription') }, ids, value('reason')); }
 return <form onSubmit={submit} className="competition-form"><fieldset disabled={busy}><h3>Новая редакция карточки</h3><p className="muted">Сохранение создаёт новый черновик. Сроки и требования потребуется проверить заново. Оригиналы прежних редакций сохранятся.</p><MetadataFields data={detail.version.data} /><h3>Документы новой редакции</h3>{detail.documents.map(document => <label className="achievement-checkbox" key={document.id}><input type="checkbox" checked={ids.includes(document.id)} onChange={e => setIds(old => e.target.checked ? [...old, document.id] : old.filter(id => id !== document.id))} />{roles[document.role]} · {document.name}</label>)}<label>Причина изменения<textarea name="reason" rows={2} required maxLength={1000} /></label></fieldset><div className="row-actions"><button className="primary" disabled={busy}>Сохранить редакцию</button><button type="button" className="secondary" disabled={busy} onClick={onCancel}>Отмена</button></div></form>;
}

export default function Competitions({ admin }: { admin: boolean }) {
 const [items, setItems] = useState<Item[]>([]); const [selected, setSelected] = useState(''); const [versionId, setVersionId] = useState('');
 const [detail, setDetail] = useState<Detail | null>(null); const [preview, setPreview] = useState<(Text & { name: string }) | null>(null);
 const [error, setError] = useState(''); const [busy, setBusy] = useState(false); const [loading, setLoading] = useState(true); const [revision, setRevision] = useState(0);
 const [includeArchived, setIncludeArchived] = useState(false); const [creating, setCreating] = useState(false); const [editing, setEditing] = useState(false); const [role, setRole] = useState('appendix'); const [archiveReason, setArchiveReason] = useState('');
 const [deleting, setDeleting] = useState(false); const [deleteReason, setDeleteReason] = useState('');
 const lastQuery = useRef(''); const activeVersion = useRef('');
 useEffect(() => {
  const controller = new AbortController(); let timer: number | undefined;
  const key = `${selected}|${versionId}`; if (lastQuery.current !== key) { setLoading(true); lastQuery.current = key; }
  Promise.all([api<Item[]>('/api/competitions?' + new URLSearchParams({ includeArchived: String(includeArchived) }), { signal: controller.signal }), selected ? api<Detail>('/api/competitions/' + selected + '?' + new URLSearchParams({ version: versionId }), { signal: controller.signal }) : Promise.resolve(null)]).then(([list, data]) => {
   if (controller.signal.aborted) return; setItems(list); setDetail(data); setLoading(false);
   if (activeVersion.current !== (data?.version.id || '')) { activeVersion.current = data?.version.id || ''; setPreview(null); }
   if (list.some(item => item.processing) || data?.documents.some(document => document.status === 'queued' || document.status === 'running')) timer = window.setTimeout(() => setRevision(v => v + 1), 4000);
  }).catch(err => { if (!controller.signal.aborted) { setError(err.message); setLoading(false); } });
  return () => { controller.abort(); window.clearTimeout(timer); };
 }, [selected, versionId, includeArchived, revision]);
 function refresh() { setRevision(v => v + 1); }
 function choose(id: string, version = '') { setSelected(id); setVersionId(version); setPreview(null); setEditing(false); setArchiveReason(''); setError(''); }
 function validFile(data: FormData) { const file = data.get('file'); return file instanceof File && file.size > 0 && file.size <= 25 * 1024 * 1024; }
 async function upload(event: FormEvent<HTMLFormElement>, initial: boolean) {
  event.preventDefault(); const form = event.currentTarget; const data = new FormData(form);
  if (!validFile(data)) { setError('Выберите файл от 1 байта до 25 МБ'); return; }
  if (!initial) { if (!detail) return; data.set('baseVersionId', detail.version.id); }
  setBusy(true); setError('');
  try { const result = await api<{ id: string; versionId: string }>(initial ? '/api/competitions' : '/api/competitions/' + selected + '/documents', { method: 'POST', body: data }); form.reset(); setRole('appendix'); setCreating(false); choose(result.id); refresh(); }
  catch (err) { setError(err instanceof Error ? err.message : 'Не удалось загрузить документ'); }
  finally { setBusy(false); }
 }
 async function save(data: Metadata, ids: string[], reason: string) {
  if (!detail) return; setBusy(true); setError('');
  try { await api('/api/competitions/' + selected + '/versions', { method: 'POST', body: JSON.stringify({ baseVersionId: detail.version.id, data, documentIds: ids, reason }) }); setEditing(false); setVersionId(''); refresh(); }
  catch (err) { setError(err instanceof Error ? err.message : 'Не удалось сохранить редакцию'); }
  finally { setBusy(false); }
 }
 async function removeCompetition() {
  if (!detail || !deleteReason.trim()) return;
  setBusy(true); setError('');
  try { await api('/api/competitions/' + selected, { method: 'DELETE', body: JSON.stringify({ baseVersionId: detail.latestVersionId, reason: deleteReason.trim() }) }); setItems(old => old.filter(item => item.id !== selected)); setDetail(null); choose(''); setDeleting(false); setDeleteReason(''); refresh(); }
  catch (err) { setError(err instanceof Error ? err.message : 'Не удалось удалить конкурс'); }
  finally { setBusy(false); }
 }
 async function archive() {
  if (!detail) return; setBusy(true); setError('');
  try { await api('/api/competitions/' + selected + '/actions', { method: 'POST', body: JSON.stringify({ baseVersionId: detail.version.id, action: detail.archived ? 'unarchive' : 'archive', reason: archiveReason }) }); setArchiveReason(''); refresh(); }
  catch (err) { setError(err instanceof Error ? err.message : 'Не удалось изменить архив'); }
  finally { setBusy(false); }
 }
 async function read(document: Source) {
  if (!detail) return; const requestedVersion = detail.version.id; setBusy(true); setError('');
  try { const data = await api<Text>('/api/competitions/' + selected + '/documents/' + document.id + '/text?' + new URLSearchParams({ version: requestedVersion })); if (activeVersion.current === requestedVersion) setPreview({ ...data, name: document.name }); }
  catch (err) { setError(err instanceof Error ? err.message : 'Не удалось получить текст'); }
  finally { setBusy(false); }
 }
 async function download(document: Source) { if (!detail) return; try { await downloadCompetitionDocument(selected, detail.version.id, document.id, document.name); } catch (err) { setError(err instanceof Error ? err.message : 'Не удалось скачать документ'); } }
 const latest = detail?.version.id === detail?.latestVersionId;
 return <section aria-label="Конкурсы">
  <p className="muted">{admin ? 'Загрузите положение конкурса. Приложения, изменения условий и формы заявки сохраняются в отдельных редакциях вместе с исходниками.' : 'Здесь доступны опубликованные положения конкурсов и их документы.'}</p>
  {error && <div className="alert-error" role="alert">{error}</div>}
  <div className="row-actions"><button className="secondary" disabled={busy} onClick={() => { setError(''); refresh(); }}>Обновить</button>{admin && <button className="primary" disabled={busy} onClick={() => setCreating(!creating)}>{creating ? 'Скрыть форму' : 'Добавить конкурс'}</button>}</div>
  {admin && creating && <section className="panel form-panel competition-section"><h2>Положение нового конкурса</h2><form onSubmit={event => upload(event, true)} className="competition-form"><fieldset disabled={busy}><MetadataFields /><label>Файл положения<input type="file" name="file" accept=".pdf,.docx,.jpg,.jpeg,.png" required /></label><p className="muted">PDF/DOCX/JPG/PNG до 25 МБ. Скан будет распознан автоматически.</p></fieldset><button className="primary" disabled={busy}>{busy ? 'Загружаем…' : 'Загрузить положение'}</button></form></section>}
  {admin && <label className="achievement-checkbox competition-section"><input type="checkbox" checked={includeArchived} disabled={busy} onChange={event => setIncludeArchived(event.target.checked)} />Показывать архивные конкурсы</label>}
  <p className="muted">Показаны последние 100 конкурсов.</p>
  <label>Конкурс<select value={selected} disabled={busy} onChange={event => choose(event.target.value)}><option value="">Выберите конкурс</option>{items.map(item => <option key={item.id} value={item.id}>{item.version.data.title}{admin ? ` · редакция ${item.version.version}${item.archived ? ' · архив' : ''}` : ''}</option>)}</select></label>
  {!items.length && !loading && <div className="panel empty-state">{admin ? 'Конкурсов пока нет. Загрузите первое положение.' : 'Опубликованных конкурсов пока нет.'}</div>}
  {loading ? <p role="status">Загрузка…</p> : detail && <>
   <section className="panel form-panel competition-section"><h2>{detail.version.data.title}</h2><p>{statuses[detail.version.status]} · редакция {detail.version.version}{detail.archived ? ' · архив' : ''}</p>
    {detail.version.status !== 'published' && <p className="muted">Условия этой редакции ещё не подтверждены. Для отбора её использовать нельзя.</p>}
    <dl className="achievement-values"><div><dt>Организатор</dt><dd>{detail.version.data.organizer || 'Не указан'}</dd></div><div><dt>Источник</dt><dd>{detail.version.data.sourceDescription || 'Не указан'}</dd></div><div><dt>Научная тематика</dt><dd>{detail.version.data.thematicDescription || 'Не определена'}</dd></div><div><dt>Срок подачи</dt><dd>{detail.version.deadlineAt ? `${new Date(detail.version.deadlineAt).toLocaleString('ru-RU')}${detail.version.deadlineTimezone ? ` · ${detail.version.deadlineTimezone}` : ''}` : 'Не проверен'}</dd></div></dl>
    {admin && <><label>Редакция<select value={versionId} disabled={busy} onChange={event => choose(selected, event.target.value)}><option value="">Актуальная редакция</option>{detail.history.map(version => <option key={version.id} value={version.id}>{version.version} · {statuses[version.status]}</option>)}</select></label>{!latest && <p className="muted">Просмотр истории. Для изменений откройте актуальную редакцию.</p>}{latest && !detail.archived && <button className="secondary" disabled={busy} onClick={() => setEditing(!editing)}>{editing ? 'Скрыть редактор' : 'Изменить карточку и набор документов'}</button>}</>}
   </section>
   {admin && latest && !detail.archived && editing && <section className="panel form-panel competition-section"><MetadataEditor key={detail.version.id} detail={detail} busy={busy} onSave={save} onCancel={() => setEditing(false)} /></section>}
   {admin && latest && !detail.archived && <section className="panel form-panel competition-section"><h2>Добавить документ или новую редакцию положения</h2><form onSubmit={event => upload(event, false)} className="competition-form"><fieldset disabled={busy}><label>Назначение<select name="role" value={role} onChange={event => setRole(event.target.value)}>{Object.entries(roles).map(([value, title]) => <option key={value} value={value}>{value === 'regulations' ? 'Новое положение · заменить набор документов' : title}</option>)}</select></label>{role === 'regulations' && <div className="notice">Новое положение создаст редакцию без прежних приложений и изменений. Добавьте актуальные документы заново. История сохранится.</div>}<label>Файл<input type="file" name="file" accept=".pdf,.docx,.jpg,.jpeg,.png" required /></label><label>Причина изменения<textarea name="reason" maxLength={1000} rows={2} required /></label></fieldset><button className="primary" disabled={busy}>Загрузить в новую редакцию</button></form></section>}
   <CompetitionRules key={detail.version.id} root={selected} version={detail.version} latest={!!latest} archived={detail.archived} published={!!detail.publishedVersionId} files={detail.documents} admin={admin} onSaved={() => { setVersionId(''); refresh(); }} />
   <section className="panel form-panel competition-section"><h2>Документы редакции · {detail.documents.length}</h2>{detail.documents.map(document => <article className="achievement-history" key={document.id}><h3>{roles[document.role]} · {document.name}</h3><p>{Math.ceil(document.size / 1024)} КБ · {processingStatuses[document.status] || 'Состояние уточняется'}</p>{document.error && <div className="alert-error">{document.error}</div>}{!!document.warnings.length && <p className="muted">Есть предупреждения распознавания. Сверьте текст с оригиналом.</p>}<div className="row-actions"><button className="secondary" disabled={busy} onClick={() => read(document)}>Прочитать текст</button><button className="text-button" disabled={busy} onClick={() => download(document)}>Скачать оригинал</button></div></article>)}
    {preview && <section className="academic-preview"><h3>{preview.name}</h3><button className="text-button" onClick={() => setPreview(null)}>Скрыть текст</button>{preview.text ? <pre style={{ whiteSpace: 'pre-wrap', overflowWrap: 'anywhere', font: 'inherit' }}>{preview.text}</pre> : <p>Текст пока отсутствует. Состояние: {processingStatuses[preview.status] || 'уточняется'}. Используйте оригинал.</p>}</section>}
   </section>
   {admin && <><details className="competition-section"><summary>История редакций · {detail.history.length}</summary>{detail.history.map(version => <article className="achievement-history" key={version.id}><h3>Редакция {version.version} · {version.data.title}</h3><p>{new Date(version.createdAt).toLocaleString('ru-RU')} · {version.reason}</p><button className="text-button" disabled={busy} onClick={() => choose(selected, version.id)}>Открыть редакцию</button></article>)}</details>
    <details className="competition-section"><summary>Журнал изменений · {detail.events.length}</summary>{detail.events.map((event, index) => <p key={index}>{new Date(event.at).toLocaleString('ru-RU')} · {event.actor} · {event.action === 'version_created' ? 'Создана редакция' : event.action === 'archive' ? 'Перемещено в архив' : event.action === 'unarchive' ? 'Возвращено из архива' : 'Изменение'} · {event.version} · {event.reason}</p>)}</details>
    {latest && <section className="panel form-panel competition-section"><label>Основание {detail.archived ? 'возврата из архива' : 'архивирования'}<textarea maxLength={1000} rows={2} value={archiveReason} onChange={event => setArchiveReason(event.target.value)} /></label><button className="secondary" disabled={busy || !archiveReason.trim()} onClick={archive}>{detail.archived ? 'Вернуть из архива' : 'Переместить в архив'}</button></section>}
    {latest && <section className="panel form-panel competition-section">{deleting ? <><p>Удалить конкурс «{detail.version.data.title}»? Он исчезнет из списка и отбора. История и документы сохранятся.</p><label>Причина удаления<textarea maxLength={500} value={deleteReason} onChange={e => setDeleteReason(e.target.value)} /></label><div className="row-actions"><button className="secondary" disabled={busy || !deleteReason.trim()} onClick={removeCompetition}>Да, удалить конкурс</button><button className="text-button" disabled={busy} onClick={() => setDeleting(false)}>Отмена</button></div></> : <button className="text-button" disabled={busy} onClick={() => { setDeleting(true); setDeleteReason(''); }}>Удалить конкурс</button>}</section>}
   </>}
  </>}
 </section>;
}
