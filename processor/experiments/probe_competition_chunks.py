"""Open-ended requirements extraction from every structural chunk, offline."""
import argparse
import hashlib
import json
from pathlib import Path
import re
import sys
import time

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from competition_model.llama_runtime import LocalLlamaServer
from competition_chunks import read_blocks, make_chunks
from probe_competition_qwen import write_json
from probe_competition_llamacpp import load_examples

ROOT = Path(__file__).resolve().parents[2]


from competition_model.extraction import schema, parse_result, merge_results


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("document", type=Path)
    parser.add_argument("--model", type=Path, default=ROOT / "models/LFM3-1.7B-Q4_K_M.gguf")
    parser.add_argument("--output", type=Path, required=True)
    parser.add_argument("--chunk-size", type=int, default=1600, help="Soft character target; 0 means whole document")
    parser.add_argument("--max-new-tokens", type=int, default=3200)
    parser.add_argument("--prompt-file", type=Path, default=Path(__file__).parent / "prompts/competition_all_requirements_v1.txt")
    parser.add_argument("--examples-file", type=Path)
    args = parser.parse_args()
    if args.chunk_size < 0 or args.output.exists():
        parser.error("Use nonnegative chunk size and a new output directory")
    args.output.mkdir(parents=True)
    blocks = read_blocks(args.document)
    chunks = make_chunks(blocks, args.chunk_size)
    sources = {b["id"]: b["text"] for b in blocks}
    prompt = args.prompt_file.read_text(encoding="utf-8-sig")
    examples = load_examples(args.examples_file)
    (args.output / "system_prompt.txt").write_text(prompt, encoding="utf-8")
    write_json(args.output / "examples.json", examples)
    write_json(args.output / "blocks.json", blocks)
    write_json(args.output / "chunks.json", chunks)
    with args.model.open("rb") as stream:
        model_hash = hashlib.file_digest(stream, "sha256").hexdigest()
    report = {"source": str(args.document.resolve()),
        "source_sha256": hashlib.sha256(args.document.read_bytes()).hexdigest(),
        "model": str(args.model.resolve()), "model_sha256": model_hash,
        "prompt_sha256": hashlib.sha256(prompt.encode()).hexdigest(),
        "examples_sha256": hashlib.sha256(json.dumps(examples, ensure_ascii=False).encode()).hexdigest(),
        "chunk_size": args.chunk_size, "max_new_tokens": args.max_new_tokens,
        "site_integration": False, "training": False, "temperature": 0, "thinking": False,
        "source_blocks": len(blocks), "chunks": {}}
    results = []
    with LocalLlamaServer(args.model, ROOT / ".tools/llama.cpp/b12329/installation.json",
                          args.output / "runtime", device="gpu") as server:
        report["runtime"] = server.info
        print(json.dumps({"phase": "ready", **server.info}), flush=True)
        for chunk in chunks:
            messages = [{"role": "system", "content": prompt}, *examples, {"role": "user", "content":
                "Фрагмент документа:\n<document>\n" + chunk["text"] + "\n</document>\nИзвлеки все условия из этого фрагмента."}]
            write_json(args.output / f'{chunk["id"]}.messages.json', messages)
            start = time.perf_counter()
            raw, stats = server.extract(messages, schema(chunk["source_ids"]), args.max_new_tokens)
            (args.output / f'{chunk["id"]}.raw.txt').write_text(raw, encoding="utf-8")
            items, issues = parse_result(raw, chunk["source_ids"])
            if stats.get("finish_reason") == "length":
                issues.append({"code": "token_limit_reached", "warning": "Partial output: requirements may be missing"})
            results.append((chunk["id"], items))
            report["chunks"][chunk["id"]] = {"seconds": time.perf_counter()-start,
                "requirements": items, "issues": issues, **stats}
            write_json(args.output / "requirements.json", merge_results(results, sources))
            write_json(args.output / "report.json", report)
            print(json.dumps({"chunk": chunk["id"], "count": len(items), "issues": issues,
                              "seconds": report["chunks"][chunk["id"]]["seconds"]}), flush=True)
    with args.model.open("rb") as stream:
        report["model_unchanged"] = hashlib.file_digest(stream, "sha256").hexdigest() == model_hash
    report["source_coverage"] = sorted({s for c in chunks for s in c["core_ids"]}) == sorted(sources)
    write_json(args.output / "report.json", report)
    print("Report:", args.output / "report.json", flush=True)


if __name__ == "__main__":
    main()
