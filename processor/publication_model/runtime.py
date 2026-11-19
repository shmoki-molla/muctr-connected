"""The verified INT8 token decoder used by the application (no training)."""
import hashlib
import json
import os
from pathlib import Path
from types import MethodType

os.environ.setdefault("HF_HUB_OFFLINE", "1")
os.environ.setdefault("HF_HUB_DISABLE_TELEMETRY", "1")
os.environ.setdefault("TOKENIZERS_PARALLELISM", "false")

FIELDS = {"title": "article title", "authors": "article author", "abstract": "abstract",
          "keywords": "keywords", "journal": "journal name", "publication_year": "publication year",
          "doi": "DOI", "udc": "UDC code", "publication_date": "publication date",
          "received_date": "received date", "accepted_date": "accepted date"}
CONTEXT = 16000


def _linear(module, activation):
    import torch
    # Dequantize BEFORE multiplication: native weight-only FP16 intermediates
    # overflow on this checkpoint. Keep the verified reference arithmetic.
    weight = module.weight.dequantize().to(torch.float16)
    bias = module.bias.to(torch.float16) if module.bias is not None else None
    return torch.nn.functional.linear(activation.to(torch.float16), weight, bias)


class PublicationModel:
    def __init__(self, folder, batch_size=16):
        import torch
        from gliner.config import UniEncoderTokenConfig
        from gliner.model import UniEncoderTokenGLiNER
        from gliner.data_processing.collator import TokenDataCollator
        from transformers import AutoTokenizer
        from torchao.quantization import quantize_, Int8WeightOnlyConfig

        if not torch.cuda.is_available():
            raise RuntimeError("Publication INT8 inference requires an NVIDIA CUDA GPU")
        torch.set_num_threads(4)
        self.batch_size = batch_size
        folder = Path(folder).resolve()
        manifest = json.loads((folder / "quantization.json").read_text(encoding="utf-8"))
        verification = manifest.get("verification", {})
        if (manifest.get("format") != "gliner-torchao-int8-v2" or
                not verification.get("reload_verified") or not verification.get("numerically_valid")):
            raise ValueError("Only the verified INT8 v2 artifact can be served")
        with (folder / "model_int8.pt").open("rb") as stream:
            digest = hashlib.file_digest(stream, "sha256").hexdigest()
        if digest != manifest["quantized_sha256"]:
            raise ValueError("INT8 weights do not match the verified artifact")
        settings = json.loads((folder / "article_extraction.json").read_text(encoding="utf-8"))
        if settings["fields"] != FIELDS or len(settings["thresholds"]) != len(FIELDS):
            raise ValueError("Unexpected extraction fields/thresholds")
        self.thresholds = settings["thresholds"]
        self.version = "gliner-article-int8-v2:" + digest[:16]
        cfg = UniEncoderTokenConfig(**json.loads((folder / "gliner_config.json").read_text(encoding="utf-8")))
        cfg.model_name = str(folder)
        tokenizer = AutoTokenizer.from_pretrained(folder, local_files_only=True, use_fast=True)
        self.model = UniEncoderTokenGLiNER(cfg, tokenizer=tokenizer, backbone_from_pretrained=False, local_files_only=True)
        self.model.requires_grad_(False)
        self.model.half().to("cuda:0").eval()
        scope = manifest["scope"]
        if scope not in ("all", "encoder"):
            raise ValueError("Unknown quantization scope")
        target = self.model.model if scope == "all" else self.model.model.token_rep_layer
        quantize_(target, Int8WeightOnlyConfig(version=2))
        for module in target.modules():
            if isinstance(module, torch.nn.Linear):
                module.forward = MethodType(_linear, module)
        state = torch.load(folder / "model_int8.pt", map_location="cuda:0", weights_only=True)
        self.model.model.load_state_dict(state, strict=True, assign=True)
        del state
        self.model.eval()
        self.collator = TokenDataCollator(cfg, data_processor=self.model.data_processor, prepare_labels=False)

    def predict(self, full_text):
        import numpy as np
        import torch
        text = full_text[:CONTEXT]
        words = list(self.model.data_processor.words_splitter(text))
        predicted = {field: [] for field in FIELDS}
        if words:
            tokens = [item[0] for item in words]
            tokenizer = self.model.data_processor.transformer_tokenizer
            encoded = tokenizer(tokens, is_split_into_words=True, add_special_tokens=False)
            counts = [0] * len(words)
            for word in encoded.word_ids():
                if word is not None:
                    counts[word] += 1
            windows, start = [], 0
            while start < len(words):
                end, size = start, 0
                while end < len(words) and size + max(counts[end], 1) <= 256:
                    size += max(counts[end], 1)
                    end += 1
                end = max(end, start + 1)
                windows.append({"tokenized_text": tokens[start:end], "ner": [], "start": start, "end": end})
                if end == len(words):
                    break
                start = max(start + 1, end - 48)
            accum = np.zeros((len(words), len(FIELDS)), np.float32)
            denominator = np.zeros(len(words), np.float32)
            with torch.inference_mode():
                for pos in range(0, len(windows), self.batch_size):
                    batch = windows[pos:pos + self.batch_size]
                    raw = self.collator(batch, entity_types=[list(FIELDS.values()) for _ in batch])
                    if raw["input_ids"].shape[1] > 512:
                        raise ValueError("Window exceeds the encoder limit")
                    inputs = {k: v.to("cuda:0") if isinstance(v, torch.Tensor) else v for k, v in raw.items() if k != "labels"}
                    with torch.autocast("cuda", dtype=torch.float16):
                        probabilities = self.model(**inputs).logits[..., 2].sigmoid().float().cpu().numpy()
                    if not np.isfinite(probabilities).all():
                        raise ValueError("Nonfinite model predictions")
                    for row, window in enumerate(batch):
                        a, b = window["start"], window["end"]
                        weight = np.minimum(np.arange(b-a)+1, np.arange(b-a, 0, -1)).clip(1, 24)
                        accum[a:b] += probabilities[row, :b-a] * weight[:, None]
                        denominator[a:b] += weight
            scores = accum / denominator[:, None]
            for column, field in enumerate(FIELDS):
                start = None
                for index, selected in enumerate(list(scores[:, column] >= self.thresholds[column]) + [False]):
                    if selected and start is None:
                        start = index
                    if not selected and start is not None:
                        a, b = words[start][1], words[index-1][2]
                        predicted[field].append({"start": a, "end": b, "text": text[a:b],
                                                 "mean_score": float(scores[start:index, column].mean())})
                        start = None
        return {"model_version": self.version, "predicted": predicted,
                "context_characters": len(text), "truncated": len(full_text) > CONTEXT}
