import argparse
import sys
from pathlib import Path

from doc_reconcile.adapters.llm_client import LLMClient
from doc_reconcile.core.db import close_pools, run_migrations
from doc_reconcile.core.eval_runner import run_golden_eval
from doc_reconcile.core.pipeline import run_pipeline
from doc_reconcile.profiles.quote_normalizer import compare_quote_files
from doc_reconcile.profiles.registry import list_profiles


def _add_llm_override_args(parser: argparse.ArgumentParser) -> None:
    parser.add_argument(
        "--model-profile",
        default=None,
        choices=["local", "frontier"],
        help="Override MODEL_PROFILE (local or frontier)",
    )
    parser.add_argument(
        "--model",
        default=None,
        help="Override model ID (e.g. qwen2.5-coder:7b)",
    )
    parser.add_argument(
        "--base-url",
        default=None,
        help="Override OpenAI-compatible base URL (e.g. http://127.0.0.1:8085/v1)",
    )
    parser.add_argument(
        "--no-cache",
        action="store_true",
        help="Bypass LLM disk cache for this run",
    )
    parser.add_argument(
        "--timeout",
        type=float,
        default=None,
        help="Per-request LLM timeout in seconds",
    )
    parser.add_argument(
        "--reasoning-effort",
        default=None,
        choices=["none", "low", "medium", "high"],
        help="Optional reasoning_effort override for reasoning models on /v1",
    )
    parser.add_argument(
        "--max-tokens",
        type=int,
        default=None,
        help="Override max completion tokens (default: 8192)",
    )


def _build_llm_client(args: argparse.Namespace) -> LLMClient | None:
    has_override = any(
        (
            args.model_profile is not None,
            args.model is not None,
            args.base_url is not None,
            args.no_cache,
            args.timeout is not None,
            args.reasoning_effort is not None,
            args.max_tokens is not None,
        )
    )
    if not has_override:
        return None
    return LLMClient(
        profile=args.model_profile,
        model_id=args.model,
        base_url=args.base_url,
        default_use_cache=not args.no_cache,
        timeout_seconds=args.timeout if args.timeout is not None else 120.0,
        reasoning_effort=args.reasoning_effort,
        max_tokens=args.max_tokens if args.max_tokens is not None else 8192,
    )


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(
        prog="doc-reconcile",
        description="Deterministic-first document reconciliation CLI",
    )
    sub = parser.add_subparsers(dest="command", required=True)

    sub.add_parser("migrate", help="Apply versioned SQL migrations")
    sub.add_parser("mcp", help="Start local stdio Model Context Protocol (MCP) server")

    run_p = sub.add_parser("run", help="Run the full pipeline on a PDF or XLSX file")
    run_p.add_argument("file", type=Path, help="Path to input .pdf or .xlsx file")
    run_p.add_argument(
        "--profile",
        default="generic_summary",
        choices=list_profiles(),
        help="Verification profile name",
    )
    run_p.add_argument("--skip-llm", action="store_true", help="Run CPU extraction/split only")
    run_p.add_argument("--report", type=Path, default=None, help="Optional .xlsx report path")
    run_p.add_argument(
        "--spec-schedule",
        type=Path,
        default=None,
        help="Optional external Project Spec / Finish Schedule (.json, .csv, .xlsx)",
    )
    _add_llm_override_args(run_p)

    cmp_p = sub.add_parser(
        "compare", help="Normalize and compare 2+ supplier quotes side by side"
    )
    cmp_p.add_argument("files", nargs="+", type=Path, help="2+ quote files (.pdf or .xlsx)")
    cmp_p.add_argument(
        "--report",
        required=True,
        type=Path,
        help="Output .xlsx side-by-side comparison workbook path",
    )
    _add_llm_override_args(cmp_p)

    eval_p = sub.add_parser("eval", help="Run the 28-document Golden Eval Suite")
    eval_p.add_argument(
        "--mode",
        default="offline",
        choices=["offline", "live"],
        help="offline=deterministic CI replay, live=real Ollama/frontier model",
    )
    eval_p.add_argument(
        "--model-profile",
        default="local",
        choices=["local", "frontier"],
        help="Model profile when running --mode live",
    )
    eval_p.add_argument(
        "--out-dir",
        type=Path,
        default=None,
        help="Output directory for JSON/Markdown scorecards",
    )
    eval_p.add_argument(
        "--model",
        default=None,
        help="Override model ID for --mode live (e.g. qwen2.5-coder:7b)",
    )
    eval_p.add_argument(
        "--base-url",
        default=None,
        help="Override OpenAI-compatible base URL (e.g. http://127.0.0.1:8085/v1)",
    )
    eval_p.add_argument(
        "--no-cache",
        action="store_true",
        help="Bypass LLM disk cache for true live latency/accuracy benchmarking",
    )
    eval_p.add_argument(
        "--timeout",
        type=float,
        default=180.0,
        help="Per-request LLM timeout in seconds (default: 180)",
    )
    eval_p.add_argument(
        "--reasoning-effort",
        default=None,
        choices=["none", "low", "medium", "high"],
        help="Optional reasoning_effort override for reasoning models on /v1",
    )

    args = parser.parse_args(argv)
    try:
        if args.command == "mcp":
            from doc_reconcile.mcp_server import serve_stdio

            return serve_stdio()

        if args.command == "migrate":
            applied = run_migrations()
            print("Applied:" if applied else "Up to date.", applied or "")
            return 0

        run_migrations()
        if args.command == "compare":
            cmp_res = compare_quote_files(
                file_paths=args.files,
                output_path=args.report,
                actor="cli",
                llm_client=_build_llm_client(args),
            )
            print(cmp_res.model_dump_json(indent=2))
            return 0

        if args.command == "eval":
            scorecard = run_golden_eval(
                mode=args.mode,
                model_profile=args.model_profile,
                out_dir=args.out_dir,
                model_id=args.model,
                base_url=args.base_url,
                use_cache=not args.no_cache,
                timeout_seconds=args.timeout,
                reasoning_effort=args.reasoning_effort,
            )
            print(scorecard.model_dump_json(indent=2))
            return 0 if scorecard.false_approval_count == 0 else 1

        client = None if args.skip_llm else _build_llm_client(args)
        result = run_pipeline(
            file_path=args.file,
            profile=args.profile,
            actor="cli",
            skip_llm=args.skip_llm,
            llm_client=client,
            report_path=args.report,
        )
        print(result.model_dump_json(indent=2))
        return 0
    finally:
        close_pools()


if __name__ == "__main__":
    sys.exit(main())
