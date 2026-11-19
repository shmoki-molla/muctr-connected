"""Short in-memory training timing probe. Never saves/deletes checkpoint files."""
import argparse
import gc
import hashlib
import json
from pathlib import Path
import random
import re
import statistics
import time

from finetune_articles import (FIELDS,LABELS,TokenDataCollator,UniEncoderTokenGLiNER,
                              load_records,prepare,torch,F,write_json)


def digest(path):
    with path.open('rb') as stream:return hashlib.file_digest(stream,'sha256').hexdigest()


class SlowBatch(RuntimeError):pass


def benchmark(model,collator,windows,batch_size,lr,warmup,steps,phased=False,max_step_seconds=0):
    parameters=[p for p in model.parameters() if p.requires_grad]
    optimizer=torch.optim.AdamW(parameters,lr=lr,weight_decay=.01)
    scaler=torch.amp.GradScaler('cuda')
    phases={key:[] for key in ('collate_cpu','to_gpu','forward_loss','backward','clip_and_optimizer')}
    lengths=[];step_times=[]

    def step(index,record):
        step_started=time.perf_counter()
        batch=[windows[(index*batch_size+i)%len(windows)] for i in range(batch_size)]
        if phased:torch.cuda.synchronize()
        t=time.perf_counter()
        raw=collator(batch,entity_types=[LABELS for _ in batch])
        if record and phased:phases['collate_cpu'].append(time.perf_counter()-t)
        t=time.perf_counter()
        inputs={k:v.to('cuda') if isinstance(v,torch.Tensor) else v for k,v in raw.items()}
        labels=inputs.pop('labels')
        if phased:torch.cuda.synchronize()
        if record and phased:phases['to_gpu'].append(time.perf_counter()-t)
        optimizer.zero_grad(set_to_none=True)
        t=time.perf_counter()
        with torch.autocast('cuda',dtype=torch.float16):
            logits=model(**inputs).logits
            parts=F.binary_cross_entropy_with_logits(logits.float(),labels,reduction='none')
            mask=torch.arange(labels.shape[1],device='cuda')[None,:]<inputs['text_lengths'].view(-1,1)
            mask=mask[:,:,None,None].expand_as(labels).clone()
            for row,w in enumerate(batch):
                for a,b,col,left,right in w['clipped']:
                    if left:mask[row,a,col,0]=False
                    if right:mask[row,b,col,1]=False
            loss=(parts*mask).sum()/mask.sum()
        if not torch.isfinite(loss):raise RuntimeError('Nonfinite diagnostic loss')
        if phased:torch.cuda.synchronize()
        if record and phased:phases['forward_loss'].append(time.perf_counter()-t)
        t=time.perf_counter();scaler.scale(loss).backward()
        if phased:torch.cuda.synchronize()
        if record and phased:phases['backward'].append(time.perf_counter()-t)
        t=time.perf_counter()
        scaler.unscale_(optimizer);torch.nn.utils.clip_grad_norm_(parameters,1.)
        scaler.step(optimizer);scaler.update();loss.item()
        if phased:torch.cuda.synchronize()
        if record and phased:phases['clip_and_optimizer'].append(time.perf_counter()-t)
        if record:
            lengths.append(raw['input_ids'].shape[1]);step_times.append(time.perf_counter()-step_started)
        if record and max_step_seconds and time.perf_counter()-step_started>max_step_seconds:
            raise SlowBatch(f'Step exceeded {max_step_seconds}s: {time.perf_counter()-step_started:.3f}s')

    model.train()
    for i in range(warmup):step(i,False)
    torch.cuda.synchronize();torch.cuda.reset_peak_memory_stats();started=time.perf_counter()
    for i in range(steps):step(i+warmup,True)
    torch.cuda.synchronize();seconds=time.perf_counter()-started
    return {'batch_size':batch_size,'steps':steps,'seconds':seconds,'seconds_per_step':seconds/steps,
            'windows_per_second':steps*batch_size/seconds,'mean_padded_subwords':statistics.mean(lengths),
            'median_step_seconds':statistics.median(step_times),'max_step_seconds':max(step_times),
            'peak_allocated_bytes':torch.cuda.max_memory_allocated(),
            'peak_reserved_bytes':torch.cuda.max_memory_reserved(),
            'synchronized_phases':phased,
            'phase_mean_seconds':{key:statistics.mean(values) for key,values in phases.items() if values}}


def main():
    p=argparse.ArgumentParser();p.add_argument('--run',type=Path,required=True);p.add_argument('--dataset',type=Path,required=True)
    p.add_argument('--output',type=Path,required=True);p.add_argument('--steps',type=int,default=12)
    p.add_argument('--batch-sizes',type=int,nargs='+',default=[2,4,8,16])
    p.add_argument('--sample-articles',type=int,default=24)
    p.add_argument('--warmup',type=int,default=3);p.add_argument('--repeats',type=int,default=1)
    p.add_argument('--stop-on-limit',action='store_true');p.add_argument('--no-phases',action='store_true')
    p.add_argument('--max-step-seconds',type=float,default=0)
    p.add_argument('--worst-case',action='store_true',help='Repeat the widest real training window for memory stress')
    args=p.parse_args()
    if min(args.steps,args.warmup,args.repeats,args.sample_articles,*args.batch_sizes)<1:
        p.error('Counts and batch sizes must be positive')
    if args.output.exists():raise ValueError('Choose a fresh diagnostic output file')
    torch.set_num_threads(4);torch.manual_seed(20261113)
    metadata=json.loads((args.run/'run_config.json').read_text(encoding='utf-8'))
    checkpoint=args.run/metadata.get('checkpoint_subdir','best')
    weights=checkpoint/'model.safetensors';before=digest(weights);stat_before=weights.stat()
    model=UniEncoderTokenGLiNER.from_pretrained(checkpoint,local_files_only=True,map_location='cuda')
    for name,parameter in model.named_parameters():
        layer=re.search(r'\.encoder\.layer\.(\d+)\.',name)
        parameter.requires_grad=(bool(layer and int(layer[1])>=8) if '.token_rep_layer.' in name else True)
    assert sum(p.numel() for p in model.parameters() if p.requires_grad)==metadata['trainable_parameters']
    records=load_records(args.dataset/'splits/train.jsonl')
    records=random.Random(20261113).sample(records,min(args.sample_articles,len(records)))
    docs=prepare(records,model)
    windows=[]
    for doc in docs:
        for i,w in enumerate(doc['windows']):
            key=int(hashlib.sha256(f'{doc["id"]}:{i}'.encode()).hexdigest()[:8],16)
            if w['ner'] or key%4==0:windows.append(w)
    random.Random(20261113).shuffle(windows)
    widest=max(windows,key=lambda w:len(w['tokenized_text']))
    if args.worst_case:windows=[widest]
    collator=TokenDataCollator(model.config,data_processor=model.data_processor,prepare_labels=True)
    result={'checkpoint':str(checkpoint.resolve()),'sha256_before':before,'hardware':torch.cuda.get_device_name(),
            'free_total_gpu_bytes_before':torch.cuda.mem_get_info(),
            'sample_articles':len(records),'sample_windows':len(windows),
            'max_word_count':len(widest['tokenized_text']),'worst_case':args.worst_case,
            'warmup_steps':args.warmup,'measurement_steps':args.steps,'repeats':args.repeats,
            'note':'Updates only an in-memory copy; no save_pretrained/deletion. Unit positive BCE weights in probe; compare timing, not loss/quality. Same masking, FP16, optimizer and frozen layers.',
            'throughput':[]}
    passed=[]
    for repeat in range(args.repeats):
        sizes=args.batch_sizes if repeat==0 else list(reversed(passed))
        for size in sizes:
            try:item=benchmark(model,collator,windows,size,metadata['learning_rate'],args.warmup,args.steps,
                               max_step_seconds=args.max_step_seconds)
            except torch.cuda.OutOfMemoryError:item={'batch_size':size,'error':'CUDA OOM','peak_allocated_bytes':torch.cuda.max_memory_allocated(),'peak_reserved_bytes':torch.cuda.max_memory_reserved()}
            except SlowBatch as exc:item={'batch_size':size,'error':'too_slow','detail':str(exc),'peak_allocated_bytes':torch.cuda.max_memory_allocated(),'peak_reserved_bytes':torch.cuda.max_memory_reserved()}
            item['repeat']=repeat+1
            if repeat==0 and 'error' not in item:passed.append(size)
            result['throughput'].append(item);print(json.dumps(item),flush=True)
            write_json(args.output,result)
            for parameter in model.parameters():parameter.grad=None
            gc.collect();torch.cuda.empty_cache()
            if 'error' in item and args.stop_on_limit:break
    if not args.no_phases:
        result['phased_batch2']=benchmark(model,collator,windows,2,metadata['learning_rate'],3,8,phased=True)
        print(json.dumps(result['phased_batch2']),flush=True)
    after=digest(weights);stat_after=weights.stat()
    assert before==after and stat_before.st_size==stat_after.st_size and stat_before.st_mtime_ns==stat_after.st_mtime_ns
    result.update(sha256_after=after,checkpoint_file_unchanged=True)
    write_json(args.output,result)
    print('CHECKPOINT_UNCHANGED',flush=True)


if __name__=='__main__':main()
