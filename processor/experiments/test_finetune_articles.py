"""Offset/window and metric checks without loading model weights or using CUDA."""
import json
from pathlib import Path
import re
from tempfile import TemporaryDirectory
from types import SimpleNamespace
import unittest
from unittest.mock import patch

import numpy as np

from finetune_articles import FIELDS, calibrate, evaluate, export_predictions, prepare, validate_checkpoint


class FakeEncoding:
    def __init__(self, n): self.n=n
    def word_ids(self): return list(range(self.n))


class FakeTokenizer:
    def __call__(self, words, **kwargs): return FakeEncoding(len(words))


def document():
    text='aaa bbb ccc ddd eee fff ggg hhh'
    fields={key:{'spans':[]} for key in FIELDS}
    fields['abstract']['spans']=[{'start':4,'end':23,'text':text[4:23]}]
    return {'id':'example','text':text,'fields':fields}


class DatasetTrainingChecks(unittest.TestCase):
    def setUp(self):
        self.model=SimpleNamespace(data_processor=SimpleNamespace(
            words_splitter=lambda text:[(m[0],m.start(),m.end()) for m in re.finditer(r'\S+',text)],
            transformer_tokenizer=FakeTokenizer()))

    def test_gold_does_not_change_window_boundaries(self):
        record=document()
        doc=prepare([record],self.model,budget=4,overlap=1)[0]
        record['fields']['abstract']['spans']=[]
        blank=prepare([record],self.model,budget=4,overlap=1)[0]
        self.assertEqual([(w['start'],w['end']) for w in doc['windows']],[(w['start'],w['end']) for w in blank['windows']])
        covered={i for w in doc['windows'] for i in range(w['start'],w['end'])}
        self.assertEqual(covered,set(range(8)))
        self.assertTrue(any(left or right for w in doc['windows'] for a,b,c,left,right in w['clipped']))

    def test_perfect_and_false_positive_scores(self):
        doc=prepare([document()],self.model,budget=4,overlap=1)[0]
        probabilities=doc['gold'].astype(float)
        score=evaluate([doc],[probabilities],[.5]*len(FIELDS))
        self.assertEqual(score['micro']['f1'],1.0)
        self.assertEqual(score['fields']['abstract']['exact_word_mask_documents'],1)
        probabilities[0,0]=1
        score=evaluate([doc],[probabilities],[.5]*len(FIELDS))
        self.assertGreater(score['micro']['false_positive_chars'],0)
        self.assertLess(score['micro']['precision'],1)

    def test_empty_label_calibration_and_exact_export(self):
        doc=prepare([document()],self.model,budget=4,overlap=1)[0]
        probabilities=doc['gold'].astype(float)*.8
        thresholds=calibrate([doc],[probabilities])
        self.assertEqual(thresholds[0],.5)
        workspace=Path(__file__).resolve().parent
        with TemporaryDirectory(dir=workspace/'.venv') as directory:
            self.assertTrue(Path(directory).resolve().is_relative_to(workspace))
            path=Path(directory)/'predictions.json'
            export_predictions(path,[doc],[probabilities],thresholds)
            prediction=json.loads(path.read_text(encoding='utf-8'))[0]['predicted']['abstract'][0]
            self.assertEqual(prediction['text'],doc['text'][prediction['start']:prediction['end']])
            self.assertEqual(prediction['text'],'bbb ccc ddd eee fff')

    def test_final_validation_persists_thresholds_and_reuses_them(self):
        doc=prepare([document()],self.model,budget=4,overlap=1)[0]
        probabilities=doc['gold'].astype(float)*.8
        workspace=Path(__file__).resolve().parent
        with TemporaryDirectory(dir=workspace/'.venv') as directory:
            self.assertTrue(Path(directory).resolve().is_relative_to(workspace))
            checkpoint=Path(directory)/'final';checkpoint.mkdir()
            config=checkpoint/'article_extraction.json'
            config.write_text(json.dumps({'thresholds':[.5]*len(FIELDS),'thresholds_calibrated':False,'selected_epoch':100}),encoding='utf-8')
            with patch('finetune_articles.predict_token',return_value=([probabilities],.25)):
                score,_,thresholds=validate_checkpoint(None,[doc],None,2,checkpoint)
                self.assertEqual(score['micro']['f1'],1)
                saved=json.loads(config.read_text(encoding='utf-8'))
                self.assertTrue(saved['thresholds_calibrated'])
                self.assertEqual(saved['thresholds'],thresholds)
                self.assertEqual(json.loads((Path(directory)/'validation.json').read_text())['after_epoch'],100)
                with patch('finetune_articles.calibrate',side_effect=AssertionError('Repeated calibration')):
                    validate_checkpoint(None,[doc],None,2,checkpoint)


if __name__=='__main__':unittest.main()
