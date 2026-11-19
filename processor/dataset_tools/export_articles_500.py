"""Export exactly 500 provisional records, with fresh journal-held-out splits."""
import argparse
from collections import Counter,defaultdict
import copy
import csv
import hashlib
import json
from pathlib import Path
import re
from xml.etree.ElementTree import Element,SubElement,indent,tostring

from prepare_articles_500 import LABELS,stable
from select_articles import canonical


def read(path):return [json.loads(line) for line in path.read_text(encoding='utf-8').splitlines()]


def penalty(record):
    flags=record['review']['flags']
    return (8*('unmarked_abstract_inferred_review_required' in flags)
            +5*('abstract_footer_removed_review_required' in flags)
            +4*('fuzzy_title_alignment_review_required' in flags)
            +3*('keyword_end_inferred_review_required' in flags)
            +2*('full_name_or_partial_initial_alignment_review_required' in flags))


def group_subset(groups,total,salt):
    states={(0,0):[]}
    for key in sorted(groups,key=lambda key:stable(salt+key)):
        size=len(groups[key])
        for (count,names),selected in list(states.items()):
            if count+size<=total:states.setdefault((count+size,names+1),selected+[key])
    choices=[(abs(names-15),names,keys) for (count,names),keys in states.items() if count==total]
    if not choices:raise ValueError('Cannot create exact journal-held-out split')
    return min(choices)[2]


def balance_heldout(groups):
    target=sum(not r['features']['explicit_russian_abstract'] for rows in groups.values() for r in rows)/2
    states={(0,0):[]}
    for key in sorted(groups,key=lambda key:stable('balance:'+key)):
        size=len(groups[key]);inferred=sum(not r['features']['explicit_russian_abstract'] for r in groups[key])
        for (count,weak),keys in list(states.items()):
            if count+size<=75:
                state=(count+size,weak+inferred);candidate=keys+[key]
                if state not in states or abs(len(candidate)-15)<abs(len(states[state])-15):states[state]=candidate
    choices=[(abs(weak-target),abs(len(keys)-15),keys) for (count,weak),keys in states.items() if count==75]
    if not choices:raise ValueError('Cannot balance held-out split')
    left=set(min(choices)[2]);return left,set(groups)-left


def select(candidates,previous):
    seen_ids=set();seen_titles=set();seen_hashes=set();groups=defaultdict(list)
    for r in sorted(candidates,key=lambda r:(penalty(r),stable(r['id']))):
        title=canonical(r['fields']['title']['value'])[0]
        if r['id'] in seen_ids or title in seen_titles or r['source']['text_sha256'] in seen_hashes:continue
        seen_ids.add(r['id']);seen_titles.add(title);seen_hashes.add(r['source']['text_sha256'])
        groups[r['fields']['journal']['value'].casefold()].append(r)
    oldjournals={r['fields']['journal']['value'].casefold() for r in previous}
    oldids={r['id'] for r in previous}
    groups={key:sorted(rows,key=lambda r:(penalty(r),-bool(r['fields']['publication_date']['value']),
                                         -bool(r['fields']['doi']['value']),stable(r['id'])))[:15] for key,rows in groups.items()}
    fresh={key:rows for key,rows in groups.items() if key not in oldjournals}
    val=set(group_subset(fresh,75,'validation:'))
    test=set(group_subset({key:rows for key,rows in fresh.items() if key not in val},75,'test:'))
    val,test=balance_heldout({key:groups[key] for key in val|test})
    selected=[]
    for split,keys in [('validation',val),('test',test)]:
        for key in sorted(keys):
            for record in groups[key]:
                item=copy.deepcopy(record);item['split']=split;selected.append(item)
    training=[r for key,rows in groups.items() if key not in val|test for r in rows]
    chosen=[];journals=Counter();categories=Counter()
    while len(chosen)<350:
        if not training:raise ValueError(f'Only {len(chosen)} training candidates')
        record=min(training,key=lambda r:(penalty(r),journals[r['fields']['journal']['value']],
                                         categories[r['source']['category']],r['id'] not in oldids,
                                         -bool(r['fields']['publication_date']['value']),stable(r['id'])))
        training.remove(record);chosen.append(record)
        journals[record['fields']['journal']['value']]+=1;categories[record['source']['category']]+=1
    for record in chosen:
        item=copy.deepcopy(record);item['split']='train';selected.append(item)
    for item in selected:item['review']['in_previous_100']=item['id'] in oldids
    return sorted(selected,key=lambda r:(r['split'],r['source']['category'],r['id'])),oldjournals


def export(records,output,audit,oldjournals,previous_hash):
    if (output/'annotations.jsonl').exists():raise ValueError('Output already exists; choose a fresh output directory')
    output.mkdir(parents=True,exist_ok=True);(output/'texts').mkdir();(output/'splits').mkdir()
    for name,rows in [('annotations.jsonl',records)]+[(f'splits/{s}.jsonl',[r for r in records if r['split']==s]) for s in ('train','validation','test')]:
        with (output/name).open('w',encoding='utf-8',newline='\n') as stream:
            for r in rows:stream.write(json.dumps(r,ensure_ascii=False)+'\n')
    for r in records:(output/'texts'/f'{r["id"]}.txt').write_bytes(r['text'].encode('utf-8'))
    columns=['id','split','category','journal','title','authors','publication_year','doi','udc','publication_date','abstract_type','review_priority','review_flags','source_relative_path']
    with (output/'manifest.csv').open('w',encoding='utf-8-sig',newline='') as stream:
        writer=csv.DictWriter(stream,fieldnames=columns);writer.writeheader()
        for r in records:
            f=r['fields'];writer.writerow(dict(zip(columns,[r['id'],r['split'],r['source']['category'],f['journal']['value'],f['title']['value'],
                '; '.join(f['authors']['value']),f['publication_year']['value'],f['doi']['value'],f['udc']['value'],f['publication_date']['value'],
                'explicit' if r['features']['explicit_russian_abstract'] else 'inferred',penalty(r),'; '.join(r['review']['flags']),r['source']['relative_path']])))
    with (output/'review_queue.csv').open('w',encoding='utf-8-sig',newline='') as stream:
        writer=csv.writer(stream);writer.writerow(['id','split','priority','flags','title'])
        for r in sorted(records,key=lambda r:(-penalty(r),r['split'],r['id'])):
            writer.writerow([r['id'],r['split'],penalty(r),'; '.join(r['review']['flags']),r['fields']['title']['value']])
    tasks=[]
    for r in records:
        results=[];seen=set()
        for name,label in LABELS.items():
            for s in r['fields'][name]['spans']:
                key=(label,s['start'],s['end'])
                if key in seen:continue
                seen.add(key);results.append({'id':f's{len(results)+1}','from_name':'label','to_name':'text','type':'labels',
                    'value':{'start':s['start'],'end':s['end'],'text':s['text'],'labels':[label]}})
        tasks.append({'data':{'text':r['text'],'article_id':r['id'],'split':r['split'],
                              'review_flags':r['review']['flags'],'title':r['fields']['title']['value']},
                      'predictions':[{'model_version':'article500-source-alignment-v2','result':results}]})
    (output/'label_studio_predictions.json').write_text(json.dumps(tasks,ensure_ascii=False),encoding='utf-8')
    view=Element('View');SubElement(view,'Header',{'value':'$article_id'});SubElement(view,'Header',{'value':'$title'})
    labels=SubElement(view,'Labels',{'name':'label','toName':'text'})
    for label in LABELS.values():SubElement(labels,'Label',{'value':label})
    SubElement(view,'Text',{'name':'text','value':'$text'});indent(view)
    (output/'label_studio_config.xml').write_text(tostring(view,encoding='unicode'),encoding='utf-8')
    summary={'articles':len(records),'splits':dict(Counter(r['split'] for r in records)),
             'journals':len({r['fields']['journal']['value'].casefold() for r in records}),
             'categories':len({r['source']['category'] for r in records}),
             'max_per_journal':max(Counter(r['fields']['journal']['value'].casefold() for r in records).values()),
             'metadata_fields':{name:sum(bool(r['fields'][name]['value']) for r in records) for name in LABELS},
             'text_aligned_fields':{name:sum(bool(r['fields'][name]['spans']) for r in records) for name in LABELS},
             'explicit_abstracts':sum(r['features']['explicit_russian_abstract'] for r in records),
             'inferred_abstracts':sum(not r['features']['explicit_russian_abstract'] for r in records),
             'review_status':'automatic_preannotation_needs_review','human_gold':False,
             'flags':dict(Counter(flag for r in records for flag in r['review']['flags'])),
             'previous_100_sha256':previous_hash,'previous_articles_in_train':sum(r['review']['in_previous_100'] for r in records),
             'heldout_excludes_previous_journals':True,'previous_journal_keys':sorted(oldjournals),
             'source_total_txt':audit['total_txt'],'source_candidates':audit['candidates'],'rejections':audit['rejections'],
             'by_split':{s:{'journals':len({r['fields']['journal']['value'] for r in records if r['split']==s}),
                            'inferred_abstracts':sum(not r['features']['explicit_russian_abstract'] for r in records if r['split']==s)} for s in ('train','validation','test')}}
    (output/'summary.json').write_text(json.dumps(summary,ensure_ascii=False,indent=2),encoding='utf-8')
    preview=[]
    for i,r in enumerate(records,1):
        f=r['fields'];a=f['abstract']['value']
        preview.append(f'{i:03} {r["id"]} [{r["split"]}] {f["journal"]["value"]}\nTITLE {f["title"]["value"]}\nAUTHORS {"; ".join(f["authors"]["value"])}\nABSTRACT {a[:110]} … {a[-150:]}\nKEYWORDS {"; ".join(f["keywords"]["value"])}\nFLAGS {"; ".join(r["review"]["flags"])}\n')
    (output/'boundary_review.txt').write_text('\n'.join(preview),encoding='utf-8')
    print(json.dumps({k:v for k,v in summary.items() if k not in ('previous_journal_keys','flags')},ensure_ascii=False,indent=2))


def main():
    p=argparse.ArgumentParser();p.add_argument('--work',type=Path,required=True);p.add_argument('--output',type=Path,required=True)
    p.add_argument('--previous',type=Path,default=Path('datasets/article_extraction_100'));args=p.parse_args()
    previous=read(args.previous/'annotations.jsonl')
    records,oldjournals=select(read(args.work/'candidates.jsonl'),previous)
    export(records,args.output,json.loads((args.work/'audit.json').read_text(encoding='utf-8')),oldjournals,
           hashlib.sha256((args.previous/'annotations.jsonl').read_bytes()).hexdigest())


if __name__=='__main__':main()
