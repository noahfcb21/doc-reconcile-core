"""Zero-dependency local Model Context Protocol (MCP) server over stdio JSON-RPC 2.0.

Exposes doc-reconcile-core verification, multi-vendor quote comparison, and
immutable audit trail inspection to local AI coding agents.
All diagnostic logs write strictly to stderr; stdout carries only JSON-RPC frames.
"""

import json
import sys
from pathlib import Path
from typing import TextIO
from uuid import UUID

import psycopg
from fastapi import HTTPException

from doc_reconcile import __version__
from doc_reconcile.adapters.llm_client import StructuredExtractionError
from doc_reconcile.api import (
    CompareJobsRequest,
    compare_quote_jobs,
    get_job_audit_trail,
    list_jobs,
)
from doc_reconcile.core.db import close_pools, run_migrations
from doc_reconcile.core.pipeline import run_pipeline
from doc_reconcile.profiles.registry import list_profiles

MCP_PROTOCOL_VERSION = "2024-11-05"

_TOOL_ERRORS = (
    HTTPException,
    ValueError,
    TypeError,
    OSError,
    LookupError,
    RuntimeError,
    StructuredExtractionError,
    psycopg.Error,
)

MCP_TOOLS: list[dict[str, object]] = [
    {
        "name": "list_profiles",
        "description": "List all available deterministic document verification profiles.",
        "inputSchema": {
            "type": "object",
            "properties": {},
            "additionalProperties": False,
        },
    },
    {
        "name": "reconcile_document",
        "description": (
            "Run the deterministic-first reconciliation pipeline on a local PDF or XLSX file. "
            "Supports CoAs, supplier quotes, and CSI construction submittals with optional "
            "external Project Spec / Finish Schedules."
        ),
        "inputSchema": {
            "type": "object",
            "properties": {
                "file_path": {
                    "type": "string",
                    "description": "Absolute or relative path to a local .pdf or .xlsx file.",
                },
                "profile": {
                    "type": "string",
                    "default": "generic_summary",
                    "description": (
                        "Verification profile: quote_normalizer, submittal_spec_verifier, "
                        "coa_spec_verifier, or generic_summary."
                    ),
                },
                "spec_schedule_path": {
                    "type": "string",
                    "description": "Optional .json, .csv, or .xlsx schedule for submittal_spec_verifier.",
                },
                "skip_llm": {
                    "type": "boolean",
                    "default": False,
                    "description": "If true, runs CPU ingest, triage, extraction, and split only.",
                },
                "report_path": {
                    "type": "string",
                    "description": "Optional output path for the sanitized .xlsx verification workbook.",
                },
            },
            "required": ["file_path"],
            "additionalProperties": False,
        },
    },
    {
        "name": "list_recent_jobs",
        "description": "List recent verification jobs from PostgreSQL with check counts and sign-off status.",
        "inputSchema": {
            "type": "object",
            "properties": {
                "limit": {"type": "integer", "minimum": 1, "maximum": 100, "default": 20},
                "status": {
                    "type": "string",
                    "enum": ["FAILED", "COMPLETED", "NEEDS_ACTION", "SIGNED_OFF"],
                },
                "q": {"type": "string", "description": "Filename or profile search substring."},
                "include_archived": {"type": "boolean", "default": False},
            },
            "additionalProperties": False,
        },
    },
    {
        "name": "get_job_audit_trail",
        "description": "Retrieve the append-only audit_events ledger for a specific job_id.",
        "inputSchema": {
            "type": "object",
            "properties": {
                "job_id": {"type": "string", "description": "UUID of the job."},
            },
            "required": ["job_id"],
            "additionalProperties": False,
        },
    },
    {
        "name": "compare_quote_jobs",
        "description": (
            "Compare 2+ verified quote_normalizer jobs (or 1 multi-quote bundle) side-by-side "
            "with zero extra LLM calls and generate a sanitized comparison .xlsx workbook."
        ),
        "inputSchema": {
            "type": "object",
            "properties": {
                "job_ids": {
                    "type": "array",
                    "items": {"type": "string"},
                    "minItems": 1,
                    "maxItems": 10,
                },
                "match_threshold": {
                    "type": "number",
                    "minimum": 0.1,
                    "maximum": 1.0,
                    "default": 0.5,
                },
                "actor": {"type": "string", "default": "mcp-agent"},
            },
            "required": ["job_ids"],
            "additionalProperties": False,
        },
    },
]


def _execute_tool(name: str, arguments: dict[str, object]) -> dict[str, object]:
    if name == "list_profiles":
        return {"profiles": list_profiles()}

    if name == "reconcile_document":
        raw_file = str(arguments.get("file_path") or "").strip()
        if not raw_file:
            raise ValueError("file_path is required")
        profile = str(arguments.get("profile") or "generic_summary")
        skip_llm = bool(arguments.get("skip_llm", False))
        raw_sched = arguments.get("spec_schedule_path")
        sched_path = Path(str(raw_sched)) if raw_sched else None
        raw_rep = arguments.get("report_path")
        rep_path = Path(str(raw_rep)) if raw_rep else None

        res = run_pipeline(
            file_path=Path(raw_file),
            profile=profile,
            actor="mcp-agent",
            skip_llm=skip_llm,
            report_path=rep_path,
            spec_schedule_path=sched_path,
        )
        return res.model_dump(mode="json")

    if name == "list_recent_jobs":
        raw_limit = arguments.get("limit", 20)
        limit = int(raw_limit) if not isinstance(raw_limit, bool) else -1
        if not 1 <= limit <= 100:
            raise ValueError("limit must be an integer between 1 and 100")
        status = str(arguments["status"]) if arguments.get("status") else None
        q = str(arguments["q"]) if arguments.get("q") else None
        include_archived = bool(arguments.get("include_archived", False))
        rows = list_jobs(
            limit=limit,
            include_archived=include_archived,
            archived_only=False,
            status=status,
            q=q,
        )
        return {"jobs": [r.model_dump(mode="json") for r in rows]}

    if name == "get_job_audit_trail":
        jid = UUID(str(arguments["job_id"]))
        events = get_job_audit_trail(jid)
        return {"events": [e.model_dump(mode="json") for e in events]}

    if name == "compare_quote_jobs":
        raw_ids = arguments.get("job_ids")
        if not isinstance(raw_ids, list) or not raw_ids:
            raise ValueError("job_ids must be a non-empty list of UUID strings")
        req = CompareJobsRequest(
            job_ids=[UUID(str(x)) for x in raw_ids],
            match_threshold=float(arguments.get("match_threshold", 0.5)),
            actor=str(arguments.get("actor") or "mcp-agent"),
        )
        cmp_res = compare_quote_jobs(req)
        return cmp_res.model_dump(mode="json")

    raise KeyError(f"Unknown MCP tool: {name}")


def handle_mcp_request(request: dict[str, object]) -> dict[str, object] | None:
    """Process a single JSON-RPC 2.0 MCP message and return a response (or None for notifications)."""
    req_id = request.get("id")
    method = str(request.get("method") or "")
    params = request.get("params")
    if not isinstance(params, dict):
        params = {}

    if req_id is None and method.startswith("notifications/"):
        return None

    if method == "initialize":
        return {
            "jsonrpc": "2.0",
            "id": req_id,
            "result": {
                "protocolVersion": MCP_PROTOCOL_VERSION,
                "capabilities": {"tools": {"listChanged": False}},
                "serverInfo": {
                    "name": "doc-reconcile-core",
                    "version": __version__,
                },
            },
        }

    if method == "ping":
        return {"jsonrpc": "2.0", "id": req_id, "result": {}}

    if method == "tools/list":
        return {"jsonrpc": "2.0", "id": req_id, "result": {"tools": MCP_TOOLS}}

    if method == "tools/call":
        tool_name = str(params.get("name") or "")
        raw_args = params.get("arguments")
        args = raw_args if isinstance(raw_args, dict) else {}
        try:
            data = _execute_tool(tool_name, args)
            return {
                "jsonrpc": "2.0",
                "id": req_id,
                "result": {
                    "content": [{"type": "text", "text": json.dumps(data, indent=2)}],
                    "isError": False,
                },
            }
        except KeyError as exc:
            return {
                "jsonrpc": "2.0",
                "id": req_id,
                "error": {"code": -32601, "message": str(exc)},
            }
        except _TOOL_ERRORS as exc:
            detail = exc.detail if isinstance(exc, HTTPException) else str(exc)
            return {
                "jsonrpc": "2.0",
                "id": req_id,
                "result": {
                    "content": [{"type": "text", "text": f"Tool error: {detail}"}],
                    "isError": True,
                },
            }

    return {
        "jsonrpc": "2.0",
        "id": req_id,
        "error": {"code": -32601, "message": f"Method not found: {method}"},
    }


def serve_stdio(
    stdin: TextIO | None = None,
    stdout: TextIO | None = None,
) -> int:
    """Run the newline-delimited JSON-RPC 2.0 MCP server loop over stdio."""
    in_stream = stdin or sys.stdin
    out_stream = stdout or sys.stdout
    run_migrations()
    try:
        for raw_line in in_stream:
            line = raw_line.strip()
            if not line:
                continue
            try:
                msg = json.loads(line)
                if not isinstance(msg, dict):
                    raise TypeError("JSON-RPC payload must be an object")
            except (ValueError, TypeError) as exc:
                err_resp = {
                    "jsonrpc": "2.0",
                    "id": None,
                    "error": {"code": -32700, "message": f"Parse error: {exc}"},
                }
                out_stream.write(json.dumps(err_resp) + "\n")
                out_stream.flush()
                continue

            resp = handle_mcp_request(msg)
            if resp is not None:
                out_stream.write(json.dumps(resp) + "\n")
                out_stream.flush()
    finally:
        close_pools()
    return 0
