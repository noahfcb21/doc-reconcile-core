from pathlib import Path

from reportlab.lib.pagesizes import letter
from reportlab.pdfgen import canvas

from doc_reconcile.core.db import get_connection
from doc_reconcile.core.extract import extract_document
from doc_reconcile.core.ingest import ingest_document
from doc_reconcile.core.sample_gen import generate_starter_samples
from doc_reconcile.core.splitter import split_extracted_document
from doc_reconcile.core.triage import triage_document


def test_extract_native_owner_locked_xlsx_and_rotated_ocr(tmp_path: Path) -> None:
    samples = generate_starter_samples(out_dir=tmp_path)

    # 1. Native digital CoA
    coa_ext = extract_document(samples["coa_clean"])
    assert len(coa_ext.pages) == 1
    assert coa_ext.pages[0].extraction_method == "pdf_native"
    assert "BG-2026-0418" in coa_ext.pages[0].text

    # 2. Owner-locked readable PDF
    owner_ext = extract_document(samples["triage_owner_locked"])
    assert len(owner_ext.pages) == 1
    assert owner_ext.pages[0].extraction_method == "pdf_native"
    assert "Q-8841" in owner_ext.pages[0].text

    # 3. Spreadsheet quote (.xlsx)
    xlsx_ext = extract_document(samples["quote_xlsx_clean"])
    assert len(xlsx_ext.pages) == 1
    assert xlsx_ext.pages[0].extraction_method == "xlsx_openpyxl"
    assert "| EMT-075 |" in xlsx_ext.pages[0].tables_markdown[0]
    xlsx_segs = split_extracted_document(xlsx_ext)
    assert len(xlsx_segs) == 1
    assert xlsx_segs[0].detected_type == "QUOTE"

    # 4. Rotated image-only scan triggers Tesseract OCR fallback
    ocr_ext = extract_document(samples["coa_scanned_rotated"])
    assert ocr_ext.ocr_page_count == 1
    assert ocr_ext.pages[0].extraction_method == "pdf_ocr"
    assert ocr_ext.pages[0].ocr_confidence is not None
    assert ocr_ext.pages[0].ocr_confidence > 50.0
    assert "CERTIFICATE OF ANALYSIS" in ocr_ext.pages[0].text.upper()
    assert "BG-2026-0418" in ocr_ext.pages[0].text


def test_stage05_splits_mixed_bundle_and_persists_to_postgres(tmp_path: Path) -> None:
    samples = generate_starter_samples(out_dir=tmp_path)
    bundle_path = samples["bundle_mixed"]

    ing = ingest_document(bundle_path, actor="pytest")
    tri = triage_document(bundle_path, document_id=ing.document_id, actor="pytest")
    assert tri.status == "TRIAGED_OK"

    extracted = extract_document(bundle_path)
    segments = split_extracted_document(extracted, document_id=ing.document_id, actor="pytest")

    assert len(segments) == 3

    assert segments[0].detected_type == "QUOTE"
    assert (segments[0].page_start, segments[0].page_end) == (1, 2)
    assert segments[0].anchor_id == "Q-9012"
    assert segments[0].skip_extraction is False

    assert segments[1].detected_type == "COA"
    assert (segments[1].page_start, segments[1].page_end) == (3, 3)
    assert segments[1].anchor_id == "BG-2026-091"
    assert segments[1].skip_extraction is False

    assert segments[2].detected_type == "TERMS_AND_CONDITIONS"
    assert (segments[2].page_start, segments[2].page_end) == (4, 4)
    assert segments[2].skip_extraction is True

    with get_connection() as conn:
        status = conn.execute(
            "SELECT status FROM documents WHERE id = %s;",
            (ing.document_id,),
        ).fetchone()
        assert status == ("EXTRACTED",)

        seg_rows = conn.execute(
            """
            SELECT segment_index, page_start, page_end, detected_type
            FROM document_segments
            WHERE document_id = %s
            ORDER BY segment_index ASC;
            """,
            (ing.document_id,),
        ).fetchall()
        assert seg_rows == [
            (0, 1, 2, "QUOTE"),
            (1, 3, 3, "COA"),
            (2, 4, 4, "TERMS_AND_CONDITIONS"),
        ]

        events = conn.execute(
            "SELECT event_type FROM audit_events WHERE document_id = %s ORDER BY id ASC;",
            (ing.document_id,),
        ).fetchall()
        assert [e[0] for e in events] == [
            "DOCUMENT_INGESTED",
            "TRIAGE_PASSED",
            "SEGMENT_CREATED",
            "SEGMENT_CREATED",
            "SEGMENT_CREATED",
            "EXTRACTION_COMPLETED",
        ]


def test_stage05_splits_back_to_back_same_type_quotes_and_keeps_headerless_continuations(
    tmp_path: Path,
) -> None:
    pdf_path = tmp_path / "back_to_back_quotes.pdf"
    c = canvas.Canvas(str(pdf_path), pagesize=letter, invariant=1)
    _, h = letter

    # Page 1: Quote Q-100
    c.setFont("Helvetica-Bold", 12)
    c.drawString(54, h - 54, "VENDOR QUOTE — ALPHA SUPPLY")
    c.setFont("Helvetica", 10)
    c.drawString(54, h - 74, "Quote No: Q-100   Date: 2026-12-10")
    c.drawString(54, h - 94, "Item 1: Conduit 100 FT @ $0.90 = $90.00")
    c.showPage()

    # Page 2: Headerless continuation of Q-100
    c.setFont("Helvetica", 10)
    c.drawString(54, h - 54, "Item 2: Wire 500 FT @ $0.20 = $100.00")
    c.drawString(54, h - 74, "Subtotal: $190.00   Total: $190.00")
    c.showPage()

    # Page 3: Distinct second quote Q-200
    c.setFont("Helvetica-Bold", 12)
    c.drawString(54, h - 54, "VENDOR QUOTE — BETA SUPPLY")
    c.setFont("Helvetica", 10)
    c.drawString(54, h - 74, "Quote No: Q-200   Date: 2026-12-11")
    c.drawString(54, h - 94, "Item 1: Junction Box 20 EA @ $2.50 = $50.00")
    c.showPage()
    c.save()

    segs = split_extracted_document(extract_document(pdf_path))
    assert len(segs) == 2
    assert (segs[0].page_start, segs[0].page_end, segs[0].anchor_id) == (1, 2, "Q-100")
    assert (segs[1].page_start, segs[1].page_end, segs[1].anchor_id) == (3, 3, "Q-200")
