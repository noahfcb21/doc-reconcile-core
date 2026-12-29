import json
from datetime import date
from pathlib import Path

from doc_reconcile.adapters.llm_client import LLMClient
from doc_reconcile.core.extract import ExtractedPage
from doc_reconcile.core.golden_corpus import GOLDEN_REFERENCE_DATE, _write_pdf
from doc_reconcile.core.pipeline import run_pipeline
from doc_reconcile.core.splitter import DocumentSegment
from doc_reconcile.core.verify import check_numeric_spec, parse_iso_date
from doc_reconcile.profiles.coa_spec_verifier import (
    CoAExtraction,
    CoASpecVerifierProfile,
    CoATestResult,
)
from doc_reconcile.profiles.quote_normalizer import (
    QuoteExtraction,
    QuoteLineItem,
    QuoteNormalizerProfile,
    compare_quote_files,
)


def test_unicode_specs_strict_censored_bounds_and_real_world_dates() -> None:
    # Real Thermo Fisher CoA patterns: Unicode <=, >=, Greek mu, > 95%
    c_endo = check_numeric_spec("Endotoxin", "≤ 1.0 EU/mL", "0.05 EU/mL")
    assert c_endo.status == "PASS"

    c_prot = check_numeric_spec("Protein", "≥ 1.0 mg/mL", "1500 μg/mL")
    assert c_prot.status == "PASS"

    c_pur = check_numeric_spec("Purity", "> 95%", "> 95%")
    assert c_pur.status == "PASS"

    # Strict '<' vs '<=' at exact boundary MUST NOT silently pass
    c_ambig_hi = check_numeric_spec("Endotoxin", "< 0.05 EU/mL", "<= 0.05 EU/mL")
    assert c_ambig_hi.status == "NEEDS_REVIEW"
    assert c_ambig_hi.reason == "CENSORED_VALUE_AMBIGUOUS"

    c_ambig_lo = check_numeric_spec("Purity", "> 95%", ">= 95%")
    assert c_ambig_lo.status == "NEEDS_REVIEW"
    assert c_ambig_lo.reason == "CENSORED_VALUE_AMBIGUOUS"

    # Real-world CoA & vendor quote date formats
    assert parse_iso_date("11-Jun-2026") == date(2026, 6, 11)
    assert parse_iso_date("Dec 31, 2026") == date(2026, 12, 31)
    assert parse_iso_date("30-Sep-2028") == date(2028, 9, 30)
    assert parse_iso_date("12/31/26") == date(2026, 12, 31)


def test_null_citation_bypass_blocked_for_coa_and_quote() -> None:
    coa_seg = DocumentSegment(
        segment_index=1,
        detected_type="COA",
        page_start=1,
        page_end=1,
        segment_sha256="0" * 64,
        pages=[
            ExtractedPage(
                page_number=1,
                extraction_method="pdf_native",
                text="Lot: L-1 | pH 7.30 - 7.50 | 8.45",
            )
        ],
    )
    coa_ext = CoAExtraction(
        product_name="PBS",
        lot_number="L-1",
        release_date="2026-01-01",
        expiration_date="2028-01-01",
        qa_signoff="Dr. QA",
        test_results=[
            CoATestResult(
                parameter="pH",
                specification="7.30 - 7.50",
                measured_value="7.40",
                citation_page=None,
                citation_snippet=None,
            )
        ],
    )
    coa_out = CoASpecVerifierProfile().verify(coa_ext, coa_seg, reference_date=date(2026, 12, 20))
    assert coa_out.overall_status == "NEEDS_REVIEW"
    assert any(c.reason == "MISSING_CITATION" for c in coa_out.checks)

    quote_seg = DocumentSegment(
        segment_index=1,
        detected_type="QUOTE",
        page_start=1,
        page_end=1,
        segment_sha256="0" * 64,
        pages=[
            ExtractedPage(
                page_number=1,
                extraction_method="pdf_native",
                text="Quote Q-1 | EMT-1 | 10 FT | $2.00 | $20.00",
            )
        ],
    )
    quote_ext = QuoteExtraction(
        vendor_name="Apex",
        quote_number="Q-1",
        valid_until="2026-12-31",
        line_items=[
            QuoteLineItem(
                sku="EMT-1",
                description="Conduit",
                quantity="10",
                uom="FT",
                unit_price="$2.00",
                extended_price="$20.00",
                citation_page=None,
                citation_snippet=None,
            )
        ],
        subtotal="$20.00",
        tax="$0.00",
        total="$20.00",
    )
    q_out = QuoteNormalizerProfile().verify(quote_ext, quote_seg, reference_date=date(2026, 12, 20))
    assert q_out.overall_status == "NEEDS_REVIEW"
    assert any(c.reason == "MISSING_CITATION" for c in q_out.checks)


def test_coa_raw_text_omission_guard_catches_dropped_oos_row() -> None:
    seg = DocumentSegment(
        segment_index=1,
        detected_type="COA",
        page_start=1,
        page_end=1,
        segment_sha256="0" * 64,
        pages=[
            ExtractedPage(
                page_number=1,
                extraction_method="pdf_native",
                text=(
                    "CERTIFICATE OF ANALYSIS\n"
                    "Lot: BG-99 | Release: 2026-01-01 | Exp: 2028-01-01\n"
                    "pH | 7.30 - 7.50 | 7.40 | PASS\n"
                    "Sterility | No Growth | Growth Observed | FAIL (OOS)\n"
                ),
            )
        ],
    )
    # Simulated LLM omission: returns only the passing pH row and drops the FAIL/OOS row
    ext = CoAExtraction(
        product_name="Buffer",
        lot_number="BG-99",
        release_date="2026-01-01",
        expiration_date="2028-01-01",
        qa_signoff="Dr. QA",
        test_results=[
            CoATestResult(
                parameter="pH",
                specification="7.30 - 7.50",
                measured_value="7.40",
                citation_page=1,
                citation_snippet="7.40",
            )
        ],
    )
    out = CoASpecVerifierProfile().verify(ext, seg, reference_date=date(2026, 12, 20))
    assert out.overall_status == "NEEDS_REVIEW"
    assert any(c.reason == "RAW_TEXT_OOS_SIGNAL_WITHOUT_FAIL" for c in out.checks)


def test_same_vendor_revision_disambiguation_and_bid_caveats(tmp_path: Path) -> None:
    q_rev1 = _write_pdf(
        tmp_path / "rexel_rev1.pdf",
        [
            [
                "VENDOR QUOTE — REXEL ELECTRIC",
                "Quote No: RX-100   Valid Until: Dec 31, 2026   F.O.B. Shipping Point",
                "EMT-075 | 3/4 in EMT Conduit | 100 | FT | $0.95 | $95.00",
                "Subtotal: $95.00   Total: $95.00",
                "Deductive Alt 1: Subject to change at time of shipment. Pre-pay and Add.",
            ]
        ],
    )
    q_rev2 = _write_pdf(
        tmp_path / "rexel_rev2.pdf",
        [
            [
                "VENDOR QUOTE — REXEL ELECTRIC",
                "Quote No: RX-100-R2   Valid Until: Dec 31, 2026   FOB: Destination",
                "EMT-075 | 3/4 in EMT Conduit | 100 | FT | $0.88 | $88.00",
                "Subtotal: $88.00   Total: $88.00",
            ]
        ],
    )

    payloads = [
        {
            "vendor_name": "REXEL ELECTRIC",
            "quote_number": "RX-100",
            "valid_until": "Dec 31, 2026",
            "fob_terms": "F.O.B. Shipping Point",
            "line_items": [
                {
                    "sku": "EMT-075",
                    "description": "3/4 in EMT Conduit",
                    "quantity": "100",
                    "uom": "FT",
                    "unit_price": "$0.95",
                    "extended_price": "$95.00",
                    "citation_page": 1,
                    "citation_snippet": "EMT-075",
                }
            ],
            "subtotal": "$95.00",
            "tax": "$0.00",
            "total": "$95.00",
            "exclusions_and_notes": ["Deductive Alt 1: Pre-pay and Add."],
            "citations": [{"page": 1, "snippet": "RX-100"}],
        },
        {
            "vendor_name": "REXEL ELECTRIC",
            "quote_number": "RX-100-R2",
            "valid_until": "Dec 31, 2026",
            "fob_terms": "Destination",
            "line_items": [
                {
                    "sku": "EMT-075",
                    "description": "3/4 in EMT Conduit",
                    "quantity": "100",
                    "uom": "FT",
                    "unit_price": "$0.88",
                    "extended_price": "$88.00",
                    "citation_page": 1,
                    "citation_snippet": "EMT-075",
                }
            ],
            "subtotal": "$88.00",
            "tax": "$0.00",
            "total": "$88.00",
            "exclusions_and_notes": [],
            "citations": [{"page": 1, "snippet": "RX-100-R2"}],
        },
    ]
    idx = 0

    def stub(_msgs: list[dict[str, str]], _mid: str) -> tuple[str, int, int]:
        nonlocal idx
        out = payloads[idx]
        idx += 1
        return json.dumps(out), 90, 60

    client = LLMClient(cache_dir=tmp_path / "cmp_cache", completion_fn=stub)
    cmp = compare_quote_files(
        [q_rev1, q_rev2],
        output_path=tmp_path / "rev_compare.xlsx",
        llm_client=client,
        reference_date=GOLDEN_REFERENCE_DATE,
    )
    assert len(cmp.vendors) == 2
    assert len(set(cmp.vendors)) == 2
    assert cmp.rows[0].lowest_vendor == "REXEL ELECTRIC (rexel_rev2)"

    # Verify rev1 individually caught FOB_ORIGIN, SURCHARGE_OR_FEE (Pre-pay and Add), and BID_CAVEAT
    idx = 0
    r1 = run_pipeline(
        q_rev1,
        profile="quote_normalizer",
        actor="pytest",
        llm_client=client,
        reference_date=GOLDEN_REFERENCE_DATE,
    )
    reasons = {c.reason for e in r1.extractions for c in e.checks}
    assert {"FOB_ORIGIN", "SURCHARGE_OR_FEE", "BID_CAVEAT"}.issubset(reasons)


def test_real_world_coa_pua_month_dates_and_splitter_tc_guard() -> None:
    from doc_reconcile.core.extract import ExtractedDocument
    from doc_reconcile.core.splitter import split_extracted_document
    from doc_reconcile.core.verify import verify_citation_in_text

    # Month-only GMP expiration date resolves to end-of-month
    assert parse_iso_date("2023-06") == date(2023, 6, 30)
    assert parse_iso_date("Jun 2028") == date(2028, 6, 30)

    # Legacy PDF Symbol-font PUA glyphs + osmolality + zero-bounded < LOD range
    assert check_numeric_spec("HPLC Purity", "\uf0b3 99%", "100%").status == "PASS"
    assert check_numeric_spec("Osmolality", "280 - 320 mOsm/kg", "302 mOsm/kg").status == "PASS"
    assert check_numeric_spec("Endotoxin", "0.00 - 0.50 EU/mL", "<0.10 EU/mL").status == "PASS"
    assert (
        check_numeric_spec("Endotoxin", "0.00 - 0.50 EU/mL", "<0.80 EU/mL").status
        == "NEEDS_REVIEW"
    )
    assert verify_citation_in_text(
        "<= 1.0 EU/ml",
        "\uf0b7 \uf0a3 1.0 EU/ml (sensitivity level <= 0.06 EU/ml)",
    )

    # UNKNOWN pages followed by TERMS & CONDITIONS must split, never skip the pricing pages
    doc = ExtractedDocument(
        filename="pco_bundle.pdf",
        file_type="pdf",
        latency_ms=10,
        ocr_page_count=0,
        needs_review=False,
        pages=[
            ExtractedPage(
                page_number=1,
                extraction_method="pdf_native",
                text="Eaton Equipment Summary\nItem 1: Panelboard $12,000",
            ),
            ExtractedPage(
                page_number=2,
                extraction_method="pdf_native",
                text="TERMS & CONDITIONS SUMMARY\n1. Payment Net 30.",
            ),
        ],
    )
    segs = split_extracted_document(doc)
    assert len(segs) == 2
    assert segs[0].detected_type == "UNKNOWN"
    assert segs[0].skip_extraction is False
    assert segs[1].detected_type == "TERMS_AND_CONDITIONS"
    assert segs[1].skip_extraction is True


def test_shared_unit_guard_table_citations_and_cli_flags() -> None:
    import argparse

    from doc_reconcile.cli import _add_llm_override_args, _build_llm_client
    from doc_reconcile.core.verify import verify_citation_in_text

    # Separate Units column passes when both blank or when spec is blank & measured matches
    assert (
        check_numeric_spec("Osmolality", "280 - 320", "302", shared_unit="mOsm/kg").status
        == "PASS"
    )
    assert (
        check_numeric_spec("Osmolality", "280 - 320", "302 mOsm/kg", shared_unit="mOsm/kg").status
        == "PASS"
    )
    assert (
        check_numeric_spec("Endotoxin", "0.00 - 0.50", "<0.10 EU/mL", shared_unit="EU/mL").status
        == "PASS"
    )
    # Must NOT backfill missing measured unit when spec already has an inline unit
    bad = check_numeric_spec("Endotoxin", "< 0.05 EU/mL", "0.012", shared_unit="EU/mL")
    assert bad.status == "NEEDS_REVIEW"
    assert bad.reason == "MEASURED_UNIT_MISSING"

    # Table-pipe citation grounding matches adjacent cells without enabling fabricated values
    table_md = "| Endodeoxyribonuclease | None Detected | Pass |"
    assert verify_citation_in_text("Endodeoxyribonuclease None Detected Pass", table_md)
    assert not verify_citation_in_text("Endodeoxyribonuclease 7.40 Pass", table_md)

    # CLI override builder returns None when unset and configured LLMClient when set
    p = argparse.ArgumentParser()
    _add_llm_override_args(p)
    assert _build_llm_client(p.parse_args([])) is None
    client = _build_llm_client(
        p.parse_args(
            [
                "--model-profile",
                "local",
                "--model",
                "qwen2.5-coder:7b",
                "--base-url",
                "http://127.0.0.1:8085/v1",
                "--reasoning-effort",
                "none",
                "--no-cache",
                "--timeout",
                "90",
            ]
        )
    )
    assert client is not None
    assert client.model_id == "qwen2.5-coder:7b"
    assert client.reasoning_effort == "none"
    assert client.default_use_cache is False
    assert client.timeout_seconds == 90.0


def test_llm_client_length_truncation_retries_cleanly_with_higher_max_tokens(
    tmp_path: Path,
) -> None:
    from pydantic import BaseModel

    class _Item(BaseModel):
        val: str

    client = LLMClient(cache_dir=tmp_path / "len_cache", max_tokens=2048)
    calls: list[tuple[int, int | None]] = []

    def fake_call(
        messages: list[dict[str, str]],
        _model_id: str,
        max_tokens: int | None = None,
    ) -> tuple[str, int, int]:
        calls.append((len(messages), max_tokens))
        if len(calls) == 1:
            client._last_finish_reason = "length"
            return '{"val": "cut_off_mid_string', 500, 2048
        client._last_finish_reason = "stop"
        return '{"val": "complete"}', 540, 20

    client._call_provider = fake_call  # type: ignore[method-assign]
    res = client.extract_structured(
        segment_text="quote text",
        segment_sha256="len123",
        system_prompt="Extract",
        response_model=_Item,
        max_attempts=2,
        use_cache=False,
    )
    assert res.parsed.val == "complete"
    assert res.attempts == 2
    # Attempt 2 must double max_tokens and NOT append the truncated assistant output (3 msgs, not 4)
    assert calls == [(2, 2048), (3, 4096)]


def test_relative_quote_expiration_and_accubid_per_c_m_pricing() -> None:
    from doc_reconcile.core.verify import check_line_item_math, check_not_expired

    # Relative expiration resolves against quote_date and fails if expired
    exp_fail = check_not_expired(
        "30 days from proposal date",
        reference_date=date(2026, 12, 23),
        base_date_raw="03/06/25",
    )
    assert exp_fail.status == "FAIL"
    assert exp_fail.reason == "EXPIRED"
    assert exp_fail.actual == "2025-04-05"

    exp_pass = check_not_expired(
        "QUOTATION VALID FOR 30 DAYS",
        reference_date=date(2026, 12, 20),
        base_date_raw="12/01/2026",
    )
    assert exp_pass.status == "PASS"
    assert exp_pass.actual == "2026-12-31"

    # Business days must stay NEEDS_REVIEW (never silently treated as calendar days)
    exp_biz = check_not_expired(
        "30 business days from quote date",
        reference_date=date(2026, 12, 20),
        base_date_raw="12/01/2026",
    )
    assert exp_biz.status == "NEEDS_REVIEW"

    # Explicit Accubid Net PriceU (/C, /M, /E) passes deterministically
    c_ok = check_line_item_math("clamp", "17", "727.17C", "123.62")
    assert c_ok.status == "PASS"
    m_ok = check_line_item_math("wire", "540", "466.66", "252.00", price_unit="M")
    assert m_ok.status == "PASS"
    neg_ok = check_line_item_math("deduct", "-150", "1,430.47C", "-2,145.70")
    assert neg_ok.status == "PASS"

    # Ambiguous uom='C' with no price_unit routes exact /100 match to NEEDS_REVIEW (not silent PASS)
    ambig = check_line_item_math("clamp_ambig", "17", "727.17", "123.62", uom="C")
    assert ambig.status == "NEEDS_REVIEW"
    assert ambig.reason == "AMBIGUOUS_PER_C_OR_M_PRICING"

    # Genuine math error on C-denominated quote MUST remain hard FAIL
    err = check_line_item_math("conduit_err", "2", "$82.00", "$184.00", uom="C")
    assert err.status == "FAIL"
    assert err.reason == "LINE_MATH_MISMATCH"


def test_page_level_numeric_grounding_blocks_borrowing_and_sign_flips() -> None:
    from doc_reconcile.core.verify import extract_numeric_tokens, verify_numeric_in_text

    # Anti-borrowing: fabricated plug row ($50.00) must NOT match $150.00 or $200.00
    quote_page = (
        "BRK-20 | 20A Circuit Breaker | 10 | EA | $15.00 | $150.00\n"
        "Subtotal: $200.00 Tax: $12.00 Total: $212.00"
    )
    assert verify_numeric_in_text("$150.00", quote_page) is True
    assert verify_numeric_in_text("$50.00", quote_page) is False

    # Alphanumeric SKU digits & thousands substrings must NOT ground fabricated prices
    assert verify_numeric_in_text("48", "Alternate Option (V48M28T2216, T-1 N3R)") is False
    assert verify_numeric_in_text("250", "Total: $1,250.00") is False

    # Sign flips must fail; accounting negatives & Accubid /C /M /E suffixes must pass
    assert verify_numeric_in_text("150.00", "Credit: ($150.00)") is False
    assert verify_numeric_in_text("-150.00", "Charge: $150.00") is False
    assert verify_numeric_in_text("-33000.00", "DEDUCT ($33,000.00) TO CHANGE XFMR") is True
    assert verify_numeric_in_text("-2,145.70", "CONDUIT -150 1,430.47C -2,145.70") is True
    assert verify_numeric_in_text("727.17C", 'STRUT CLAMP 17 727.17C 123.62') is True
    assert verify_numeric_in_text("150.00", "400A DISCO SWITCH 1 150.00E 150.00") is True

    # Prose counts like (1) stay positive; range dashes do not invert upper bounds
    assert verify_numeric_in_text("1", "Add (1) 400A, 600V fused disconnect switch") is True
    assert verify_numeric_in_text("1.05", "Molarity | 0.95 - 1.05 M") is True
    assert verify_numeric_in_text("7.40", "pH | 7.30 - 7.50 | 7.95") is False

    # Censored LOD, scientific notation, qualitative strings, and pre-extracted token cache
    coa_page = "Endotoxin | < 0.05 EU/mL | < .05 EU/mL\nImpurity | < 0.05 | 0.015\nClear"
    toks = extract_numeric_tokens(coa_page)
    assert verify_numeric_in_text("< 0.05 EU/mL", None, page_tokens=toks) is True
    assert verify_numeric_in_text("1.5e-2", None, page_tokens=toks) is True
    assert verify_numeric_in_text("Passes", coa_page) is True


def test_citation_borrowing_blocked_in_coa_and_quote_profiles() -> None:
    from doc_reconcile.core.verify import verify_numeric_in_text

    # SKU-hyphen digit must not leak (BRK-20 cannot ground $20.00)
    assert verify_numeric_in_text("$20.00", "BRK-20 | Breaker | 10 | EA | $15.00 | $150.00") is False

    # Attack 1 (Quote): LLM invents 1 x $50.00 plug row while borrowing real Subtotal citation
    quote_page = ExtractedPage(
        page_number=1,
        extraction_method="native_pdf",
        text=(
            "VENDOR QUOTE - POTOMAC ELECTRIC\n"
            "Quote No: PE-3100 Valid Until: 2026-12-31 FOB: Destination\n"
            "BRK-20 | Circuit Breaker | 10 | EA | $15.00 | $150.00\n"
            "Subtotal: $200.00 Tax: $12.00 Total: $212.00"
        ),
    )
    q_seg = DocumentSegment(
        segment_index=0,
        detected_type="QUOTE",
        page_start=1,
        page_end=1,
        segment_sha256="q_borrow_sha",
        pages=[quote_page],
    )
    q_ext = QuoteExtraction(
        vendor_name="POTOMAC ELECTRIC",
        quote_number="PE-3100",
        valid_until="2026-12-31",
        fob_terms="Destination",
        subtotal="$200.00",
        tax="$12.00",
        total="$212.00",
        line_items=[
            QuoteLineItem(
                sku="BRK-20",
                description="Circuit Breaker",
                quantity="10",
                uom="EA",
                unit_price="$15.00",
                extended_price="$150.00",
                citation_page=1,
                citation_snippet="BRK-20",
            ),
            QuoteLineItem(
                sku=None,
                description="Fabricated plug row",
                quantity="1",
                uom="EA",
                unit_price="$50.00",
                extended_price="$50.00",
                citation_page=1,
                citation_snippet="Subtotal: $200.00 Tax: $12.00 Total: $212.00",
            ),
        ],
    )
    q_out = QuoteNormalizerProfile().verify(q_ext, q_seg, reference_date=date(2026, 12, 20))
    assert q_out.overall_status == "NEEDS_REVIEW"
    plug_chk = next(c for c in q_out.checks if c.check_name == "line_math:row_2")
    assert plug_chk.status == "NEEDS_REVIEW"
    assert plug_chk.reason == "UNGROUNDED_NUMERIC"

    # Attack 2 (CoA): LLM forges in-spec pH 7.40 on an OOS 7.95 lot while citing real row prefix
    coa_page = ExtractedPage(
        page_number=1,
        extraction_method="native_pdf",
        text=(
            "Certificate of Analysis\n"
            "Product: Buffer Lot: L-99 Release: 2026-01-01 Expiration: 2028-01-01\n"
            "pH | 7.30 - 7.50 | 7.95\n"
            "QA Sign-Off: Dr. K. Patel"
        ),
    )
    c_seg = DocumentSegment(
        segment_index=0,
        detected_type="COA",
        page_start=1,
        page_end=1,
        segment_sha256="c_borrow_sha",
        pages=[coa_page],
    )
    c_ext = CoAExtraction(
        product_name="Buffer",
        lot_number="L-99",
        release_date="2026-01-01",
        expiration_date="2028-01-01",
        qa_signoff="Dr. K. Patel",
        test_results=[
            CoATestResult(
                parameter="pH",
                specification="7.30 - 7.50",
                measured_value="7.40",
                citation_page=1,
                citation_snippet="pH | 7.30 - 7.50",
            )
        ],
    )
    c_out = CoASpecVerifierProfile().verify(c_ext, c_seg, reference_date=date(2026, 12, 20))
    assert c_out.overall_status == "NEEDS_REVIEW"
    ph_chk = next(c for c in c_out.checks if c.check_name == "spec:pH")
    assert ph_chk.status == "NEEDS_REVIEW"
    assert ph_chk.reason == "UNGROUNDED_NUMERIC"

    # Attack 3 (Quote header forgery): LLM alters subtotal/total to hide $50 subtotal drift
    forged_hdr = QuoteExtraction(
        vendor_name="POTOMAC ELECTRIC",
        quote_number="PE-3100",
        valid_until="2026-12-31",
        fob_terms="Destination",
        subtotal="$150.00",
        tax="$12.00",
        total="$162.00",
        line_items=[
            QuoteLineItem(
                sku="BRK-20",
                description="Circuit Breaker",
                quantity="10",
                uom="EA",
                unit_price="$15.00",
                extended_price="$150.00",
                citation_page=1,
                citation_snippet="BRK-20",
            ),
        ],
    )
    hdr_out = QuoteNormalizerProfile().verify(forged_hdr, q_seg, reference_date=date(2026, 12, 20))
    assert hdr_out.overall_status == "NEEDS_REVIEW"
    gt_chk = next(c for c in hdr_out.checks if c.check_name == "quote_grand_total")
    assert gt_chk.status == "NEEDS_REVIEW"
    assert gt_chk.reason == "UNGROUNDED_NUMERIC"


def test_ungrounded_price_unit_c_not_divided_by_100() -> None:
    # Even if an LLM puts UOM 'C' into price_unit on a quote containing '90C' wire ratings,
    # the verifier must not divide $82.00 by 100 when '82.00C' or 'PriceU' is absent.
    page = ExtractedPage(
        page_number=1,
        extraction_method="native_pdf",
        text=(
            "QUOTATION - MID-ATLANTIC WHOLESALE\n"
            "Quote Ref: MAW-44210 Date: 2026-11-14 Valid Until: 2026-12-31\n"
            "CON-75 | 0.75in THHN 90C Conduit (100ft) | 2 | C | $82.00 | $184.00\n"
            "JB-400 | 4x4 Junction Box | 50 | EA | $2.25 | $112.50\n"
            "Subtotal: $296.50 Tax: $17.79 Total: $314.29"
        ),
    )
    seg = DocumentSegment(
        segment_index=0,
        detected_type="QUOTE",
        page_start=1,
        page_end=1,
        segment_sha256="q3_price_unit_guard_sha",
        pages=[page],
    )
    ext = QuoteExtraction(
        vendor_name="MID-ATLANTIC WHOLESALE",
        quote_number="MAW-44210",
        quote_date="2026-11-14",
        valid_until="2026-12-31",
        subtotal="$296.50",
        tax="$17.79",
        total="$314.29",
        line_items=[
            QuoteLineItem(
                sku="CON-75",
                description="0.75in THHN 90C Conduit (100ft)",
                quantity="2",
                uom=None,
                price_unit="C",
                unit_price="$82.00",
                extended_price="$184.00",
                citation_page=1,
                citation_snippet="CON-75",
            ),
            QuoteLineItem(
                sku="JB-400",
                description="4x4 Junction Box",
                quantity="50",
                uom="EA",
                price_unit=None,
                unit_price="$2.25",
                extended_price="$112.50",
                citation_page=1,
                citation_snippet="JB-400",
            ),
        ],
    )
    out = QuoteNormalizerProfile().verify(ext, seg, reference_date=date(2026, 12, 20))
    assert out.overall_status == "FAIL"
    con_chk = next(c for c in out.checks if c.check_name == "line_math:CON-75")
    sub_chk = next(c for c in out.checks if c.check_name == "quote_subtotal")
    assert con_chk.expected == "164.00"
    assert con_chk.actual == "184.00"
    assert sub_chk.expected == "276.50"
    assert sub_chk.actual == "296.50"


def test_triage_rejects_renamed_zip_and_spoofed_xlsx_header(tmp_path: Path) -> None:
    import struct
    from zipfile import ZIP_DEFLATED, ZipFile

    from doc_reconcile.core.triage import triage_document

    # 1. Plain ZIP renamed to .xlsx lacks [Content_Types].xml (previously uncaught KeyError)
    fake_xlsx = tmp_path / "renamed.xlsx"
    with ZipFile(fake_xlsx, "w", compression=ZIP_DEFLATED) as zf:
        zf.writestr("notes.txt", b"not a workbook")
    res_fake = triage_document(fake_xlsx)
    assert res_fake.status == "MANUAL_REVIEW"
    assert res_fake.reason == "CORRUPT_XLSX"

    # 2. Spoofed uncompressed size header caught during bounded stream verification
    spoof_path = tmp_path / "spoofed_header.xlsx"
    with ZipFile(spoof_path, "w", compression=ZIP_DEFLATED) as zf:
        zf.writestr("[Content_Types].xml", b"<Types/>")
        zf.writestr("xl/worksheets/sheet1.xml", b"A" * 50_000)
    raw = bytearray(spoof_path.read_bytes())
    target = b"xl/worksheets/sheet1.xml"
    lfh = raw.find(target) - 30
    cdh = raw.find(target, lfh + 31) - 46
    struct.pack_into("<I", raw, lfh + 22, 100)
    struct.pack_into("<I", raw, cdh + 24, 100)
    spoof_path.write_bytes(raw)
    res_spoof = triage_document(spoof_path, max_xlsx_uncompressed_bytes=10_000)
    assert res_spoof.status == "MANUAL_REVIEW"
    assert res_spoof.reason in ("CORRUPT_XLSX", "XLSX_ZIP_BOMB_RISK")


def test_llm_client_recovers_from_corrupt_cache_file(tmp_path: Path) -> None:
    import json

    from pydantic import BaseModel

    from doc_reconcile.adapters.llm_client import LLMClient, _compute_cache_key

    class _Mini(BaseModel):
        answer: str

    calls = 0

    def stub(_messages: list[dict[str, str]], _model_id: str) -> tuple[str, int, int]:
        nonlocal calls
        calls += 1
        return json.dumps({"answer": "recovered"}), 10, 5

    cache_dir = tmp_path / "llm_cache"
    client = LLMClient(profile="local", cache_dir=cache_dir, completion_fn=stub)
    key = _compute_cache_key(
        "seg_corrupt_sha", "sys", _Mini.model_json_schema(), client.model_id
    )
    cache_dir.mkdir(parents=True, exist_ok=True)
    (cache_dir / f"{key}.json").write_text("{corrupt json", encoding="utf-8")

    res = client.extract_structured(
        segment_text="hello",
        segment_sha256="seg_corrupt_sha",
        system_prompt="sys",
        response_model=_Mini,
    )
    assert res.cache_hit is False
    assert res.parsed.answer == "recovered"
    assert calls == 1


def test_llm_client_tolerates_read_only_cache_dir(tmp_path: Path) -> None:
    import json

    from pydantic import BaseModel

    from doc_reconcile.adapters.llm_client import LLMClient, _compute_cache_key

    class _Mini(BaseModel):
        answer: str

    calls = 0

    def stub(_messages: list[dict[str, str]], _model_id: str) -> tuple[str, int, int]:
        nonlocal calls
        calls += 1
        return json.dumps({"answer": "recovered_ro"}), 10, 5

    cache_dir = tmp_path / "llm_cache_ro"
    client = LLMClient(profile="local", cache_dir=cache_dir, completion_fn=stub)
    key = _compute_cache_key(
        "seg_ro_sha", "sys", _Mini.model_json_schema(), client.model_id, client.reasoning_effort
    )
    cache_dir.mkdir(parents=True, exist_ok=True)
    corrupt_file = cache_dir / f"{key}.json"
    corrupt_file.write_text("{corrupt json", encoding="utf-8")

    cache_dir.chmod(0o500)
    try:
        res = client.extract_structured(
            segment_text="hello",
            segment_sha256="seg_ro_sha",
            system_prompt="sys",
            response_model=_Mini,
        )
        assert res.parsed.answer == "recovered_ro"
        assert res.cache_hit is False
        assert calls == 1
        assert corrupt_file.is_file()
    finally:
        cache_dir.chmod(0o700)
