"""Text extraction only. Achievement and competition interpretation comes later."""

from contextlib import closing
from pathlib import Path
from zipfile import ZipFile

import pypdfium2 as pdfium
import pytesseract
from docx import Document
from docx.table import Table
from docx.text.paragraph import Paragraph
from PIL import Image, ImageOps
from pytesseract import Output

MAX_BYTES = 25 * 1024 * 1024
MAX_PAGES = 100
MAX_PIXELS = 25_000_000
MAX_TEXT = 2_000_000
Image.MAX_IMAGE_PIXELS = MAX_PIXELS


class ExtractionError(ValueError):
    """Invalid, unsupported or resource-intensive input; retry will not fix it."""


def clean(text):
    return text.replace("\x00", "").replace("\r\n", "\n").strip()


def ocr(image, locator, language):
    if image.width * image.height > MAX_PIXELS:
        raise ExtractionError("Image exceeds 25 million pixels")
    normalized = ImageOps.exif_transpose(image).convert("RGB")
    try:
        data = pytesseract.image_to_data(
            normalized, lang=language, config="--psm 3", output_type=Output.DICT, timeout=45
        )
    finally:
        normalized.close()
    lines = {}
    confidences = []
    for i, word in enumerate(data["text"]):
        word = clean(word)
        if not word:
            continue
        key = (data["block_num"][i], data["par_num"][i], data["line_num"][i])
        lines.setdefault(key, []).append(word)
        value = float(data["conf"][i])
        if value >= 0:
            confidences.append(value / 100)
    return {
        "text": "\n".join(" ".join(words) for words in lines.values()),
        "locator": locator,
        "method": "ocr",
        "confidence": sum(confidences) / len(confidences) if confidences else None,
    }


def pdf_fragments(path, language):
    with closing(pdfium.PdfDocument(path)) as pdf:
        if len(pdf) > MAX_PAGES:
            raise ExtractionError("PDF exceeds 100 pages")
        for number in range(len(pdf)):
            page = pdf[number]
            try:
                textpage = page.get_textpage()
                try:
                    text = clean(textpage.get_text_range())
                finally:
                    textpage.close()
                locator = {"page": number + 1}
                # Short headers/page numbers alone do not constitute a usable text layer.
                if sum(char.isalnum() for char in text) >= 30:
                    yield {"text": text, "locator": locator, "method": "pdf_text"}
                else:
                    width, height = page.get_size()
                    if width * height * 9 > MAX_PIXELS:
                        raise ExtractionError("Rendered PDF page exceeds pixel limit")
                    bitmap = page.render(scale=3)
                    try:
                        image = bitmap.to_pil()
                        try:
                            yield ocr(image, locator, language)
                        finally:
                            image.close()
                    finally:
                        bitmap.close()
            finally:
                page.close()


def docx_fragments(path):
    with ZipFile(path) as archive:
        if sum(entry.file_size for entry in archive.infolist()) > 100 * 1024 * 1024:
            raise ExtractionError("Uncompressed DOCX exceeds 100 MiB")
    document = Document(path)
    # iter_inner_content keeps paragraphs and tables in original body order.
    def blocks(container, prefix):
        for index, block in enumerate(container.iter_inner_content(), 1):
            locator = {"block": f"{prefix}{index}"}
            if isinstance(block, Paragraph):
                yield {"text": clean(block.text), "locator": locator, "method": "docx_text"}
            elif isinstance(block, Table):
                seen = set()
                for row_index, row in enumerate(block.rows, 1):
                    for col_index, cell in enumerate(row.cells, 1):
                        # Merged cells may appear multiple times in row.cells.
                        if cell._tc in seen:
                            continue
                        seen.add(cell._tc)
                        yield from blocks(cell, f"{prefix}{index}/r{row_index}c{col_index}/")
    yield from blocks(document, "")


def extract(path, language="rus+eng"):
    path = Path(path)
    if not 0 < path.stat().st_size <= MAX_BYTES:
        raise ExtractionError("File must be between 1 byte and 25 MiB")
    suffix = path.suffix.lower()
    warnings = []
    if suffix == ".pdf":
        iterator = pdf_fragments(path, language)
    elif suffix == ".docx":
        iterator = docx_fragments(path)
        with ZipFile(path) as archive:
            if any(name.startswith("word/media/") for name in archive.namelist()):
                warnings.append({"code": "docx_embedded_images_not_ocr"})
    elif suffix in (".jpg", ".jpeg", ".png"):
        with Image.open(path) as image:
            if image.format not in ("JPEG", "PNG"):
                raise ExtractionError("Image format does not match supported formats")
            iterator = [ocr(image, {"page": 1}, language)]
    else:
        raise ExtractionError("Supported formats: PDF, DOCX, JPG, PNG")
    fragments = []
    length = 0
    for fragment in iterator:
        length += len(fragment["text"])
        if length > MAX_TEXT:
            raise ExtractionError("Extracted text exceeds 2 million characters")
        fragments.append(fragment)
        if not fragment["text"]:
            warnings.append({"code": "empty_fragment", "locator": fragment["locator"]})
        elif fragment.get("confidence") is not None and fragment["confidence"] < 0.6:
            warnings.append({"code": "low_ocr_confidence", "locator": fragment["locator"]})
    text = "\n\n".join(f["text"] for f in fragments if f["text"])
    if not text:
        warnings.append({"code": "no_text"})
    return {"text_content": text, "fragments": fragments, "extracted_fields": {}, "warnings": warnings}
