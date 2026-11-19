"""Independent read-only checks of exported annotations and their original files."""
import argparse
import csv
from datetime import date
import hashlib
import json
from pathlib import Path
import re
from select_articles import canonical
from curate_articles import LABELS


def load(path):
    return [json.loads(line) for line in path.read_text(encoding='utf-8').splitlines()]


def check(dataset, source=None):
    records=load(dataset/'annotations.jsonl')
    summary=json.loads((dataset/'summary.json').read_text(encoding='utf-8'))
    expected=summary['articles']
    assert expected in (100,500) and len(records)==expected
    ids={r['id'] for r in records}
    assert len(ids)==expected
    assert len({canonical(r['fields']['title']['value'])[0] for r in records})==expected
    assert {p.stem for p in (dataset/'texts').glob('*.txt')}==ids
    assert len({r['source']['text_sha256'] for r in records})==expected
    split_ids={name:{r['id'] for r in load(dataset/'splits'/f'{name}.jsonl')} for name in ('train','validation','test')}
    sizes={'train':70,'validation':15,'test':15} if expected==100 else {'train':350,'validation':75,'test':75}
    assert {k:len(v) for k,v in split_ids.items()}==sizes
    lookup={r['id']:r for r in records}
    for split in sizes:
        rows=load(dataset/'splits'/f'{split}.jsonl')
        assert len(rows)==sizes[split]
        assert all(r==lookup[r['id']] and r['split']==split for r in rows)
    assert set.union(*split_ids.values())==ids
    for a,b in [('train','validation'),('train','test'),('validation','test')]:
        assert not split_ids[a]&split_ids[b]
        left={r['fields']['journal']['value'].casefold() for r in records if r['id'] in split_ids[a]}
        right={r['fields']['journal']['value'].casefold() for r in records if r['id'] in split_ids[b]}
        assert not left&right
    csv_cache={};span_count=0
    for record in records:
        text=record['text'];encoded=text.encode('utf-8')
        assert (dataset/'texts'/f'{record["id"]}.txt').read_bytes()==encoded
        assert hashlib.sha256(encoded).hexdigest()==record['source']['text_sha256']
        assert record['review']['status']==('assistant_boundary_reviewed' if expected==100 else 'automatic_preannotation_needs_review')
        assert record['review']['training_gold'] is False
        for key in ('title','authors','abstract','keywords'):
            assert record['fields'][key]['value'] and record['fields'][key]['spans']
        for key,field in record['fields'].items():
            for span in field['spans']:
                assert 0<=span['start']<span['end']<=len(text)
                assert text[span['start']:span['end']]==span['text']
                span_count+=1
        fields=record['fields']
        if expected==500:
            for s in fields['authors']['spans']:
                assert not re.search(r'©|copyright|ISSN|https?://|\b(?:19|20)\d{2}\b',s['text'],re.I)
        if fields['doi']['value']:
            assert re.fullmatch(r'10\.\d{4,9}/\S+',fields['doi']['value'])
        for key in ('publication_date','received_date','accepted_date'):
            if fields[key]['value']:date.fromisoformat(fields[key]['value'])
        if fields['publication_date']['value'] and fields['accepted_date']['value']:
            assert fields['publication_date']['value']>=fields['accepted_date']['value']
        if source:
            origin=(source/record['source']['relative_path']).resolve()
            assert origin.is_relative_to(source.resolve())
            assert hashlib.sha256(origin.read_bytes()).hexdigest()==record['source']['original_sha256']
            meta=(source/record['source']['metadata_csv']).resolve()
            assert meta.is_relative_to(source.resolve())
            if str(meta) not in csv_cache:
                with meta.open(encoding='utf-8-sig',newline='') as stream:csv_cache[str(meta)]=list(csv.DictReader(stream))
            row=csv_cache[str(meta)][record['source']['metadata_record']-1]
            assert row['Field1'].strip()==fields['title']['value']
            assert [v.strip() for v in re.split(r'[,;]',row['Field2']) if v.strip()]==fields['authors']['value']
            assert row['Field3_text'].strip()==fields['journal']['value']
    tasks=json.loads((dataset/'label_studio_predictions.json').read_text(encoding='utf-8'))
    assert len(tasks)==expected and {task['data']['article_id'] for task in tasks}==ids
    for task in tasks:
        record=lookup[task['data']['article_id']]
        assert task['data']['text']==record['text']
        exported=set()
        for item in task['predictions'][0]['result']:
            value=item['value'];assert task['data']['text'][value['start']:value['end']]==value['text']
            exported.add((value['labels'][0],value['start'],value['end']))
        assert exported=={(LABELS[name],s['start'],s['end']) for name,f in record['fields'].items() for s in f['spans']}
    if expected==500:
        previous=dataset.parent/'article_extraction_100'/'annotations.jsonl'
        if previous.exists():
            assert hashlib.sha256(previous.read_bytes()).hexdigest()==summary['previous_100_sha256']
        old=set(summary['previous_journal_keys'])
        assert not old&{r['fields']['journal']['value'].casefold() for r in records if r['split']!='train'}
    return {'articles':len(records),'source_spans':span_count,'source_files_checked':bool(source),'splits':{k:len(v) for k,v in split_ids.items()},'journals':len({r['fields']['journal']['value'] for r in records}),
            'assistant_reviewed':sum(r['review']['status']=='assistant_boundary_reviewed' for r in records),
            'automatic_needs_review':sum(r['review']['status']=='automatic_preannotation_needs_review' for r in records)}


if __name__=='__main__':
    parser=argparse.ArgumentParser();parser.add_argument('dataset',type=Path);parser.add_argument('--source',type=Path);args=parser.parse_args()
    print(json.dumps(check(args.dataset,args.source),ensure_ascii=False,indent=2))
