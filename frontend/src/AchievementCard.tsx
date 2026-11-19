import { useState, type FormEvent } from 'react';
import { api, downloadAchievementDocument } from './api/driveApi';

type Data = {
 title: string; eventDate: string; kind: string; documentType: string; authors: string[]; doi: string;
 abstract: string; keywords: string[]; udc: string; venue: string; venueCategory: string;
 quartile: number | null; quartileYear: number | null; quartileSource: string;
 recipient: string; event: string; organizer: string; level: string; result: string;
};
type Version = { id: string; achievementId: string; version: number; status: string; comment: string; reason: string; reviewedBy: string; reviewedAt: string | null; createdAt: string; data: Data };
type Duplicate = { achievementId: string; versionId: string; title: string; reason: string; resolved: boolean };
type Response = { card: Version | null; history: Version[]; duplicates: Duplicate[];
 events: { action: string; reason: string; at: string; actor: string; version: number }[];
 evidence: { documentId: string; name: string; sources: { quote: string; field?: string; locator: { page?: number; block?: string } }[] }[] };
export const achievementStatuses: Record<string, string> = { draft: 'Черновик', pending_review: 'На проверке', confirmed: 'Подтверждено', needs_changes: 'Требует исправления', rejected: 'Отклонено', revoked: 'Подтверждение отозвано' };
const labels: Record<keyof Data, string> = { title: 'Название', eventDate: 'Дата достижения', kind: 'Вид достижения', documentType: 'Тип документа', authors: 'Авторы', doi: 'DOI', abstract: 'Аннотация', keywords: 'Ключевые слова', udc: 'УДК', venue: 'Издание', venueCategory: 'Категория издания', quartile: 'Квартиль', quartileYear: 'Год квартиля', quartileSource: 'Источник квартиля', recipient: 'Получатель', event: 'Мероприятие', organizer: 'Организатор', level: 'Уровень', result: 'Результат' };
const types: Record<string, string> = { publication: 'Публикация', diploma: 'Диплом', certificate: 'Сертификат', other: 'Другое подтверждение' };
const kinds: Record<string, string> = { publication: 'Публикация', academic: 'Учебное достижение', olympiad: 'Олимпиада', project: 'Проект', social: 'Общественная деятельность', sport: 'Спорт', other: 'Другое' };

function Values({ data }: { data: Data }) {
 return <dl className="achievement-values">{Object.entries(data).filter(([, value]) => value !== null && value !== '' && (!Array.isArray(value) || value.length)).map(([name, value]) => <div key={name}><dt>{labels[name as keyof Data]}</dt><dd>{name === 'kind' ? kinds[String(value)] : name === 'documentType' ? types[String(value)] : Array.isArray(value) ? value.join('; ') : String(value)}</dd></div>)}</dl>;
}

export default function AchievementCard({ documentId, admin, processing, onChange }: { documentId: string; admin: boolean; processing: boolean; onChange: () => void }) {
 const [open, setOpen] = useState(false); const [response, setResponse] = useState<Response | null>(null);
 const [error, setError] = useState(''); const [busy, setBusy] = useState(false); const [edit, setEdit] = useState(false);
 const [comment, setComment] = useState(''); const [ack, setAck] = useState(false);
 const [documentType, setDocumentType] = useState('publication'); const [kind, setKind] = useState('publication');
 const path = '/api/achievement-documents/' + documentId;
 async function load() {
  setBusy(true); setError('');
  try { const data = await api<Response>(path + '/card'); setResponse(data); setDocumentType(data.card?.data.documentType || 'publication'); setKind(data.card?.data.kind || 'publication'); }
  catch (err) { setError(err instanceof Error ? err.message : 'Не удалось открыть карточку'); }
  finally { setBusy(false); }
 }
 async function toggle() { if (!open) await load(); setOpen(!open); }
 async function save(event: FormEvent<HTMLFormElement>) {
  event.preventDefault(); const form = new FormData(event.currentTarget);
  const data: Record<string, unknown> = {};
  for (const name of Object.keys(labels)) data[name] = String(form.get(name) || '').trim();
  data.kind = kind; data.documentType = documentType;
  data.authors = String(form.get('authors') || '').split(';').map(x => x.trim()).filter(Boolean);
  data.keywords = String(form.get('keywords') || '').split(';').map(x => x.trim()).filter(Boolean);
  data.quartile = form.get('quartile') ? Number(form.get('quartile')) : null;
  data.quartileYear = form.get('quartileYear') ? Number(form.get('quartileYear')) : null;
  setBusy(true); setError('');
  try { await api(path + '/card', { method: 'POST', body: JSON.stringify({ baseVersionId: response?.card?.id || '', reason: String(form.get('reason')), data }) }); setEdit(false); onChange(); await load(); }
  catch (err) { setError(err instanceof Error ? err.message : 'Не удалось сохранить'); }
  finally { setBusy(false); }
 }
 async function action(name: string, targetVersionId = '') {
  if (!response?.card) return; setBusy(true); setError('');
  try { await api(path + '/actions', { method: 'POST', body: JSON.stringify({ versionId: response.card.id, action: name, comment, acknowledged: ack, targetVersionId }) }); setComment(''); setAck(false); onChange(); await load(); }
  catch (err) { setError(err instanceof Error ? err.message : 'Не удалось выполнить действие'); }
  finally { setBusy(false); }
 }
 const card = response?.card;
 function input(name: keyof Data, options: { type?: string; required?: boolean; large?: boolean } = {}) {
  const value = card?.data[name]; const defaultValue = Array.isArray(value) ? value.join('; ') : value ?? '';
  return <label key={name}>{labels[name]}{(name === 'authors' || name === 'keywords') && <small> · через точку с запятой</small>}
   {options.large ? <textarea name={name} rows={5} maxLength={10000} defaultValue={String(defaultValue)} /> : <input name={name} type={options.type || 'text'} required={options.required} maxLength={name === 'title' ? 255 : 2000} defaultValue={defaultValue} />}
  </label>;
 }
 return <div className="achievement-workflow">
  <button className="secondary" onClick={toggle} disabled={busy}>{open ? 'Скрыть карточку' : 'Карточка и история'}</button>
  {open && <>
   {error && <div className="alert-error" role="alert">{error}</div>}
   {card ? <><h3>Версия {card.version} · {achievementStatuses[card.status]}</h3>{card.comment && <p className="notice">Комментарий проверяющего: {card.comment}</p>}<Values data={card.data} /></> : <p>Карточка ещё не создана. После обработки можно заполнить сведения вручную.</p>}
   {!admin && card?.status !== 'pending_review' && !processing && !edit && <button className="primary" disabled={busy} onClick={() => setEdit(true)}>{card ? 'Создать исправленную версию' : 'Создать карточку вручную'}</button>}
   {edit && <form onSubmit={save} key={card?.id || 'new'} className="achievement-edit"><fieldset disabled={busy}>
    <p className="muted">Сохранение создаёт новую версию. Для использования в отборе её потребуется подтвердить повторно.</p>
    <label>Тип документа<select value={documentType} onChange={e => { setDocumentType(e.target.value); if (e.target.value === 'publication') setKind('publication'); else if (kind === 'publication') setKind('other'); }}>{Object.entries(types).map(([value, title]) => <option key={value} value={value}>{title}</option>)}</select></label>
    <label>Вид достижения<select value={kind} onChange={e => setKind(e.target.value)}>{Object.entries(kinds).map(([value, title]) => <option key={value} value={value}>{title}</option>)}</select></label>
    {input('title', { required: true })}{input('eventDate', { type: 'date' })}
    {documentType === 'publication' ? <>{input('authors')}{input('venue')}{input('venueCategory')}{input('doi')}{input('udc')}{input('abstract', { large: true })}{input('keywords')}<label>Квартиль<select name="quartile" defaultValue={card?.data.quartile || ''}><option value="">Не установлен</option>{[1, 2, 3, 4].map(q => <option key={q} value={q}>Q{q}</option>)}</select></label>{input('quartileYear', { type: 'number' })}{input('quartileSource')}</> : <>{input('recipient')}{input('event')}{input('organizer')}{input('level')}{input('result')}</>}
    <label>Причина изменения<textarea name="reason" required maxLength={1000} rows={2} /></label>
   </fieldset><div className="row-actions"><button className="primary" disabled={busy}>Сохранить новую версию</button><button type="button" className="secondary" disabled={busy} onClick={() => setEdit(false)}>Отмена</button></div></form>}
   {!admin && card?.status === 'draft' && !edit && <button className="secondary" disabled={busy} onClick={() => action('submit')}>Отправить на проверку</button>}
   {!!response?.duplicates.length && <section><h3>Возможные дубли</h3><p className="muted">Совпадение требует проверки. При объединении текущая карточка будет связана с выбранной, а её документы войдут в новый черновик.</p>{response.duplicates.map(duplicate => <div className="achievement-duplicate" key={duplicate.versionId}><strong>{duplicate.title}</strong><p>{duplicate.reason === 'doi' ? 'Совпадает DOI' : duplicate.reason === 'file' ? 'Совпадает содержимое файла' : 'Совпадают реквизиты достижения'}{duplicate.resolved ? ' · Проверено: разные достижения' : ''}</p>{admin && !duplicate.resolved && <div className="row-actions"><button className="secondary" disabled={busy || !comment.trim()} onClick={() => action('distinct', duplicate.versionId)}>Это разные достижения</button><button className="secondary" disabled={busy || !comment.trim()} onClick={() => action('merge', duplicate.versionId)}>Объединить с этой карточкой</button></div>}</div>)}</section>}
   {admin && card && <section className="achievement-review"><label>Комментарий и основание решения<textarea value={comment} onChange={e => setComment(e.target.value)} maxLength={1000} rows={3} /></label>
    {card.status === 'pending_review' && <><label className="achievement-checkbox"><input type="checkbox" checked={ack} onChange={e => setAck(e.target.checked)} />Я проверил исходный документ, сведения и принадлежность достижения студенту</label><div className="row-actions"><button className="primary" disabled={busy || !comment.trim() || !ack} onClick={() => action('confirm')}>Подтвердить</button><button className="secondary" disabled={busy || !comment.trim()} onClick={() => action('return')}>Вернуть на исправление</button><button className="secondary" disabled={busy || !comment.trim()} onClick={() => action('reject')}>Отклонить</button></div></>}
    {card.status === 'confirmed' && <button className="secondary" disabled={busy || !comment.trim()} onClick={() => action('revoke')}>Отозвать подтверждение</button>}
   </section>}
   {!!response?.evidence.length && <details><summary>Подтверждающие документы · {response.evidence.length}</summary>{response.evidence.map(evidence => <section className="achievement-history" key={evidence.documentId}><button className="text-button" onClick={async () => { try { await downloadAchievementDocument(evidence.documentId, evidence.name); } catch (err) { setError(err instanceof Error ? err.message : 'Не удалось скачать документ'); } }}>{evidence.name}</button>{evidence.sources.map((source, index) => <blockquote key={index}><small>{source.field || ''} · {source.locator?.page ? `Страница ${source.locator.page}` : `Блок ${source.locator?.block || '—'}`}</small><p>{source.quote}</p></blockquote>)}</section>)}</details>}
   {!!response?.events.length && <details><summary>Решения и изменения · {response.events.length}</summary>{response.events.map((event, index) => <p key={index}>{new Date(event.at).toLocaleString('ru-RU')} · {event.actor} · {({ version_created: 'Создана версия', draft_extracted: 'Распознан черновик', submit: 'Отправлено на проверку', confirm: 'Подтверждено', return: 'Возвращено', reject: 'Отклонено', revoke: 'Подтверждение отозвано', distinct: 'Признаны разными достижениями', merge: 'Объединено' } as Record<string, string>)[event.action] || event.action} · версия {event.version}{event.reason ? ` · ${event.reason}` : ''}</p>)}</details>}
   {!!response?.history.length && <details><summary>История версий · {response.history.length}</summary>{response.history.map(version => <section className="achievement-history" key={version.id}><h3>Версия {version.version} · {achievementStatuses[version.status]}</h3><p>{new Date(version.createdAt).toLocaleString('ru-RU')} · {version.reason}</p>{version.reviewedBy && <p>Проверил: {version.reviewedBy} · {version.reviewedAt ? new Date(version.reviewedAt).toLocaleString('ru-RU') : ''}</p>}{version.comment && <p>{version.comment}</p>}<details><summary>Сведения этой версии</summary><Values data={version.data} /></details></section>)}</details>}
  </>}
 </div>;
}
