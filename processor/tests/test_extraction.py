from contextlib import closing

import pypdfium2 as pdfium
import pytest
from docx import Document
from PIL import Image, ImageDraw, ImageFont
from reportlab.pdfgen import canvas

from worker.extraction import ExtractionError, extract


def text_image():
    image = Image.new("RGB", (1800, 500), "white")
    font = ImageFont.truetype("/usr/share/fonts/truetype/dejavu/DejaVuSans.ttf", 42)
    ImageDraw.Draw(image).multiline_text(
        (50, 60), "Научный конкурс студентов\nСредний балл не ниже 4,5\nСрок подачи 15 ноября 2026 года", font=font, fill="black", spacing=25
    )
    return image


def test_pdf_text_layer_preserves_page_locators(tmp_path):
    path = tmp_path / "text.pdf"
    pdf = canvas.Canvas(str(path))
    pdf.drawString(50, 750, "Student scientific competition: applications close November 15, 2026.")
    pdf.showPage()
    pdf.drawString(50, 750, "Eligibility: at least two verified publications during the last two years.")
    pdf.save()
    result = extract(path)
    assert "two verified publications" in result["text_content"]
    assert [f["locator"]["page"] for f in result["fragments"]] == [1, 2]
    assert all(f["method"] == "pdf_text" for f in result["fragments"])


@pytest.mark.parametrize("suffix", [".png", ".jpg", ".pdf"])
def test_russian_ocr_for_images_and_scanned_pdf(tmp_path, suffix):
    path = tmp_path / ("scan" + suffix)
    with text_image() as image:
        image.save(path, resolution=150)
    result = extract(path)
    assert "конкурс" in result["text_content"].lower()
    assert "2026" in result["text_content"]
    assert result["fragments"][0]["method"] == "ocr"
    assert 0 <= result["fragments"][0]["confidence"] <= 1


def test_docx_preserves_paragraph_table_and_nested_table_order(tmp_path):
    path = tmp_path / "requirements.docx"
    document = Document()
    document.add_paragraph("Первый абзац")
    table = document.add_table(rows=1, cols=2)
    table.cell(0, 0).text = "Курс"
    table.cell(0, 1).text = "От 2 до 4"
    nested = table.cell(0, 1).add_table(rows=1, cols=1)
    nested.cell(0, 0).text = "Вложенное условие"
    document.add_paragraph("Последний абзац")
    document.save(path)
    result = extract(path)
    text = result["text_content"]
    assert text.index("Первый") < text.index("Курс") < text.index("От 2") < text.index("Вложенное") < text.index("Последний")
    assert all(f["method"] == "docx_text" for f in result["fragments"])
    assert any("r1c2" in f["locator"]["block"] for f in result["fragments"])


def test_empty_page_is_explicit_not_invented_text(tmp_path):
    path = tmp_path / "empty.png"
    with Image.new("RGB", (200, 200), "white") as image:
        image.save(path)
    result = extract(path)
    assert result["text_content"] == ""
    assert {w["code"] for w in result["warnings"]} == {"empty_fragment", "no_text"}


def test_docx_embedded_images_are_flagged_for_review(tmp_path):
    image_path = tmp_path / "scan.png"
    with text_image() as image:
        image.save(image_path)
    document = Document()
    document.add_paragraph("Подтверждение приложено изображением")
    document.add_picture(str(image_path))
    path = tmp_path / "image.docx"
    document.save(path)
    result = extract(path)
    assert {"code": "docx_embedded_images_not_ocr"} in result["warnings"]


def test_unsupported_and_empty_inputs(tmp_path):
    path = tmp_path / "script.exe"
    path.write_bytes(b"MZtest")
    with pytest.raises(ExtractionError, match="Supported formats"):
        extract(path)
    path.write_bytes(b"")
    with pytest.raises(ExtractionError, match="25 MiB"):
        extract(path)


def test_pdf_page_limit(tmp_path):
    path = tmp_path / "too-many.pdf"
    with closing(pdfium.PdfDocument.new()) as document:
        for _ in range(101):
            page = document.new_page(100, 100)
            page.close()
        document.save(path)
    with pytest.raises(ExtractionError, match="100 pages"):
        extract(path)
