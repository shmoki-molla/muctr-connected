"""Select exactly 100 distinct articles, export spans and journal-disjoint splits."""
import argparse
from collections import Counter, defaultdict
import csv
import hashlib
import json
from pathlib import Path
import re

from select_articles import canonical, plain, span


LABELS = {'title':'TITLE','authors':'AUTHOR','abstract':'ABSTRACT','keywords':'KEYWORDS',
          'journal':'JOURNAL','doi':'DOI','udc':'UDC','publication_year':'PUBLICATION_YEAR',
          'publication_date':'PUBLICATION_DATE','received_date':'RECEIVED_DATE','accepted_date':'ACCEPTED_DATE'}


def stable(value):
    return hashlib.sha256(('20261112:'+value).encode()).hexdigest()


def group_subset(groups, count, salt):
    states = {(0,0): []}
    for name in sorted(groups,key=lambda name:stable(salt+name)):
        size = len(groups[name])
        for (total,names),selected in list(states.items()):
            if total+size<=count:
                states.setdefault((total+size,names+1),selected+[name])
    options=[(abs(names-8),names,selected) for (total,names),selected in states.items() if total==count]
    if not options:
        raise ValueError('Cannot create exact journal-disjoint split')
    return min(options)[2]


def validate(records):
    assert len(records)==100 and len({r['id'] for r in records})==100
    assert len({canonical(r['fields']['title']['value'])[0] for r in records})==100
    for record in records:
        text=record['text']
        assert hashlib.sha256(text.encode()).hexdigest()==record['source']['text_sha256']
        for name,field in record['fields'].items():
            for source in field['spans']:
                assert 0<=source['start']<source['end']<=len(text)
                assert text[source['start']:source['end']]==source['text']
        for key in ('title','authors','abstract','keywords'):
            assert record['fields'][key]['value'] and record['fields'][key]['spans']
        for entity in record['fields']['authors']['entities']:
            assert entity['spans']
    for left,right in [('train','validation'),('train','test'),('validation','test')]:
        assert not ({r['fields']['journal']['value'] for r in records if r['split']==left}&{r['fields']['journal']['value'] for r in records if r['split']==right})


def main():
    parser=argparse.ArgumentParser()
    parser.add_argument('--candidates',type=Path,required=True)
    parser.add_argument('--audit',type=Path,required=True)
    parser.add_argument('--output',type=Path,required=True)
    parser.add_argument('--review-file',type=Path)
    parser.add_argument('--max-per-journal',type=int,default=3)
    args=parser.parse_args()
    reviews=json.loads(args.review_file.read_text(encoding='utf-8')) if args.review_file else {'exclude':[],'approved':[]}
    excluded=set(reviews.get('exclude',[]));approved=set(reviews.get('approved',[]))
    candidates=[json.loads(line) for line in args.candidates.read_text(encoding='utf-8').splitlines()]
    candidates=[r for r in candidates if r['id'] not in excluded]
    for record in candidates:
        record['fields']['abstract']['value']=plain(record['fields']['abstract']['spans'][0]['text'])
        record['fields']['keywords']['value']=[plain(item) for item in re.split(r'[,;]',record['fields']['keywords']['spans'][0]['text']) if plain(item)]
        for field, correction in reviews.get('overrides',{}).get(record['id'],{}).items():
            corrected=[span(record['text'],part['start'],part['end']) for part in correction.get('spans',[correction])]
            raw_value='\n'.join(part['text'] for part in corrected)
            if field=='keywords':
                value=[plain(item) for item in re.split(r'[,;]',raw_value) if plain(item)]
            elif field=='abstract':
                value=plain(raw_value)
            else:
                value=correction['value']
            record['fields'][field]={'value':value,'spans':corrected,'status':'assistant_boundary_corrected','review_note':correction['reason']}
    quality_rejections=[]
    retained=[]
    for record in candidates:
        a=record['fields']['abstract']['spans'][0]['text'];k=record['fields']['keywords']['spans'][0]['text']
        if re.search(r'(?i)\b(?:abstract|annotation|summary)\s*[.:]',a) or k.rstrip().endswith(('-', '‐')) or re.search(r'(?i)как цитировать',k):
            quality_rejections.append(record['id'])
        else:
            retained.append(record)
    candidates=retained
    seen_ids,seen_titles,seen_hashes=set(),set(),set()
    selected=[];journals=Counter();categories=Counter()
    def score(record):
        f=record['fields'];features=record['features']
        return 2*bool(f['journal']['spans'])+2*bool(f['doi']['value'])+bool(f['udc']['value'])+bool(f['publication_date']['value'])+features['title_wrapped']+features['authors_before_title']
    while len(selected)<100:
        eligible=[r for r in candidates if r['id'] not in seen_ids and canonical(r['fields']['title']['value'])[0] not in seen_titles
                  and r['source']['text_sha256'] not in seen_hashes and journals[r['fields']['journal']['value']]<args.max_per_journal]
        if not eligible:
            raise ValueError(f'Only {len(selected)} articles pass journal cap {args.max_per_journal}')
        record=min(eligible,key=lambda r:(journals[r['fields']['journal']['value']],categories[r['source']['category']],-score(r),stable(r['id'])))
        selected.append(record);seen_ids.add(record['id']);seen_titles.add(canonical(record['fields']['title']['value'])[0]);seen_hashes.add(record['source']['text_sha256'])
        journals[record['fields']['journal']['value']]+=1;categories[record['source']['category']]+=1
    groups=defaultdict(list)
    for record in selected:
        groups[record['fields']['journal']['value']].append(record['id'])
    validation=set(group_subset(groups,15,'validation:'))
    test=set(group_subset({k:v for k,v in groups.items() if k not in validation},15,'test:'))
    for record in selected:
        journal=record['fields']['journal']['value']
        title=record['fields']['title']['spans'][-1]
        nearest=min(record['fields']['authors']['spans'],key=lambda s:min(abs(s['start']-title['end']),abs(s['end']-title['start'])))
        record['features']['authors_before_title']=nearest['end']<=title['start']
        record['features']['keywords_wrapped']=len(record['fields']['keywords']['spans'])>1 or any('\n' in s['text'] for s in record['fields']['keywords']['spans'])
        record['split']='validation' if journal in validation else 'test' if journal in test else 'train'
        if record['id'] in approved:
            record['review']={'status':'assistant_boundary_reviewed','training_gold':False,
                              'scope':'CSV/text alignment and abstract/keyword boundaries; independent human QA still recommended'}
    selected.sort(key=lambda r:(r['split'],r['source']['category'],r['id']))
    validate(selected)
    output=args.output;output.mkdir(parents=True,exist_ok=True);(output/'texts').mkdir(exist_ok=True);(output/'splits').mkdir(exist_ok=True)
    for name,items in [('annotations.jsonl',selected)]+[(f'splits/{split}.jsonl',[r for r in selected if r['split']==split]) for split in ('train','validation','test')]:
        with (output/name).open('w',encoding='utf-8',newline='\n') as stream:
            for record in items:
                stream.write(json.dumps(record,ensure_ascii=False)+'\n')
    for record in selected:
        (output/'texts'/f'{record["id"]}.txt').write_bytes(record['text'].encode('utf-8'))
    expected={f'{record["id"]}.txt' for record in selected}
    for previous in (output/'texts').glob('*.txt'):
        if previous.name not in expected and re.fullmatch(r'(?:elibrary_\d+|article_[0-9a-f]{12})\.txt',previous.name):
            if not previous.resolve().is_relative_to(output.resolve()):
                raise ValueError('Unsafe stale output path')
            previous.unlink()
    columns=['id','split','category','journal','title','authors','year','doi','udc','publication_date','journal_in_text','review_status','source_relative_path','source_sha256']
    with (output/'manifest.csv').open('w',encoding='utf-8-sig',newline='') as stream:
        writer=csv.DictWriter(stream,fieldnames=columns);writer.writeheader()
        for record in selected:
            f=record['fields'];writer.writerow(dict(zip(columns,[record['id'],record['split'],record['source']['category'],f['journal']['value'],f['title']['value'],'; '.join(f['authors']['value']),f['publication_year']['value'],f['doi']['value'],f['udc']['value'],f['publication_date']['value'],bool(f['journal']['spans']),record['review']['status'],record['source']['relative_path'],record['source']['original_sha256']])))
    tasks=[]
    for record in selected:
        results=[];seen=set()
        for field,label in LABELS.items():
            for source in record['fields'][field]['spans']:
                key=(label,source['start'],source['end'])
                if key in seen:continue
                seen.add(key);results.append({'id':f's{len(results)+1}','from_name':'label','to_name':'text','type':'labels','value':{'start':source['start'],'end':source['end'],'text':source['text'],'labels':[label]}})
        tasks.append({'data':{'text':record['text'],'article_id':record['id']},'predictions':[{'model_version':'csv-aligned-preannotation-v1','result':results}]})
    (output/'label_studio_predictions.json').write_text(json.dumps(tasks,ensure_ascii=False),encoding='utf-8')
    audit=json.loads(args.audit.read_text(encoding='utf-8'))
    summary={'articles':100,'journals':len(journals),'categories':len(categories),'max_per_journal':max(journals.values()),'splits':dict(Counter(r['split'] for r in selected)),
             'metadata_fields':{key:sum(bool(r['fields'][key]['value']) for r in selected) for key in LABELS},
             'text_aligned_fields':{key:sum(bool(r['fields'][key]['spans']) for r in selected) for key in LABELS},
             'features':{key:dict(Counter(str(r['features'][key]) for r in selected)) for key in selected[0]['features']},
             'reviewed':sum(r['id'] in approved for r in selected),'journals_distribution':dict(journals),'categories_distribution':dict(categories),
             'manual_exclusions':sorted(excluded),'additional_quality_exclusions':quality_rejections,
             'audit':{k:v for k,v in audit.items() if k not in ('rejected','journals','categories')}}
    (output/'summary.json').write_text(json.dumps(summary,ensure_ascii=False,indent=2),encoding='utf-8')
    review=[]
    for index,record in enumerate(selected,1):
        f=record['fields'];abstract=f['abstract']['value']
        review.append(f'{index:03} {record["id"]} | {f["journal"]["value"]}\nTITLE {f["title"]["value"]}\nABSTRACT {abstract[:110]} … {abstract[-160:]}\nKEYWORDS {"; ".join(f["keywords"]["value"])}\n')
    (output/'boundary_review.txt').write_text('\n'.join(review),encoding='utf-8')
    print(json.dumps({k:v for k,v in summary.items() if k not in ['journals_distribution','categories_distribution','audit']},ensure_ascii=False,indent=2))


if __name__=='__main__':
    main()
