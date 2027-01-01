import json
from decimal import Decimal
from pathlib import Path

from fastapi.testclient import TestClient
from reportlab.lib.pagesizes import letter
from reportlab.pdfgen import canvas

from doc_reconcile.adapters.llm_client import LLMClient
from doc_reconcile.api import app
from doc_reconcile.core.csi_trades import resolve_csi_trade
from doc_reconcile.core.pipeline import run_pipeline
from doc_reconcile.core.verify import check_engineering_spec, convert_unit


def _make_pdf(path: Path, lines: list[str]) -> Path:
    c = canvas.Canvas(str(path), pagesize=letter)
    y = 750
    for ln in lines:
        c.drawString(50, y, ln)
        y -= 18
    c.save()
    return path


def test_csi_trade_catalog_covers_multiple_subcontractor_trades() -> None:
    tile = resolve_csi_trade("09 30 00")
    marble = resolve_csi_trade("Section 09 63 40")
    hvac = resolve_csi_trade("23 34 00")
    plumb = resolve_csi_trade("22 40 00")
    elec = resolve_csi_trade("26 51 00")
    concrete = resolve_csi_trade("Div 3")

    assert tile.division_code == "09" and "Tiling" in tile.display_label
    assert marble.division_code == "09" and "Stone" in marble.display_label
    assert hvac.division_code == "23" and "HVAC Fans" in hvac.display_label
    assert plumb.division_code == "22" and "Plumbing Fixtures" in plumb.display_label
    assert elec.division_code == "26" and "Interior Lighting" in elec.display_label
    assert concrete.division_code == "03" and "Concrete" in concrete.display_label


def test_engineering_unit_conversions_and_multi_trade_checks() -> None:
    # 1. Marble slab thickness: 3/4 in (19.05 mm) specified min vs 20 mm submitted -> PASS
    assert convert_unit(Decimal("0.75"), "in", "mm", domain="engineering") == Decimal("19.05")
    c_marble = check_engineering_spec("slab_thickness", ">= 3/4 in", "20 mm")
    assert c_marble.status == "PASS"

    # 2. Porcelain tile: 12" x 24" vs 300 mm x 600 mm (nominal metric equivalent) -> PASS
    c_tile_size_ok = check_engineering_spec("tile_size", '12" x 24"', "300 mm x 600 mm")
    assert c_tile_size_ok.status == "PASS"
    # Wrong tile size 12" x 12" -> FAIL
    c_tile_size_bad = check_engineering_spec("tile_size", '12" x 24"', '12" x 12"')
    assert c_tile_size_bad.status == "FAIL"

    # 3. Tile DCOF & PEI Roman numeral rating
    assert check_engineering_spec("wet_dcof", ">= 0.42 DCOF", "0.51 DCOF").status == "PASS"
    assert check_engineering_spec("wet_dcof", ">= 0.42 DCOF", "0.38 DCOF").status == "FAIL"
    assert check_engineering_spec("abrasion", "PEI 4", "PEI Class IV").status == "PASS"
    assert check_engineering_spec("abrasion", "PEI 4", "PEI Class III").status == "FAIL"

    # 4. Tile water absorption & standard code check
    assert check_engineering_spec("absorption", "Max 0.5%", "0.3%").status == "PASS"
    assert check_engineering_spec("standard", "ASTM C373, ANSI A326.3", "Meets ASTM-C373 & ANSI A326.3").status == "PASS"
    c_missing_std = check_engineering_spec("standard", "ASTM C373, ANSI A326.3", "Meets ASTM C373")
    assert c_missing_std.status == "FAIL"
    assert "ANSIA326.3" in (c_missing_std.reason or "")

    # 5. HVAC fan: 2,500 CFM min vs 1,300 L/s (~2,754 CFM) -> PASS; static pressure in. wg vs Pa
    assert check_engineering_spec("airflow", "Min 2,500 CFM", "1,300 L/s").status == "PASS"
    assert check_engineering_spec("static_pressure", ">= 1.5 in. wg", "400 Pa").status == "PASS"
    assert check_engineering_spec("sound_level", "Max 55 dBA", "61 dBA").status == "FAIL"

    # 6. Plumbing flow & Concrete compressive strength (psi vs MPa)
    assert check_engineering_spec("flow_rate", "<= 1.5 GPM", "5.0 L/min").status == "PASS"
    assert check_engineering_spec("compressive_strength", ">= 4,000 psi", "30 MPa").status == "PASS"

    # 7. Electrical CCT range & fire damper rating (hr vs min)
    assert check_engineering_spec("cct", "3000 - 4000 K", "3500 K").status == "PASS"
    assert check_engineering_spec("fire_rating", ">= 1.5 hr", "90 min").status == "PASS"

    # 8. Qualitative finish mismatch must NOT false-approve
    c_finish = check_engineering_spec("stone_finish", "Honed Carrara Marble", "Polished Carrara Marble")
    assert c_finish.status == "NEEDS_REVIEW"
    assert c_finish.reason == "QUALITATIVE_MISMATCH"


def test_submittal_pipeline_passes_clean_tile_and_blocks_hvac_substitution(tmp_path: Path) -> None:
    # A. Clean Porcelain Tile Submittal (CSI 09 30 00)
    tile_pdf = _make_pdf(
        tmp_path / "tile_submittal.pdf",
        [
            "MATERIAL SUBMITTAL # SUB-0930-01",
            "Spec Section: 09 30 00 - Porcelain Tiling",
            "Tag: TL-04 Lobby Floor Tile",
            "Manufacturer: Daltile",
            "Product: Quarry Matte 12\" x 24\" Porcelain Tile",
            "Wet DCOF: Specified >= 0.42 DCOF | Submitted 0.52 DCOF",
            "Water Absorption: Specified Max 0.5% | Submitted 0.2%",
            "Standards: Specified ANSI A326.3 | Submitted ANSI A326.3",
        ],
    )
    tile_payload = {
        "submittal_number": "SUB-0930-01",
        "spec_section": "09 30 00",
        "trade_or_division": "Porcelain Tiling",
        "item_tag": "TL-04",
        "product_name": "Quarry Matte Porcelain Tile",
        "specified_manufacturer": "Daltile",
        "submitted_manufacturer": "Daltile",
        "subcontractor": "Metro Tile & Stone LLC",
        "is_substitution": False,
        "requirements": [
            {
                "parameter": "wet_dcof",
                "specified_value": ">= 0.42 DCOF",
                "submitted_value": "0.52 DCOF",
                "citation_page": 1,
                "citation_snippet": "Wet DCOF: Specified >= 0.42 DCOF | Submitted 0.52 DCOF",
            },
            {
                "parameter": "water_absorption",
                "specified_value": "Max 0.5%",
                "submitted_value": "0.2%",
                "citation_page": 1,
                "citation_snippet": "Water Absorption: Specified Max 0.5% | Submitted 0.2%",
            },
            {
                "parameter": "standards",
                "specified_value": "ANSI A326.3",
                "submitted_value": "ANSI A326.3",
                "citation_page": 1,
                "citation_snippet": "Standards: Specified ANSI A326.3 | Submitted ANSI A326.3",
            },
        ],
        "citations": [],
    }
    tile_client = LLMClient(
        profile="local",
        cache_dir=tmp_path / "cache_tile",
        completion_fn=lambda _m, _mid: (json.dumps(tile_payload), 60, 40),
    )
    tile_res = run_pipeline(
        file_path=tile_pdf,
        profile="submittal_spec_verifier",
        llm_client=tile_client,
        report_path=tmp_path / "tile_report.xlsx",
    )
    assert tile_res.status == "PROCESSED"
    assert tile_res.extractions[0].detected_type == "SUBMITTAL"
    assert tile_res.extractions[0].verification_status == "PASS"

    # B. Adversarial HVAC Submittal: LLM tries to hide a "PROPOSED SUBSTITUTION" & fails airflow
    hvac_pdf = _make_pdf(
        tmp_path / "hvac_submittal.pdf",
        [
            "SUBMITTAL # SUB-2334-04 — PROPOSED SUBSTITUTION",
            "Spec Section: 23 34 00 HVAC Fans",
            "Specified Manufacturer: Greenheck | Submitted Manufacturer: GenericAir Co.",
            "Airflow: Specified >= 2,500 CFM | Submitted 1,900 CFM",
        ],
    )
    hvac_payload = {
        "submittal_number": "SUB-2334-04",
        "spec_section": "23 34 00",
        "product_name": "Exhaust Fan EF-2",
        "specified_manufacturer": "Greenheck",
        "submitted_manufacturer": "GenericAir Co.",
        "is_substitution": False,  # LLM tries to omit substitution flag
        "substitution_allowed": False,
        "requirements": [
            {
                "parameter": "airflow",
                "specified_value": ">= 2,500 CFM",
                "submitted_value": "1,900 CFM",
                "citation_page": 1,
                "citation_snippet": "Airflow: Specified >= 2,500 CFM | Submitted 1,900 CFM",
            }
        ],
        "citations": [],
    }
    hvac_client = LLMClient(
        profile="local",
        cache_dir=tmp_path / "cache_hvac",
        completion_fn=lambda _m, _mid: (json.dumps(hvac_payload), 60, 40),
    )
    hvac_res = run_pipeline(
        file_path=hvac_pdf,
        profile="submittal_spec_verifier",
        llm_client=hvac_client,
    )
    assert hvac_res.status == "PROCESSED_FAIL"
    reasons = [c.reason for c in hvac_res.extractions[0].checks if c.reason]
    assert "UNAPPROVED_SUBSTITUTION_PROHIBITED" in reasons
    assert "OUT_OF_SPEC_BOUND" in reasons

    # C. Confirm API exposes submittal_spec_verifier in /profiles
    with TestClient(app) as client:
        profs = client.get("/profiles").json()["profiles"]
        assert "submittal_spec_verifier" in profs


def test_external_finish_schedule_xlsx_csv_json_and_api_cutsheet(tmp_path: Path) -> None:
    from openpyxl import Workbook

    from doc_reconcile.core.spec_schedule import load_spec_schedule

    # 1. Build a wide-matrix multi-trade Finish & Equipment Schedule (.xlsx)
    xlsx_path = tmp_path / "project_finish_schedule.xlsx"
    wb = Workbook()
    ws = wb.active
    assert ws is not None
    ws.title = "Schedules"
    ws.append(
        [
            "Tag",
            "Spec Section",
            "Manufacturer",
            "Substitution Allowed",
            "Slab Thickness",
            "Stone Finish",
            "Water Absorption",
            "Standards",
        ]
    )
    ws.append(
        [
            "ST-01",
            "09 63 40",
            "Carrara Stone Works",
            "No",
            ">= 3/4 in",
            "Honed Bianco Carrara",
            "Max 0.4%",
            "ASTM C503",
        ]
    )
    ws.append(
        [
            "TL-04",
            "09 30 00",
            "Daltile",
            "Yes",
            ">= 9 mm",
            "Matte Porcelain",
            "Max 0.5%",
            "ANSI A326.3",
        ]
    )
    wb.save(xlsx_path)
    wb.close()

    loaded_xlsx = load_spec_schedule(xlsx_path)
    assert len(loaded_xlsx.items) == 2
    assert loaded_xlsx.items[0].item_tag == "ST-01"
    assert loaded_xlsx.items[0].substitution_allowed is False

    # 2. CSV long-format schedule loader check
    csv_path = tmp_path / "hvac_schedule.csv"
    csv_path.write_text(
        "Tag,Spec Section,Manufacturer,Parameter,Specified,Unit\n"
        "EF-2,23 34 00,Greenheck,Airflow,>= 2500,CFM\n"
        "EF-2,23 34 00,Greenheck,Sound Level,<= 55,dBA\n",
        encoding="utf-8",
    )
    loaded_csv = load_spec_schedule(csv_path)
    assert len(loaded_csv.items) == 1
    assert len(loaded_csv.items[0].requirements) == 2

    # 3. JSON flat schedule loader check
    json_path = tmp_path / "simple_spec.json"
    json_path.write_text(json.dumps({"wet_dcof": ">= 0.42 DCOF"}), encoding="utf-8")
    assert len(load_spec_schedule(json_path).items[0].requirements) == 1

    # 4. Standalone marble cut sheet PDF (NO 'Specified' values printed inside the PDF!)
    marble_pdf = _make_pdf(
        tmp_path / "carrara_cutsheet.pdf",
        [
            "PRODUCT DATA SHEET — TAG ST-01",
            "Carrara Stone Works — Honed Bianco Carrara Marble Slab",
            "Nominal Thickness: 20 mm",
            "Finish: Honed Bianco Carrara",
            "Water Absorption (ASTM C97): 0.25%",
            "Compliance: Exceeds ASTM C503 Marble Dimension Stone",
        ],
    )
    cutsheet_payload = {
        "spec_section": "09 63 40",
        "item_tag": "ST-01",
        "product_name": "Honed Bianco Carrara Marble Slab",
        "submitted_manufacturer": "Carrara Stone Works",
        "is_substitution": False,
        "requirements": [
            {
                "parameter": "Slab Thickness",
                "specified_value": None,
                "submitted_value": "20 mm",
                "citation_page": 1,
                "citation_snippet": "Nominal Thickness: 20 mm",
            },
            {
                "parameter": "Stone Finish",
                "specified_value": None,
                "submitted_value": "Honed Bianco Carrara",
                "citation_page": 1,
                "citation_snippet": "Finish: Honed Bianco Carrara",
            },
            {
                "parameter": "Water Absorption",
                "specified_value": None,
                "submitted_value": "0.25%",
                "citation_page": 1,
                "citation_snippet": "Water Absorption (ASTM C97): 0.25%",
            },
            {
                "parameter": "Standards",
                "specified_value": None,
                "submitted_value": "ASTM C503",
                "citation_page": 1,
                "citation_snippet": "Compliance: Exceeds ASTM C503 Marble Dimension Stone",
            },
        ],
        "citations": [],
    }
    stub_client = LLMClient(
        profile="local",
        cache_dir=tmp_path / "cache_marble",
        completion_fn=lambda _m, _mid: (json.dumps(cutsheet_payload), 70, 50),
    )

    # End-to-end API upload with attached XLSX schedule
    app.state.llm_client_override = stub_client
    try:
        with TestClient(app) as client:
            # Reject schedule attached to non-submittal profile
            with marble_pdf.open("rb") as pf, xlsx_path.open("rb") as sf:
                bad_prof = client.post(
                    "/jobs",
                    files={
                        "file": ("carrara.pdf", pf, "application/pdf"),
                        "spec_schedule": ("sched.xlsx", sf, "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet"),
                    },
                    data={"profile": "quote_normalizer"},
                )
            assert bad_prof.status_code == 400

            # Valid submittal + schedule upload passes deterministically (20 mm >= 3/4 in)
            with marble_pdf.open("rb") as pf, xlsx_path.open("rb") as sf:
                ok_resp = client.post(
                    "/jobs",
                    files={
                        "file": ("carrara.pdf", pf, "application/pdf"),
                        "spec_schedule": ("sched.xlsx", sf, "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet"),
                    },
                    data={"profile": "submittal_spec_verifier"},
                )
            assert ok_resp.status_code == 202, ok_resp.text
            job = client.get(f"/jobs/{ok_resp.json()['job_id']}").json()
            assert job["status"] == "COMPLETED"
            assert job["document_status"] == "PROCESSED"
            assert job["extractions"][0]["verification_status"] == "PASS"
    finally:
        app.state.llm_client_override = None

    # Missing required schedule parameter must FAIL (zero silent omissions)
    incomplete_payload = dict(cutsheet_payload)
    incomplete_payload["requirements"] = cutsheet_payload["requirements"][:2]
    inc_client = LLMClient(
        profile="local",
        cache_dir=tmp_path / "cache_marble_inc",
        completion_fn=lambda _m, _mid: (json.dumps(incomplete_payload), 70, 40),
    )
    inc_res = run_pipeline(
        file_path=marble_pdf,
        profile="submittal_spec_verifier",
        llm_client=inc_client,
        spec_schedule_path=xlsx_path,
    )
    assert inc_res.status == "PROCESSED_FAIL"
    miss_reasons = [c.reason for c in inc_res.extractions[0].checks if c.reason]
    assert "MISSING_SCHEDULE_PARAMETER" in miss_reasons
