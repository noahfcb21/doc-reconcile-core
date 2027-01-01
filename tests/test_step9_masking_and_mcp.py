import io
import json
import os
import subprocess
import sys
from pathlib import Path
from uuid import uuid4

from psycopg.types.json import Jsonb
from pydantic import BaseModel

from doc_reconcile.adapters.llm_client import LLMClient
from doc_reconcile.core.db import get_connection, run_migrations
from doc_reconcile.core.masking import mask_sensitive_entities
from doc_reconcile.core.sample_gen import generate_starter_samples
from doc_reconcile.mcp_server import handle_mcp_request, serve_stdio


class _ContactSample(BaseModel):
    vendor_email: str
    vendor_phone: str
    tax_id: str
    address: str
    price: str


def test_entity_masking_redacts_pii_preserves_specs_and_unmasks_cleanly() -> None:
    raw = (
        "Contact: sales@acme-supply.com | Phone: (301) 555-0199 | EIN: 52-1234567\n"
        "Address: 1450 Rockville Pike, Suite 200\n"
        "Spec Section 09 30 00 | Tile 12 x 24 in | Price: $4,250.00 | Date: 2026-06-01"
    )
    masked, mmap = mask_sensitive_entities(raw)
    assert "sales@acme-supply.com" not in masked
    assert "(301) 555-0199" not in masked
    assert "52-1234567" not in masked
    assert "1450 Rockville Pike" not in masked
    assert "Suite 200" not in masked
    # Engineering specs, prices, dates, and CSI sections remain untouched
    assert "09 30 00" in masked
    assert "$4,250.00" in masked
    assert "2026-06-01" in masked
    assert mmap.total_masked == 4
    assert mmap.unmask_text(masked) == raw


def test_llm_client_masks_outbound_prompt_and_unmasks_structured_response(tmp_path: Path) -> None:
    seen_prompts: list[str] = []

    def frontier_stub(messages: list[dict[str, str]], _model_id: str) -> tuple[str, int, int]:
        user_msg = messages[-1]["content"]
        seen_prompts.append(user_msg)
        # Verify raw PII never reached the outbound provider
        assert "qa@biolab.org" not in user_msg
        assert "301-555-0144" not in user_msg
        assert "52-7654321" not in user_msg
        assert "742 Evergreen Street" not in user_msg
        return (
            json.dumps(
                {
                    "vendor_email": "__EMAIL_1__",
                    "vendor_phone": "__PHONE_1__",
                    "tax_id": "__TAXID_1__",
                    "address": "__ADDR_1__",
                    "price": "$1,200.00",
                }
            ),
            45,
            25,
        )

    client = LLMClient(
        profile="local",
        cache_dir=tmp_path / "mask_cache",
        completion_fn=frontier_stub,
        mask_entities=True,
    )
    segment_text = (
        "Email: qa@biolab.org | Tel: 301-555-0144 | EIN: 52-7654321\n"
        "Ship To: 742 Evergreen Street | Total: $1,200.00"
    )
    res = client.extract_structured(
        segment_text=segment_text,
        segment_sha256="mask_test_sha",
        system_prompt="Extract contact fields.",
        response_model=_ContactSample,
        use_cache=False,
    )
    assert len(seen_prompts) == 1
    assert res.masked_entity_count == 4
    assert res.parsed.vendor_email == "qa@biolab.org"
    assert res.parsed.vendor_phone == "301-555-0144"
    assert res.parsed.tax_id == "52-7654321"
    assert res.parsed.address == "742 Evergreen Street"
    assert res.parsed.price == "$1,200.00"


def test_mcp_server_stdio_handshake_tools_list_and_reconcile(tmp_path: Path) -> None:
    run_migrations()
    samples = generate_starter_samples(out_dir=tmp_path / "mcp_samples")
    coa_pdf = samples["coa_clean"]

    with get_connection() as conn, conn.transaction():
        d_row = conn.execute(
            """
            INSERT INTO documents (file_sha256, original_filename, byte_size, status)
            VALUES (%s, 'mcp_seeded_job.pdf', 512, 'PROCESSED')
            RETURNING id;
            """,
            (uuid4().hex + uuid4().hex,),
        ).fetchone()
        assert d_row is not None
        j_row = conn.execute(
            """
            INSERT INTO jobs (profile, status, document_id, original_filename, result_json)
            VALUES ('submittal_spec_verifier', 'COMPLETED', %s, 'mcp_seeded_job.pdf', %s)
            RETURNING id;
            """,
            (d_row[0], Jsonb({"status": "PROCESSED", "segment_count": 1, "extractions": []})),
        ).fetchone()
        assert j_row is not None
        seeded_job_id = str(j_row[0])
        conn.execute(
            """
            INSERT INTO audit_events (document_id, event_type, stage, actor, payload)
            VALUES (%s, 'DOCUMENT_INGESTED', 'ingest', 'mcp-test', %s);
            """,
            (d_row[0], Jsonb({"filename": "mcp_seeded_job.pdf"})),
        )

    requests = [
        {"jsonrpc": "2.0", "id": 1, "method": "initialize", "params": {}},
        {"jsonrpc": "2.0", "method": "notifications/initialized"},
        {"jsonrpc": "2.0", "id": 2, "method": "tools/list"},
        {
            "jsonrpc": "2.0",
            "id": 3,
            "method": "tools/call",
            "params": {"name": "list_profiles", "arguments": {}},
        },
        {
            "jsonrpc": "2.0",
            "id": 4,
            "method": "tools/call",
            "params": {
                "name": "reconcile_document",
                "arguments": {
                    "file_path": str(coa_pdf),
                    "profile": "coa_spec_verifier",
                    "skip_llm": True,
                },
            },
        },
        {
            "jsonrpc": "2.0",
            "id": 5,
            "method": "tools/call",
            "params": {
                "name": "list_recent_jobs",
                "arguments": {"limit": 10, "q": "mcp_seeded_job"},
            },
        },
        {
            "jsonrpc": "2.0",
            "id": 6,
            "method": "tools/call",
            "params": {
                "name": "get_job_audit_trail",
                "arguments": {"job_id": seeded_job_id},
            },
        },
    ]
    in_buf = io.StringIO("\n".join(json.dumps(r) for r in requests) + "\n")
    out_buf = io.StringIO()

    rc = serve_stdio(stdin=in_buf, stdout=out_buf)
    assert rc == 0

    responses = [json.loads(line) for line in out_buf.getvalue().splitlines() if line.strip()]
    assert [r["id"] for r in responses] == [1, 2, 3, 4, 5, 6]
    assert responses[0]["result"]["serverInfo"]["name"] == "doc-reconcile-core"

    tool_names = {t["name"] for t in responses[1]["result"]["tools"]}
    assert {
        "list_profiles",
        "reconcile_document",
        "list_recent_jobs",
        "get_job_audit_trail",
        "compare_quote_jobs",
    }.issubset(tool_names)

    prof_payload = json.loads(responses[2]["result"]["content"][0]["text"])
    assert "submittal_spec_verifier" in prof_payload["profiles"]

    rec_payload = json.loads(responses[3]["result"]["content"][0]["text"])
    assert responses[3]["result"]["isError"] is False
    assert rec_payload["status"] == "EXTRACTED"
    assert rec_payload["extractions"][0]["skipped"] is True
    assert rec_payload["extractions"][0]["skip_reason"] == "SKIP_LLM"
    assert rec_payload["segment_count"] == 1

    jobs_payload = json.loads(responses[4]["result"]["content"][0]["text"])
    assert any(j["job_id"] == seeded_job_id for j in jobs_payload["jobs"])

    audit_payload = json.loads(responses[5]["result"]["content"][0]["text"])
    assert any(e["event_type"] == "DOCUMENT_INGESTED" for e in audit_payload["events"])

    # Unknown tool returns JSON-RPC -32601 error
    err = handle_mcp_request(
        {
            "jsonrpc": "2.0",
            "id": 99,
            "method": "tools/call",
            "params": {"name": "nonexistent_tool", "arguments": {}},
        }
    )
    assert err is not None
    assert err["error"]["code"] == -32601

    # Invalid tool input returns isError=True without crashing the server
    bad_limit = handle_mcp_request(
        {
            "jsonrpc": "2.0",
            "id": 100,
            "method": "tools/call",
            "params": {"name": "list_recent_jobs", "arguments": {"limit": 999}},
        }
    )
    assert bad_limit is not None
    assert bad_limit["result"]["isError"] is True


def test_mcp_cli_subprocess_emits_clean_stdout_jsonrpc() -> None:
    cli_bin = Path(sys.executable).with_name("doc-reconcile")
    assert cli_bin.is_file(), f"Expected console script at {cli_bin}"

    frames = [
        {"jsonrpc": "2.0", "id": 1, "method": "initialize", "params": {}},
        {"jsonrpc": "2.0", "id": 2, "method": "tools/list"},
    ]
    payload = "\n".join(json.dumps(f) for f in frames) + "\n"
    proc = subprocess.run(
        [str(cli_bin), "mcp"],
        input=payload,
        text=True,
        capture_output=True,
        env=os.environ.copy(),
        timeout=20,
        check=False,
    )
    assert proc.returncode == 0, f"stderr={proc.stderr}"
    lines = [ln for ln in proc.stdout.splitlines() if ln.strip()]
    assert len(lines) == 2, f"Unexpected stdout noise: {proc.stdout!r}"
    parsed = [json.loads(ln) for ln in lines]
    assert [r["id"] for r in parsed] == [1, 2]
    assert parsed[0]["result"]["serverInfo"]["name"] == "doc-reconcile-core"
