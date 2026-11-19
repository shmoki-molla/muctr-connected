"""Read-only corpus audit and source-grounded annotation candidates, no model training."""
import argparse
import csv
from collections import Counter, defaultdict
import hashlib
import json
from pathlib import Path
import re
import unicodedata
from datetime import date as calendar_date


def canonical(text, letters_only=False):
    value, positions = [], []
    for index, char in enumerate(text):
        for normalized in unicodedata.normalize("NFKC", char).casefold().replace('ё', 'е'):
            if normalized.isalpha() or (normalized.isdigit() and not letters_only):
                value.append(normalized)
                positions.append(index)
    return ''.join(value), positions


def plain(text):
    text = re.sub(r'(?<=[а-яёa-z])¬\s*(?=[а-яёa-z])', '', text, flags=re.I)
    text = re.sub(r'([а-яёa-z])[-‐]\s*\n\s*(?=[а-яёa-z])', r'\1', text)
    return re.sub(r'\s+', ' ', text).strip(' \t\r\n.:;')


def span(text, start, end):
    while start < end and text[start].isspace():
        start += 1
    while end > start and text[end - 1].isspace():
        end -= 1
    return {'start': start, 'end': end, 'text': text[start:end]}


def locate(text, target, letters_only=False):
    normalized, positions = canonical(text, letters_only)
    needle, _ = canonical(target, letters_only)
    if not needle:
        return []
    found, index = [], 0
    while (index := normalized.find(needle, index)) >= 0:
        found.append(span(text, positions[index], positions[index + len(needle) - 1] + 1))
        index += len(needle)
        if len(found) == 8:
            break
    return found


def author_spans(text, name):
    variants = [name]
    match = re.fullmatch(r'\s*([А-ЯЁA-Zа-яёa-z\-]+)\s+((?:[А-ЯЁA-Z]\.\s*){1,3})\s*', name)
    if match:
        variants.append(match[2] + ' ' + match[1])
    result = []
    for variant in variants:
        result.extend(locate(text, variant, True))
    for item in result:
        if item['end'] < len(text) and text[item['end']] == '.':
            item['end'] += 1
            item['text'] = text[item['start']:item['end']]
    return sorted({(s['start'], s['end']): s for s in result}.values(), key=lambda s:s['start'])


ABSTRACT = re.compile(r'(?im)^[ \t]*(?:аннотация|резюме)\b[ \t.:：–—-]*')
KEYWORDS = re.compile(r'(?im)^[ \t]*ключевые[ \t]+слова\b[ \t.:：–—-]*')
STOP = re.compile(r'(?im)^[ \t]*(?:abstract\b|keywords\b|key words\b|введение\b|introduction\b|для цитирования\b|цитирование\b|ссылка при цитировании\b|for citation\b|список литературы\b|библиографический список\b)')
EDITORIAL = re.compile(r'(?i)(?:получение|исправление|принятие|публикация онлайн|дата поступления|дата публикации)[ \t]*[:–—-]|(?:поступила в редакцию|принята к публикации|received|accepted|published)[ \t:–—-]+(?=\d)')
MONTHS = {name:i for i,name in enumerate('января февраля марта апреля мая июня июля августа сентября октября ноября декабря'.split(),1)}
DATE = r'(?:\d{1,2}[./]\d{1,2}[./]\d{4}|\d{4}-\d{2}-\d{2}|\d{1,2}\s+(?:'+'|'.join(MONTHS)+r')\s+\d{4})'


def iso_date(value):
    if re.fullmatch(r'\d{4}-\d{2}-\d{2}',value):
        parts = [int(p) for p in value.split('-')]
    elif re.fullmatch(r'\d{1,2}[./]\d{1,2}[./]\d{4}',value):
        day,month,year = map(int,re.split(r'[./]',value));parts=[year,month,day]
    else:
        day,month,year=value.lower().split();parts=[int(year),MONTHS[month],int(day)]
    try:
        return calendar_date(*parts).isoformat()
    except ValueError:
        return None


def annotate(path, root, metadata):
    raw = path.read_bytes()
    try:
        text = raw.decode('utf-8-sig')
    except UnicodeDecodeError:
        return None, 'encoding'
    head = text[:16000]
    a, k = ABSTRACT.search(head), KEYWORDS.search(head)
    if not a or not k or a.end() >= k.start():
        return None, 'missing_abstract_or_keywords_markers'
    abstract = span(text, a.end(), k.start())
    if not 180 <= len(abstract['text']) <= 5000:
        return None, 'abstract_length'
    if STOP.search(abstract['text']) or ABSTRACT.search(abstract['text']):
        return None, 'ambiguous_abstract_boundary'
    if re.search(r'[\ufffd\x00\ue000-\uf8ff]', abstract['text']):
        return None, 'damaged_abstract'
    if re.search(r'©|copyright|ISSN|https?://|ORCID', abstract['text'], re.I):
        return None, 'abstract_contains_footer'
    words = re.findall(r'\b[А-Яа-яЁё]{2,}\b', abstract['text'])
    if len(words) < 22:
        return None, 'abstract_not_readable'
    key_end = min(len(text), k.end() + 1400)
    stop = STOP.search(text, k.end(), key_end)
    blank = re.search(r'\n[ \t\r]*\n', text[k.end():key_end])
    if stop:
        key_end = min(key_end, stop.start())
    if blank:
        key_end = min(key_end, k.end() + blank.start())
    editorial = EDITORIAL.search(text,k.end(),key_end)
    if editorial:
        key_end = editorial.start()
    keyword = span(text, k.end(), key_end)
    if not 15 <= len(keyword['text']) <= 1000:
        return None, 'keyword_length'
    if not keyword['text'].rstrip().endswith(('.', ';')):
        # Without punctuation require a clearly separated next block.
        if not blank and not stop:
            return None, 'uncertain_keyword_end'
    keyword_values = [plain(item) for item in re.split(r'[,;]', keyword['text']) if plain(item)]
    if not 2 <= len(keyword_values) <= 20 or any(len(item) > 160 for item in keyword_values):
        return None, 'keyword_structure'
    if re.search(r'\b(?:и|или|в|на|по|для|из|с|к|от|при|о)$',keyword_values[-1],re.I):
        return None, 'incomplete_keywords'
    if len(re.findall(r'[A-Za-z]', keyword['text'])) > len(re.findall(r'[А-Яа-яЁё]', keyword['text'])):
        return None, 'keywords_not_russian'
    prefix = text[:a.start()]
    match_rows = []
    for row in metadata:
        titles = locate(prefix, row['Field1'])
        if titles:
            match_rows.append((row, titles))
    if len(match_rows) != 1:
        return None, 'metadata_title_missing_or_ambiguous'
    row, titles = match_rows[0]
    if locate(abstract['text'], row['Field3_text']) or locate(abstract['text'], row['Field1']):
        return None, 'abstract_contains_running_header'
    authors = [item.strip() for item in re.split(r'[,;]', row['Field2']) if item.strip()]
    if not authors or len(authors) > 20:
        return None, 'author_metadata'
    entities = [{'value': name, 'spans': author_spans(prefix, name)} for name in authors]
    if any(not entity['spans'] for entity in entities):
        return None, 'authors_not_all_present'
    if any(author_spans(abstract['text'],name) for name in authors):
        return None, 'abstract_contains_author_footer'
    fields = {
        'title': {'value': row['Field1'].strip(), 'spans': titles, 'status': 'text_aligned_with_metadata'},
        'authors': {'value': authors, 'spans': [s for item in entities for s in item['spans']], 'entities': entities, 'status': 'text_aligned_with_metadata'},
        'abstract': {'value': plain(abstract['text']), 'spans': [abstract], 'status': 'boundary_candidate'},
        'keywords': {'value': keyword_values, 'spans': [keyword], 'status': 'boundary_candidate'},
    }
    journal = row['Field3_text'].strip()
    journal_spans = locate(text[:k.start()], journal)
    fields['journal'] = {'value': journal, 'spans': journal_spans, 'status': 'text_aligned_with_metadata' if journal_spans else 'external_metadata_only'}
    year_match = re.search(r'\b(?:19|20)\d{2}\b', row['Field4'])
    year = year_match[0] if year_match else None
    year_spans = [span(text, m.start(), m.end()) for m in re.finditer(r'(?<![\w./-])' + str(year) + r'(?![\w./-])', prefix)] if year else []
    fields['publication_year'] = {'value': year, 'spans': year_spans, 'status': 'text_aligned_with_metadata' if year_spans else 'external_metadata_only' if year else 'not_found'}
    doi_values = {}
    # Only front matter, never the reference list; no guessing from cited papers.
    doi_region = prefix[:5000]
    for m in re.finditer(r'10\.\d{4,9}/[^\s<>"\u00ab\u00bb]+', doi_region, re.I):
        value = m[0].rstrip('.,;:)]}')
        doi_values.setdefault(value.lower(), []).append(span(text, m.start(), m.start() + len(value)))
    fields['doi'] = {'value': next(iter(doi_values)) if len(doi_values) == 1 else None,
                     'spans': next(iter(doi_values.values())) if len(doi_values) == 1 else [],
                     'status': 'front_matter_candidate' if len(doi_values) == 1 else 'ambiguous' if doi_values else 'not_found'}
    udc = re.search(r'(?im)^[ \t]*(?:УДК|UDC)[ \t:]*([0-9][0-9 .:;+\-\[\]()/=\"\u0027]{2,120})[ \t\r]*$', prefix)
    fields['udc'] = {'value': udc[1].strip() if udc else None, 'spans': [span(text, udc.start(1), udc.end(1))] if udc else [], 'status': 'front_matter_candidate' if udc else 'not_found'}
    # Date of submission/acceptance is deliberately not a publication date.
    date_region_end = min(len(text), key_end + 2000)
    body = re.search(r'(?im)^[ \t]*(?:введение|introduction)\b',text)
    if body:
        date_region_end=min(date_region_end,body.start())
    for field,marker in [('publication_date',r'дата публикации|публикация онлайн|опубликовано(?: онлайн)?|published online|published on|publication date'),
                         ('received_date',r'получение|поступила в редакцию|поступило в редакцию|received'),
                         ('accepted_date',r'принятие|принята к публикации|принята к опубликованию|accepted')]:
        match = re.search(r'(?i)(?:'+marker+r')[ \t:–—-]+('+DATE+r')',text[:date_region_end])
        value=iso_date(plain(match[1])) if match else None
        fields[field]={'value':value,'spans':[span(text,match.start(1),match.end(1))] if value else [],'status':'explicit_role_label_candidate' if value else 'not_found'}
    title_raw = titles[-1]['text']
    features = {
        'title_case': 'uppercase' if title_raw.isupper() else 'mixed',
        'title_wrapped': '\n' in title_raw,
        'authors_before_title': min(s['start'] for s in fields['authors']['spans']) < titles[-1]['start'],
        'abstract_same_line': '\n' not in text[a.start():abstract['start']],
        'keywords_wrapped': '\n' in keyword['text'],
        'bilingual': bool(re.search(r'(?im)^[ \t]*abstract\b', head)),
    }
    identifier = re.search(r'elibrary_(\d+)', path.name)
    article_id = 'elibrary_' + identifier[1] if identifier else 'article_' + hashlib.sha256(raw).hexdigest()[:12]
    candidate = {'id': article_id, 'text': text,
        'source': {'relative_path': str(path.relative_to(root)), 'original_sha256': hashlib.sha256(raw).hexdigest(),
                   'text_sha256': hashlib.sha256(text.encode('utf-8')).hexdigest(), 'encoding': 'utf-8-sig',
                   'category': path.parent.name, 'metadata_csv': row['_csv'], 'metadata_record': row['_record'],
                   'journal_catalog_url': row['Field3_links'], 'issue_information': row['Field4']},
        'fields': fields, 'features': features,
        'review': {'status': 'needs_boundary_review', 'training_gold': False}}
    return candidate, None


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument('--source', type=Path, required=True)
    parser.add_argument('--work', type=Path, required=True)
    args = parser.parse_args()
    args.work.mkdir(parents=True, exist_ok=True)
    metadata = {}
    for path in sorted((args.source / 'Info').rglob('*.csv')):
        with path.open(encoding='utf-8-sig', newline='') as stream:
            rows = list(csv.DictReader(stream))
        for index, row in enumerate(rows, 1):
            row['_csv'] = str(path.relative_to(args.source))
            row['_record'] = index
        metadata[path.stem] = rows
    counts, candidates, rejected = Counter(), [], []
    paths = sorted(args.source.rglob('*.txt'))
    for index, path in enumerate(paths, 1):
        candidate, reason = annotate(path, args.source, metadata.get(path.parent.name, []))
        if candidate:
            candidates.append(candidate)
        else:
            counts[reason] += 1
            rejected.append({'path': str(path.relative_to(args.source)), 'reason': reason})
        if index % 300 == 0:
            print(f'Audited {index}/{len(paths)}, candidates {len(candidates)}', flush=True)
    with (args.work / 'candidates.jsonl').open('w', encoding='utf-8', newline='\n') as out:
        for item in candidates:
            out.write(json.dumps(item, ensure_ascii=False) + '\n')
    report = {'source': str(args.source), 'total_txt': len(paths), 'metadata_files': len(metadata), 'candidates': len(candidates),
              'rejections': dict(counts), 'journals': dict(Counter(c['fields']['journal']['value'] for c in candidates)),
              'categories': dict(Counter(c['source']['category'] for c in candidates)),
              'field_counts': {field: sum(bool(c['fields'][field]['value']) for c in candidates) for field in ['doi','udc','publication_date']},
              'journal_text_aligned': sum(bool(c['fields']['journal']['spans']) for c in candidates),
              'rejected': rejected}
    (args.work / 'audit.json').write_text(json.dumps(report, ensure_ascii=False, indent=2), encoding='utf-8')
    print(json.dumps({k:v for k,v in report.items() if k not in ['journals','categories','rejected']}, ensure_ascii=False), flush=True)


if __name__ == '__main__':
    main()
