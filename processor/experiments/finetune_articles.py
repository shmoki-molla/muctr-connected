"""Offline GLiNER token-head adaptation; journal-held-out evaluation, no app writes.

The span checkpoint is the initialization, not a token-head pretrained checkpoint.
All requested epochs run before validation; the final epoch is retained.
"""
import argparse
import hashlib
import importlib.metadata
import json
import os
from pathlib import Path
import random
import re
import time

BASE = Path(__file__).resolve().parent
os.environ.setdefault('HF_HOME', str(BASE / '.venv/hf-cache'))
os.environ.setdefault('HF_HUB_OFFLINE', '1')
os.environ.setdefault('HF_HUB_DISABLE_TELEMETRY', '1')
os.environ.setdefault('TOKENIZERS_PARALLELISM', 'false')

import numpy as np
import torch
from torch.nn import functional as F
from gliner import GLiNER
from gliner.config import UniEncoderTokenConfig
from gliner.model import UniEncoderTokenGLiNER
from gliner.data_processing.collator import TokenDataCollator

FIELDS = {'title':'article title', 'authors':'article author', 'abstract':'abstract',
          'keywords':'keywords', 'journal':'journal name', 'publication_year':'publication year',
          'doi':'DOI', 'udc':'UDC code', 'publication_date':'publication date',
          'received_date':'received date', 'accepted_date':'accepted date'}
LABELS = list(FIELDS.values())
DEFAULT_MODEL = BASE / '.venv/models/urchade--gliner_multi-v2.1/443d26d654e0324125a96bebd8e796c14ff2efe6/local-wrapper'


def write_json(path, value):
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(value, ensure_ascii=False, indent=2), encoding='utf-8')


def load_records(path):
    return [json.loads(line) for line in path.read_text(encoding='utf-8').splitlines()]


def prepare(records, model, budget=256, overlap=48, context=16000):
    """Use fixed prefix/windows, never gold-dependent cropping at inference."""
    docs = []
    tokenizer = model.data_processor.transformer_tokenizer
    for record in records:
        text = record['text'][:context]
        words = list(model.data_processor.words_splitter(text))
        tokens = [item[0] for item in words]
        encoded = tokenizer(tokens, is_split_into_words=True, add_special_tokens=False)
        counts = [0]*len(words)
        for word in encoded.word_ids():
            if word is not None:
                counts[word] += 1
        gold = np.zeros((len(words), len(FIELDS)), dtype=bool)
        entities = []
        for column, field in enumerate(FIELDS):
            for span in record['fields'][field]['spans']:
                indices = [i for i, (_,a,b) in enumerate(words) if a < span['end'] and b > span['start']]
                if indices:
                    gold[indices, column] = True
                    entities.append((indices[0], indices[-1], LABELS[column]))
        windows = []
        start = 0
        while start < len(words):
            end = start; size = 0
            while end < len(words) and size + max(counts[end],1) <= budget:
                size += max(counts[end],1); end += 1
            end = max(end, start+1)
            ner = [(max(a,start)-start,min(b,end-1)-start,label)
                   for a,b,label in entities if a < end and b >= start]
            # Ignore artificial start/end targets of spans clipped by a window.
            clipped = [(max(a,start)-start,min(b,end-1)-start,LABELS.index(label),a<start,b>=end)
                       for a,b,label in entities if a < end and b >= start]
            windows.append({'tokenized_text':tokens[start:end], 'ner':ner,
                            'start':start, 'end':end, 'clipped':clipped})
            if end == len(words): break
            start = max(start+1,end-overlap)
        weights = np.array([sum(not c.isspace() for c in word) for word,_,_ in words])
        docs.append({'id':record['id'], 'text':text, 'words':words, 'windows':windows,
                     'gold':gold, 'weights':weights, 'record':record})
    return docs


def counts_for(scores, doc, column, threshold):
    pred=scores[:,column] >= threshold; gold=doc['gold'][:,column]; w=doc['weights']
    return np.array([w[pred & gold].sum(),w[pred & ~gold].sum(),w[~pred & gold].sum()],dtype=np.int64)


def metrics(counts):
    tp,fp,fn=map(int,counts)
    p=tp/(tp+fp) if tp+fp else 0.0
    r=tp/(tp+fn) if tp+fn else 0.0
    return {'precision':p,'recall':r,'f1':2*p*r/(p+r) if p+r else 0.0,
            'true_positive_chars':tp,'false_positive_chars':fp,'false_negative_chars':fn}


def calibrate(docs, scores):
    thresholds=[]
    for col in range(len(FIELDS)):
        if not any(doc['gold'][:,col].any() for doc in docs):
            thresholds.append(.5); continue
        choices=[]
        for threshold in np.arange(.1,.91,.05):
            counts=sum((counts_for(s,d,col,threshold) for d,s in zip(docs,scores)),start=np.zeros(3,dtype=np.int64))
            choices.append((metrics(counts)['f1'],float(threshold)))
        thresholds.append(max(choices)[1])
    return thresholds


def evaluate(docs, scores, thresholds):
    fields={}; total=np.zeros(3,dtype=np.int64)
    for col, field in enumerate(FIELDS):
        counts=sum((counts_for(s,d,col,thresholds[col]) for d,s in zip(docs,scores)),start=np.zeros(3,dtype=np.int64))
        support=sum(bool(d['gold'][:,col].any()) for d in docs)
        exact=sum(bool(d['gold'][:,col].any()) and np.array_equal(s[:,col]>=thresholds[col],d['gold'][:,col]) for d,s in zip(docs,scores))
        total+=counts
        fields[field]={**metrics(counts),'documents_with_gold':support,
                       'exact_word_mask_documents':int(exact),
                       'threshold':thresholds[col]}
    supported=[v['f1'] for v in fields.values() if v['documents_with_gold']]
    return {'micro':metrics(total),'macro_f1_supported_fields':sum(supported)/len(supported),
            'fields':fields,'documents':len(docs)}


def batch_input(collator, batch, device):
    raw=collator(batch,entity_types=[LABELS for _ in batch])
    if raw['input_ids'].shape[1]>512:
        raise ValueError('Window exceeds encoder position limit')
    return {k:v.to(device) if isinstance(v,torch.Tensor) else v for k,v in raw.items()}


def predict_token(model, docs, collator, batch_size=2):
    model.eval(); result=[]; started=time.perf_counter()
    with torch.inference_mode():
        for doc in docs:
            accum=np.zeros((len(doc['words']),len(FIELDS)),np.float32)
            denominator=np.zeros(len(doc['words']),np.float32)
            for pos in range(0,len(doc['windows']),batch_size):
                windows=doc['windows'][pos:pos+batch_size]
                inputs=batch_input(collator,windows,'cuda')
                inputs.pop('labels',None)
                with torch.autocast('cuda',dtype=torch.float16):
                    logits=model(**inputs).logits
                probabilities=logits[...,2].sigmoid().float().cpu().numpy()
                for row,window in enumerate(windows):
                    a,b=window['start'],window['end']; length=b-a
                    # Centre weighting downweights uncertain window edges; no label rules.
                    weight=np.minimum(np.arange(length)+1,np.arange(length,0,-1)).clip(1,24)
                    accum[a:b]+=probabilities[row,:length]*weight[:,None]
                    denominator[a:b]+=weight
            assert (denominator>0).all()
            result.append(accum/denominator[:,None])
    torch.cuda.synchronize()
    return result,time.perf_counter()-started


def predict_span(model, docs):
    """Original checkpoint's native span predictions projected to the same words."""
    model.eval(); result=[]; started=time.perf_counter()
    for doc in docs:
        scores=np.zeros((len(doc['words']),len(FIELDS)),np.float32)
        for window in doc['windows']:
            a,b=window['start'],window['end']
            start=doc['words'][a][1]; end=doc['words'][b-1][2]
            text=doc['text'][start:end]
            with torch.inference_mode(),torch.autocast('cuda',dtype=torch.float16):
                entities=model.predict_entities(text,LABELS,threshold=.05,flat_ner=False,multi_label=True)
            for entity in entities:
                col=LABELS.index(entity['label'])
                for i in range(a,b):
                    if doc['words'][i][1]<start+entity['end'] and doc['words'][i][2]>start+entity['start']:
                        scores[i,col]=max(scores[i,col],entity['score'])
        result.append(scores)
    torch.cuda.synchronize()
    return result,time.perf_counter()-started


def export_predictions(path, docs, scores, thresholds):
    rows=[]
    for doc, probabilities in zip(docs,scores):
        predicted={}
        for col,field in enumerate(FIELDS):
            selected=probabilities[:,col]>=thresholds[col]
            spans=[]; start=None
            for i, flag in enumerate(list(selected)+[False]):
                if flag and start is None: start=i
                if not flag and start is not None:
                    a=doc['words'][start][1];b=doc['words'][i-1][2]
                    spans.append({'start':a,'end':b,'text':doc['text'][a:b],
                                  'mean_score':float(probabilities[start:i,col].mean())})
                    start=None
            predicted[field]=spans
        rows.append({'id':doc['id'],'predicted':predicted,
                     'gold':{k:v['spans'] for k,v in doc['record']['fields'].items()}})
    write_json(path,rows)


def save_checkpoint(model, path, thresholds, metadata):
    model.save_pretrained(path,safe_serialization=True)
    write_json(path/'article_extraction.json',{'fields':FIELDS,'thresholds':thresholds,**metadata})


def validate_checkpoint(model, val, collator, batch_size, checkpoint):
    saved=json.loads((checkpoint/'article_extraction.json').read_text(encoding='utf-8'))
    scores,seconds=predict_token(model,val,collator,batch_size)
    thresholds=saved['thresholds']
    if not saved.get('thresholds_calibrated',True):
        thresholds=calibrate(val,scores)
        saved.update(thresholds=thresholds,thresholds_calibrated=True)
        write_json(checkpoint/'article_extraction.json',saved)
    result=evaluate(val,scores,thresholds)
    write_json(checkpoint.parent/'validation.json',{'metrics':result,'seconds':seconds,
               'after_epoch':saved.get('selected_epoch',saved.get('best_epoch'))})
    return result,seconds,thresholds


def final_evaluation(original, args, metadata, selected_epoch, epochs_completed, started):
    dataset_hash=hashlib.sha256((args.dataset/'annotations.jsonl').read_bytes()).hexdigest()
    if dataset_hash!=metadata['dataset_sha256']:
        raise ValueError('Dataset changed since training')
    checkpoint=args.output/metadata.get('checkpoint_subdir','best')
    selected=UniEncoderTokenGLiNER.from_pretrained(checkpoint,local_files_only=True,map_location='cuda')
    val=prepare(load_records(args.dataset/'splits/validation.jsonl'),selected)
    test=prepare(load_records(args.dataset/'splits/test.jsonl'),selected)
    collator=TokenDataCollator(selected.config,data_processor=selected.data_processor,prepare_labels=False)
    val_metrics,val_time,thresholds=validate_checkpoint(selected,val,collator,args.batch_size,checkpoint)
    test_scores,test_time=predict_token(selected,test,collator,args.batch_size)
    trained={'validation':val_metrics,'test':evaluate(test,test_scores,thresholds),
             'validation_seconds':val_time,'test_seconds':test_time}
    export_predictions(args.output/'test_predictions.json',test,test_scores,thresholds)
    del selected;torch.cuda.empty_cache();original.to('cuda')
    base_val,base_val_time=predict_span(original,val)
    base_thresholds=calibrate(val,base_val)
    base_test,base_test_time=predict_span(original,test)
    baseline={'validation':evaluate(val,base_val,base_thresholds),'test':evaluate(test,base_test,base_thresholds),
              'validation_seconds':base_val_time,'test_seconds':base_test_time}
    export_predictions(args.output/'baseline_test_predictions.json',test,base_test,base_thresholds)
    report={**metadata,'selected_epoch':selected_epoch,'baseline':baseline,'finetuned':trained,
            'elapsed_seconds':time.perf_counter()-started,'epochs_completed':epochs_completed}
    if metadata.get('selection_strategy')!='last_epoch_no_selection':
        report['best_epoch']=selected_epoch
    write_json(args.output/'report.json',report)
    print(json.dumps({'phase':'complete','selected_epoch':selected_epoch,'baseline_test_macro':baseline['test']['macro_f1_supported_fields'],
                      'finetuned_test_macro':trained['test']['macro_f1_supported_fields'],'report':str(args.output/'report.json')},ensure_ascii=False),flush=True)


def main():
    parser=argparse.ArgumentParser()
    parser.add_argument('--dataset',type=Path,default=Path('datasets/article_extraction_100'))
    parser.add_argument('--model',type=Path,default=DEFAULT_MODEL)
    parser.add_argument('--output',type=Path,default=BASE/'.venv/article-finetune-100epochs')
    parser.add_argument('--epochs',type=int,default=100)
    parser.add_argument('--lr',type=float,default=.001)
    parser.add_argument('--batch-size',type=int,default=16)
    parser.add_argument('--smoke',action='store_true')
    parser.add_argument('--evaluate-only',action='store_true')
    args=parser.parse_args()
    if args.epochs<1 or args.batch_size<1 or not np.isfinite(args.lr) or args.lr<=0:
        parser.error('epochs, batch size and learning rate must be positive')
    if not args.evaluate_only and (args.output/'run_config.json').exists():
        parser.error('Output already contains a run; choose a new --output directory')
    torch.set_num_threads(4);random.seed(20261112);np.random.seed(20261112);torch.manual_seed(20261112)
    if not torch.cuda.is_available(): raise RuntimeError('This experiment requires CUDA')
    args.output.mkdir(parents=True,exist_ok=True)
    start=time.perf_counter()
    original=GLiNER.from_pretrained(args.model,local_files_only=True,map_location='cpu')
    if args.evaluate_only:
        metadata=json.loads((args.output/'run_config.json').read_text(encoding='utf-8'))
        history=json.loads((args.output/'history.json').read_text(encoding='utf-8'))
        checkpoint=args.output/metadata.get('checkpoint_subdir','best')
        selected=json.loads((checkpoint/'article_extraction.json').read_text(encoding='utf-8'))
        final_evaluation(original,args,metadata,selected.get('selected_epoch',selected.get('best_epoch')),len(history),start)
        return
    config=UniEncoderTokenConfig(**original.config.to_dict())
    config.span_mode='token_level';config.dropout=.15;config.max_len=384
    config.shuffle_types=False;config.random_drop=False;config.max_types=len(LABELS)
    adapted=UniEncoderTokenGLiNER(config,tokenizer=original.data_processor.transformer_tokenizer,
                   backbone_from_pretrained=False,local_files_only=True)
    # Reuse every compatible checkpoint tensor; new token scorer is seeded above.
    source=original.model.state_dict(); destination=adapted.model.state_dict()
    shared={k:v for k,v in source.items() if k in destination and v.shape==destination[k].shape}
    loaded=adapted.model.load_state_dict(shared,strict=False)
    initialization={'source':str(args.model),'source_parameters':sum(p.numel() for p in original.parameters()),
                    'shared_tensors':len(shared),'shared_parameters':sum(v.numel() for v in shared.values()),
                    'new_tensor_names':loaded.missing_keys,
                    'discarded_span_tensor_names':[k for k in source if k not in shared]}
    del source,destination,shared
    train_records=load_records(args.dataset/'splits/train.jsonl')
    val_records=load_records(args.dataset/'splits/validation.jsonl')
    dataset_summary=json.loads((args.dataset/'summary.json').read_text(encoding='utf-8'))
    assert len(train_records)==dataset_summary['splits']['train']>0
    assert len(val_records)==dataset_summary['splits']['validation']>0
    assert not {r['id'] for r in train_records}&{r['id'] for r in val_records}
    assert not {r['fields']['journal']['value'].casefold() for r in train_records}&{r['fields']['journal']['value'].casefold() for r in val_records}
    train=prepare(train_records,adapted); val=prepare(val_records,adapted)
    if args.smoke: train=train[:2];val=val[:1]
    training=[]
    for doc in train:
        for index,w in enumerate(doc['windows']):
            # Retain all positive windows, deterministic 1/4 of negatives.
            digest=int(hashlib.sha256(f'{doc["id"]}:{index}'.encode()).hexdigest()[:8],16)
            if w['ner'] or digest%4==0:
                training.append(w)
    for name,parameter in adapted.named_parameters():
        if '.token_rep_layer.' in name:
            layer=re.search(r'\.encoder\.layer\.(\d+)\.',name)
            parameter.requires_grad=bool(layer and int(layer[1])>=8)
        else:
            parameter.requires_grad=True
    trainable=sum(p.numel() for p in adapted.parameters() if p.requires_grad)
    adapted.to('cuda')
    collator=TokenDataCollator(config, data_processor=adapted.data_processor,prepare_labels=True)
    positive=np.zeros((len(FIELDS),3),np.float64);total=0
    for w in training:
        labels=collator([w],entity_types=[LABELS])['labels'].numpy()[0]
        positive+=labels.sum(axis=0);total+=len(labels)
    pos_weight=np.clip((total-positive)/np.maximum(positive,1),1,30)
    pos_weight=torch.tensor(pos_weight,dtype=torch.float32,device='cuda')
    optimizer=torch.optim.AdamW([p for p in adapted.parameters() if p.requires_grad],lr=args.lr,weight_decay=.01)
    scaler=torch.amp.GradScaler('cuda')
    steps_per_epoch=(len(training)+args.batch_size-1)//args.batch_size
    epochs=min(args.epochs,2) if args.smoke else args.epochs
    metadata={'seed':20261112,'architecture':'GLiNER token_level adapted from span markerV0',
              'initialization':initialization,'parameters':sum(p.numel() for p in adapted.parameters()),
              'trainable_parameters':trainable,'training_articles':len(train),'validation_articles':len(val),
              'epochs_requested':args.epochs,'epochs_to_run':epochs,'learning_rate':args.lr,
              'scheduler':'constant','warmup_steps':0,'early_stopping':False,
              'validation_schedule':'after_training_only','selection_strategy':'last_epoch_no_selection',
              'checkpoint_subdir':'final','batch_size':args.batch_size,
              'training_windows':len(training),'validation_windows':sum(len(d['windows']) for d in val),
              'context_characters':16000,'window_subword_budget':256,'overlap_words':48,
              'negative_window_retention':'deterministic 1/4; all positive windows kept',
              'metric':'non-whitespace character-weighted word membership; not exact span F1',
              'decoder':'inside-score threshold by field, centre-weighted window averaging; adjacent words merged',
              'training_data_gold':False,'hardware':torch.cuda.get_device_name(),
              'packages':{n:importlib.metadata.version(n) for n in ['gliner','torch','transformers']},
              'dataset_sha256':hashlib.sha256((args.dataset/'annotations.jsonl').read_bytes()).hexdigest()}
    write_json(args.output/'run_config.json',metadata)
    print(json.dumps({'phase':'prepared','training_windows':len(training),'steps_per_epoch':steps_per_epoch,
                      'parameters':metadata['parameters'],'trainable':trainable,'new_tensors':len(loaded.missing_keys)},ensure_ascii=False),flush=True)
    # Span checkpoint stays on CPU during training; test files are not loaded yet.
    history=[]
    for epoch in range(1,epochs+1):
        adapted.train();order=list(range(len(training)));random.shuffle(order)
        running=0;epoch_start=time.perf_counter();torch.cuda.reset_peak_memory_stats()
        for step in range(steps_per_epoch):
            batch=[training[i] for i in order[step*args.batch_size:(step+1)*args.batch_size]]
            inputs=batch_input(collator,batch,'cuda'); labels=inputs.pop('labels')
            optimizer.zero_grad(set_to_none=True)
            with torch.autocast('cuda',dtype=torch.float16):
                logits=adapted(**inputs).logits
                loss_parts=F.binary_cross_entropy_with_logits(logits.float(),labels,pos_weight=pos_weight,reduction='none')
                mask=torch.arange(labels.shape[1],device='cuda')[None,:] < inputs['text_lengths'].view(-1,1)
                mask=mask[:,:,None,None].expand_as(labels).clone()
                for row,w in enumerate(batch):
                    for a,b,col,left,right in w['clipped']:
                        if left:mask[row,a,col,0]=False
                        if right:mask[row,b,col,1]=False
                loss=(loss_parts*mask).sum()/mask.sum()
            if not torch.isfinite(loss):raise RuntimeError('Nonfinite loss')
            scaler.scale(loss).backward();scaler.unscale_(optimizer)
            torch.nn.utils.clip_grad_norm_([p for p in adapted.parameters() if p.requires_grad],1.0)
            scaler.step(optimizer);scaler.update()
            running+=loss.item()
            if step%40==0:print(json.dumps({'epoch':epoch,'step':step+1,'of':steps_per_epoch,'loss':running/(step+1),'elapsed':time.perf_counter()-epoch_start}),flush=True)
            if args.smoke and step>=1:break
        item={'epoch':epoch,'training_loss':running/(step+1),'learning_rate':optimizer.param_groups[0]['lr'],
              'steps':step+1,'epoch_seconds':time.perf_counter()-epoch_start,
              'cuda_peak_allocated_bytes':torch.cuda.max_memory_allocated()}
        history.append(item);write_json(args.output/'history.json',history)
        print(json.dumps({'phase':'epoch_complete',**item}),flush=True)
    checkpoint=args.output/'final'
    save_checkpoint(adapted,checkpoint,[.5]*len(FIELDS),{**metadata,'selected_epoch':epochs,'thresholds_calibrated':False})
    if args.smoke:
        score,seconds,_=validate_checkpoint(adapted,val,collator,args.batch_size,checkpoint)
        print(json.dumps({'phase':'validation','after_epoch':epochs,'macro_f1':score['macro_f1_supported_fields'],'seconds':seconds}),flush=True)
        print('SMOKE_OK',flush=True);return
    del optimizer,scaler,adapted,inputs,logits,loss_parts,loss
    torch.cuda.empty_cache()
    final_evaluation(original,args,metadata,epochs,len(history),start)


if __name__=='__main__':main()
