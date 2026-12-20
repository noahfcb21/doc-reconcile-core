import re
import time
from pathlib import Path
from statistics import mean

import openpyxl
import pdfplumber
import pypdfium2 as pdfium
import pytesseract
from PIL import ImageOps
from pydantic import BaseModel, Field

DEFAULT_MIN_NATIVE_ALNUM = 40
DEFAULT_OCR_LOW_CONF = 70.0
DEFAULT_XLSX_MAX_ROWS = 5_000
DEFAULT_XLSX_MAX_COLS = 100


class ExtractedPage(BaseModel):
    page_number: int
    extraction_method: str  # pdf_native | pdf_ocr | xlsx_openpyxl
    text: str
    tables_markdown: list[str] = Field(default_factory=list)
    ocr_confidence: float | None = None
    needs_review: bool = False
    review_reason: str | None = None

    def combined_text(self) -> str:
        parts = [self.text.strip()] if self.text.strip() else []
        for idx, table in enumerate(self.tables_markdown, start=1):
            parts.append(f"[TABLE {idx}]\n{table}")
        return "\n\n".join(parts)


class ExtractedDocument(BaseModel):
    filename: str
    file_type: str
    pages: list[ExtractedPage]
    latency_ms: int
    ocr_page_count: int
    needs_review: bool


def _clean_cell(val: object) -> str:
    if val is None:
        return ""
    return re.sub(r"\s+", " ", str(val)).strip().replace("|", "\\|")


def _rows_to_markdown(rows: list[list[object]]) -> str | None:
    cleaned = [[_clean_cell(c) for c in row] for row in rows]
    non_empty = [row for row in cleaned if any(cell != "" for cell in row)]
    if not non_empty:
        return None

    max_cols = max(len(r) for r in non_empty)
    padded = [r + [""] * (max_cols - len(r)) for r in non_empty]

    # Trim trailing completely empty columns
    last_used = max_cols
    while last_used > 0 and all(row[last_used - 1] == "" for row in padded):
        last_used -= 1
    if last_used == 0:
        return None
    trimmed = [row[:last_used] for row in padded]

    header = trimmed[0]
    sep = ["---"] * last_used
    lines = [
        "| " + " | ".join(header) + " |",
        "| " + " | ".join(sep) + " |",
    ]
    for row in trimmed[1:]:
        lines.append("| " + " | ".join(row) + " |")
    return "\n".join(lines)


def _open_pdfium(path: Path) -> pdfium.PdfDocument:
    try:
        return pdfium.PdfDocument(str(path))
    except pdfium.PdfiumError:
        return pdfium.PdfDocument(str(path), password="")


def _ocr_pdf_page(path: Path, page_index: int, scale: float = 2.5) -> tuple[str, float | None]:
    pdf = _open_pdfium(path)
    page = None
    try:
        page = pdf[page_index]
        bitmap = page.render(scale=scale)
        pil_img = bitmap.to_pil()
    finally:
        if page is not None:
            page.close()
        pdf.close()

    gray = ImageOps.autocontrast(ImageOps.grayscale(pil_img))
    text = pytesseract.image_to_string(gray, config="--psm 3").strip()
    data = pytesseract.image_to_data(gray, config="--psm 3", output_type=pytesseract.Output.DICT)

    confs: list[float] = []
    for raw_conf, raw_word in zip(data.get("conf", []), data.get("text", []), strict=False):
        if str(raw_word).strip() == "":
            continue
        try:
            val = float(raw_conf)
        except (TypeError, ValueError):
            continue
        if val >= 0.0:
            confs.append(val)

    mean_conf = round(mean(confs), 2) if confs else None
    return text, mean_conf


def _extract_pdf(
    path: Path,
    min_native_alnum: int,
    ocr_low_conf: float,
) -> list[ExtractedPage]:
    pages: list[ExtractedPage] = []
    with pdfplumber.open(path, password="") as pdf:
        for idx, page in enumerate(pdf.pages, start=1):
            raw_text = (page.extract_text() or "").strip()
            alnum_count = sum(ch.isalnum() for ch in raw_text)

            if alnum_count >= min_native_alnum:
                raw_tables = page.extract_tables() or []
                tables_md = [
                    md for tbl in raw_tables if (md := _rows_to_markdown(tbl)) is not None
                ]
                pages.append(
                    ExtractedPage(
                        page_number=idx,
                        extraction_method="pdf_native",
                        text=raw_text,
                        tables_markdown=tables_md,
                    )
                )
            else:
                ocr_text, ocr_conf = _ocr_pdf_page(path, idx - 1)
                low_conf = ocr_conf is None or ocr_conf < ocr_low_conf
                pages.append(
                    ExtractedPage(
                        page_number=idx,
                        extraction_method="pdf_ocr",
                        text=ocr_text,
                        tables_markdown=[],
                        ocr_confidence=ocr_conf,
                        needs_review=low_conf,
                        review_reason="LOW_OCR_CONFIDENCE" if low_conf else None,
                    )
                )
    return pages


def _extract_xlsx(
    path: Path,
    max_rows: int = DEFAULT_XLSX_MAX_ROWS,
    max_cols: int = DEFAULT_XLSX_MAX_COLS,
) -> list[ExtractedPage]:
    pages: list[ExtractedPage] = []
    wb = openpyxl.load_workbook(filename=path, read_only=True, data_only=True)
    try:
        for idx, sheet_name in enumerate(wb.sheetnames, start=1):
            ws = wb[sheet_name]
            rows = [
                list(row)
                for row in ws.iter_rows(
                    max_row=max_rows, max_col=max_cols, values_only=True
                )
            ]
            md = _rows_to_markdown(rows)
            if md is None:
                continue
            pages.append(
                ExtractedPage(
                    page_number=idx,
                    extraction_method="xlsx_openpyxl",
                    text=f"WORKSHEET: {sheet_name}",
                    tables_markdown=[md],
                )
            )
    finally:
        wb.close()
    return pages


def extract_document(
    file_path: Path,
    min_native_alnum: int = DEFAULT_MIN_NATIVE_ALNUM,
    ocr_low_conf: float = DEFAULT_OCR_LOW_CONF,
) -> ExtractedDocument:
    path = Path(file_path)
    if not path.is_file():
        raise FileNotFoundError(f"Input file not found: {path}")

    ext = path.suffix.lower()
    t0 = time.perf_counter()

    if ext == ".pdf":
        pages = _extract_pdf(path, min_native_alnum=min_native_alnum, ocr_low_conf=ocr_low_conf)
    elif ext == ".xlsx":
        pages = _extract_xlsx(path)
    else:
        raise ValueError(f"Unsupported extension for extraction: {ext}")

    latency_ms = int((time.perf_counter() - t0) * 1000)
    ocr_count = sum(1 for p in pages if p.extraction_method == "pdf_ocr")
    any_review = any(p.needs_review for p in pages)

    return ExtractedDocument(
        filename=path.name,
        file_type=ext.lstrip("."),
        pages=pages,
        latency_ms=latency_ms,
        ocr_page_count=ocr_count,
        needs_review=any_review,
    )
