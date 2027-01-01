from pathlib import Path

import pytest
from fastapi.testclient import TestClient

from doc_reconcile import api as api_mod
from doc_reconcile.api import app
from doc_reconcile.core import preview as preview_mod
from doc_reconcile.core.sample_gen import generate_starter_samples


def test_static_ui_assets_and_csp_headers() -> None:
    with TestClient(app) as client:
        html_resp = client.get("/")
        assert html_resp.status_code == 200
        csp = html_resp.headers.get("content-security-policy", "")
        assert "script-src 'self'" in csp
        assert "style-src 'self'" in csp
        assert '/ui/styles.css' in html_resp.text

        css_resp = client.get("/ui/styles.css")
        assert css_resp.status_code == 200
        assert "text/css" in css_resp.headers.get("content-type", "")
        assert css_resp.headers.get("x-content-type-options") == "nosniff"
        assert ".pdf-box" in css_resp.text

        js_resp = client.get("/ui/app.js")
        assert js_resp.status_code == 200
        assert "openPdfPreview" in js_resp.text
        assert "innerHTML" not in js_resp.text


def test_pdf_blob_resolution_blocks_traversal_and_invalid_hashes(tmp_path: Path) -> None:
    assert preview_mod.resolve_pdf_blob("../etc/passwd", blob_dir=tmp_path) is None
    assert preview_mod.resolve_pdf_blob("not_a_sha", blob_dir=tmp_path) is None
    assert preview_mod.resolve_pdf_blob("a" * 64, blob_dir=tmp_path) is None


def test_pdf_preview_png_and_citation_bounding_boxes_end_to_end(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    blob_dir = tmp_path / "blobs"
    report_dir = tmp_path / "reports"
    monkeypatch.setattr(preview_mod, "BLOB_DIR", blob_dir)
    monkeypatch.setattr(api_mod, "REPORT_DIR", report_dir)

    samples = generate_starter_samples(out_dir=tmp_path / "samples")
    coa_pdf = samples["coa_clean"]

    with TestClient(app) as client:
        with coa_pdf.open("rb") as f:
            post_resp = client.post(
                "/jobs",
                files={"file": ("coa_clean.pdf", f, "application/pdf")},
                data={"profile": "coa_spec_verifier", "skip_llm": "true"},
            )
        assert post_resp.status_code == 202
        job_id = post_resp.json()["job_id"]

        detail = client.get(f"/jobs/{job_id}").json()
        assert detail["status"] == "COMPLETED"
        assert detail["has_preview"] is True
        assert detail["page_count"] == 1

        # Render page 1 PNG
        img_resp = client.get(f"/jobs/{job_id}/pages/1")
        assert img_resp.status_code == 200
        assert img_resp.headers.get("content-type") == "image/png"
        assert img_resp.content[:8] == b"\x89PNG\r\n\x1a\n"

        # Out-of-range page returns 404
        assert client.get(f"/jobs/{job_id}/pages/99").status_code == 404

        # Locate exact citation phrase on page 1
        loc_resp = client.get(
            f"/jobs/{job_id}/pages/1/locate",
            params={"snippet": "Certificate of Analysis", "actual": "99.8%"},
        )
        assert loc_resp.status_code == 200, loc_resp.text
        loc = loc_resp.json()
        assert loc["page_number"] == 1
        assert loc["page_count"] == 1
        assert loc["method"] == "pdf_native"
        assert loc["match_quality"] in ("exact", "fuzzy", "value")
        assert len(loc["boxes"]) >= 1
        first_box = loc["boxes"][0]
        assert 0.0 <= first_box["x0"] < first_box["x1"] <= 1.0
        assert 0.0 <= first_box["y0"] < first_box["y1"] <= 1.0

        # Non-PDF (.xlsx) job reports has_preview=False and returns 404 on page endpoint
        xlsx_path = next(p for p in samples.values() if p.suffix.lower() == ".xlsx")
        with xlsx_path.open("rb") as f:
            x_post = client.post(
                "/jobs",
                files={
                    "file": (
                        "quote.xlsx",
                        f,
                        "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet",
                    )
                },
                data={"profile": "quote_normalizer", "skip_llm": "true"},
            )
        assert x_post.status_code == 202
        x_job_id = x_post.json()["job_id"]
        x_detail = client.get(f"/jobs/{x_job_id}").json()
        assert x_detail["has_preview"] is False
        assert client.get(f"/jobs/{x_job_id}/pages/1").status_code == 404
