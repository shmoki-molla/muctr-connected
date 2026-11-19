"""CUDA INT8 weight-only export/load for the fine-tuned token GLiNER.

Linear weights use TorchAO INT8; embeddings, LSTM, norms and biases use FP16.
Original checkpoints are read-only. No training or threshold fitting.
"""
import argparse
import gc
import hashlib
import importlib.metadata
import json
from pathlib import Path
from types import MethodType

from finetune_articles import (BASE,FIELDS,TokenDataCollator,UniEncoderTokenGLiNER,
                              evaluate,export_predictions,load_records,predict_token,prepare,torch,write_json)
from gliner.config import UniEncoderTokenConfig
from transformers import AutoTokenizer

DEFAULT_SOURCE=BASE/'.venv/article-finetune-10epochs-10-5-16batches/final'
DEFAULT_OUTPUT=BASE/'.venv/article-int8-v2'
DEVICE='cuda:0'  # Explicit device index is important for tensor-subclass reload.


def digest(path):
    with path.open('rb') as stream:return hashlib.file_digest(stream,'sha256').hexdigest()


def dequantized_fp16_linear(module,activation):
    # Reference weight-only inference: dequantize the current layer BEFORE
    # matmul. TorchAO's direct int8 path can overflow its FP16 intermediate
    # (unscaled integer-weight matmul) in this fine-tuned DeBERTa's layer 9.
    # The packed weights remain INT8; compute is FP16, not an INT8 GEMM.
    weight=module.weight.dequantize().to(torch.float16)
    bias=module.bias.to(torch.float16) if module.bias is not None else None
    return torch.nn.functional.linear(activation.to(torch.float16),weight,bias)


def apply_int8(model,scope):
    try:
        from torchao.quantization import quantize_,Int8WeightOnlyConfig
    except ImportError as exc:
        raise RuntimeError('Install torchao==0.17.0 from the official PyTorch CPU wheel index in this experiment venv.') from exc
    target=model.model if scope=='all' else model.model.token_rep_layer
    count=sum(isinstance(m,torch.nn.Linear) for m in target.modules())
    parameters=sum(m.weight.numel() for m in target.modules() if isinstance(m,torch.nn.Linear))
    quantize_(target,Int8WeightOnlyConfig(version=2))
    for module in target.modules():
        if isinstance(module,torch.nn.Linear):module.forward=MethodType(dequantized_fp16_linear,module)
    return {'linear_modules':count,'linear_weight_parameters':parameters}


def load_int8_checkpoint(path,allow_unverified=False):
    path=Path(path)
    manifest=json.loads((path/'quantization.json').read_text(encoding='utf-8'))
    if manifest['format']!='gliner-torchao-int8-v2':raise ValueError('Unknown/unusable INT8 artifact format')
    if not allow_unverified and not (manifest['verification'].get('reload_verified') and manifest['verification'].get('numerically_valid')):
        raise ValueError('INT8 artifact has not passed reload verification')
    cfg=UniEncoderTokenConfig(**json.loads((path/'gliner_config.json').read_text(encoding='utf-8')))
    cfg.model_name=str(path.resolve())
    tokenizer=AutoTokenizer.from_pretrained(path,local_files_only=True,use_fast=True)
    model=UniEncoderTokenGLiNER(cfg,tokenizer=tokenizer,backbone_from_pretrained=False,local_files_only=True)
    model.requires_grad_(False);model.half().to(DEVICE).eval()
    apply_int8(model,manifest['scope'])
    # This is our locally produced tensor-only state; no unsafe pickle fallback.
    state=torch.load(path/'model_int8.pt',map_location=DEVICE,weights_only=True)
    model.model.load_state_dict(state,strict=True,assign=True)
    del state
    model.eval()
    return model


def docs_for_text(path,model):
    record={'id':Path(path).stem,'text':Path(path).read_bytes().decode('utf-8-sig'),
            'fields':{key:{'spans':[]} for key in FIELDS}}
    return prepare([record],model)


def infer(model,docs,batch_size=16):
    collator=TokenDataCollator(model.config,data_processor=model.data_processor,prepare_labels=False)
    scores,seconds=predict_token(model,docs,collator,batch_size)
    import numpy as np
    if any(not np.isfinite(s).all() for s in scores):raise ValueError('Nonfinite predictions: artifact is not valid')
    return scores,seconds


def convert(args):
    source=args.source.resolve();output=args.output.resolve()
    if output==source or output.is_relative_to(source) or source.is_relative_to(output):
        raise ValueError('Choose a separate output outside the original checkpoint')
    if output.exists():raise ValueError('Output exists; choose a new directory')
    weights=source/'model.safetensors';before=digest(weights);original_stat=weights.stat()
    settings=json.loads((source/'article_extraction.json').read_text(encoding='utf-8'))
    print('Loading the trained FP32 model; original files remain read-only.',flush=True)
    model=UniEncoderTokenGLiNER.from_pretrained(source,local_files_only=True,map_location=DEVICE)
    model.eval();model.requires_grad_(False)
    docs=None;fp32_scores=None
    if args.verify_text:
        docs=docs_for_text(args.verify_text,model)
        fp32_scores,fp32_time=infer(model,docs)
    model.half()
    print('Quantizing linear weights to INT8; other modules remain FP16.',flush=True)
    stats=apply_int8(model,args.scope)
    expected=None
    if docs:expected,quantized_time=infer(model,docs)
    output.mkdir(parents=True)
    model.config.to_json_file(output/'gliner_config.json')
    model.data_processor.transformer_tokenizer.save_pretrained(output)
    write_json(output/'article_extraction.json',settings)
    torch.save(model.model.state_dict(),output/'model_int8.pt')
    manifest={'format':'gliner-torchao-int8-v2','scope':args.scope,'quantizer':'Int8WeightOnlyConfig(version=2)',
              'linear_weights':'int8 symmetric per-row','other_parameters':'float16',
              'runtime':'CUDA; per-layer dequantization to FP16 before GEMM; not INT8 GEMM',
              'source_checkpoint':str(source),'source_sha256':before,'source_weight_bytes':weights.stat().st_size,
              'quantized_weight_bytes':(output/'model_int8.pt').stat().st_size,
              'quantized_sha256':digest(output/'model_int8.pt'),**stats,
              'packages':{name:importlib.metadata.version(name) for name in ('torch','torchao','gliner','transformers')},
              'verification':{'reload_verified':False,'numerically_valid':False}}
    write_json(output/'quantization.json',manifest)
    if docs:
        export_predictions(output/'fp32_text_predictions.json',docs,fp32_scores,settings['thresholds'])
    del model;gc.collect();torch.cuda.empty_cache()
    print('Reloading the exported INT8 artifact without reading the source weights.',flush=True)
    reloaded=load_int8_checkpoint(output,allow_unverified=True)
    if docs:
        actual,reloaded_time=infer(reloaded,docs)
        import numpy as np
        largest=max(float(np.max(np.abs(a-b))) for a,b in zip(expected,actual))
        if not np.isfinite(largest) or largest>1e-4:raise ValueError(f'Reloaded predictions changed: max difference {largest}')
        export_predictions(output/'int8_text_predictions.json',docs,actual,settings['thresholds'])
        manifest['verification'].update(text=str(args.verify_text),max_reload_score_difference=largest,
                fp32_inference_seconds=fp32_time,int8_inference_seconds=quantized_time,reloaded_inference_seconds=reloaded_time)
    assert digest(weights)==before and weights.stat().st_mtime_ns==original_stat.st_mtime_ns
    manifest['verification'].update(reload_verified=True,numerically_valid=True,source_weights_unchanged=True)
    write_json(output/'quantization.json',manifest)
    print(json.dumps(manifest,ensure_ascii=False,indent=2),flush=True)


def assess(args):
    folder=args.checkpoint
    manifest=json.loads((folder/'quantization.json').read_text(encoding='utf-8'))
    settings=json.loads((folder/'article_extraction.json').read_text(encoding='utf-8'))
    dataset_hash=digest(args.dataset/'annotations.jsonl')
    if dataset_hash!=settings['dataset_sha256']:raise ValueError('Use the same dataset for the fixed-threshold comparison')
    output=args.output
    if output.exists():raise ValueError('Use a fresh report path')
    records=load_records(args.dataset/'splits'/f'{args.split}.jsonl')
    # Fresh forward for both versions; no recalibration on validation or test.
    source=Path(manifest['source_checkpoint'])
    if digest(source/'model.safetensors')!=manifest['source_sha256']:raise ValueError('Source weights changed')
    report={'dataset_sha256':dataset_hash,'split':args.split,'documents':len(records),'thresholds_fixed':True,'models':{}}
    for name in ('fp32','int8'):
        model=UniEncoderTokenGLiNER.from_pretrained(source,local_files_only=True,map_location=DEVICE) if name=='fp32' else load_int8_checkpoint(folder)
        model.eval();model.requires_grad_(False)
        docs=prepare(records,model)
        torch.cuda.reset_peak_memory_stats()
        scores,seconds=infer(model,docs,args.batch_size)
        metrics=evaluate(docs,scores,settings['thresholds'])
        report['models'][name]={'metrics':metrics,'inference_seconds':seconds,
                              'cuda_peak_allocated_bytes':torch.cuda.max_memory_allocated()}
        export_predictions(output.with_name(output.stem+f'-{name}-predictions.json'),docs,scores,settings['thresholds'])
        print(name,metrics['macro_f1_supported_fields'],seconds,flush=True)
        del model;gc.collect();torch.cuda.empty_cache()
    report['macro_f1_change']=report['models']['int8']['metrics']['macro_f1_supported_fields']-report['models']['fp32']['metrics']['macro_f1_supported_fields']
    report['source_weights_unchanged']=digest(source/'model.safetensors')==manifest['source_sha256']
    write_json(output,report)
    print('Report:',output,flush=True)


def main():
    parser=argparse.ArgumentParser();commands=parser.add_subparsers(dest='command',required=True)
    c=commands.add_parser('convert');c.add_argument('--source',type=Path,default=DEFAULT_SOURCE)
    c.add_argument('--output',type=Path,default=DEFAULT_OUTPUT);c.add_argument('--scope',choices=['all','encoder'],default='all')
    c.add_argument('--verify-text',type=Path,required=True)
    e=commands.add_parser('evaluate');e.add_argument('--checkpoint',type=Path,default=DEFAULT_OUTPUT)
    e.add_argument('--dataset',type=Path,default=Path('datasets/article_extraction_500'))
    e.add_argument('--split',choices=['validation','test'],default='test');e.add_argument('--batch-size',type=int,default=16)
    e.add_argument('--output',type=Path,required=True)
    args=parser.parse_args()
    if not torch.cuda.is_available():raise RuntimeError('This INT8 runner requires CUDA')
    torch.set_num_threads(4)
    if args.command=='convert':convert(args)
    else:assess(args)


if __name__=='__main__':main()
