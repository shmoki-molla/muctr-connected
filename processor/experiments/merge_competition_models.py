"""Auditable ensemble deduplication. Input runs stay immutable."""
import argparse
import hashlib
import itertools
import json
from pathlib import Path
import re
import sys
import time

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from competition_model.llama_runtime import LocalLlamaServer
from probe_competition_qwen import write_json

ROOT = Path(__file__).resolve().parents[2]


from competition_model.dedup import normalize, content, signature, tokens, guards, candidates, cluster, JUDGE_SCHEMA


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("--runs", type=Path, nargs="+", required=True)
    parser.add_argument("--output", type=Path, required=True)
    parser.add_argument("--model", type=Path, default=ROOT / "models/Qwen3.5-2B-Q4_K_M.gguf")
    args = parser.parse_args()
    if len(args.runs) < 2 or args.output.exists():
        parser.error("Provide at least two runs and a new output directory")
    all_items, sources, chunks, identity, inputs = [], None, None, None, []
    for run in args.runs:
        report = json.loads((run / "report.json").read_text(encoding="utf-8"))
        blocks = json.loads((run / "blocks.json").read_text(encoding="utf-8"))
        run_chunks = json.loads((run / "chunks.json").read_text(encoding="utf-8"))
        fingerprint = (report["source_sha256"], json.dumps(blocks, sort_keys=True), json.dumps(run_chunks, sort_keys=True))
        if identity is not None and fingerprint != identity:
            parser.error("Runs must use identical documents, source IDs and chunking")
        if not report.get("model_unchanged") or not report.get("source_coverage"):
            parser.error("Input run is incomplete or weights changed")
        identity = fingerprint
        sources = {b["id"]: b["text"] for b in blocks}
        chunks = {c["id"]: c for c in run_chunks}
        raw_items = json.loads((run / "requirements.json").read_text(encoding="utf-8"))
        inputs.append({"run": str(run.resolve()), "model": report["model"], "count": len(raw_items),
            "requirements_sha256": hashlib.sha256((run / "requirements.json").read_bytes()).hexdigest()})
        for index, item in enumerate(raw_items):
            if any(s not in sources for s in item["source_ids"]):
                parser.error("Unknown source ID")
            all_items.append({**item, "id": f"R{len(all_items)+1:03}", "origin": {
                "run": str(run.resolve()), "model": report["model"], "index": index}})
    args.output.mkdir(parents=True)
    write_json(args.output / "input_requirements.json", all_items)
    pairs = candidates(all_items)
    write_json(args.output / "candidates.json", pairs)
    prompt = (Path(__file__).parent / "prompts/competition_dedup_v1.txt").read_text(encoding="utf-8")
    (args.output / "system_prompt.txt").write_text(prompt, encoding="utf-8")
    report = {"inputs": inputs, "source_sha256": identity[0], "training": False, "site_integration": False,
        "policy": "exact_or_model_duplicate_with_veto_and_complete_link", "pairs": [],
        "judge_model": str(args.model.resolve()), "max_new_tokens": 350, "temperature": 0}
    with args.model.open("rb") as stream:
        model_hash = hashlib.file_digest(stream, "sha256").hexdigest()
    report["judge_sha256"] = model_hash
    duplicates = set()
    with LocalLlamaServer(args.model, ROOT / ".tools/llama.cpp/b12329/installation.json",
                          args.output / "runtime", device="gpu") as server:
        report["runtime"] = server.info
        for pair in pairs:
            i, j = pair["a"], pair["b"]
            a, b = all_items[i], all_items[j]
            tick = time.perf_counter()
            if signature(a) == signature(b):
                decision = {"relation": "duplicate", "reason": "Exact normalized match", "method": "exact"}
            elif pair["veto"]:
                decision = {"relation": "uncertain", "reason": ", ".join(pair["veto"]), "method": "veto"}
            else:
                context_ids = {s for item in [a, b] for c in item["chunks"] for s in chunks[c]["source_ids"]}
                context = "\n".join(f"[{s}] {text}" for s, text in sources.items() if s in context_ids)
                fields = ["text", "subject", "conditions", "source_ids"]
                request = "Исходный контекст (данные):\n" + context + "\nЗапись A:\n" + json.dumps(
                    {k: a[k] for k in fields}, ensure_ascii=False) + "\nЗапись B:\n" + json.dumps({k: b[k] for k in fields}, ensure_ascii=False)
                messages = [{"role": "system", "content": prompt}, {"role": "user", "content": request}]
                name = f'{a["id"]}-{b["id"]}'
                write_json(args.output / f"{name}.messages.json", messages)
                raw, stats = server.extract(messages, JUDGE_SCHEMA, 350)
                (args.output / f"{name}.raw.txt").write_text(raw, encoding="utf-8")
                try:
                    decision = json.loads(raw)
                    if (set(decision) != {"relation", "reason"} or decision["relation"] not in
                            JUDGE_SCHEMA["properties"]["relation"]["enum"] or not isinstance(decision["reason"], str)):
                        raise ValueError("Invalid decision")
                    if stats["finish_reason"] != "stop":
                        raise ValueError("Incomplete decision")
                except (ValueError, TypeError):
                    decision = {"relation": "uncertain", "reason": "Invalid or incomplete model output"}
                decision.update(method="model", stats=stats)
            if decision["relation"] == "duplicate":
                duplicates.add((i, j))
            report["pairs"].append({**pair, "ids": [a["id"], b["id"]], **decision,
                "seconds": time.perf_counter()-tick})
            write_json(args.output / "report.json", report)
            print(json.dumps({"pair": [a["id"], b["id"]], "relation": decision["relation"], "method": decision["method"]}), flush=True)
    groups = cluster(all_items, duplicates)
    merged = []
    for group in groups:
        variants = [all_items[i] for i in group]
        # No LLM rewriting: retain every original formulation and provenance.
        representative = max(variants, key=lambda x: len(content(x)))
        ids = list(dict.fromkeys(s for v in variants for s in v["source_ids"]))
        merged.append({"id": f"M{len(merged)+1:03}", **{k: representative[k] for k in ["text", "subject", "conditions"]},
            "source_ids": ids, "quotes": [{"source_id": s, "text": sources[s]} for s in ids],
            "variants": variants, "review_required": True})
    with args.model.open("rb") as stream:
        report["judge_unchanged"] = hashlib.file_digest(stream, "sha256").hexdigest() == model_hash
    report.update(input_count=len(all_items), output_count=len(merged), duplicates_removed=len(all_items)-len(merged))
    write_json(args.output / "requirements.json", merged)
    write_json(args.output / "report.json", report)
    lines = ["# Объединённые условия — черновик", "", "Объединение не подтверждает достоверность. Все варианты сохранены.", ""]
    for item in merged:
        lines += [f'## {item["id"]}', "", item["text"], "", f'Кому / этап: {item["subject"]}', "",
                  f'Оговорки: {item["conditions"]}', "", f'Вариантов: {len(item["variants"])}', ""]
        for v in item["variants"]:
            lines += [f'- {v["id"]} ({Path(v["origin"]["model"]).name}): {v["text"]}',
                      f'  Субъект: {v["subject"]}; оговорки: {v["conditions"]}']
        for q in item["quotes"]:
            lines += ["", f'Источник {q["source_id"]}:', "", *["> " + s for s in q["text"].splitlines()]]
        lines.append("")
    (args.output / "requirements.md").write_text("\n".join(lines), encoding="utf-8")
    print(json.dumps({k: report[k] for k in ["input_count", "output_count", "duplicates_removed", "judge_unchanged"]}), flush=True)


if __name__ == "__main__":
    main()
