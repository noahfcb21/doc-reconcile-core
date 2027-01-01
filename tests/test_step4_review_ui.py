import copy
import io
import json
from pathlib import Path

import pytest
from fastapi.testclient import TestClient
from openpyxl import load_workbook

from doc_reconcile import api as api_mod
from doc_reconcile.adapters.llm_client import LLMClient
from doc_reconcile.api import app
from doc_reconcile.core.db import get_connection, run_migrations
from doc_reconcile.core.golden_corpus import (
    GOLDEN_REFERENCE_DATE,
    generate_golden_corpus,
)
from doc_reconcile.core.sample_gen import generate_starter_samples


def test_review_ui_routes_csp_and_profiles() -> None:
    with TestClient(app) as client:
        html_resp = client.get("/")
        assert html_resp.status_code == 200
        assert "NOT FDA 21 CFR Part 11" in html_resp.text
        csp = html_resp.headers.get("content-security-policy", "")
        assert "script-src 'self'" in csp
        assert html_resp.headers.get("x-content-type-options") == "nosniff"

        js_resp = client.get("/ui/app.js")
        assert js_resp.status_code == 200
        assert "innerHTML" not in js_resp.text

        prof_resp = client.get("/profiles")
        assert prof_resp.status_code == 200
        profiles = prof_resp.json()["profiles"]
        assert "coa_spec_verifier" in profiles
        assert "quote_normalizer" in profiles


def test_api_ssrf_guard_blocks_non_loopback_base_url(tmp_path: Path) -> None:
    samples = generate_starter_samples(out_dir=tmp_path)
    with TestClient(app) as client:
        bad_probe = client.get("/local-models", params={"base_url": "http://169.254.169.254/v1"})
        assert bad_probe.status_code == 400

        with samples["coa_clean"].open("rb") as f:
            bad_post = client.post(
                "/jobs",
                files={"file": ("coa.pdf", f, "application/pdf")},
                data={
                    "profile": "coa_spec_verifier",
                    "base_url": "http://169.254.169.254/latest",
                },
            )
        assert bad_post.status_code == 400


def test_api_job_review_checks_citations_xlsx_download_and_dedup_isolation(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(api_mod, "REPORT_DIR", tmp_path / "api_reports")
    golden_dir, cases = generate_golden_corpus(out_dir=tmp_path / "golden_docs")
    q1_case = next(c for c in cases if c.case_id == "quote_01_clean_apex")
    q1_pdf = golden_dir / q1_case.filename

    # Inject an XSS payload into description while keeping grounded numbers/citations intact
    payload = copy.deepcopy(q1_case.mock_responses[0])
    line_items = payload["line_items"]
    assert isinstance(line_items, list) and isinstance(line_items[0], dict)
    line_items[0]["description"] = f"<img src=x onerror=alert(1)> {line_items[0]['description']}"

    def quote_stub(_messages: list[dict[str, str]], _model_id: str) -> tuple[str, int, int]:
        return json.dumps(payload), 80, 40

    stub_client = LLMClient(
        profile="local",
        cache_dir=tmp_path / "ui_cache",
        completion_fn=quote_stub,
    )

    app.state.llm_client_override = stub_client
    app.state.reference_date_override = GOLDEN_REFERENCE_DATE
    try:
        with TestClient(app) as client:
            # 1. Run quote with skip_llm=True first
            with q1_pdf.open("rb") as f:
                r1 = client.post(
                    "/jobs",
                    files={"file": ("vendor_a.pdf", f, "application/pdf")},
                    data={"profile": "quote_normalizer", "skip_llm": "true"},
                )
            assert r1.status_code == 202
            job1_id = r1.json()["job_id"]

            # 2. Run exact same file with LLM active (shares document_id via SHA-256 dedup)
            with q1_pdf.open("rb") as f:
                r2 = client.post(
                    "/jobs",
                    files={"file": ("vendor_a.pdf", f, "application/pdf")},
                    data={"profile": "quote_normalizer", "skip_llm": "false"},
                )
            assert r2.status_code == 202
            job2_id = r2.json()["job_id"]

            j1 = client.get(f"/jobs/{job1_id}").json()
            j2 = client.get(f"/jobs/{job2_id}").json()

            # Dedup isolation: same document_id, independent per-job results & verified PASS
            assert j1["document_id"] == j2["document_id"]
            assert j1["extractions"][0]["skipped"] is True
            assert j2["extractions"][0]["skipped"] is False
            assert j2["document_status"] == "PROCESSED"
            assert len(j2["extractions"][0]["checks"]) >= 3
            assert all(c["status"] == "PASS" for c in j2["extractions"][0]["checks"])
            assert j2["has_report"] is True
            assert j2["report_url"] == f"/jobs/{job2_id}/report"

            # Verify GET /jobs lists both recent runs
            listed = client.get("/jobs", params={"limit": 10}).json()
            listed_ids = [item["job_id"] for item in listed]
            assert job2_id in listed_ids
            assert job1_id in listed_ids

            # Verify sanitized .xlsx download opens cleanly
            dl = client.get(j2["report_url"])
            assert dl.status_code == 200
            assert "vendor_a_report.xlsx" in dl.headers.get("content-disposition", "")
            wb = load_workbook(io.BytesIO(dl.content), data_only=False)
            assert "Summary" in wb.sheetnames
            assert "Verification Checks" in wb.sheetnames
            wb.close()
    finally:
        app.state.llm_client_override = None
        app.state.reference_date_override = None


def test_api_lifespan_recovers_orphaned_jobs() -> None:
    run_migrations()
    with get_connection() as conn, conn.transaction():
        r_row = conn.execute(
            """
            INSERT INTO jobs (profile, status, original_filename)
            VALUES ('quote_normalizer', 'RUNNING', 'orphaned_running.pdf')
            RETURNING id;
            """
        ).fetchone()
        q_row = conn.execute(
            """
            INSERT INTO jobs (profile, status, original_filename)
            VALUES ('quote_normalizer', 'QUEUED', 'orphaned_queued.pdf')
            RETURNING id;
            """
        ).fetchone()
    assert r_row is not None and q_row is not None
    running_id, queued_id = str(r_row[0]), str(q_row[0])

    with TestClient(app) as client:
        r_resp = client.get(f"/jobs/{running_id}")
        q_resp = client.get(f"/jobs/{queued_id}")
        assert r_resp.status_code == 200
        assert q_resp.status_code == 200
        r_body = r_resp.json()
        q_body = q_resp.json()
        assert r_body["status"] == "FAILED"
        assert q_body["status"] == "FAILED"
        assert "interrupted" in (r_body["error_message"] or "").lower()
        assert "interrupted" in (q_body["error_message"] or "").lower()
