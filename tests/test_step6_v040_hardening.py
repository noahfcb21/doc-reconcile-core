import io
import os
from pathlib import Path
from urllib.parse import urlsplit, urlunsplit
from uuid import uuid4

import pytest
from fastapi.testclient import TestClient
from openpyxl import load_workbook
from psycopg.types.json import Jsonb

from doc_reconcile import api as api_mod
from doc_reconcile.api import app
from doc_reconcile.core.config import PROJECT_ROOT
from doc_reconcile.core.db import close_pools, get_connection, run_migrations
from doc_reconcile.core.reporting import ReportSheet, write_verification_workbook


def test_archived_job_blocks_review_and_audit_trail_is_isolated() -> None:
    run_migrations()
    with get_connection() as conn, conn.transaction():
        doc_row = conn.execute(
            """
            INSERT INTO documents (file_sha256, original_filename, byte_size, status)
            VALUES (%s, 'audit_iso.pdf', 512, 'PROCESSED')
            RETURNING id;
            """,
            (uuid4().hex + uuid4().hex,),
        ).fetchone()
        assert doc_row is not None
        doc_id = doc_row[0]

        conn.execute(
            """
            INSERT INTO audit_events (document_id, event_type, stage, actor, payload)
            VALUES (%s, 'DOCUMENT_INGESTED', 'ingest', 'system', %s);
            """,
            (doc_id, Jsonb({"filename": "audit_iso.pdf"})),
        )
        j1 = conn.execute(
            """
            INSERT INTO jobs (profile, status, document_id, original_filename, result_json)
            VALUES ('coa_spec_verifier', 'COMPLETED', %s, 'audit_iso.pdf', %s)
            RETURNING id;
            """,
            (doc_id, Jsonb({"status": "PROCESSED", "segment_count": 1, "extractions": []})),
        ).fetchone()
        j2 = conn.execute(
            """
            INSERT INTO jobs (profile, status, document_id, original_filename, result_json)
            VALUES ('coa_spec_verifier', 'COMPLETED', %s, 'audit_iso.pdf', %s)
            RETURNING id;
            """,
            (doc_id, Jsonb({"status": "PROCESSED", "segment_count": 1, "extractions": []})),
        ).fetchone()
        assert j1 is not None and j2 is not None
        job1_id, job2_id = j1[0], j2[0]

    with TestClient(app) as client:
        # Archive job1 with custom actor
        r_arch = client.post(f"/jobs/{job1_id}/archive", json={"actor": "Noah QA"})
        assert r_arch.status_code == 200

        # Archived job blocks review with 409
        r_blocked = client.post(
            f"/jobs/{job1_id}/review",
            json={"decision": "APPROVED", "reviewer": "Noah QA", "notes": "Trying archived."},
        )
        assert r_blocked.status_code == 409

        # Restore and approve job1
        assert client.post(f"/jobs/{job1_id}/restore", json={"actor": "Noah QA"}).status_code == 200
        r_ok = client.post(
            f"/jobs/{job1_id}/review",
            json={"decision": "APPROVED", "reviewer": "Noah QA", "notes": "Clean audit."},
        )
        assert r_ok.status_code == 201

        # Audit trail for job1 includes ingest + its lifecycle/review events with custom actor
        audit1 = client.get(f"/jobs/{job1_id}/audit").json()
        types1 = [e["event_type"] for e in audit1]
        assert "DOCUMENT_INGESTED" in types1
        assert "JOB_ARCHIVED" in types1
        assert "JOB_RESTORED" in types1
        assert "HUMAN_REVIEW_APPROVED" in types1
        arch_ev = next(e for e in audit1 if e["event_type"] == "JOB_ARCHIVED")
        assert arch_ev["actor"] == "Noah QA"

        # Dedup isolation: job2 sees DOCUMENT_INGESTED but NOT job1's review or archive events
        audit2 = client.get(f"/jobs/{job2_id}/audit").json()
        types2 = [e["event_type"] for e in audit2]
        assert "DOCUMENT_INGESTED" in types2
        assert "HUMAN_REVIEW_APPROVED" not in types2
        assert "JOB_ARCHIVED" not in types2


def test_xlsx_download_syncs_live_human_signoff_and_sanitizes_formulas(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    report_dir = tmp_path / "reports"
    monkeypatch.setattr(api_mod, "REPORT_DIR", report_dir)
    run_migrations()

    with get_connection() as conn, conn.transaction():
        doc_row = conn.execute(
            """
            INSERT INTO documents (file_sha256, original_filename, byte_size, status)
            VALUES (%s, 'signed_quote.pdf', 2048, 'PROCESSED_FAIL')
            RETURNING id;
            """,
            (uuid4().hex + uuid4().hex,),
        ).fetchone()
        assert doc_row is not None
        doc_id = doc_row[0]

        job_row = conn.execute(
            """
            INSERT INTO jobs (profile, status, document_id, original_filename, result_json)
            VALUES ('quote_normalizer', 'COMPLETED', %s, 'signed_quote.pdf', %s)
            RETURNING id;
            """,
            (doc_id, Jsonb({"status": "PROCESSED_FAIL", "segment_count": 1, "extractions": []})),
        ).fetchone()
        assert job_row is not None
        job_id = job_row[0]

        report_file = report_dir / f"{job_id}.xlsx"
        write_verification_workbook(
            dest=report_file,
            summary_rows=[("Overall Status", "PROCESSED_FAIL")],
            sheets=[
                ReportSheet(
                    title="Verification Checks",
                    headers=["Check", "Status"],
                    rows=[["line_1_math", "FAIL"]],
                    status_col_index=1,
                )
            ],
        )
        conn.execute(
            "UPDATE jobs SET report_path = %s WHERE id = %s;",
            (str(report_file.resolve()), job_id),
        )

    with TestClient(app) as client:
        # Submit OVERRIDDEN with formula-injection attempt in reviewer/notes
        resp = client.post(
            f"/jobs/{job_id}/review",
            json={
                "decision": "OVERRIDDEN",
                "reviewer": "=CMD|' /C calc'!A0",
                "notes": "+SUM(1,2) Vendor confirmed credit memo in writing.",
            },
        )
        assert resp.status_code == 201

        dl = client.get(f"/jobs/{job_id}/report")
        assert dl.status_code == 200
        assert "signed_quote_report.xlsx" in dl.headers.get("content-disposition", "")

        wb = load_workbook(io.BytesIO(dl.content), data_only=False)
        assert "Summary" in wb.sheetnames
        assert "Human Sign-Off" in wb.sheetnames

        summary_vals = {
            wb["Summary"].cell(row=r, column=1).value: wb["Summary"].cell(row=r, column=2).value
            for r in range(2, wb["Summary"].max_row + 1)
        }
        assert summary_vals["Human Sign-Off"] == "OVERRIDDEN"
        assert str(summary_vals["Reviewed By"]).startswith("'=")
        assert "UTC" in str(summary_vals["Reviewed At (UTC)"])

        sign_ws = wb["Human Sign-Off"]
        assert sign_ws.cell(row=2, column=2).value == "OVERRIDDEN"
        assert str(sign_ws.cell(row=2, column=3).value).startswith("'=")
        assert str(sign_ws.cell(row=2, column=6).value).startswith("'+")
        wb.close()

        # Verify original on-disk workbook was NOT mutated
        orig_wb = load_workbook(report_file, data_only=False)
        assert "Human Sign-Off" not in orig_wb.sheetnames
        orig_wb.close()


def test_lifespan_sweeps_stale_upload_directories(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    fake_uploads = tmp_path / "uploads"
    stale_dir = fake_uploads / "dead_job_123"
    stale_dir.mkdir(parents=True)
    stale_pdf = stale_dir / "leaked.pdf"
    stale_pdf.write_bytes(b"%PDF-1.4 stale")

    monkeypatch.setattr(api_mod, "UPLOAD_DIR", fake_uploads)
    with TestClient(app) as client:
        assert client.get("/health").status_code == 200

    assert fake_uploads.is_dir()
    assert not stale_dir.exists()


def test_least_privilege_app_role_executes_review_archive_and_audit_routes(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    run_migrations()
    harden_sql = (PROJECT_ROOT / "scripts" / "harden_app_role.sql").read_text(encoding="utf-8")
    with get_connection() as owner_conn, owner_conn.transaction():
        owner_conn.execute(harden_sql)
        doc_row = owner_conn.execute(
            """
            INSERT INTO documents (file_sha256, original_filename, byte_size, status)
            VALUES (%s, 'app_role_job.pdf', 512, 'PROCESSED_NEEDS_REVIEW')
            RETURNING id;
            """,
            (uuid4().hex + uuid4().hex,),
        ).fetchone()
        assert doc_row is not None
        job_row = owner_conn.execute(
            """
            INSERT INTO jobs (profile, status, document_id, original_filename, result_json)
            VALUES ('coa_spec_verifier', 'COMPLETED', %s, 'app_role_job.pdf', %s)
            RETURNING id;
            """,
            (
                doc_row[0],
                Jsonb({"status": "PROCESSED_NEEDS_REVIEW", "segment_count": 1, "extractions": []}),
            ),
        ).fetchone()
        assert job_row is not None
        job_id = job_row[0]

    parts = urlsplit(os.environ["DATABASE_URL"])
    host = parts.hostname or "127.0.0.1"
    port = f":{parts.port}" if parts.port else ""
    app_url = urlunsplit(
        (parts.scheme, f"reconcile_app:reconcile_app_local_dev@{host}{port}", parts.path, parts.query, parts.fragment)
    )

    monkeypatch.setenv("DATABASE_URL", app_url)
    try:
        with TestClient(app) as client:
            assert client.get("/jobs?limit=5").status_code == 200
            r_rev = client.post(
                f"/jobs/{job_id}/review",
                json={"decision": "APPROVED", "reviewer": "App Role QA", "notes": "Least-privilege check."},
            )
            assert r_rev.status_code == 201, r_rev.text
            assert client.post(f"/jobs/{job_id}/archive", json={"actor": "App Role QA"}).status_code == 200
            assert client.post(f"/jobs/{job_id}/restore", json={"actor": "App Role QA"}).status_code == 200
            audit = client.get(f"/jobs/{job_id}/audit")
            assert audit.status_code == 200
            ev_types = [e["event_type"] for e in audit.json()]
            assert "HUMAN_REVIEW_APPROVED" in ev_types
            assert "JOB_ARCHIVED" in ev_types
            assert "JOB_RESTORED" in ev_types
    finally:
        close_pools()


def test_compare_jobs_endpoint_and_xlsx_download(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    report_dir = tmp_path / "cmp_reports"
    monkeypatch.setattr(api_mod, "REPORT_DIR", report_dir)
    run_migrations()

    quote_a = {
        "vendor_name": "Apex Electrical Supply",
        "quote_number": "Q-100",
        "quote_date": "2026-06-01",
        "expiration_date": "2026-07-01",
        "currency": "USD",
        "subtotal": "500.00",
        "tax": "0.00",
        "shipping": "0.00",
        "total": "500.00",
        "line_items": [
            {
                "description": "3/4 in EMT Conduit 10ft",
                "quantity": "100",
                "uom": "ft",
                "unit_price": "5.00",
                "extended_price": "500.00",
                "citation_page": 1,
                "citation_snippet": "3/4 in EMT Conduit 100 ft @ 5.00 = 500.00",
            }
        ],
    }
    quote_b = {
        "vendor_name": "Beacon Wire & Supply",
        "quote_number": "B-200",
        "quote_date": "2026-06-01",
        "expiration_date": "2026-07-01",
        "currency": "USD",
        "subtotal": "450.00",
        "tax": "0.00",
        "shipping": "0.00",
        "total": "450.00",
        "line_items": [
            {
                "description": "3/4 inch EMT Conduit 10ft",
                "quantity": "100",
                "uom": "ft",
                "unit_price": "4.50",
                "extended_price": "450.00",
                "citation_page": 1,
                "citation_snippet": "3/4 inch EMT Conduit 100 ft @ 4.50 = 450.00",
            }
        ],
    }

    with get_connection() as conn, conn.transaction():
        j_ids = []
        for fname, qdata in [("apex.pdf", quote_a), ("beacon.pdf", quote_b)]:
            d_row = conn.execute(
                """
                INSERT INTO documents (file_sha256, original_filename, byte_size, status)
                VALUES (%s, %s, 1024, 'PROCESSED')
                RETURNING id;
                """,
                (uuid4().hex + uuid4().hex, fname),
            ).fetchone()
            assert d_row is not None
            j_row = conn.execute(
                """
                INSERT INTO jobs (profile, status, document_id, original_filename, result_json)
                VALUES ('quote_normalizer', 'COMPLETED', %s, %s, %s)
                RETURNING id;
                """,
                (
                    d_row[0],
                    fname,
                    Jsonb(
                        {
                            "status": "PROCESSED",
                            "segment_count": 1,
                            "extractions": [
                                {
                                    "segment_index": 0,
                                    "detected_type": "QUOTE",
                                    "skipped": False,
                                    "verification_status": "PASS",
                                    "data": qdata,
                                    "checks": [],
                                }
                            ],
                        }
                    ),
                ),
            ).fetchone()
            assert j_row is not None
            j_ids.append(j_row[0])

        coa_row = conn.execute(
            """
            INSERT INTO jobs (profile, status, original_filename, result_json)
            VALUES ('coa_spec_verifier', 'COMPLETED', 'coa.pdf', %s)
            RETURNING id;
            """,
            (Jsonb({"status": "PROCESSED", "segment_count": 1, "extractions": []}),),
        ).fetchone()
        assert coa_row is not None
        coa_job_id = coa_row[0]

    with TestClient(app) as client:
        # Reject single-segment job comparison
        assert client.post("/compare/jobs", json={"job_ids": [str(j_ids[0])]}).status_code == 400
        # Reject non-quote profile
        assert (
            client.post("/compare/jobs", json={"job_ids": [str(j_ids[0]), str(coa_job_id)]}).status_code
            == 400
        )
        # Missing report returns 404
        assert client.get(f"/compare/{uuid4()}/report").status_code == 404

        # Valid multi-vendor comparison succeeds
        resp = client.post(
            "/compare/jobs",
            json={"job_ids": [str(j_ids[0]), str(j_ids[1])], "actor": "Noah Estimator"},
        )
        assert resp.status_code == 200, resp.text
        body = resp.json()
        assert body["vendors"] == ["Apex Electrical Supply", "Beacon Wire & Supply"]
        assert len(body["rows"]) == 1
        assert body["rows"][0]["lowest_vendor"] == "Beacon Wire & Supply"
        assert body["report_url"] == f"/compare/{body['comparison_id']}/report"

        # Download sanitized comparison .xlsx
        dl = client.get(body["report_url"])
        assert dl.status_code == 200
        wb = load_workbook(io.BytesIO(dl.content), data_only=False)
        assert "Summary" in wb.sheetnames
        assert "Side-by-Side Quotes" in wb.sheetnames
        assert "Exclusions & Flags" in wb.sheetnames
        wb.close()

    with get_connection() as conn:
        ev = conn.execute(
            """
            SELECT actor, payload->>'comparison_id'
            FROM audit_events
            WHERE event_type = 'QUOTE_COMPARISON_RUN'
              AND payload->>'comparison_id' = %s;
            """,
            (body["comparison_id"],),
        ).fetchone()
        assert ev is not None
        assert ev[0] == "Noah Estimator"
