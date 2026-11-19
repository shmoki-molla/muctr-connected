"""Regression tests for safe export and finite/reloadable INT8 weight-only math."""
import io
from pathlib import Path
from types import SimpleNamespace
import unittest
from unittest.mock import patch
import numpy as np

from gliner_int8 import apply_int8,convert,infer,torch


class ExportProtection(unittest.TestCase):
    def test_nan_predictions_are_rejected(self):
        model=SimpleNamespace(config=None,data_processor=None)
        with patch('gliner_int8.TokenDataCollator'),patch('gliner_int8.predict_token',return_value=([np.array([[np.nan]])],.1)):
            with self.assertRaisesRegex(ValueError,'Nonfinite'):
                infer(model,[])

    def test_original_directory_cannot_be_output(self):
        source=Path(__file__).resolve().parent/'never-created-checkpoint'
        for output in (source,source/'nested'):
            with self.assertRaisesRegex(ValueError,'separate output'):
                convert(SimpleNamespace(source=source,output=output))


@unittest.skipUnless(torch.cuda.is_available(),'CUDA required')
class Int8Math(unittest.TestCase):
    def model(self):
        import torchao  # noqa: F401 - optional experiment dependency
        dense=torch.nn.Linear(3072,16,bias=False,device='cuda:0',dtype=torch.float16)
        dense.requires_grad_(False)
        with torch.no_grad():dense.weight.fill_(.01)
        wrapper=SimpleNamespace(model=torch.nn.Sequential(dense).eval())
        apply_int8(wrapper,'all')
        return wrapper

    def test_rescaling_before_matmul_prevents_half_overflow(self):
        wrapper=self.model()
        self.assertEqual(wrapper.model[0].weight.qdata.dtype,torch.int8)
        inputs=torch.full((2,3072),2.,device='cuda:0',dtype=torch.float16)
        with torch.inference_mode(),torch.autocast('cuda',dtype=torch.float16):result=wrapper.model(inputs)
        self.assertTrue(torch.isfinite(result).all())
        # Per-row signed INT8 has about 1/127 resolution; a constant row at
        # the saturation boundary incurs roughly 0.4% rounding error.
        torch.testing.assert_close(result,torch.full_like(result,61.44),rtol=.006,atol=.05)

    def test_tensor_only_save_reload_preserves_output(self):
        wrapper=self.model();inputs=torch.randn(2,3072,device='cuda:0',dtype=torch.float16)
        buffer=io.BytesIO();torch.save(wrapper.model.state_dict(),buffer);buffer.seek(0)
        state=torch.load(buffer,map_location='cuda:0',weights_only=True)
        reloaded=self.model();reloaded.model.load_state_dict(state,strict=True,assign=True)
        with torch.inference_mode():torch.testing.assert_close(wrapper.model(inputs),reloaded.model(inputs),rtol=0,atol=0)


if __name__=='__main__':unittest.main()
