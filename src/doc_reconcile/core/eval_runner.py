import json
import math
import re
import sys
import time
from datetime import date
from pathlib import Path
from typing import Literal

from openpyxl import load_workbook
from pydantic import BaseModel, Field

from doc_reconcile.adapters.llm_client import LLMClient
from doc_reconcile.core.config import PROJECT_ROOT
from doc_reconcile.core.golden_corpus import (
    GOLDEN_REFERENCE_DATE,
    GoldenCase,
    generate_golden_corpus,
)
from doc_reconcile.core.pipeline import run_pipeline

_FAIL_OR_BLOCK_STATUSES = {"PROCESSED_FAIL", "MANUAL_REVIEW"}


class EvalCaseOutcome(BaseModel):
    case_id: str
    category: str
    profile: str
    adversarial: bool
    expected_status: str
    actual_status: str
    expected_triage_reason: str | None = None
    actual_triage_reason: str | None = None
    expected_check_reasons: list[str] = Field(default_factory=list)
    actual_check_reasons: list[str] = Field(default_factory=list)
    passed: bool
    false_approval: bool
    segment_count: int
    latency_ms: int
    retries: int = 0
    prompt_tokens: int = 0
    completion_tokens: int = 0
    notes: str | None = None


class EvalScorecard(BaseModel):
    mode: Literal["offline", "live"]
    model_profile: str
    model_id: str
    total_cases: int
    passed_cases: int
    exact_accuracy_pct: float
    false_approval_count: int
    adversarial_passed: int
    adversarial_total: int
    p50_latency_ms: int
    p95_latency_ms: int
    total_retries: int = 0
    total_prompt_tokens: int
    total_completion_tokens: int
    estimated_cost_usd: float
    outcomes: list[EvalCaseOutcome] = Field(default_factory=list)


def _percentile(values: list[int], pct: float) -> int:
    if not values:
        return 0
    ordered = sorted(values)
    idx = max(0, math.ceil((pct / 100.0) * len(ordered)) - 1)
    return ordered[min(idx, len(ordered) - 1)]


def is_false_approval(expected_status: str, actual_status: str) -> bool:
    return expected_status in _FAIL_OR_BLOCK_STATUSES and actual_status == "PROCESSED"


def _verify_workbook_has_no_raw_formulas(xlsx_path: Path) -> bool:
    wb = load_workbook(xlsx_path, data_only=False)
    try:
        for ws in wb.worksheets:
            for row in ws.iter_rows(values_only=True):
                for val in row:
                    if isinstance(val, str) and val and (
                        val[0] in ("=", "+", "-", "@", "\t", "\r", "\n")
                        or val.lstrip(" \t\r\n")[:1] in ("=", "+", "-", "@")
                    ):
                        return False
    finally:
        wb.close()
    return True


def run_golden_eval(
    mode: Literal["offline", "live"] = "offline",
    model_profile: str = "local",
    corpus_dir: Path | None = None,
    out_dir: Path | None = None,
    cache_dir: Path | None = None,
    reference_date: date = GOLDEN_REFERENCE_DATE,
    input_cost_per_1m: float = 0.0,
    output_cost_per_1m: float = 0.0,
    model_id: str | None = None,
    base_url: str | None = None,
    use_cache: bool = True,
    timeout_seconds: float = 180.0,
    reasoning_effort: str | None = None,
) -> EvalScorecard:
    samples_dir, cases = generate_golden_corpus(out_dir=corpus_dir)
    eval_out = out_dir or (PROJECT_ROOT / "output" / "eval")
    eval_out.mkdir(parents=True, exist_ok=True)
    llm_cache = cache_dir or (PROJECT_ROOT / "cache" / "eval_llm")

    outcomes: list[EvalCaseOutcome] = []
    live_client: LLMClient | None = None
    active_model_id = "offline-replay-stub"

    if mode == "live":
        live_client = LLMClient(
            profile=model_profile,
            cache_dir=llm_cache,
            timeout_seconds=timeout_seconds,
            model_id=model_id,
            base_url=base_url,
            default_use_cache=use_cache,
            reasoning_effort=reasoning_effort,
        )
        active_model_id = live_client.model_id

    total_cases = len(cases)
    for idx, case in enumerate(cases, 1):
        outcome = _run_single_case(
            case=case,
            samples_dir=samples_dir,
            eval_out=eval_out,
            llm_cache=llm_cache,
            mode=mode,
            live_client=live_client,
            reference_date=reference_date,
        )
        outcomes.append(outcome)
        if mode == "live":
            tag = "PASS" if outcome.passed else ("FALSE_APP" if outcome.false_approval else "MISS")
            suffix = f" ({outcome.notes})" if outcome.notes else ""
            print(
                f"[{idx:02d}/{total_cases}] {case.case_id}: {outcome.actual_status} "
                f"(exp={outcome.expected_status}) [{tag}] {outcome.latency_ms}ms{suffix}",
                file=sys.stderr,
                flush=True,
            )

    latencies = [o.latency_ms for o in outcomes]
    passed_cnt = sum(1 for o in outcomes if o.passed)
    false_app_cnt = sum(1 for o in outcomes if o.false_approval)
    adv_cases = [o for o in outcomes if o.adversarial]
    adv_passed = sum(1 for o in adv_cases if o.passed)
    total_retries = sum(o.retries for o in outcomes)
    total_p_tok = sum(o.prompt_tokens for o in outcomes)
    total_c_tok = sum(o.completion_tokens for o in outcomes)

    cost_usd = 0.0
    if mode == "live" and model_profile != "local":
        cost_usd = round(
            (total_p_tok / 1_000_000.0) * input_cost_per_1m
            + (total_c_tok / 1_000_000.0) * output_cost_per_1m,
            6,
        )

    scorecard = EvalScorecard(
        mode=mode,
        model_profile=model_profile if mode == "live" else "offline",
        model_id=active_model_id,
        total_cases=len(outcomes),
        passed_cases=passed_cnt,
        exact_accuracy_pct=round((passed_cnt / len(outcomes)) * 100.0, 2) if outcomes else 0.0,
        false_approval_count=false_app_cnt,
        adversarial_passed=adv_passed,
        adversarial_total=len(adv_cases),
        p50_latency_ms=_percentile(latencies, 50),
        p95_latency_ms=_percentile(latencies, 95),
        total_retries=total_retries,
        total_prompt_tokens=total_p_tok,
        total_completion_tokens=total_c_tok,
        estimated_cost_usd=cost_usd,
        outcomes=outcomes,
    )

    _write_scorecard_artifacts(scorecard, eval_out)
    return scorecard


def _run_single_case(
    case: GoldenCase,
    samples_dir: Path,
    eval_out: Path,
    llm_cache: Path,
    mode: Literal["offline", "live"],
    live_client: LLMClient | None,
    reference_date: date,
) -> EvalCaseOutcome:
    file_path = samples_dir / case.filename
    retries = 0
    prompt_tokens = 0
    completion_tokens = 0

    if mode == "offline":
        call_idx = 0

        def replay_completion(
            _messages: list[dict[str, str]], _model_id: str
        ) -> tuple[str, int, int]:
            nonlocal call_idx, prompt_tokens, completion_tokens
            if call_idx >= len(case.mock_responses):
                raise RuntimeError(f"Case {case.case_id} requested extra mock response #{call_idx}")
            payload = case.mock_responses[call_idx]
            call_idx += 1
            prompt_tokens += 100
            completion_tokens += 60
            return json.dumps(payload), 100, 60

        client = LLMClient(
            profile="local",
            cache_dir=llm_cache / case.case_id,
            completion_fn=replay_completion,
        )
    else:
        if live_client is None:
            raise RuntimeError("Live mode requires an initialized LLMClient")
        client = live_client

    report_path = (
        eval_out / f"{case.case_id}_report.xlsx" if case.verify_excel_sanitization else None
    )

    t0 = time.perf_counter()
    res = run_pipeline(
        file_path=file_path,
        profile=case.profile,
        actor=f"eval_{mode}",
        llm_client=client,
        report_path=report_path,
        reference_date=reference_date,
    )
    latency_ms = int((time.perf_counter() - t0) * 1000)
    if mode == "live":
        retries = sum(max(0, e.attempts - 1) for e in res.extractions)
        prompt_tokens = sum(e.prompt_tokens for e in res.extractions)
        completion_tokens = sum(e.completion_tokens for e in res.extractions)

    notes: list[str] = []
    passed = res.status == case.expected_status

    actual_reasons: list[str] = []
    for ext in res.extractions:
        for chk in ext.checks:
            if chk.status != "PASS" and chk.reason:
                for part in chk.reason.split(";"):
                    token = part.strip()
                    if token and token not in actual_reasons:
                        actual_reasons.append(token)

    if case.expected_triage_reason is not None and res.triage_reason != case.expected_triage_reason:
        passed = False
        notes.append(f"triage_reason={res.triage_reason}")

    if case.expected_check_reasons:
        missing_reasons = [
            req
            for req in case.expected_check_reasons
            if not any(r == req or r.startswith(f"{req}_") for r in actual_reasons)
        ]
        if missing_reasons:
            passed = False
            notes.append(
                f"missing_reasons={','.join(missing_reasons)} "
                f"(actual={','.join(actual_reasons) or 'none'})"
            )

    if res.segment_count < case.expected_min_segments:
        passed = False
        notes.append(f"segments={res.segment_count}<{case.expected_min_segments}")

    if case.verify_excel_sanitization:
        if report_path is None or not report_path.is_file():
            passed = False
            notes.append("missing_report_xlsx")
        elif not _verify_workbook_has_no_raw_formulas(report_path):
            passed = False
            notes.append("RAW_EXCEL_FORMULA_DETECTED")

    false_app = is_false_approval(case.expected_status, res.status)

    return EvalCaseOutcome(
        case_id=case.case_id,
        category=case.category,
        profile=case.profile,
        adversarial=case.adversarial,
        expected_status=case.expected_status,
        actual_status=res.status,
        expected_triage_reason=case.expected_triage_reason,
        actual_triage_reason=res.triage_reason,
        expected_check_reasons=list(case.expected_check_reasons),
        actual_check_reasons=actual_reasons,
        passed=passed,
        false_approval=false_app,
        segment_count=res.segment_count,
        latency_ms=latency_ms,
        retries=retries,
        prompt_tokens=prompt_tokens,
        completion_tokens=completion_tokens,
        notes=";".join(notes) if notes else None,
    )


def _write_scorecard_artifacts(scorecard: EvalScorecard, out_dir: Path) -> None:
    json_path = out_dir / f"eval_scorecard_{scorecard.mode}.json"
    md_path = out_dir / f"eval_scorecard_{scorecard.mode}.md"

    json_path.write_text(scorecard.model_dump_json(indent=2), encoding="utf-8")

    lines = [
        f"# Golden Eval Scorecard ({scorecard.mode} / {scorecard.model_id})",
        "",
        "| Metric | Value |",
        "| :--- | :--- |",
        f"| Accuracy | {scorecard.passed_cases}/{scorecard.total_cases} ({scorecard.exact_accuracy_pct:.2f}%) |",
        f"| False Approvals (Critical) | {scorecard.false_approval_count} |",
        f"| Adversarial Cases Passed | {scorecard.adversarial_passed}/{scorecard.adversarial_total} |",
        f"| Latency (p50 / p95) | {scorecard.p50_latency_ms} ms / {scorecard.p95_latency_ms} ms |",
        f"| Schema / API Retries | {scorecard.total_retries} |",
        f"| Tokens (prompt / completion) | {scorecard.total_prompt_tokens} / {scorecard.total_completion_tokens} |",
        f"| Estimated Cost | ${scorecard.estimated_cost_usd:.6f} |",
        "",
        "## Per-Case Results",
        "",
        "| Case | Category | Expected | Actual | Pass | False Approval | Latency (ms) |",
        "| :--- | :--- | :--- | :--- | :--- | :--- | ---: |",
    ]
    for o in scorecard.outcomes:
        lines.append(
            f"| {o.case_id} | {o.category} | {o.expected_status} | {o.actual_status} | "
            f"{'YES' if o.passed else 'NO'} | {'YES' if o.false_approval else 'no'} | {o.latency_ms} |"
        )

    md_text = "\n".join(lines) + "\n"
    md_path.write_text(md_text, encoding="utf-8")
    if scorecard.mode == "live":
        slug = re.sub(r"[^a-zA-Z0-9._-]+", "_", scorecard.model_id).strip("_")
        (out_dir / f"eval_scorecard_live_{slug}.json").write_text(
            scorecard.model_dump_json(indent=2), encoding="utf-8"
        )
        (out_dir / f"eval_scorecard_live_{slug}.md").write_text(md_text, encoding="utf-8")
