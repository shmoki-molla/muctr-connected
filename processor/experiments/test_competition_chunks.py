from pathlib import Path
import sys

sys.path.insert(0, str(Path(__file__).resolve().parent))
from competition_chunks import read_blocks, make_chunks
from probe_competition_chunks import parse_result, merge_results


def test_docx_lists_tables_and_every_block_survive_chunking(tmp_path):
    from docx import Document
    doc = Document()
    doc.add_paragraph("1. Необычные условия")
    doc.add_paragraph("1.1. Необходимо предоставить:")
    doc.add_paragraph("1) отзыв наставника;")
    doc.add_paragraph("2) образец изделия.")
    table = doc.add_table(rows=3, cols=2)
    for row, values in zip(table.rows, [("Этап", "Срок"), ("Регистрация", "до 5 мая"), ("Испытание", "10 июня")]):
        for cell, text in zip(row.cells, values):
            cell.text = text
    path = tmp_path / "example.docx"
    doc.save(path)
    blocks = read_blocks(path)
    chunks = make_chunks(blocks, 35)
    covered = {s for c in chunks for s in c["core_ids"]}
    assert covered == {b["id"] for b in blocks}
    listing = next(c for c in chunks if "S002" in c["core_ids"])
    assert {"S002", "S003", "S004"} <= set(listing["core_ids"])
    for chunk in chunks:
        if {"S006", "S007"} & set(chunk["core_ids"]):
            assert "S005" in chunk["source_ids"]  # Table headings repeated.
    assert all("S001" in c["source_ids"] for c in chunks)


def test_unknown_topics_and_long_paragraphs_are_never_filtered_or_truncated():
    text = "Необходимо владеть редким инструментом. " * 200
    blocks = [{"id": "S001", "text": text, "heading": False, "table_header": None}]
    chunks = make_chunks(blocks, 100)
    assert len(chunks) == 1 and text in chunks[0]["text"]
    assert make_chunks([], 100) == []
    assert make_chunks(blocks, 0)[0]["core_ids"] == ["S001"]


def test_merging_keeps_different_limits_and_preserves_provenance():
    a = {"text": "Не менее 8", "subject": "участник", "conditions": None, "source_ids": ["S001"]}
    b = {**a, "text": "Не менее 9", "source_ids": ["S002"]}
    merged = merge_results([("C001", [a]), ("C002", [a, b])], {"S001": "8", "S002": "9"})
    assert len(merged) == 2
    assert merged[0]["chunks"] == ["C001", "C002"]
    assert merged[0]["quotes"] == [{"source_id": "S001", "text": "8"}]


def test_invalid_or_out_of_chunk_sources_are_reported():
    import json
    item = {"text": "Условие", "subject": None, "conditions": None, "source_ids": ["S999"]}
    assert parse_result(json.dumps({"requirements": [item]}), ["S001"])[1][0]["code"] == "invalid_item"
    assert parse_result('{"requirements":', ["S001"])[1] == [{"code": "invalid_json"}]
