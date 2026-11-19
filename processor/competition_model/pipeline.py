"""GPU-only competition ensemble, shared with the offline experiments."""
import hashlib
import json
from pathlib import Path
import re
import time

from .chunks import make_chunks
from .criteria import schema, parse_checked, merge, tree, canonical
from .llama_runtime import LocalLlamaServer

PROMPTS = Path(__file__).parent / "prompts"


def write(path, data):
    path.write_text(json.dumps(data, ensure_ascii=False, indent=2), encoding="utf-8")


def prepare_sources(sources, chunk_size=1600):
    blocks, proofs, chunks = [], {}, []
    for source in sources:
        local = []
        table_rows, headers = {}, {}
        for index, fragment in enumerate(source["fragments"]):
            text = fragment["text"].strip()
            if not text:
                continue
            proof = {"documentId": source["documentId"], "extractionId": source["extractionId"],
                     "fragmentIndex": index, "quote": fragment["text"][:3000],
                     "locator": fragment.get("locator", {}), "method": "extracted"}
            location = str(fragment.get("locator", {}).get("block", ""))
            row = re.match(r"^(.*?)/r(\d+)c\d+/", location)
            if row:
                key = row.group(1), row.group(2)
                if key in table_rows:
                    local[table_rows[key]]["text"] += " | " + text
                    continue
                table_rows[key] = len(local)
                header = headers.get(row.group(1))
                headers.setdefault(row.group(1), len(local))
                texts = [text]
            else:
                header = None
                # PDF/OCR fragments are pages; DOCX fragments are paragraphs/cells.
                texts = text.splitlines() if "page" in fragment.get("locator", {}) else [text]
            for part in texts:
                if not part.strip():
                    continue
                sid = f"S{len(blocks)+len(local)+1:05}"
                heading = bool(re.match(r"^\d+\.\s+\S", part) and len(part) < 180 and not part.endswith((";", ":", ".")))
                local.append({"id": sid, "text": part, "heading": heading, "table_header": header})
                proofs[sid] = proof
        new_chunks = make_chunks(local, chunk_size)
        for chunk in new_chunks:
            chunk["id"] = f"C{len(chunks)+1:05}"
            chunks.append(chunk)
        blocks.extend(local)
    return blocks, chunks, proofs


def proposal(items, proofs, sources, issues=None):
    result_issues = [{"id": "model-review", "code": "model_review_required" if items else "no_requirements_found"}]
    result_issues.extend(issues or [])
    for item in items:
        if any(rule["attribute"] == "average_grade" and rule.get("gradeScale") is None for branch in item["typed"] for rule in branch):
            result_issues.append({"id": "grade-scale-" + str(len(result_issues)), "code": "grade_scale_missing"})
    return {"fields": {}, "requirements": tree(items, proofs), "requiredDocuments": [], "issues": result_issues,
            "sources": [{key: s[key] for key in ("documentId", "extractionId", "role", "sha256")} for s in sources]}


class Ensemble:
    def __init__(self, root, audit_root, budget=300):
        self.root, self.audit_root, self.budget = Path(root), Path(audit_root), budget
        self.models = [self.root / "models/Qwen3.5-2B-Q4_K_M.gguf", self.root / "models/LFM3-1.7B-Q4_K_M.gguf"]
        self.installation = self.root / ".tools/llama.cpp/b12329/installation.json"
        if any(not p.is_file() for p in [*self.models, self.installation]):
            raise FileNotFoundError("Both competition weights and llama.cpp installation are required")

    def predict(self, sources, request_id):
        audit = self.audit_root / request_id
        audit.mkdir(parents=True, exist_ok=False)
        blocks, chunks, proofs = prepare_sources(sources)
        if not blocks:
            raise ValueError("No text available")
        write(audit / "blocks.json", blocks)
        write(audit / "chunks.json", chunks)
        prompt = (PROMPTS / "competition_all_requirements_v1.txt").read_text(encoding="utf-8")
        examples = json.loads((PROMPTS / "competition_universal_examples_v1.json").read_text(encoding="utf-8"))
        _, retry_chunks, _ = prepare_sources(sources, 600)
        source_texts = {b["id"]: b["text"] for b in blocks}
        started = time.monotonic()
        report, items = {"models": [], "pairs": [], "source_coverage": True, "incomplete_chunks": []}, []
        presented_ids = set()

        def extract(server, messages, output_schema, limit):
            remaining = self.budget - (time.monotonic() - started)
            if remaining <= 0:
                raise TimeoutError("Competition inference budget exceeded")
            raw, stats = server.extract(messages, output_schema, limit, timeout=min(180, remaining))
            return raw, stats

        for number, model in enumerate(self.models):
            if time.monotonic()-started >= self.budget:
                report["incomplete_chunks"].append({"model": model.name, "reason": "budget", "chunks": [c["id"] for c in chunks]})
                continue
            with model.open("rb") as stream:
                digest = hashlib.file_digest(stream, "sha256").hexdigest()
            model_report = {"model": model.name, "sha256": digest, "chunks": []}
            report["models"].append(model_report)
            with LocalLlamaServer(model, self.installation, audit / f"runtime-{number}", device="gpu", low_memory=True) as server:
                model_report["runtime"] = server.info

                def process(chunk, root_id, retry=False):
                    messages = [{"role": "system", "content": prompt}, *examples, {"role": "user", "content":
                        "Фрагмент документа:\n<document>\n" + chunk["text"] + "\n</document>\nВерни только указанные в system критерии с их логикой И/ИЛИ. Остальные сведения пропусти."}]
                    if retry:
                        messages[-1]["content"] += "\nКраткий ответ: text до 120 символов. Не повторяй критерии. В values только числа или значения из схемы, не копируй туда весь абзац."
                    try:
                        raw, stats = extract(server, messages, schema(chunk["source_ids"]), 2400 if retry else 3200)
                        presented_ids.update(chunk["core_ids"])
                        # Save the failed/truncated response too, before deciding to retry.
                        write(audit / f'{number}-{chunk["id"]}.json', {"messages": messages, "raw": raw, "stats": stats})
                        if stats.get("finish_reason") != "stop":
                            raise ValueError("token_limit")
                        parsed, rejected = parse_checked(raw, chunk["source_ids"], source_texts)
                    except (ValueError, TimeoutError) as exc:
                        reason = "budget" if isinstance(exc, TimeoutError) else str(exc)[:160]
                        model_report["chunks"].append({"id": chunk["id"], "count": 0, "issues": [], "retry_reason": reason})
                        write(audit / "report.json", report)
                        if not retry and time.monotonic()-started < self.budget:
                            core = set(chunk["core_ids"])
                            children = [c for c in retry_chunks if core & set(c["core_ids"]) and len(c["text"]) < len(chunk["text"])*.85]
                            covered = {s for c in children for s in c["core_ids"]}
                            if len(children)>1 and core <= covered:
                                for index, child in enumerate(children):
                                    process({**child, "id": root_id+f"-retry-{index+1}"}, root_id, True)
                            else:
                                process({**chunk, "id": root_id+"-retry"}, root_id, True)
                            return
                        report["incomplete_chunks"].append({"model": model.name, "chunk": root_id, "reason": reason, "source_ids": chunk["source_ids"]})
                        return
                    for item in parsed:
                        items.append({**item, "model": model.name, "chunk": root_id, "id": len(items)})
                    model_report["chunks"].append({"id": chunk["id"], "count": len(parsed), "issues": rejected})
                    write(audit / "report.json", report)

                for chunk in chunks:
                    process(chunk, chunk["id"])
            write(audit / "report.json", report)
        # Identical typed conditions are deduplicated without another LLM pass.
        # Do not AND a contradictory alternative interpretation from the other model.
        accepted, review_issues = [], []
        has_rejected = any(c["issues"] for m in report["models"] for c in m["chunks"])
        report["analysis_complete"] = not report["incomplete_chunks"]
        report["source_coverage"] = presented_ids == {b["id"] for b in blocks}
        if not report["analysis_complete"]:
            issue = {"id": "partial-analysis", "code": "analysis_limit"}
            first_ids = next((part.get("source_ids", []) for part in report["incomplete_chunks"] if part.get("source_ids")), [])
            if first_ids:
                issue["source"] = proofs[first_ids[0]]
            review_issues.append(issue)
        primary = {}
        for item in items:
            attrs = {rule["attribute"] for branch in item["typed"] for rule in branch}
            previous = primary.setdefault(item["chunk"], [])
            if item["model"] != self.models[0].name and any(
                    attrs & known_attrs and canonical(item) != canonical(known)
                    for known, known_attrs in previous):
                review_issues.append({"id": "model-conflict-" + str(len(review_issues)), "code": "conflicting_field"})
                continue
            accepted.append(item)
            if item["model"] == self.models[0].name:
                previous.append((item, attrs))
        combined = merge(accepted)
        # A successful reconstruction needs the general review warning, not a
        # separate error for each discarded model suggestion. Keep all in audit.
        if has_rejected and not combined:
            review_issues.append({"id": "criterion-mapping", "code": "criterion_mapping_failed"})
        write(audit / "all_model_records.json", items)
        write(audit / "requirements.json", combined)
        report.update(input_count=len(items), output_count=len(combined), seconds=time.monotonic()-started)
        write(audit / "report.json", report)
        return proposal(combined, proofs, sources, review_issues)
