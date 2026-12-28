# AGENTS.md — doc-reconcile-core

## Architecture
Deterministic-first, ALCOA+-inspired FastAPI + Pydantic v2 document reconciliation engine (`doc_reconcile.cli:main`, PostgreSQL 18 via `compose.yaml` / `doc-reconcile-pg18`). Read `PROJECT_HANDOFF.md` and `README.md` before structural changes.
- `src/doc_reconcile/api.py`: FastAPI endpoints, job detail/report API, and FIFO worker lock.
- `src/doc_reconcile/cli.py`: CLI entrypoints.
- `src/doc_reconcile/ui.py`: Local verification review console.
- `src/doc_reconcile/core/`: Deterministic parsing, numeric grounding, and reconciliation logic.
- `src/doc_reconcile/adapters/`: External/LLM/OCR/PDF/XLSX adapters (bounded streams, capped OCR bitmap scale, cache recovery).
- `src/doc_reconcile/profiles/`: Domain reconciliation profiles (including Accubid `/C` and `/M` unit grounding).
- `migrations/`: PostgreSQL schema migrations.
- `tests/` & `samples/`: Unit tests and 28-doc golden verification suite.

## Mandatory Verification Loop & Evidence Gate
Before reporting any task complete, run both commands and paste the raw pass/fail summary and exit status (never claim tests passed from memory):
- Ensure `doc-reconcile-pg18` is running (`podman start doc-reconcile-pg18`) before running `pytest`; never edit DB/pool code on `PoolTimeout` without checking container status first.
- `uv run --extra dev pytest -q` (verified baseline: 44 passing)
- `uv run --extra dev ruff check .` (verified baseline: 0 errors)
Add or update targeted regression tests for any behavior or schema change.

## Domain & Engineering Rules
- Preserve deterministic-first ALCOA+ invariants: never replace numeric grounding, unit conversion (`/C`, `/M`), or Pydantic schema validation with ungrounded LLM heuristics.
- Preserve least-privilege container hardening (`Containerfile`), FIFO worker locking, bounded XLSX streaming, and capped OCR bitmap scaling.
- Keep changes minimal and scoped; do not refactor unrelated modules.

## Context & Security Boundaries
- Context budget is 16K tokens: read only the specific files/functions needed—never dump raw PDFs, spreadsheets, `cache/`, or `output/` artifacts into context.
- Credential isolation: never read, print, pass into prompts, stage, or commit `.env`, database credentials, API keys, or client project documents.
- Never run `migrations/` against a live database, `git merge`, `git rebase`, `git push`, `git reset --hard`, destructive `rm`, or dependency upgrades without explicit user approval.

## Cross-Model Review Gate (Read-Only Separation)
- Build and test with `litellm/local-coder`.
- Before committing non-trivial diffs, invoke the read-only `reviewer` subagent (`litellm/local-loyal`, edit/write denied) to inspect `git diff` for edge cases, numeric grounding regressions, and silent data loss; apply any fixes back in `litellm/local-coder`.
