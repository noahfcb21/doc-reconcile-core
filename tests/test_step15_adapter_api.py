import json
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

from doc_reconcile.adapters.llm_client import LLMClient, StructuredExtractionError
from doc_reconcile.api import app
from doc_reconcile.core.db import get_connection, run_migrations
from doc_reconcile.core.pipeline import GenericSegmentSummary, run_pipeline
from doc_reconcile.core.sample_gen import generate_starter_samples


def test_llm_client_retry_recovery_and_disk_cache(tmp_path: Path) -> None:
    calls = 0

    def flaky_completion(
        _messages: list[dict[str, str]], _model_id: str
    ) -> tuple[str, int, int]:
        nonlocal calls
        calls += 1
        if calls == 1:
            return '{"document_type": "COA", "citations": [{"page": 0, "snippet": "bad"}]}', 50, 20
        valid = {
            "document_type": "COA",
            "issuer_name": "BIOGENIC REAGENTS INC.",
            "document_date": "2026-04-20",
            "reference_id": "BG-2026-0418",
            "key_facts": ["pH 7.41", "Purity 99.6%"],
            "citations": [{"page": 1, "snippet": "Lot No: BG-2026-0418"}],
        }
        return f"```json\n{json.dumps(valid)}\n```", 70, 35

    client = LLMClient(
        profile="local",
        cache_dir=tmp_path / "llm_cache",
        completion_fn=flaky_completion,
    )

    first = client.extract_structured(
        segment_text="Lot No: BG-2026-0418",
        segment_sha256="abc123",
        system_prompt="Extract CoA summary.",
        response_model=GenericSegmentSummary,
    )
    assert first.cache_hit is False
    assert first.attempts == 2
    assert first.parsed.reference_id == "BG-2026-0418"
    assert calls == 2

    second = client.extract_structured(
        segment_text="Lot No: BG-2026-0418",
        segment_sha256="abc123",
        system_prompt="Extract CoA summary.",
        response_model=GenericSegmentSummary,
    )
    assert second.cache_hit is True
    assert second.attempts == 0
    assert second.parsed == first.parsed
    assert calls == 2


def test_llm_client_raises_after_exhausting_retries(tmp_path: Path) -> None:
    def always_bad(
        _messages: list[dict[str, str]], _model_id: str
    ) -> tuple[str, int, int]:
        return "not valid json at all", 10, 5

    client = LLMClient(
        profile="local",
        cache_dir=tmp_path / "llm_cache",
        completion_fn=always_bad,
    )
    with pytest.raises(StructuredExtractionError, match="after 2 attempts"):
        client.extract_structured(
            segment_text="hello",
            segment_sha256="deadbeef",
            system_prompt="Extract summary.",
            response_model=GenericSegmentSummary,
        )


def test_migration_checksum_mismatch_raises(tmp_path: Path) -> None:
    mig_dir = tmp_path / "migs"
    mig_dir.mkdir()
    mig_file = mig_dir / "999_test_checksum.sql"
    mig_file.write_text("SELECT 1;", encoding="utf-8")

    try:
        run_migrations(migrations_dir=mig_dir)
        mig_file.write_text("SELECT 2;", encoding="utf-8")
        with pytest.raises(RuntimeError, match="checksum mismatch"):
            run_migrations(migrations_dir=mig_dir)
    finally:
        with get_connection() as conn, conn.transaction():
            conn.execute(
                "DELETE FROM schema_migrations WHERE filename = '999_test_checksum.sql';"
            )


def test_pipeline_and_fastapi_background_job_lifecycle(tmp_path: Path) -> None:
    samples = generate_starter_samples(out_dir=tmp_path)

    def stub_completion(
        _messages: list[dict[str, str]], _model_id: str
    ) -> tuple[str, int, int]:
        payload = {
            "document_type": "BUNDLE_PART",
            "issuer_name": "SYNTHETIC VENDOR",
            "document_date": "2026-12-01",
            "reference_id": "REF-1",
            "key_facts": ["Verified stub extraction"],
            "citations": [{"page": 1, "snippet": "Synthetic snippet"}],
        }
        return json.dumps(payload), 40, 25

    stub_client = LLMClient(
        profile="local",
        cache_dir=tmp_path / "api_cache",
        completion_fn=stub_completion,
    )

    # 1. Direct pipeline run on 4-page bundle (2 active segments + 1 skipped T&C)
    pipe_res = run_pipeline(
        samples["bundle_mixed"],
        actor="pytest",
        llm_client=stub_client,
    )
    assert pipe_res.status == "PROCESSED"
    assert pipe_res.segment_count == 3
    assert sum(1 for e in pipe_res.extractions if not e.skipped) == 2
    assert sum(1 for e in pipe_res.extractions if e.skipped) == 1

    # 2. FastAPI POST /jobs -> GET /jobs/{id}
    app.state.llm_client_override = stub_client
    try:
        with TestClient(app) as client:
            assert client.get("/health").json() == {"status": "ok"}

            with samples["coa_clean"].open("rb") as f:
                post_resp = client.post(
                    "/jobs",
                    files={"file": ("coa_clean_pbs_buffer.pdf", f, "application/pdf")},
                    data={"profile": "generic_summary"},
                )
            assert post_resp.status_code == 202
            job_id = post_resp.json()["job_id"]

            status_resp = client.get(f"/jobs/{job_id}")
            assert status_resp.status_code == 200
            body = status_resp.json()
            assert body["status"] == "COMPLETED"
            assert body["document_status"] == "PROCESSED"
            assert body["segment_count"] == 1
            assert body["extraction_count"] == 1
    finally:
        app.state.llm_client_override = None
