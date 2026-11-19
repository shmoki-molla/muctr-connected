"""Extract raw metadata regions from a TXT with the saved token-level experiment."""
import argparse
import json
from pathlib import Path

from finetune_articles import (BASE, FIELDS, TokenDataCollator, UniEncoderTokenGLiNER,
                               export_predictions, predict_token, prepare, torch)


def main():
    parser=argparse.ArgumentParser()
    parser.add_argument('text',type=Path)
    parser.add_argument('--checkpoint',type=Path,default=BASE/'.venv/article-finetune-v1/best')
    parser.add_argument('--output',type=Path,required=True)
    args=parser.parse_args()
    if not torch.cuda.is_available():raise RuntimeError('CUDA required for this experimental runner')
    torch.set_num_threads(4)
    config=json.loads((args.checkpoint/'article_extraction.json').read_text(encoding='utf-8'))
    if (args.checkpoint/'quantization.json').exists():
        from gliner_int8 import load_int8_checkpoint
        model=load_int8_checkpoint(args.checkpoint)
    else:
        model=UniEncoderTokenGLiNER.from_pretrained(args.checkpoint,local_files_only=True,map_location='cuda')
    record={'id':args.text.stem,'text':args.text.read_bytes().decode('utf-8-sig'),
            'fields':{field:{'spans':[]} for field in FIELDS}}
    docs=prepare([record],model)
    collator=TokenDataCollator(model.config,data_processor=model.data_processor,prepare_labels=False)
    predictions,seconds=predict_token(model,docs,collator)
    import numpy as np
    if any(not np.isfinite(scores).all() for scores in predictions):
        raise ValueError('Model returned nonfinite scores; predictions were not exported')
    export_predictions(args.output,docs,predictions,config['thresholds'])
    print(json.dumps({'output':str(args.output),'seconds':seconds,'context_characters':len(docs[0]['text'])}))


if __name__=='__main__':main()
