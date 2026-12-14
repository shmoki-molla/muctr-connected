import { useEffect, useState, type FormEvent } from 'react';
import { api, downloadAchievementDocument } from './api/driveApi';
import AchievementCard, { achievementStatuses } from './AchievementCard';

type Source = { quote: string; locator: { page?: number; block?: string } };
type Field = { value: string | string[]; sources: Source[]; model_version?: string; candidates?: { value: string; sources: Source[] }[] };
type Document = {
 canDelete: boolean; id: string; name: string; owner: string; jobStatus: string; outcome: string;
 title: string; kind: string; status: string; eventDate: string;
 fields: Record<string, Field>; warnings: { code: string; field?: string }[];
};
type UploadFeedback = { status: 'success' | 'error'; text: string };

function isProcessing(document: Document) {
 return document.jobStatus === 'queued' || document.jobStatus === 'running';
}

const labels: Record<string, string> = { publication_year: 'Год публикации (точная дата не указана)', title: 'Название', event_date: 'Дата события', authors: 'Авторы', doi: 'DOI', udc: 'УДК', abstract: 'Аннотация', keywords: 'Ключевые слова', venue: 'Издание', venue_category: 'Категория издания', recipient: 'Получатель', event: 'Мероприятие', organizer: 'Организатор', level: 'Уровень', result: 'Результат' };
function warningText(warning: Document['warnings'][number]) {
 const field = warning.field ? labels[warning.field] || ({ publication_date: 'Дата публикации', received_date: 'Дата поступления', accepted_date: 'Дата принятия' } as Record<string, string>)[warning.field] || warning.field : '';
 const texts: Record<string, string> = {
  missing_field: `Не найдено поле: ${field}`, ambiguous_field: `Несколько вариантов поля: ${field}`,
  invalid_or_incomplete_date: 'Дата не распознана однозначно', unknown_or_ambiguous_type: 'Тип документа требует уточнения',
  type_hint_conflict: 'Указанный тип отличается от признаков документа', ownership_requires_review: 'Авторство или получателя необходимо проверить',
  no_text: 'Текст не найден', empty_fragment: 'Есть пустые фрагменты', low_ocr_confidence: 'Низкая уверенность распознавания',
  docx_embedded_images_not_ocr: 'Изображения внутри DOCX не распознаны: загрузите скан отдельным PDF или изображением',
  section_too_long: `Границы раздела требуют проверки: ${field}`,
  alternate_language_section: `Выбран русский вариант поля: ${field}`,
  existing_card_retained: 'Существующая карточка сохранена; новый разбор не заменяет её сведения. Исправления вносятся в новую версию карточки.',
  text_normalized: 'Исправлены переносы и разрывы слов. Проверьте написание по оригиналу.',
  date_year_only: 'Найден только год публикации. День и месяц нужно уточнить по источнику.',
  front_matter_limit: 'Вводная часть статьи слишком длинная: проверьте границы извлечённых разделов.',
  model_requires_review: 'Сведения извлечены автоматически. Проверьте их по исходному документу перед отправкой.',
  model_alternatives: `Модель нашла несколько фрагментов поля «${field}». Основным выбран первый; проверьте остальные варианты в результате распознавания.`,
  model_context_limit: 'Обработана начальная часть документа. Сверьте сведения по всему оригиналу.',
  unknown_document_type: 'Тип документа требует уточнения',
  unverified_model_field: `Поле «${field}» требует заполнения по источнику`,
 };
 return texts[warning.code] || warning.code;
}

export default function Achievements({ admin }: { admin: boolean }) {
 const [documents, setDocuments] = useState<Document[]>([]);
 const [revision, setRevision] = useState(0);
 const [error, setError] = useState('');
 const [listError, setListError] = useState('');
 const [busy, setBusy] = useState(false);
 const [uploading, setUploading] = useState(false);
 const [uploadFeedback, setUploadFeedback] = useState<UploadFeedback | null>(null);
 const [reparseError, setReparseError] = useState('');
 const [deleting, setDeleting] = useState('');
 const [deleteReason, setDeleteReason] = useState('');
 const [loading, setLoading] = useState(true);
 useEffect(() => {
  const controller = new AbortController();
  let timer: number | undefined;
  async function loadDocuments() {
   try {
    const data = await api<Document[]>('/api/achievement-documents', { signal: controller.signal });
    if (controller.signal.aborted) return;
    setDocuments(data);
    setListError('');
    if (data.some(isProcessing)) timer = window.setTimeout(loadDocuments, 4000);
   } catch {
    if (controller.signal.aborted) return;
    setListError('Не удалось обновить список документов. Пробуем ещё раз.');
    timer = window.setTimeout(loadDocuments, 4000);
   } finally {
    if (!controller.signal.aborted) setLoading(false);
   }
  }
  void loadDocuments();
  return () => { controller.abort(); window.clearTimeout(timer); };
 }, [revision]);
 async function upload(event: FormEvent<HTMLFormElement>) {
  event.preventDefault();
  if (uploading) return;
  const form = event.currentTarget;
  const data = new FormData(form);
  const file = data.get('file');
  if (!(file instanceof File) || !file.size || file.size > 25 * 1024 * 1024) {
   setUploadFeedback({ status: 'error', text: 'Выберите непустой файл размером до 25 МБ.' });
   return;
  }
  setUploading(true);
  setUploadFeedback(null);
  try {
   await api('/api/achievement-documents', { method: 'POST', body: data });
   form.reset();
   setUploadFeedback({ status: 'success', text: 'Загрузка успешна.' });
   setRevision(v => v + 1);
  } catch {
   setUploadFeedback({ status: 'error', text: 'Не удалось загрузить документ. Повторите попытку.' });
  } finally {
   setUploading(false);
  }
 }
 async function reparse(document: Document) {
  setBusy(true);
  setReparseError('');
  try {
   await api('/api/achievement-documents/' + document.id + '/reparse', { method: 'POST', body: JSON.stringify({ reason: 'Повторное извлечение сведений текущей версией обработчика' }) });
  } catch {
   setReparseError(document.id);
  } finally {
   setRevision(v => v + 1);
   setBusy(false);
  }
 }
 async function remove(document: Document) {
  setBusy(true); setError('');
  try { await api('/api/achievement-documents/' + document.id, { method: 'DELETE', body: JSON.stringify({ reason: document.status === 'confirmed' ? deleteReason.trim() : 'Удалена неудачная или лишняя загрузка пользователем' }) }); setDocuments(old => old.filter(item => item.id !== document.id)); setDeleting(''); setRevision(v => v + 1); }
  catch (err) { setError(err instanceof Error ? err.message : 'Не удалось удалить загрузку'); setRevision(v => v + 1); }
  finally { setBusy(false); }
 }
 async function download(document: Document) {
  try { await downloadAchievementDocument(document.id, document.name); }
  catch (err) { setError(err instanceof Error ? err.message : 'Не удалось скачать документ'); }
 }
 return <section aria-label="Достижения">
  <p className="muted">Публикации, дипломы и сертификаты. Проверьте распознанные сведения, исправьте карточку и отправьте её на проверку.</p>
  {error && <div className="alert-error" role="alert">{error}</div>}
  {!admin && <section className="panel form-panel achievement-upload"><h2>Добавить подтверждение</h2><form noValidate onSubmit={upload}>
   <fieldset disabled={uploading}><label>Тип документа<select name="hint" defaultValue="auto"><option value="auto">Определить автоматически</option><option value="publication">Публикация</option><option value="diploma">Диплом</option><option value="certificate">Сертификат</option></select></label>
    <label>Файл<input name="file" type="file" accept=".pdf,.docx,.png,.jpg,.jpeg" required onChange={() => setUploadFeedback(null)} /></label><p className="muted">PDF, DOCX, JPG или PNG · до 25 МБ.</p>
   </fieldset><button className="primary" disabled={uploading}>{uploading ? 'Загружаем…' : 'Загрузить и распознать'}</button>
   {uploadFeedback && <p className={'upload-feedback ' + uploadFeedback.status} role={uploadFeedback.status === 'success' ? 'status' : 'alert'}>{uploadFeedback.text}</p>}
  </form></section>}
  <div className="achievement-list-heading"><h2>{admin ? 'Документы студентов' : 'Мои документы'}</h2><button className="secondary" onClick={() => { setError(''); setRevision(v => v + 1); }}>Обновить</button></div>
  <p className="muted">Показаны последние 100 документов. Пока идёт обработка, список обновляется автоматически.</p>
  {listError && <p className="alert-error" role="status">{listError}</p>}
  {loading ? <p role="status">Загрузка…</p> : !documents.length ? !listError && <div className="panel empty-state">Подтверждений пока нет</div> : documents.map(document => {
   const processing = isProcessing(document);
   return <article className="panel form-panel achievement-card" key={document.id}>
   <h3>{document.title || document.name}</h3><p className="muted">{document.name}{admin ? ` · ${document.owner}` : ''}</p>
   {document.status && <p>{achievementStatuses[document.status]}</p>}
   {document.jobStatus === 'failed' ? <p className="alert-error" role="status">Не удалось распознать документ. Повторите попытку.</p>
    : (processing || !document.status) && <p role="status">{processing ? 'Обработка документа…' : document.outcome === 'needs_information' ? 'Нужно уточнить сведения — карточка не создана' : 'Распознавание завершено'}</p>}
   <details><summary>Результат автоматического распознавания</summary>{Object.entries(document.fields).map(([name, field]) => <div className="achievement-field" key={name}><strong>{labels[name] || ({ publication_date: 'Дата публикации', received_date: 'Дата поступления', accepted_date: 'Дата принятия' } as Record<string, string>)[name] || name}</strong><p>{Array.isArray(field.value) ? field.value.join('; ') : field.value}</p>
    {field.model_version && <small className="muted">Извлечено моделью · требуется проверка</small>}
    {!!field.candidates?.length && <details><summary>Все варианты модели · {field.candidates.length}</summary>{field.candidates.map((candidate, index) => <blockquote key={index}><p>{candidate.value}</p>{candidate.sources.map((source, sourceIndex) => <small key={sourceIndex}>{source.locator.page ? `Страница ${source.locator.page}` : `Блок ${source.locator.block || '—'}`} </small>)}</blockquote>)}</details>}
    <details><summary>Источник</summary>{field.sources.map((source, index) => <blockquote key={index}><small>{source.locator.page ? `Страница ${source.locator.page}` : `Блок ${source.locator.block || '—'}`}</small><p>{source.quote}</p></blockquote>)}</details>
   </div>)}</details>
   {!!document.warnings.length && <details><summary>Предупреждения распознавания · {document.warnings.length}</summary><ul>{document.warnings.map((warning, index) => <li key={index}>{warningText(warning)}</li>)}</ul></details>}
   <button className="text-button" onClick={() => download(document)}>Скачать исходный документ</button>
   <button className="secondary" disabled={busy || processing} onClick={() => reparse(document)}>Повторить разбор сведений</button>
   {reparseError === document.id && <p className="alert-error" role="alert">Не удалось запустить повторный разбор. Повторите попытку.</p>}
   {document.canDelete && (deleting === document.id ? <div className="notice" role="group" aria-label="Подтверждение удаления"><p>{document.status === 'confirmed' ? `Удалить подтверждённое достижение «${document.title || document.name}» из портфолио? Связанные загрузки также исчезнут из списка. История и исходники сохранятся.` : `Удалить загрузку «${document.name}»? Файл будет удалён, обработка отменена. Восстановить загрузку нельзя.`}</p>{document.status === 'confirmed' && <label>Причина удаления<textarea maxLength={500} value={deleteReason} onChange={e => setDeleteReason(e.target.value)} /></label>}<div className="row-actions"><button className="secondary" disabled={busy || (document.status === 'confirmed' && !deleteReason.trim())} onClick={() => remove(document)}>Да, удалить</button><button className="text-button" disabled={busy} onClick={() => setDeleting('')}>Отмена</button></div></div> : <button className="text-button" disabled={busy} onClick={() => { setDeleting(document.id); setDeleteReason(''); }}>{document.status === 'confirmed' ? 'Удалить достижение' : 'Удалить загрузку'}</button>)}
   <AchievementCard documentId={document.id} admin={admin} processing={processing} onChange={() => setRevision(v => v + 1)} />
  </article>;
  })}
 </section>;
}
