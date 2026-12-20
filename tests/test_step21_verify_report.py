from datetime import date
from decimal import Decimal
from pathlib import Path

from openpyxl import load_workbook

from doc_reconcile.core.reporting import (
    ReportSheet,
    sanitize_excel_value,
    write_verification_workbook,
)
from doc_reconcile.core.verify import (
    aggregate_status,
    check_line_item_math,
    check_not_expired,
    check_numeric_spec,
    check_quote_totals,
    convert_unit,
    verify_citation_in_text,
)


def test_decimal_line_math_and_quote_totals() -> None:
    ok = check_line_item_math("EMT-075", "200", "$0.85", "$170.00")
    assert ok.status == "PASS"
    assert ok.delta == "0.00"

    # Matches Step 1.3 quote_math_error fixture: 2 * $82.00 = $164.00, stated $184.00
    bad = check_line_item_math("CON-75", "2", "$82.00", "$184.00")
    assert bad.status == "FAIL"
    assert bad.expected == "164.00"
    assert bad.delta == "20.00"
    assert bad.reason == "LINE_MATH_MISMATCH"

    missing = check_line_item_math("X", None, "$5.00", "$10.00")
    assert missing.status == "NEEDS_REVIEW"

    totals = check_quote_totals(
        line_totals=["170.00", "370.00", "120.00"],
        stated_subtotal="660.00",
        stated_tax="39.60",
        stated_total="699.60",
    )
    assert [c.status for c in totals] == ["PASS", "PASS"]

    bad_totals = check_quote_totals(
        line_totals=["164.00", "360.00", "112.50"],
        stated_subtotal="656.50",
        stated_tax="39.39",
        stated_total="695.89",
    )
    assert bad_totals[0].status == "FAIL"
    assert bad_totals[0].reason == "SUBTOTAL_MISMATCH"


def test_domain_isolated_unit_conversion_and_coa_specs() -> None:
    # Commercial C = 100, M = 1000; Scientific M = Molar
    assert convert_unit(Decimal("2"), "C", "EA", domain="commercial") == Decimal("200")
    assert convert_unit(Decimal("1"), "M", "EA", domain="commercial") == Decimal("1000")
    assert convert_unit(Decimal("1"), "M", "mM", domain="scientific") == Decimal("1000")
    assert convert_unit(Decimal("5"), "RL", "FT", domain="commercial") is None

    # Passing specs including unit conversion & censored < LOD result
    assert check_numeric_spec("pH", "7.30 - 7.50", "7.41").status == "PASS"
    assert check_numeric_spec("Purity", ">= 99.0%", "99.6%").status == "PASS"
    assert check_numeric_spec("Endotoxin", "< 0.05 EU/mL", "12 mEU/mL").status == "PASS"
    assert check_numeric_spec("Endotoxin", "< 0.05 EU/mL", "< 0.005 EU/mL").status == "PASS"
    assert check_numeric_spec("DNase", "None Detected", "none   detected").status == "PASS"

    # Failing OOS specs
    assert check_numeric_spec("pH", "7.90 - 8.10", "8.34").status == "FAIL"
    assert check_numeric_spec("Purity", ">= 99.5%", "98.1%").status == "FAIL"
    assert check_numeric_spec("Endotoxin", "< 0.05 EU/mL", "0.140 EU/mL").status == "FAIL"
    assert check_numeric_spec("DNase", "None Detected", "Detected").status == "FAIL"

    # Ambiguous / missing unit / unit mismatch -> NEEDS_REVIEW (never silent pass)
    missing_u = check_numeric_spec("Endotoxin", "< 0.05 EU/mL", "0.012")
    assert missing_u.status == "NEEDS_REVIEW"
    assert missing_u.reason == "MEASURED_UNIT_MISSING"

    mismatch_u = check_numeric_spec("Endotoxin", "< 0.05 EU/mL", "0.012 mg/mL")
    assert mismatch_u.status == "NEEDS_REVIEW"
    assert mismatch_u.reason == "UNIT_MISMATCH"

    # Expiration & citations
    assert check_not_expired("2028-04-20", reference_date=date(2026, 12, 20)).status == "PASS"
    assert check_not_expired("2026-02-01", reference_date=date(2026, 12, 20)).status == "FAIL"
    assert check_not_expired("TBD", reference_date=date(2026, 12, 20)).status == "NEEDS_REVIEW"

    assert verify_citation_in_text("Lot No: BG-2026-0418", "Catalog BG-1044  Lot No:  BG-2026-0418")
    assert not verify_citation_in_text("Lot No: FAKE-999", "Catalog BG-1044 Lot No: BG-2026-0418")

    assert aggregate_status([missing_u]) == "NEEDS_REVIEW"


def test_excel_report_yellow_flags_and_formula_injection_defense(tmp_path: Path) -> None:
    assert sanitize_excel_value("=HYPERLINK('http://evil')") == "'=HYPERLINK('http://evil')"
    assert sanitize_excel_value("+cmd|' /C calc'!A0") == "'+cmd|' /C calc'!A0"
    assert sanitize_excel_value(Decimal("170.00")) == Decimal("170.00")

    out_xlsx = tmp_path / "verification_report.xlsx"
    sheet = ReportSheet(
        title="Checks",
        headers=["Check", "Expected", "Actual", "Status", "Notes"],
        rows=[
            ["line_math:EMT-075", Decimal("170.00"), Decimal("170.00"), "PASS", "OK"],
            ["spec:Endotoxin", "< 0.05 EU/mL", "0.012", "NEEDS_REVIEW", "=SUM(A1:A2)"],
            ["line_math:CON-75", Decimal("164.00"), Decimal("184.00"), "FAIL", "Math mismatch"],
        ],
        status_col_index=3,
    )
    write_verification_workbook(
        out_xlsx,
        summary_rows=[
            ("Document", "sample.pdf"),
            ("Overall Status", "FAIL"),
        ],
        sheets=[sheet],
    )

    wb = load_workbook(out_xlsx)
    try:
        assert wb.sheetnames == ["Summary", "Checks"]
        ws = wb["Checks"]
        # Formula injection string is neutralized with leading apostrophe
        assert ws["E3"].value == "'=SUM(A1:A2)"
        # Status fills: green PASS, yellow NEEDS_REVIEW, red FAIL
        assert ws["D2"].fill.start_color.rgb.endswith("E2EFDA")
        assert ws["D3"].fill.start_color.rgb.endswith("FFF2CC")
        assert ws["D4"].fill.start_color.rgb.endswith("FCE4D6")
    finally:
        wb.close()
