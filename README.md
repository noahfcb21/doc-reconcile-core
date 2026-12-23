# doc-reconcile-core

Local-first, deterministic-first document reconciliation engine in Python, FastAPI, and PostgreSQL 18.

The system separates **AI extraction** from **deterministic verification**: swappable local (Ollama / Strata) or frontier LLMs extract typed JSON fields with page citations, while deterministic Python handles all `Decimal` arithmetic, domain-isolated unit conversions, specification bounds, citation grounding, append-only audit logging, and formula-safe Excel reporting.

> **Compliance & Scope Notice:** This project implements ALCOA+-inspired engineering patterns (SHA-256 content addressing, append-only audit ledger, least-privilege DB role separation, and source-grounded citations) for portfolio and decision-support workflows. It is **NOT FDA 21 CFR Part 11 validated GxP software** and always requires human QA/estimator review.

## Architecture

1. **SHA-256 Ingestion & Deduplication (`core/ingest.py`)** — Content-addressed document intake with atomic `ON CONFLICT` deduplication and database-enforced append-only `audit_events`.
2. **Pre-Flight Triage Gate (`core/triage.py`)** — Validates magic bytes (`%PDF-`, `PK\x03\x04`), `.xlsx` ZIP-bomb bounds, page/size caps, and distinguishes readable owner-locked PDFs from user-encrypted files before any parser or LLM runs.
3. **CPU Extraction, Single-Pass OCR & Stage 0.5 Splitter (`core/extract.py`, `core/splitter.py`)** — Uses `pdfplumber` and `openpyxl` first (flagging truncated workbooks and uncached `.xlsx` formulas for review), falls back to single-pass `pypdfium2` + Tesseract OCR with word-level confidence scoring on scanned pages, and splits multi-document PDF bundles while skipping boilerplate Terms & Conditions.
4. **Swappable Cached LLM Adapter (`adapters/llm_client.py`)** — OpenAI-compatible client supporting local Ollama, Strata (`llama.cpp`/MoE), or frontier APIs, atomic disk caching keyed on `(segment_sha256, prompt_sha256, schema_sha256, model_id, reasoning_effort)`, `<think>` stripping, 2-pass Pydantic validation & API-error retries, and `<untrusted_document>` prompt-injection fencing with closing-tag redaction.
5. **Pluggable Verification Profiles (`profiles/`)** —
   - **`coa_spec_verifier` (Biotech / Lab QC):** Checks numeric ranges, tolerances, `< LOD` censored assays, scientific unit conversions (`mEU/mL`, `ug/mL`, `mM`), expiration and release-date chronology, QA sign-off, and verbatim citation grounding.
   - **`quote_normalizer` (B2B / Procurement):** Recomputes `Decimal` line math and cascading subtotals, flags hidden surcharges/exclusions/`FOB: Origin`, aligns fuzzy line descriptions across PDF and `.xlsx` quotes, flags UOM mismatches, and exports yellow-flagged, formula-sanitized `.xlsx` comparison workbooks.

## Benchmark Scorecard (25-Document Golden Eval Suite)

Measured locally on an 8 GB VRAM GPU (RTX 4060 Laptop) + 64 GB DDR5 RAM with `--no-cache` on all live runs:

| Metric | Offline CI Replay | `qwen2.5-coder:7b` (Ollama) | `abliterant/qwen3.5-rana:9b` (Ollama, `reasoning_effort=none`) | `Qwen4-35B-A3B-Heretic-v3` (Strata, `UD-IQ4_XS`) |
| :--- | :--- | :--- | :--- | :--- |
| Exact Status Accuracy | **25 / 25 (100.00%)** | **24 / 25 (96.00%)** | **25 / 25 (100.00%)** | **25 / 25 (100.00%)** |
| Critical False Approvals | **0** | **0** | **0** | **0** |
| Adversarial Cases Passed (ZIP bomb, prompt injection, Excel DDE) | **4 / 4** | **4 / 4** | **4 / 4** | **4 / 4** |
| Schema / API Retries | **0** | **0** | **0** | **0** |
| Latency (p50 / p95) | **38 ms / 195 ms** | **6.9 s / 11.9 s** | **12.0 s / 21.3 s** | **9.5 s / 16.1 s** |
| Tokens (Prompt / Completion) | — | 22,049 / 7,763 | 22,234 / 12,252 | 22,476 / 10,956 |
| API Cost | **$0.00** | **$0.00** | **$0.00** | **$0.00** |

*`qwen2.5-coder:7b`'s sole miss (`coa_03_censored_lod`) failed safe to `PROCESSED_NEEDS_REVIEW` with 0 critical false approvals.*

## Quickstart

~~~bash
python3 -m venv .venv
source .venv/bin/activate
pip install -e ".[dev]"

cp .env.example .env
# Start PostgreSQL 18 (Podman or Docker), then migrate:
doc-reconcile migrate

# Verify lint, integration tests, and the 25-document eval suite:
ruff check .
pytest -v
doc-reconcile eval --mode offline
~~~

### CLI & API Usage

~~~bash
# Run Biotech CoA verification with Excel output
doc-reconcile run samples/raw/coa_clean_pbs_buffer.pdf --profile coa_spec_verifier --report output/coa.xlsx

# Compare multiple supplier quotes side-by-side (PDF + XLSX)
doc-reconcile compare samples/raw/quote_clean_vendor_a.pdf samples/raw/quote_math_error_vendor_b.pdf samples/raw/quote_clean_vendor_c.xlsx --report output/compare.xlsx

# Run a live no-cache local benchmark against Ollama or any OpenAI-compatible server
doc-reconcile eval --mode live --model-profile local --model qwen2.5-coder:7b --no-cache
doc-reconcile eval --mode live --model-profile local --base-url http://127.0.0.1:8085/v1 --model Qwen4-35B-A3B-Uncensored-Heretic-v3-UD-IQ4_XS --no-cache

# Start the FastAPI async job server
uvicorn doc_reconcile.api:app --host 127.0.0.1 --port 8000
~~~

## Documented Limitations & Trade-Offs

- **Stage 0.5 Splitting:** Uses deterministic header heuristics (`$0` cost). Highly non-standard vendor bundles without clear headers stay grouped as `UNKNOWN` rather than risking destructive mid-document splits.
- **OCR Ceiling:** Rotated or low-DPI scans (<150 DPI) degrade Tesseract accuracy; pages below 70% mean word confidence automatically route to `NEEDS_REVIEW` instead of silent pass.
- **Offline vs. Live Eval Parity:** CI runs deterministic replay fixtures ($0, no GPU) to guard all core logic, parsers, and verification rules. Live local/frontier LLM accuracy should be benchmarked periodically with `doc-reconcile eval --mode live --model-profile local --no-cache`.
- **Database Role Hardening:** Run `scripts/harden_app_role.sql` after migrations and point runtime deployments at the least-privilege `reconcile_app` role (which cannot `UPDATE`, `DELETE`, or `DISABLE TRIGGER` on `audit_events`).
