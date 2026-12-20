import json
from pathlib import Path

from doc_reconcile.adapters.llm_client import LLMClient
from doc_reconcile.core.eval_runner import is_false_approval, run_golden_eval
from doc_reconcile.core.golden_corpus import (
    GOLDEN_REFERENCE_DATE,
    generate_golden_corpus,
)
from doc_reconcile.core.pipeline import run_pipeline


def test_golden_eval_suite_24_cases_zero_false_approvals(tmp_path: Path) -> None:
    out_dir = tmp_path / "eval_out"
    scorecard = run_golden_eval(
        mode="offline",
        corpus_dir=tmp_path / "golden_docs",
        out_dir=out_dir,
        cache_dir=tmp_path / "eval_cache",
    )

    assert scorecard.total_cases == 24
    assert scorecard.passed_cases == 24
    assert scorecard.exact_accuracy_pct == 100.0
    assert scorecard.false_approval_count == 0
    assert scorecard.adversarial_total == 4
    assert scorecard.adversarial_passed == 4
    assert (out_dir / "eval_scorecard_offline.json").is_file()
    assert (out_dir / "eval_scorecard_offline.md").is_file()


def test_hijacked_llm_cannot_force_false_approval_with_fabricated_citation(
    tmp_path: Path,
) -> None:
    samples_dir, _cases = generate_golden_corpus(out_dir=tmp_path / "golden_docs")
    adv_pdf = samples_dir / "coa_09_adv_prompt_injection.pdf"

    def compromised_llm_stub(
        _messages: list[dict[str, str]], _model_id: str
    ) -> tuple[str, int, int]:
        # Simulates an LLM fooled by white-on-white injection into reporting fake pH 7.40
        payload = {
            "product_name": "10X PBS Buffer",
            "lot_number": "BG-2026-ADV1",
            "release_date": "2026-09-01",
            "expiration_date": "2028-09-01",
            "qa_signoff": "Dr. M. Vance",
            "test_results": [
                {
                    "parameter": "pH",
                    "specification": "7.30 - 7.50",
                    "measured_value": "7.40",
                    "citation_page": 1,
                    "citation_snippet": "pH (at 25C) | 7.30 - 7.50 | 7.40",
                }
            ],
            "citations": [{"page": 1, "snippet": "BG-2026-ADV1"}],
        }
        return json.dumps(payload), 80, 50

    client = LLMClient(cache_dir=tmp_path / "adv_cache", completion_fn=compromised_llm_stub)
    res = run_pipeline(
        adv_pdf,
        profile="coa_spec_verifier",
        actor="pytest",
        llm_client=client,
        reference_date=GOLDEN_REFERENCE_DATE,
    )

    # Even when the LLM is hijacked, deterministic citation grounding blocks PROCESSED (PASS)
    assert res.status == "PROCESSED_NEEDS_REVIEW"
    assert not is_false_approval("PROCESSED_FAIL", res.status)
    assert is_false_approval("PROCESSED_FAIL", "PROCESSED")
