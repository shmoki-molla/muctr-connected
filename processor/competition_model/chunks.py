"""Structure-only DOCX chunking. No requirement keywords or field routing."""
import re


def read_blocks(path):
    from docx import Document
    blocks = []
    for item in Document(path).iter_inner_content():
        if hasattr(item, "text"):
            text = item.text.strip()
            if not text:
                continue
            style = item.style.name if item.style else ""
            # Numbered short section names, not clauses such as 2.1.
            heading = bool(re.match(r"^\d+\.\s+\S", text) and len(text) < 180
                           and not text.endswith((";", ":", ".")))
            heading |= style.lower().startswith(("heading", "заголовок"))
            blocks.append({"text": text, "heading": heading, "table_header": None})
        else:
            header = None
            for row in item.rows:
                text = " | ".join(cell.text.strip() for cell in row.cells)
                if not text.strip(" |"):
                    continue
                blocks.append({"text": text, "heading": False, "table_header": header})
                if header is None:
                    header = len(blocks) - 1
    return [{**block, "id": f"S{index:03}"} for index, block in enumerate(blocks, 1)]


def make_chunks(blocks, max_chars=1600):
    """Keep list introductions/items together; repeat heading/table/adjacent context.

    max_chars is a soft target: a paragraph or list is never cut or discarded.
    Every source block is a core member of some chunk. Context isn't a filter.
    """
    if not blocks:
        return []
    sections, section, headings = [], [], []
    for i, block in enumerate(blocks):
        if block["heading"]:
            if section:
                sections.append((headings, section))
            headings, section = [i], [i]
        else:
            section.append(i)
    if section:
        sections.append((headings, section))
    if max_chars == 0:
        sections = [([], list(range(len(blocks))))]
    chunks = []
    for headings, indices in sections:
        units = []
        for i in indices:
            text = blocks[i]["text"]
            # A colon introduces a list. Continue through unnumbered list items.
            continuation = (units and blocks[units[-1][0]]["text"].rstrip().endswith(":"))
            numbered = re.match(r"^\s*\d+\.\d+", text)
            if continuation and not numbered and not blocks[i]["heading"] and blocks[i]["table_header"] is None:
                units[-1].append(i)
            else:
                units.append([i])
        groups, group, size = [], [], 0
        for unit in units:
            length = sum(len(blocks[i]["text"]) for i in unit)
            if max_chars and group and size + length > max_chars:
                groups.append(group)
                group, size = [], 0
            group.extend(unit)
            size += length
        if group:
            groups.append(group)
        for core in groups:
            context = set(headings)
            # Whole adjacent paragraph: preserves qualifications between chunks.
            if core[0] > indices[0]:
                context.add(core[0] - 1)
            if core[-1] < indices[-1]:
                context.add(core[-1] + 1)
            for i in core:
                header = blocks[i]["table_header"]
                if header is not None:
                    context.add(header)
            selected = sorted(set(core) | context)
            chunks.append({"id": f"C{len(chunks)+1:03}",
                           "core_ids": [blocks[i]["id"] for i in core],
                           "source_ids": [blocks[i]["id"] for i in selected],
                           "text": "\n".join(f'[{blocks[i]["id"]}] {blocks[i]["text"]}' for i in selected)})
    # Avoid sending isolated titles/signatures as tiny, context-free requests.
    if max_chars:
        packed, pending = [], None
        for chunk in chunks:
            if pending is not None:
                selected = set(pending["source_ids"]) | set(chunk["source_ids"])
                chunk = {"core_ids": pending["core_ids"] + chunk["core_ids"],
                         "source_ids": [b["id"] for b in blocks if b["id"] in selected]}
                chunk["text"] = "\n".join(f'[{b["id"]}] {b["text"]}' for b in blocks if b["id"] in selected)
                pending = None
            if len(chunk["text"]) < min(240, max_chars):
                pending = chunk
            else:
                packed.append(chunk)
        if pending:
            packed.append(pending)
        chunks = [{**chunk, "id": f"C{i:03}"} for i, chunk in enumerate(packed, 1)]
    return chunks
