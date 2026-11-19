"""Local zero-shot GLiNER experiment. No database writes or production integration."""
import argparse
import hashlib
import importlib.metadata
import json
import os
from pathlib import Path
import platform
import sys
import time

BASE = Path(__file__).resolve().parent
os.environ.setdefault("HF_HOME", str(BASE / ".venv" / "hf-cache"))
os.environ.setdefault("HF_HUB_DISABLE_TELEMETRY", "1")
os.environ.setdefault("HF_HUB_DISABLE_XET", "1")
os.environ.setdefault("HF_HUB_DOWNLOAD_TIMEOUT", "60")
os.environ.setdefault("TOKENIZERS_PARALLELISM", "false")
sys.path.insert(0, str(BASE.parent))

from worker.achievements import parse_achievement
from worker.adaptive_achievements import normalize

TASK_LABELS = ["article title", "article author", "journal name", "publication date", "UDC code", "DOI", "abstract", "keywords"]
GENERIC_LABELS = ["person", "organization", "date"]
RUSSIAN_LABELS = ["название научной статьи", "автор научной статьи", "название журнала", "дата публикации", "индекс УДК", "DOI", "аннотация статьи", "ключевое слово"]
RECIPES = {"bibliographic": TASK_LABELS, "generic": GENERIC_LABELS, "russian": RUSSIAN_LABELS}


def make_windows(text, tokenizer, size=300, overlap=60):
    """Subword windows, preserving absolute character offsets. No layout template."""
    offsets = tokenizer(text, add_special_tokens=False, return_offsets_mapping=True)["offset_mapping"]
    offsets = [(start, end) for start, end in offsets if end > start]
    for index in range(0, len(offsets), size - overlap):
        last = min(index + size, len(offsets))
        start, end = offsets[index][0], offsets[last - 1][1]
        yield {"start": start, "end": end, "text": text[start:end], "subwords": last - index}
        if last == len(offsets):
            break


def extract_input(path):
    started = time.perf_counter()
    if path.suffix.lower() == ".json":
        fragments = json.loads(path.read_text(encoding="utf-8"))
        data = {"fragments": fragments}
        source_mode = "cached_text_fragments"
    else:
        from worker.extraction import extract
        data = extract(path)
        source_mode = "original_file"
    baseline = parse_achievement(data["fragments"])
    # The same model receives a bounded introductory excerpt for each file.
    # This is a runtime limit, not knowledge of where any particular field is.
    is_pdf = bool(data["fragments"] and "page" in data["fragments"][0]["locator"])
    selected = data["fragments"][:3] if is_pdf else data["fragments"][:30]
    normalized = []
    for index, fragment in enumerate(selected):
        normalized.append({"index": index, "locator": fragment["locator"], "text": normalize(fragment["text"])})
    text = "\n\n".join(item["text"] for item in normalized)
    return {"name": path.name, "sourceMode": source_mode, "sha256": hashlib.sha256(path.read_bytes()).hexdigest(),
            "extractionSeconds": time.perf_counter() - started, "fragmentCount": len(data["fragments"]),
            "inputFragments": normalized, "text": text[:14000], "inputTruncated": len(text) > 14000,
            "baseline": baseline}


def infer(model, windows, labels, device):
    import psutil
    import torch
    if device == "cuda":
        torch.cuda.synchronize()
        torch.cuda.reset_peak_memory_stats()
    start = time.perf_counter()
    found = {}
    with torch.inference_mode():
        for window in windows:
            for entity in model.predict_entities(window["text"], labels, threshold=0.30):
                # Persist raw candidates, including wrong ones; never replace them by rules.
                a, b = int(entity["start"]), int(entity["end"])
                if window["text"][a:b] != entity["text"]:
                    raise ValueError("Model entity offsets do not match the supplied text")
                a, b = a + window["start"], b + window["start"]
                key = (entity["label"], a, b)
                item = {**entity, "start": a, "end": b}
                if key not in found or found[key]["score"] < item["score"]:
                    found[key] = item
    if device == "cuda":
        torch.cuda.synchronize()
    result = {"seconds": time.perf_counter() - start, "windows": len(windows),
              "rssBytes": psutil.Process().memory_info().rss,
              "processPeakWorkingSetBytes": getattr(psutil.Process().memory_info(), "peak_wset", None),
              "entities": sorted(found.values(), key=lambda item: (item["start"], item["label"]))}
    if device == "cuda":
        result["cudaPeakAllocatedBytes"] = torch.cuda.max_memory_allocated()
        result["cudaPeakReservedBytes"] = torch.cuda.max_memory_reserved()
    return result


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("files", nargs="+", type=Path)
    parser.add_argument("--device", choices=["cpu", "cuda"], default="cpu")
    parser.add_argument("--model", default="urchade/gliner_multi-v2.1")
    parser.add_argument("--revision", default="main")
    parser.add_argument("--threads", type=int, default=4)
    parser.add_argument("--recipes", nargs="+", choices=list(RECIPES), default=["bibliographic", "generic"])
    parser.add_argument("--output", type=Path, required=True)
    args = parser.parse_args()
    import psutil
    import torch
    from gliner import GLiNER
    from huggingface_hub import HfApi, snapshot_download
    from transformers import AutoTokenizer
    torch.set_num_threads(args.threads)
    if args.device == "cuda" and not torch.cuda.is_available():
        raise RuntimeError("CUDA unavailable")
    args.output.parent.mkdir(parents=True, exist_ok=True)
    inputs = [extract_input(path) for path in args.files]
    revision = HfApi().model_info(args.model, revision=args.revision).sha
    print(f"Loading {args.model}@{revision} on {args.device}", flush=True)
    load_start = time.perf_counter()
    model_dir = BASE / ".venv" / "models" / args.model.replace("/", "--") / revision
    snapshot_download(args.model, revision=revision, local_dir=model_dir,
                      allow_patterns=["gliner_config.json", "model.safetensors"])
    with (model_dir / "model.safetensors").open("rb") as weights:
        weight_hash = hashlib.file_digest(weights, "sha256").hexdigest()
    if args.model == "urchade/gliner_multi-v2.1" and revision == "443d26d654e0324125a96bebd8e796c14ff2efe6":
        if weight_hash != "2100142f31627531497850659dcb3821c99d5e71c08a8e01a98e4b11ef32a199":
            raise ValueError("Weights do not match the publisher's SHA256")
    config_path = model_dir / "gliner_config.json"
    config = json.loads(config_path.read_text(encoding="utf-8"))
    backbone_name = config["model_name"]
    backbone_revision = HfApi().model_info(backbone_name).sha
    backbone_dir = BASE / ".venv" / "models" / backbone_name.replace("/", "--") / backbone_revision
    snapshot_download(backbone_name, revision=backbone_revision, local_dir=backbone_dir,
                      allow_patterns=["config.json", "tokenizer*", "special_tokens_map.json", "spm.model", "vocab*", "merges.txt"])
    # A separate local wrapper only changes the backbone path; the weights stay untouched.
    wrapper = model_dir / "local-wrapper"
    wrapper.mkdir(exist_ok=True)
    config["model_name"] = str(backbone_dir)
    (wrapper / "gliner_config.json").write_text(json.dumps(config), encoding="utf-8")
    # Hardlink avoids a second 1.16 GB weight copy and needs no symlink privilege.
    destination = wrapper / "model.safetensors"
    if not destination.exists():
        os.link(model_dir / "model.safetensors", destination)
    model = GLiNER.from_pretrained(wrapper, map_location=args.device)
    model.eval()
    tokenizer = AutoTokenizer.from_pretrained(model.config.model_name, use_fast=True)
    report = {"model": args.model, "revision": revision, "device": args.device,
              "backbone": backbone_name, "backboneRevision": backbone_revision,
              "weightSHA256": weight_hash,
              "parameters": sum(p.numel() for p in model.parameters()), "threads": args.threads,
              "maxEntityWidth": model.config.max_width,
              "loadSecondsIncludingDownload": time.perf_counter() - load_start,
              "rssAfterLoadBytes": psutil.Process().memory_info().rss,
              "python": sys.version, "platform": platform.platform(),
              "packages": {name: importlib.metadata.version(name) for name in ["gliner", "transformers", "torch", "psutil"]},
              "scope": "First 3 PDF pages / first 30 DOCX fragments, capped at 14000 characters. No training.",
              "documents": []}
    if args.device == "cuda":
        report["gpu"] = torch.cuda.get_device_name()
    for document in inputs:
        windows = list(make_windows(document["text"], tokenizer))
        item = {**document, "runs": {}}
        for name in args.recipes:
            labels = RECIPES[name]
            print(f"{args.device}: {document['name']} / {name} / {len(windows)} windows", flush=True)
            item["runs"][name] = {"labels": labels, **infer(model, windows, labels, args.device)}
        report["documents"].append(item)
        args.output.write_text(json.dumps(report, ensure_ascii=False, indent=2), encoding="utf-8")
    print(f"Report: {args.output}", flush=True)


if __name__ == "__main__":
    main()
