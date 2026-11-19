"""Source-grounded expanded preannotations. Original corpus and v1 remain read-only."""
import argparse
from collections import Counter, defaultdict
import csv
from difflib import SequenceMatcher
import hashlib
import json
from pathlib import Path
import re
from types import SimpleNamespace

from select_articles import author_spans, canonical, iso_date, locate, plain, span, DATE

ANN=re.compile(r'(?i)\b(?:аннотация|резюме)\b[ \t.:：–—-]*')
KEY=re.compile(r'(?i)\bключевые\s+(?:слова|термины)\b[ \t.:：–—-]*')
STOP=re.compile(r'(?im)(?:^|(?<=[.!?])\s+)[ \t]*(?:abstract|annotation|summary|key\s*words|введение|introduction|для цитирования|как цитировать|for citation|ссылка при цитировании|библиографический список|список литературы)\b')
BAD=re.compile(r'©|copyright|ISSN|https?://|www\.|ORCID|\b(?:19|20)\d{2}\b',re.I)
LABELS={'title':'TITLE','authors':'AUTHOR','abstract':'ABSTRACT','keywords':'KEYWORDS','journal':'JOURNAL',
        'publication_year':'PUBLICATION_YEAR','doi':'DOI','udc':'UDC','publication_date':'PUBLICATION_DATE',
        'received_date':'RECEIVED_DATE','accepted_date':'ACCEPTED_DATE'}


def stable(value):return hashlib.sha256(('article500-v2:'+value).encode()).hexdigest()


def safe_authors(text,name):
    """Reject a canonical match crossing copyright/year/footer or another word."""
    found=[]
    for s in author_spans(text,name):
        raw=s['text']
        if BAD.search(raw) or len(raw)>max(65,3*len(name)):
            continue
        if s['start'] and text[s['start']-1].isalpha():continue
        if s['end']<len(text) and text[s['end']].isalpha():continue
        found.append(s)
    match=re.fullmatch(r'\s*([А-ЯЁA-Zа-яёa-z\-]+)\s+((?:[А-ЯЁA-Z]\.\s*){1,3})\s*',name)
    if match:
        surname=re.escape(match[1]);initials=re.findall(r'[А-ЯЁA-Z]',match[2])
        full=[re.escape(i)+r'[а-яёa-z]{1,30}' for i in initials]
        if full:
            for pattern in [surname+r'\s+'+r'\s+'.join(full),r'\s+'.join(full)+r'\s+'+surname]:
                for m in re.finditer(r'(?<!\w)'+pattern+r'(?!\w)',text,re.I):
                    found.append(span(text,m.start(),m.end()))
            # A source may give a first name without patronymic. Preserve only
            # that literal name, never manufacture the missing initial.
            if not found:
                for pattern in [surname+r'\s+'+full[0],full[0]+r'\s+'+surname]:
                    for m in re.finditer(r'(?<!\w)'+pattern+r'(?!\w)',text,re.I):
                        found.append(span(text,m.start(),m.end()))
    return sorted({(s['start'],s['end']):s for s in found}.values(),key=lambda s:s['start'])


def field(value=None,spans=None,status='not_found'):
    return {'value':value,'spans':spans or [],'status':status}


def trim_abstract(text,a,k,row,flags):
    end=k.start()
    stop=STOP.search(text,a.end(),end)
    if stop:
        end=stop.start();flags.append('abstract_translation_or_section_boundary_trimmed')
    region=text[a.end():end]
    # Explicit footer lines may interrupt a paragraph; never include their text.
    excluded=[]
    for m in re.finditer(r'(?m)^.*(?:\n|$)',region):
        line=m[0].strip()
        if not line:continue
        if re.search(r'©|copyright|ISSN|https?://|ORCID',line,re.I):
            if len(line)>190:return None
            excluded.append((a.end()+m.start(),a.end()+m.end()))
        elif len(line)<160 and (locate(line,row['Field3_text']) or locate(line,row['Field1'])):
            excluded.append((a.end()+m.start(),a.end()+m.end()))
    spans=[];start=a.end()
    for left,right in excluded:
        s=span(text,start,left)
        if s['text']:spans.append(s)
        start=right
    s=span(text,start,end)
    if s['text']:spans.append(s)
    if excluded:flags.append('abstract_footer_removed_review_required')
    raw='\n'.join(s['text'] for s in spans)
    if not 55<=len(raw)<=6500:return None
    if re.search(r'[\ufffd\x00\ue000-\uf8ff]',raw):return None
    if len(re.findall(r'\b[А-Яа-яЁё]{2,}\b',raw))<8:return None
    if ANN.search(raw):return None
    if len(re.findall('[А-Яа-яЁё]',raw))<len(re.findall('[A-Za-z]',raw)):return None
    latin=len(re.findall('[A-Za-z]',raw));cyrillic=len(re.findall('[А-Яа-яЁё]',raw))
    if latin>60 and latin>.15*cyrillic and len(re.findall(r'[A-Za-z]{3,}\s+[A-Za-z]{3,}',raw))>=3:
        return None
    return spans


def keyword_span(text,k,flags):
    end=min(len(text),k.end()+1600)
    stop=STOP.search(text,k.end(),end)
    if stop:end=stop.start()
    editorial=re.search(r'(?im)^\s*(?:поступил[ао]?|принят[ао]?|дата |получение|принятие|published|received|accepted|©|УДК|UDC|DOI|ББК|Библиографическое)',text[k.end():end])
    if editorial:end=min(end,k.end()+editorial.start())
    # A full stop followed by a block break is a stronger boundary than a blank
    # line alone: PDF conversion often puts blank lines inside a wrapped list.
    breaks=list(re.finditer(r'\n[ \t\r]*\n',text[k.end():end]))
    for blank in breaks:
        before=text[k.end():k.end()+blank.start()].rstrip()
        after=text[k.end()+blank.end():end].lstrip()
        if not before:continue
        if before.endswith('.') or not after:
            end=k.end()+blank.start();break
        first=after.splitlines()[0].strip()
        continuation=(before.endswith(('-', '‐',',',';')) or
                      re.search(r'(?i)\b(?:и|или|в|на|по|для|из|с|к|от|при|о)$',before) or
                      (first and first[0].islower() and len(first)<150 and not re.search(r'[.!?]\s',first)))
        if not continuation:
            end=k.end()+blank.start();flags.append('keyword_end_inferred_review_required');break
        flags.append('keyword_blank_line_continuation')
    raw=text[k.end():end]
    # Stop on a sentence followed by a new paragraph/heading, even if no blank.
    boundary=re.search(r'\.[ \t]*\r?\n[ \t]*(?=[А-ЯA-Z][а-яa-z]{2,}|[А-ЯЁ]{5,})',raw)
    if boundary:end=k.end()+boundary.start()+1
    result=span(text,k.end(),end)
    raw=result['text']
    values=[plain(v) for v in re.split(r'[,;]',raw) if plain(v)]
    if not 10<=len(raw)<=1100 or not 2<=len(values)<=25 or any(len(v)>190 for v in values):return None
    if re.search(r'©|copyright|https?://|ISSN|для цитирования|как цитировать',raw,re.I):return None
    if re.search(r'\b(?:DOI|JEL)\b|при поддержке|при этом|которые|является|в результате|в качестве|были|исследование выполнено|подготовлена при|Установлено|наибольший|положительный эффект',raw,re.I):return None
    if len(re.findall('[A-Za-z]',raw))>30 and len(re.findall(r'[A-Za-z]{3,}\s+[A-Za-z]{3,}',raw))>=2:return None
    if re.search(r'[\ufffd\x00\ue000-\uf8ff]',raw):return None
    if raw.endswith(('-', '‐')) or re.search(r'(?i)\b(?:и|или|в|на|по|для|из|с|к|от|при|о)$',plain(raw)):return None
    if len(re.findall('[A-Za-z]',raw))>len(re.findall('[А-Яа-яЁё]',raw)):return None
    return result


def fuzzy_title(prefix,metadata):
    normalized,positions=canonical(prefix);matches=[]
    for row in metadata:
        target=row['_title_key'];n=len(target)
        if n<22:continue
        anchor=SequenceMatcher(None,target,normalized,autojunk=False).find_longest_match()
        if anchor.size<max(18,n*.5):continue
        expected=anchor.b-anchor.a;best=(0,None)
        for start in range(max(0,expected-6),min(len(normalized),expected+7)):
            for length in range(max(10,n-6),n+7):
                end=min(len(normalized),start+length)
                ratio=SequenceMatcher(None,target,normalized[start:end],autojunk=False).ratio()
                if ratio>best[0]:best=(ratio,(start,end))
        if best[0]>=.95:
            left,right=best[1]
            matches.append((best[0],row,span(prefix,positions[left],positions[right-1]+1)))
    matches.sort(key=lambda item:item[0],reverse=True)
    if matches and (len(matches)==1 or matches[0][0]-matches[1][0]>.02):return matches[0][1],matches[0][2]
    return None,None


def annotate(path,root,metadata,old_reviews):
    raw=path.read_bytes()
    try:text=raw.decode('utf-8-sig')
    except UnicodeDecodeError:return None,'encoding'
    head=text[:16000];keys=list(KEY.finditer(head))
    pair=None
    for k in keys:
        annotations=[a for a in ANN.finditer(head[:k.start()]) if 55<=k.start()-a.end()<=8000]
        if annotations:pair=(annotations[-1],k);break
    inferred=False
    if not pair:
        for k in keys:
            # Unmarked summaries are common. Only take an isolated prose block
            # immediately before the explicit keyword label; retain a review flag.
            preceding=head[:k.start()].rstrip()
            boundaries=list(re.finditer(r'\n[ \t\r]*\n',preceding))
            start=boundaries[-1].end() if boundaries else 0
            block=preceding[start:]
            letters=re.findall(r'[А-Яа-яЁё]',block)
            prose=bool(re.match(r'(?:В\s+(?:статье|работе|настоящ)|Рассматр|Представ|Предлож|Исслед|Изуч|Показ|Проанализ|Установ|Опис|Обсужд|Разработ|Провед|Анализ|Цель|Статья|Данная)',block))
            if not (120<=len(block)<=5000 and len(re.findall(r'\b[А-Яа-яЁё]{2,}\b',block))>=16
                    and letters and sum(c.isupper() for c in letters)/len(letters)<.25
                    and not BAD.search(block) and not STOP.search(block) and not ANN.search(block)
                    and block[-1] in '.!?»' and prose):continue
            pair=(SimpleNamespace(start=lambda n=start:n,end=lambda n=start:n),k)
            inferred=True;break
    if not pair:return None,'missing_or_unsafe_russian_abstract'
    a,k=pair;prefix=text[:a.start()]
    normalized,_=canonical(prefix)
    matching=[row for row in metadata if row['_title_key'] and row['_title_key'] in normalized]
    flags=['unmarked_abstract_inferred_review_required'] if inferred else []
    fuzzy=None
    if len(matching)!=1:
        if matching:return None,'metadata_title_missing_or_ambiguous'
        row,fuzzy=fuzzy_title(prefix,metadata)
        if not row:return None,'metadata_title_missing_or_ambiguous'
        flags.append('fuzzy_title_alignment_review_required')
    else:row=matching[0]
    abstracts=trim_abstract(text,a,k,row,flags)
    keyword=keyword_span(text,k,flags)
    if not abstracts:return None,'abstract_not_safe'
    if not keyword:return None,'keywords_not_safe'
    identifier=re.search(r'elibrary_(\d+)',path.name)
    ident='elibrary_'+identifier[1] if identifier else 'article_'+hashlib.sha256(raw).hexdigest()[:12]
    if ident in old_reviews.get('exclude',[]):return None,'previously_rejected_mixed_columns'
    authors=[v.strip() for v in re.split(r'[,;]',row['Field2']) if v.strip()]
    if not authors or len(authors)>25:return None,'author_metadata'
    entities=[{'value':name,'spans':safe_authors(prefix,name)} for name in authors]
    if any(not e['spans'] for e in entities):return None,'author_not_aligned'
    f={name:field() for name in LABELS}
    f['title']=field(row['Field1'].strip(),[fuzzy] if fuzzy else locate(prefix,row['Field1']),
                     'fuzzy_csv_alignment_needs_review' if fuzzy else 'csv_text_aligned')
    f['authors']=field(authors,[s for e in entities for s in e['spans']],'csv_text_aligned')
    f['authors']['entities']=entities
    f['abstract']=field(plain('\n'.join(s['text'] for s in abstracts)),abstracts,'automatic_boundary_candidate')
    f['keywords']=field([plain(v) for v in re.split(r'[,;]',keyword['text']) if plain(v)],[keyword],'automatic_boundary_candidate')
    for name,override in old_reviews.get('overrides',{}).get(ident,{}).items():
        if name=='authors':continue
        spans=[span(text,s['start'],s['end']) for s in override.get('spans',[override])]
        joined='\n'.join(s['text'] for s in spans)
        value=plain(joined) if name=='abstract' else [plain(v) for v in re.split(r'[,;]',joined) if plain(v)] if name=='keywords' else override['value']
        f[name]=field(value,spans,'inherited_boundary_correction')
        flags.append('inherited_v1_'+name+'_correction')
    journal=row['Field3_text'].strip();spans=locate(text[:k.start()],journal)
    f['journal']=field(journal,spans,'csv_text_aligned' if spans else 'external_metadata_only')
    year=re.search(r'\b(?:19|20)\d{2}\b',row['Field4'])
    year=int(year[0]) if year else None
    spans=[span(text,m.start(),m.end()) for m in re.finditer(r'(?<![\w./-])'+str(year)+r'(?![\w./-])',prefix)] if year else []
    f['publication_year']=field(year,spans,'csv_text_aligned' if spans else 'external_metadata_only' if year else 'not_found')
    dois={}
    for m in re.finditer(r'(?i)10\.\d{4,9}/[^\s<>"«»]+',prefix):
        value=m[0].rstrip('.,;:)]}');dois.setdefault(value.lower(),[]).append(span(text,m.start(),m.start()+len(value)))
    if len(dois)==1:f['doi']=field(next(iter(dois)),next(iter(dois.values())),'explicit_identifier_candidate')
    elif len(dois)>1:flags.append('ambiguous_doi_review_required')
    m=re.search(r'(?im)^[ \t]*(?:УДК|UDC)[ \t:]*([0-9][0-9 .:;+\-\[\]()/=\"\x27]{1,100})[ \t\r]*$',prefix)
    if m:f['udc']=field(m[1].strip(),[span(text,m.start(1),m.end(1))],'explicit_identifier_candidate')
    # All role-labelled dates in the introductory excerpt; never infer from year.
    end=min(len(text),keyword['end']+2200)
    intro=re.search(r'(?im)^\s*(?:введение|introduction)\b',text[k.end():end])
    if intro:end=k.end()+intro.start()
    roles={'publication_date':r'дата публикации|публикация онлайн|опубликован[ао]?(?:\s+online|\s+онлайн)?|published(?: online| on)?|publication date',
           'received_date':r'дата поступления|поступил[ао]?(?:\s+в редакцию)?|получение|received',
           'accepted_date':r'дата принятия|принят[ао]?(?:\s+к публикации|\s+к опубликованию)?|рукопись одобрена|принятие|accepted'}
    for name,marker in roles.items():
        m=re.search(r'(?i)(?:'+marker+r')[ \t:–—-]+('+DATE+r')',text[:end])
        if m:
            value=iso_date(plain(m[1]))
            if value:f[name]=field(value,[span(text,m.start(1),m.end(1))],'explicit_date_role_candidate')
    # Reapply explicit role/DOI corrections after automatic candidates.
    for name,override in old_reviews.get('overrides',{}).get(ident,{}).items():
        if name in ('abstract','keywords','authors'):continue
        f[name]=field(override['value'],[span(text,s['start'],s['end']) for s in override.get('spans',[override])],'inherited_boundary_correction')
    if any(BAD.search(s['text']) for s in f['authors']['spans']):raise AssertionError('Unsafe author alignment')
    if any(len(canonical(s['text'],True)[0])>len(canonical(e['value'],True)[0])+4 for e in entities for s in e['spans']):
        flags.append('full_name_or_partial_initial_alignment_review_required')
    if any(s['end']>16000 for name in ('title','authors','abstract','keywords') for s in f[name]['spans']):return None,'outside_model_context'
    record={'id':ident,'text':text,'fields':f,
            'source':{'relative_path':str(path.relative_to(root)),'original_sha256':hashlib.sha256(raw).hexdigest(),
                      'text_sha256':hashlib.sha256(text.encode('utf-8')).hexdigest(),'encoding':'utf-8-sig',
                      'category':path.parent.name,'metadata_csv':row['_csv'],'metadata_record':row['_record'],
                      'journal_catalog_url':row['Field3_links'],'issue_information':row['Field4']},
            'features':{'explicit_russian_abstract':not inferred,'bilingual':bool(re.search(r'(?i)\babstract\b',head)),
                        'title_wrapped':any('\n' in s['text'] for s in f['title']['spans'])},
            'review':{'status':'automatic_preannotation_needs_review','training_gold':False,
                      'flags':sorted(set(flags)),'scope':'source/CSV alignment and automated boundaries, not human gold'}}
    return record,None


def main():
    p=argparse.ArgumentParser();p.add_argument('--source',type=Path,required=True);p.add_argument('--work',type=Path,required=True)
    p.add_argument('--previous',type=Path,default=Path('datasets/article_extraction_100'))
    p.add_argument('--review-file',type=Path);args=p.parse_args()
    args.work.mkdir(parents=True,exist_ok=True)
    reviews=json.loads((args.previous/'curation_review.json').read_text(encoding='utf-8'))
    corrections=json.loads(args.review_file.read_text(encoding='utf-8')) if args.review_file else {}
    metadata={}
    for path in sorted((args.source/'Info').glob('*.csv')):
        with path.open(encoding='utf-8-sig',newline='') as stream:rows=list(csv.DictReader(stream))
        for i,row in enumerate(rows,1):row.update(_csv=str(path.relative_to(args.source)),_record=i,_title_key=canonical(row['Field1'])[0])
        metadata[path.stem]=rows
    candidates=[];rejected=[];counts=Counter()
    for index,path in enumerate(sorted(args.source.rglob('*.txt')),1):
        record,reason=annotate(path,args.source,metadata.get(path.parent.name,[]),reviews)
        if record and record['fields']['journal']['value'] in corrections.get('exclude_journals',{}):
            record=None;reason='curated_unrecoverable_column_order'
        if record:
            for name,correction in corrections.get('overrides',{}).get(record['id'],{}).items():
                parts=[span(record['text'],s['start'],s['end']) for s in correction['spans']]
                record['fields'][name]=field(correction['value'],parts,'assistant_spot_boundary_correction')
                record['fields'][name]['review_note']=correction['reason']
                record['review']['flags'].append('dataset500_spot_boundary_correction')
        if record:candidates.append(record)
        else:rejected.append({'path':str(path.relative_to(args.source)),'reason':reason});counts[reason]+=1
        if index%400==0:print(f'Audited {index}, candidates {len(candidates)}',flush=True)
    with (args.work/'candidates.jsonl').open('w',encoding='utf-8') as stream:
        for r in candidates:stream.write(json.dumps(r,ensure_ascii=False)+'\n')
    previous=[json.loads(line) for line in (args.previous/'annotations.jsonl').read_text(encoding='utf-8').splitlines()]
    seen_journals={r['fields']['journal']['value'] for r in previous}
    report={'total_txt':index,'candidates':len(candidates),'rejections':dict(counts),'rejected':rejected,
            'journals':dict(Counter(r['fields']['journal']['value'] for r in candidates)),
            'new_journal_candidates':sum(r['fields']['journal']['value'] not in seen_journals for r in candidates),
            'field_counts':{name:sum(bool(r['fields'][name]['spans']) for r in candidates) for name in LABELS}}
    (args.work/'audit.json').write_text(json.dumps(report,ensure_ascii=False,indent=2),encoding='utf-8')
    print(json.dumps({k:v for k,v in report.items() if k not in ('rejected','journals')},ensure_ascii=False),flush=True)


if __name__=='__main__':main()
