from uuid import UUID, uuid4

import psycopg
import pytest
from fastapi.testclient import TestClient
from psycopg.types.json import Jsonb

from doc_reconcile.api import app
from doc_reconcile.core.db import get_connection, run_migrations


def _seed_doc_and_job(
    *,
    doc_status: str = "PROCESSED",
    job_status: str = "COMPLETED",
    profile: str = "coa_spec_verifier",
    existing_doc_id: UUID | None = None,
) -> tuple[UUID, UUID]:
    run_migrations()
    with get_connection() as conn, conn.transaction():
        if existing_doc_id is None:
            doc_row = conn.execute(
                """
                INSERT INTO documents (file_sha256, original_filename, byte_size, status)
                VALUES (%s, %s, 1024, %s)
                RETURNING id;
                """,
                (uuid4().hex + uuid4().hex, "review_fixture.pdf", doc_status),
            ).fetchone()
            assert doc_row is not None
            doc_id = doc_row[0]
        else:
            doc_id = existing_doc_id

        job_row = conn.execute(
            """
            INSERT INTO jobs (profile, status, document_id, original_filename, result_json)
            VALUES (%s, %s, %s, 'review_fixture.pdf', %s)
            RETURNING id;
            """,
            (
                profile,
                job_status,
                doc_id,
                Jsonb({"status": doc_status, "segment_count": 1, "extractions": []}),
            ),
        ).fetchone()
        assert job_row is not None
        return doc_id, job_row[0]


def test_human_review_approve_and_audit_trail() -> None:
    doc_id, job_id = _seed_doc_and_job(doc_status="PROCESSED_NEEDS_REVIEW")
    with TestClient(app) as client:
        resp = client.post(
            f"/jobs/{job_id}/review",
            json={
                "decision": "APPROVED",
                "reviewer": "QA Lead",
                "notes": "Verified lot label manually.",
            },
        )
        assert resp.status_code == 201, resp.text
        ev = resp.json()
        assert ev["decision"] == "APPROVED"
        assert ev["reviewer"] == "QA Lead"
        assert ev["document_status_at_review"] == "PROCESSED_NEEDS_REVIEW"

        detail = client.get(f"/jobs/{job_id}").json()
        assert detail["review_status"] == "APPROVED"
        assert detail["reviewed_by"] == "QA Lead"
        assert detail["document_status"] == "PROCESSED_NEEDS_REVIEW"
        assert len(detail["review_history"]) == 1
        assert detail["review_history"][0]["event_id"] == ev["event_id"]

        listed = client.get("/jobs?limit=50").json()
        match = next(item for item in listed if item["job_id"] == str(job_id))
        assert match["review_status"] == "APPROVED"
        assert match["reviewed_by"] == "QA Lead"

    # Confirm append-only trigger blocks mutation of human_review audit rows
    with (
        pytest.raises(psycopg.errors.RaiseException),
        get_connection() as conn,
        conn.transaction(),
    ):
            conn.execute(
                "UPDATE audit_events SET actor = 'tampered' WHERE id = %s;",
                (ev["event_id"],),
            )

    # Confirm documents.status was never mutated by human review
    with get_connection() as conn:
        row = conn.execute(
            "SELECT status FROM documents WHERE id = %s;",
            (doc_id,),
        ).fetchone()
        assert row is not None and row[0] == "PROCESSED_NEEDS_REVIEW"


def test_human_review_guardrails_and_append_only_history() -> None:
    doc_id, fail_job_id = _seed_doc_and_job(doc_status="PROCESSED_FAIL")

    with TestClient(app) as client:
        # Seed RUNNING job after lifespan startup recovery so it stays genuinely RUNNING
        _, running_job_id = _seed_doc_and_job(doc_status="INGESTED", job_status="RUNNING")
        assert client.get(f"/jobs/{running_job_id}").json()["status"] == "RUNNING"

        # Block review on non-COMPLETED job
        r_run = client.post(
            f"/jobs/{running_job_id}/review",
            json={"decision": "REJECTED", "reviewer": "QA", "notes": "Job still running test."},
        )
        assert r_run.status_code == 409

        # Block plain APPROVED on PROCESSED_FAIL
        r_app = client.post(
            f"/jobs/{fail_job_id}/review",
            json={"decision": "APPROVED", "reviewer": "QA", "notes": "Looks fine to me."},
        )
        assert r_app.status_code == 409

        # Block short rationale on OVERRIDDEN and REJECTED
        r_short = client.post(
            f"/jobs/{fail_job_id}/review",
            json={"decision": "OVERRIDDEN", "reviewer": "QA", "notes": "ok"},
        )
        assert r_short.status_code == 422

        # Override with rationale succeeds
        r_ovr = client.post(
            f"/jobs/{fail_job_id}/review",
            json={
                "decision": "OVERRIDDEN",
                "reviewer": "Senior Estimator",
                "notes": "Vendor issued written credit memo correcting line 3 math.",
            },
        )
        assert r_ovr.status_code == 201

        # Subsequent REJECTED appends a second immutable event without deleting the first
        r_rej = client.post(
            f"/jobs/{fail_job_id}/review",
            json={
                "decision": "REJECTED",
                "reviewer": "Project Manager",
                "notes": "Credit memo expired; requesting revised quote PDF.",
            },
        )
        assert r_rej.status_code == 201

        detail = client.get(f"/jobs/{fail_job_id}").json()
        assert detail["review_status"] == "REJECTED"
        assert detail["reviewed_by"] == "Project Manager"
        assert detail["document_status"] == "PROCESSED_FAIL"
        assert [h["decision"] for h in detail["review_history"]] == [
            "REJECTED",
            "OVERRIDDEN",
        ]

    # Dedup isolation: second job referencing same document_id stays unreviewed
    _, second_job_id = _seed_doc_and_job(
        doc_status="PROCESSED_FAIL",
        existing_doc_id=doc_id,
    )
    with TestClient(app) as client:
        second = client.get(f"/jobs/{second_job_id}").json()
        assert second["review_status"] is None
        assert second["review_history"] == []


def test_review_ui_serves_csp_safe_signoff_controls() -> None:
    with TestClient(app) as client:
        js_resp = client.get("/ui/app.js")
        assert js_resp.status_code == 200
        js = js_resp.text
        assert "renderHumanReviewCard" in js
        assert "/review" in js
        assert "innerHTML" not in js


def test_job_archive_restore_bulk_dismiss_and_filters() -> None:
    _, failed_id = _seed_doc_and_job(doc_status="INGESTED", job_status="FAILED")
    _, completed_id = _seed_doc_and_job(doc_status="PROCESSED", job_status="COMPLETED")

    with TestClient(app) as client:
        # Favicon does not 404
        assert client.get("/favicon.ico").status_code == 204

        # Seed RUNNING job after lifespan startup recovery so archive guard tests live RUNNING state
        _, running_id = _seed_doc_and_job(doc_status="INGESTED", job_status="RUNNING")
        assert client.get(f"/jobs/{running_id}").json()["status"] == "RUNNING"

        # Running jobs cannot be archived
        r_run = client.post(f"/jobs/{running_id}/archive")
        assert r_run.status_code == 409

        # Archive single completed job & confirm hidden from default /jobs
        r_arch = client.post(f"/jobs/{completed_id}/archive")
        assert r_arch.status_code == 200
        assert r_arch.json()["archived_at"] is not None

        active_ids = [j["job_id"] for j in client.get("/jobs?limit=100").json()]
        assert str(completed_id) not in active_ids

        archived_ids = [
            j["job_id"] for j in client.get("/jobs?limit=100&archived_only=true").json()
        ]
        assert str(completed_id) in archived_ids

        # Restore brings job back into active list
        r_rest = client.post(f"/jobs/{completed_id}/restore")
        assert r_rest.status_code == 200
        assert r_rest.json()["archived_at"] is None
        active_ids_after = [j["job_id"] for j in client.get("/jobs?limit=100").json()]
        assert str(completed_id) in active_ids_after

        # Bulk dismiss crashed jobs archives FAILED runs and records audit_events
        r_bulk = client.post("/jobs/archive-failed")
        assert r_bulk.status_code == 200
        assert r_bulk.json()["archived_count"] >= 1
        failed_detail = client.get(f"/jobs/{failed_id}").json()
        assert failed_detail["archived_at"] is not None

        # Status & filename filters work cleanly
        assert client.get("/jobs?status=INVALID").status_code == 400
        q_rows = client.get("/jobs?limit=50&q=review_fixture").json()
        assert any(j["job_id"] == str(completed_id) for j in q_rows)

    with get_connection() as conn:
        ev = conn.execute(
            """
            SELECT event_type FROM audit_events
            WHERE stage = 'job_lifecycle' AND payload->>'job_id' = %s
            ORDER BY id ASC;
            """,
            (str(completed_id),),
        ).fetchall()
        assert [r[0] for r in ev] == ["JOB_ARCHIVED", "JOB_RESTORED"]
