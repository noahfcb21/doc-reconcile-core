from pathlib import Path
from uuid import uuid4
from zipfile import ZIP_DEFLATED, ZipFile

import pytest

from doc_reconcile.core.db import get_connection
from doc_reconcile.core.ingest import ingest_document
from doc_reconcile.core.sample_gen import generate_starter_samples
from doc_reconcile.core.triage import triage_document


def test_generate_and_triage_valid_samples(tmp_path: Path) -> None:
    samples = generate_starter_samples(out_dir=tmp_path)
    assert len(samples) == 11

    for key in (
        "coa_clean",
        "coa_oos",
        "coa_scanned_rotated",
        "quote_clean",
        "quote_math_error",
        "quote_xlsx_clean",
    ):
        res = triage_document(samples[key], actor="pytest")
        assert res.status == "TRIAGED_OK"
        assert res.page_count == 1
        assert res.was_owner_encrypted is False

    owner_res = triage_document(samples["triage_owner_locked"], actor="pytest")
    assert owner_res.status == "TRIAGED_OK"
    assert owner_res.page_count == 1
    assert owner_res.was_owner_encrypted is True

    bundle_res = triage_document(samples["bundle_mixed"], actor="pytest")
    assert bundle_res.status == "TRIAGED_OK"
    assert bundle_res.page_count == 4

    page_cap_res = triage_document(samples["bundle_mixed"], actor="pytest", max_pages=2)
    assert page_cap_res.status == "MANUAL_REVIEW"
    assert page_cap_res.reason == "PAGE_LIMIT_EXCEEDED"


def test_triage_rejects_bad_pdfs_xlsx_zip_bombs_and_missing_doc(tmp_path: Path) -> None:
    samples = generate_starter_samples(out_dir=tmp_path)

    ing = ingest_document(samples["triage_encrypted"], actor="pytest")
    enc_res = triage_document(
        samples["triage_encrypted"], document_id=ing.document_id, actor="pytest"
    )
    assert enc_res.status == "MANUAL_REVIEW"
    assert enc_res.reason == "ENCRYPTED_PDF"

    with get_connection() as conn:
        doc_status = conn.execute(
            "SELECT status FROM documents WHERE id = %s;",
            (ing.document_id,),
        ).fetchone()
        assert doc_status == ("MANUAL_REVIEW",)
        events = conn.execute(
            "SELECT event_type FROM audit_events WHERE document_id = %s ORDER BY id ASC;",
            (ing.document_id,),
        ).fetchall()
        assert events[-1] == ("TRIAGE_MANUAL_REVIEW",)

    assert triage_document(samples["triage_corrupt"]).reason == "CORRUPT_PDF"
    assert triage_document(samples["triage_spoofed"]).reason == "INVALID_PDF_MAGIC"
    assert triage_document(samples["quote_clean"], max_bytes=100).reason == "FILE_TOO_LARGE"

    bad_ext = tmp_path / "notes.txt"
    bad_ext.write_text("plain text", encoding="utf-8")
    assert triage_document(bad_ext).reason == "UNSUPPORTED_FORMAT"

    spoofed_xlsx = tmp_path / "spoofed.xlsx"
    spoofed_xlsx.write_text("not a zip", encoding="utf-8")
    assert triage_document(spoofed_xlsx).reason == "INVALID_XLSX_MAGIC"

    zip_bomb_xlsx = tmp_path / "bomb.xlsx"
    with ZipFile(zip_bomb_xlsx, "w", compression=ZIP_DEFLATED) as zf:
        zf.writestr("xl/sheet1.xml", b"0" * 500_000)
    bomb_res = triage_document(zip_bomb_xlsx, max_xlsx_uncompressed_bytes=100_000)
    assert bomb_res.status == "MANUAL_REVIEW"
    assert bomb_res.reason == "XLSX_ZIP_BOMB_RISK"

    with pytest.raises(LookupError, match="not found"):
        triage_document(samples["quote_clean"], document_id=uuid4(), actor="pytest")
