import json
from datetime import date
from pathlib import Path

from fastapi.testclient import TestClient
from openpyxl import load_workbook

from doc_reconcile.adapters.llm_client import LLMClient
from doc_reconcile.api import app
from doc_reconcile.core.db import get_connection
from doc_reconcile.core.pipeline import run_pipeline
from doc_reconcile.core.sample_gen import generate_starter_samples


def test_coa_profile_passes_clean_reagent_and_writes_xlsx(tmp_path: Path) -> None:
    samples = generate_starter_samples(out_dir=tmp_path)

    def clean_coa_stub(
        _messages: list[dict[str, str]], _model_id: str
    ) -> tuple[str, int, int]:
        payload = {
            "product_name": "10X PBS Buffer, Molecular Biology Grade",
            "catalog_number": "BG-1044",
            "lot_number": "BG-2026-0418",
            "manufacturer": "BIOGENIC REAGENTS INC.",
            "release_date": "2026-04-20",
            "expiration_date": "2028-04-20",
            "qa_signoff": "Dr. M. Vance",
            "test_results": [
                {
                    "parameter": "pH (at 25C)",
                    "specification": "7.30 - 7.50",
                    "measured_value": "7.41",
                    "citation_page": 1,
                    "citation_snippet": "pH (at 25C)",
                },
                {
                    "parameter": "Purity (HPLC)",
                    "specification": ">= 99.0%",
                    "measured_value": "99.6%",
                    "citation_page": 1,
                    "citation_snippet": "Purity (HPLC)",
                },
                {
                    "parameter": "Endotoxin (LAL)",
                    "specification": "< 0.05 EU/mL",
                    "measured_value": "0.012 EU/mL",
                    "citation_page": 1,
                    "citation_snippet": "Endotoxin (LAL)",
                },
                {
                    "parameter": "DNase / RNase",
                    "specification": "None Detected",
                    "measured_value": "None Detected",
                    "citation_page": 1,
                    "citation_snippet": "DNase / RNase",
                },
            ],
            "citations": [{"page": 1, "snippet": "Lot No: BG-2026-0418"}],
        }
        return json.dumps(payload), 120, 85

    client = LLMClient(cache_dir=tmp_path / "cache", completion_fn=clean_coa_stub)
    out_xlsx = tmp_path / "coa_clean_report.xlsx"
    res = run_pipeline(
        samples["coa_clean"],
        profile="coa_spec_verifier",
        actor="pytest",
        llm_client=client,
        report_path=out_xlsx,
        reference_date=date(2026, 12, 20),
    )

    assert res.status == "PROCESSED"
    assert len(res.extractions) == 1
    assert res.extractions[0].verification_status == "PASS"
    assert out_xlsx.is_file()

    wb = load_workbook(out_xlsx)
    try:
        assert "Summary" in wb.sheetnames
        assert "CoA Assays" in wb.sheetnames
        summary_values = [
            wb["Summary"].cell(row=r, column=2).value
            for r in range(2, wb["Summary"].max_row + 1)
        ]
        assert any("NOT FDA 21 CFR Part 11" in str(v) for v in summary_values)
    finally:
        wb.close()

    with get_connection() as conn:
        ver_row = conn.execute(
            """
            SELECT overall_status, pass_count, fail_count, review_count
            FROM verifications
            WHERE document_id = %s;
            """,
            (res.document_id,),
        ).fetchone()
        assert ver_row == ("PASS", 8, 0, 0)


def test_coa_profile_catches_oos_expired_and_hallucinated_citations(tmp_path: Path) -> None:
    samples = generate_starter_samples(out_dir=tmp_path)

    def oos_coa_stub(
        _messages: list[dict[str, str]], _model_id: str
    ) -> tuple[str, int, int]:
        payload = {
            "product_name": "Tris-HCl 1M Stock Solution",
            "catalog_number": "BG-2091",
            "lot_number": "BG-2024-0082",
            "manufacturer": "BIOGENIC REAGENTS INC.",
            "release_date": "2024-02-01",
            "expiration_date": "2026-02-01",
            "qa_signoff": None,
            "test_results": [
                {
                    "parameter": "pH (at 25C)",
                    "specification": "7.90 - 8.10",
                    "measured_value": "8.34",
                    "citation_page": 1,
                    "citation_snippet": "pH (at 25C)",
                },
                {
                    "parameter": "Purity (HPLC)",
                    "specification": ">= 99.5%",
                    "measured_value": "98.1%",
                    "citation_page": 1,
                    "citation_snippet": "Purity (HPLC)",
                },
                {
                    "parameter": "Endotoxin (LAL)",
                    "specification": "< 0.05 EU/mL",
                    "measured_value": "0.140 EU/mL",
                    "citation_page": 1,
                    "citation_snippet": "FABRICATED SNIPPET NOT ON PAGE",
                },
            ],
            "citations": [{"page": 1, "snippet": "NONEXISTENT LOT CITATION"}],
        }
        return json.dumps(payload), 100, 75

    client = LLMClient(cache_dir=tmp_path / "cache", completion_fn=oos_coa_stub)
    res = run_pipeline(
        samples["coa_oos"],
        profile="coa_spec_verifier",
        actor="pytest",
        llm_client=client,
        reference_date=date(2026, 12, 20),
    )

    assert res.status == "PROCESSED_FAIL"
    checks = res.extractions[0].checks
    by_name = {c.check_name: c for c in checks}
    assert by_name["expiration_date"].status == "FAIL"
    assert by_name["spec:pH (at 25C)"].status == "FAIL"
    assert by_name["spec:Purity (HPLC)"].status == "FAIL"
    assert by_name["spec:Endotoxin (LAL)"].status == "FAIL"
    assert "UNGROUNDED_CITATION" in (by_name["spec:Endotoxin (LAL)"].reason or "")
    assert by_name["identity:qa_signoff"].status == "NEEDS_REVIEW"
    assert by_name["citation:1"].status == "NEEDS_REVIEW"


def test_coa_profile_skips_non_coa_segments_and_rejects_unknown_profile_in_api(
    tmp_path: Path,
) -> None:
    samples = generate_starter_samples(out_dir=tmp_path)
    llm_calls = 0

    def bundle_coa_stub(
        _messages: list[dict[str, str]], _model_id: str
    ) -> tuple[str, int, int]:
        nonlocal llm_calls
        llm_calls += 1
        payload = {
            "product_name": "Nuclease-Free Water",
            "lot_number": "BG-2026-091",
            "expiration_date": "2028-09-01",
            "qa_signoff": "Auto Stub",
            "test_results": [
                {
                    "parameter": "Endotoxin",
                    "specification": "< 0.005 EU/mL",
                    "measured_value": "0.001 EU/mL",
                    "citation_page": 3,
                    "citation_snippet": "Endotoxin: < 0.005 EU/mL",
                }
            ],
            "citations": [{"page": 3, "snippet": "Lot No: BG-2026-091"}],
        }
        return json.dumps(payload), 60, 40

    client = LLMClient(cache_dir=tmp_path / "cache", completion_fn=bundle_coa_stub)
    res = run_pipeline(
        samples["bundle_mixed"],
        profile="coa_spec_verifier",
        actor="pytest",
        llm_client=client,
        reference_date=date(2026, 12, 20),
    )
    # Only segment 1 (COA on page 3) hits the LLM; QUOTE and T&C are skipped
    assert llm_calls == 1
    assert res.status == "PROCESSED"
    assert res.extractions[0].skipped is True
    assert res.extractions[0].skip_reason == "SEGMENT_TYPE_NOT_MATCHED"
    assert res.extractions[1].verification_status == "PASS"
    assert res.extractions[2].skipped is True

    with TestClient(app) as api_client, samples["coa_clean"].open("rb") as f:
        bad = api_client.post(
            "/jobs",
            files={"file": ("coa_clean_pbs_buffer.pdf", f, "application/pdf")},
            data={"profile": "does_not_exist"},
        )
        assert bad.status_code == 400
