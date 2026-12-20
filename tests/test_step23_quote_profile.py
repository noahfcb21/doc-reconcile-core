import json
from datetime import date
from pathlib import Path

from openpyxl import load_workbook

from doc_reconcile.adapters.llm_client import LLMClient
from doc_reconcile.core.pipeline import run_pipeline
from doc_reconcile.core.sample_gen import generate_starter_samples
from doc_reconcile.profiles.quote_normalizer import compare_quote_files


def _vendor_a_payload() -> dict[str, object]:
    return {
        "vendor_name": "APEX INDUSTRIAL SUPPLY",
        "quote_number": "Q-8841",
        "quote_date": "2026-11-12",
        "valid_until": "2026-12-31",
        "lead_time": "5 Business Days",
        "fob_terms": "Destination",
        "currency": "USD",
        "line_items": [
            {
                "sku": "EMT-075",
                "description": "3/4 in EMT Conduit 10ft",
                "quantity": "200",
                "uom": "FT",
                "unit_price": "$0.85",
                "extended_price": "$170.00",
                "citation_page": 1,
                "citation_snippet": "EMT-075",
            },
            {
                "sku": "THHN-12",
                "description": "12 AWG Copper Wire 500ft",
                "quantity": "4",
                "uom": "RL",
                "unit_price": "$92.50",
                "extended_price": "$370.00",
                "citation_page": 1,
                "citation_snippet": "THHN-12",
            },
            {
                "sku": "BOX-4SQ",
                "description": "4in Square Steel Box 2-1/8",
                "quantity": "50",
                "uom": "EA",
                "unit_price": "$2.40",
                "extended_price": "$120.00",
                "citation_page": 1,
                "citation_snippet": "BOX-4SQ",
            },
        ],
        "subtotal": "$660.00",
        "tax": "$39.60",
        "shipping": None,
        "total": "$699.60",
        "exclusions_and_notes": [],
        "citations": [{"page": 1, "snippet": "Quote No: Q-8841"}],
    }


def _vendor_b_payload() -> dict[str, object]:
    return {
        "vendor_name": "MID-ATLANTIC WHOLESALE DIST.",
        "quote_number": "MAW-44210",
        "quote_date": "2026-11-14",
        "valid_until": None,
        "lead_time": "10-14 Business Days",
        "fob_terms": "Origin",
        "currency": "USD",
        "line_items": [
            {
                "sku": "CON-75",
                "description": "0.75in Conduit Steel (100ft)",
                "quantity": "2",
                "uom": "C",
                "unit_price": "$82.00",
                "extended_price": "$184.00",
                "citation_page": 1,
                "citation_snippet": "CON-75",
            },
            {
                "sku": "WR-12C",
                "description": "#12 THHN Stranded Spool",
                "quantity": "4",
                "uom": "EA",
                "unit_price": "$90.00",
                "extended_price": "$360.00",
                "citation_page": 1,
                "citation_snippet": "WR-12C",
            },
            {
                "sku": "JB-400",
                "description": "4x4 Junction Box Deep",
                "quantity": "50",
                "uom": "EA",
                "unit_price": "$2.25",
                "extended_price": "$112.50",
                "citation_page": 1,
                "citation_snippet": "JB-400",
            },
        ],
        "subtotal": "$656.50",
        "tax": "$39.39",
        "shipping": None,
        "total": "$695.89",
        "exclusions_and_notes": [
            "Excludes liftgate delivery ($145) and 4% copper surcharge."
        ],
        "citations": [{"page": 1, "snippet": "Quote Ref: MAW-44210"}],
    }


def _vendor_c_xlsx_payload() -> dict[str, object]:
    return {
        "vendor_name": "CHESAPEAKE SUPPLY XLSX",
        "quote_number": "CS-771",
        "quote_date": "2026-11-15",
        "valid_until": "2026-12-31",
        "lead_time": "3 Business Days",
        "fob_terms": "Destination",
        "currency": "USD",
        "line_items": [
            {
                "sku": "EMT-075",
                "description": "3/4 in EMT Conduit 10ft",
                "quantity": "200",
                "uom": "FT",
                "unit_price": "0.88",
                "extended_price": "176.00",
                "citation_page": 1,
                "citation_snippet": "EMT-075",
            },
            {
                "sku": "THHN-12",
                "description": "12 AWG Copper Wire 500ft",
                "quantity": "4",
                "uom": "RL",
                "unit_price": "91.00",
                "extended_price": "364.00",
                "citation_page": 1,
                "citation_snippet": "THHN-12",
            },
            {
                "sku": "BOX-4SQ",
                "description": "4in Square Steel Box 2-1/8",
                "quantity": "50",
                "uom": "EA",
                "unit_price": "2.30",
                "extended_price": "115.00",
                "citation_page": 1,
                "citation_snippet": "BOX-4SQ",
            },
        ],
        "subtotal": "655.00",
        "tax": "0.00",
        "shipping": None,
        "total": "655.00",
        "exclusions_and_notes": [],
        "citations": [{"page": 1, "snippet": "EMT-075"}],
    }


def _dispatch_stub(
    messages: list[dict[str, str]], _model_id: str
) -> tuple[str, int, int]:
    user_msg = messages[-1]["content"]
    if "Q-8841" in user_msg:
        return json.dumps(_vendor_a_payload()), 120, 90
    if "MAW-44210" in user_msg:
        return json.dumps(_vendor_b_payload()), 130, 95
    return json.dumps(_vendor_c_xlsx_payload()), 110, 80


def test_quote_profile_verifies_clean_and_catches_math_and_exclusions(
    tmp_path: Path,
) -> None:
    samples = generate_starter_samples(out_dir=tmp_path)
    client = LLMClient(cache_dir=tmp_path / "cache", completion_fn=_dispatch_stub)

    clean_res = run_pipeline(
        samples["quote_clean"],
        profile="quote_normalizer",
        actor="pytest",
        llm_client=client,
        reference_date=date(2026, 12, 20),
    )
    assert clean_res.status == "PROCESSED"
    assert clean_res.extractions[0].verification_status == "PASS"

    bad_res = run_pipeline(
        samples["quote_math_error"],
        profile="quote_normalizer",
        actor="pytest",
        llm_client=client,
        reference_date=date(2026, 12, 20),
    )
    assert bad_res.status == "PROCESSED_FAIL"
    by_name = {c.check_name: c for c in bad_res.extractions[0].checks}
    assert by_name["line_math:CON-75"].status == "FAIL"
    assert by_name["line_math:CON-75"].delta == "20.00"
    assert by_name["quote_subtotal"].status == "FAIL"
    assert by_name["quote_subtotal"].expected == "636.50"
    assert by_name["quote_valid_until"].status == "NEEDS_REVIEW"

    exclusion_reasons = {
        c.reason for c in bad_res.extractions[0].checks if c.check_name.startswith("exclusion:")
    }
    assert "EXCLUSION_CLAUSE" in exclusion_reasons
    assert "SURCHARGE_OR_FEE" in exclusion_reasons
    assert "FOB_ORIGIN" in exclusion_reasons


def test_multi_vendor_comparison_aligns_fuzzy_items_and_flags_uom_mismatches(
    tmp_path: Path,
) -> None:
    samples = generate_starter_samples(out_dir=tmp_path)
    client = LLMClient(cache_dir=tmp_path / "cache", completion_fn=_dispatch_stub)
    out_xlsx = tmp_path / "vendor_comparison.xlsx"

    cmp_res = compare_quote_files(
        file_paths=[
            samples["quote_clean"],
            samples["quote_math_error"],
            samples["quote_xlsx_clean"],
        ],
        output_path=out_xlsx,
        actor="pytest",
        llm_client=client,
        reference_date=date(2026, 12, 20),
    )

    # 3 distinct items aligned cleanly across all 3 vendors (PDF + PDF + XLSX)
    assert len(cmp_res.rows) == 3
    assert cmp_res.overall_status == "FAIL"
    assert out_xlsx.is_file()

    # Conduit row: FT vs C->EA triggers UOM_MISMATCH_ACROSS_VENDORS (yellow NEEDS_REVIEW)
    conduit_row = cmp_res.rows[0]
    assert len(conduit_row.entries) == 3
    assert conduit_row.status == "NEEDS_REVIEW"
    assert "UOM_MISMATCH_ACROSS_VENDORS" in (conduit_row.reason or "")

    # Wire row: RL vs EA triggers UOM mismatch + fuzzy match review
    wire_row = cmp_res.rows[1]
    assert len(wire_row.entries) == 3
    assert wire_row.status == "NEEDS_REVIEW"

    # Steel Box row: all 3 vendors use EA, lowest unit price is Vendor B ($2.25)
    box_row = cmp_res.rows[2]
    assert len(box_row.entries) == 3
    assert box_row.lowest_vendor == "MID-ATLANTIC WHOLESALE DIST."
    assert box_row.spread_pct == 6.67
    assert box_row.status == "NEEDS_REVIEW"

    wb = load_workbook(out_xlsx)
    try:
        assert wb.sheetnames == ["Summary", "Side-by-Side Quotes", "Exclusions & Flags"]
        comp_ws = wb["Side-by-Side Quotes"]
        # Row 2 status cell should be highlighted yellow (NEEDS_REVIEW -> FFF2CC)
        status_col = comp_ws.max_column - 1
        assert comp_ws.cell(row=2, column=status_col).fill.start_color.rgb.endswith("FFF2CC")
        flags_ws = wb["Exclusions & Flags"]
        assert flags_ws.max_row >= 5
    finally:
        wb.close()
