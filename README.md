# doc-reconcile-core

Local-first, deterministic-first document reconciliation engine in Python, FastAPI, and PostgreSQL 18.

The system separates **AI extraction** from **deterministic verification**: swappable local (Ollama / llama-swap / Strata) or frontier LLMs extract typed JSON fields with page citations, while deterministic Python handles all `Decimal` arithmetic, domain-isolated unit conversions, specification bounds, citation grounding, append-only audit logging, and formula-safe Excel reporting.

> **Compliance & Scope Notice:** This project implements ALCOA+-inspired engineering patterns (SHA-256 content addressing, append-only audit ledger, least-privilege DB role separation, and source-grounded citations) for portfolio and decision-support workflows. It is **NOT FDA 21 CFR Part 11 validated GxP software** and always requires human QA/estimator review.

## Architecture

1. **SHA-256 Ingestion & Deduplication (`core/ingest.py`)** — Content-addressed document intake with atomic `ON CONFLICT` deduplication and database-enforced append-only `audit_events`.
2. **Pre-Flight Triage Gate (`core/triage.py`)** — Validates magic bytes (`%PDF-`, `PK\x03\x04`), `.xlsx` ZIP-bomb bounds, page/size caps, and distinguishes readable owner-locked PDFs from user-encrypted files before any parser or LLM runs.
3. **CPU Extraction, Single-Pass OCR & Stage 0.5 Splitter (`core/extract.py`, `core/splitter.py`)** — Uses `pdfplumber` and `openpyxl` first (flagging truncated workbooks and uncached `.xlsx` formulas for review), falls back to single-pass `pypdfium2` + Tesseract OCR with word-level confidence scoring on scanned pages, and splits multi-document PDF bundles while skipping boilerplate Terms & Conditions.
4. **Swappable Cached LLM Adapter (`adapters/llm_client.py`)** — OpenAI-compatible client supporting local Ollama, Strata (`llama.cpp`/MoE), or frontier APIs, atomic disk caching keyed on `(segment_sha256, prompt_sha256, schema_sha256, model_id, reasoning_effort)`, `<think>` stripping, 2-pass Pydantic validation & API-error retries, and `<untrusted_document>` prompt-injection fencing with closing-tag redaction.
5. **Pluggable Verification Profiles (`profiles/`)** —
   - **`coa_spec_verifier` (Biotech / Lab QC):** Checks numeric ranges, tolerances, `< LOD` censored assays, scientific unit conversions (`mEU/mL`, `ug/mL`, `mM`), dedicated `Units` columns, `YYYY-MM` expiration and release-date chronology, QA sign-off, raw-text OOS omission detection, and verbatim + page-level numeric citation grounding.
   - **`quote_normalizer` (B2B / Procurement):** Recomputes `Decimal` line math (including electrical Accubid `/C`, `/M`, `/E` pricing basis), resolves relative expiration terms (`30 days from proposal date`), enforces page-level and header-total numeric grounding, flags hidden surcharges/exclusions/`FOB: Origin`/bid caveats, aligns fuzzy line descriptions across PDF and `.xlsx` quotes, and exports yellow-flagged, formula-sanitized `.xlsx` comparison workbooks.
6. **Auditable Human Sign-Off & Review Console (`api.py`, `ui.py`)** — Serves a CSP-hardened (`script-src 'self'`, DOM `textContent`-only) local review UI with queue search/filters, SQL-side check aggregation, soft-archiving (`POST /jobs/{job_id}/archive`, `/restore`, `/jobs/archive-failed`), and `POST /jobs/{job_id}/review` (`APPROVED`, `OVERRIDDEN`, `REJECTED`). Plain approvals are blocked on `PROCESSED_FAIL` and `MANUAL_REVIEW` jobs, overrides and rejections require a 10+ character rationale, and every review or lifecycle action appends immutably to `audit_events` without altering deterministic machine verdicts.
7. **Browser Multi-Vendor Comparison & Full Audit Ledger (`api.py`, `ui.py`, `reporting.py`)** — Aligns 2+ verified `quote_normalizer` jobs (or multi-quote bundles) in milliseconds with zero extra LLM calls via `POST /compare/jobs` and exports sanitized comparison workbooks (`GET /compare/{comparison_id}/report`). Exposes per-job `GET /jobs/{job_id}/audit` timelines, injects live human sign-off history into downloaded `.xlsx` reports without mutating on-disk artifacts, and sweeps stale `cache/uploads/` files on startup.
8. **Static Review Console & Visual PDF Citation Preview (`ui.py`, `static/`, `preview.py`)** — Separates HTML, CSS, and JS into packaged static assets under strict `script-src 'self'` CSP, persists validated PDFs in a content-addressed SHA-256 blob store (`cache/blobs/`), renders pages on demand via `GET /jobs/{job_id}/pages/{page_number}`, and overlays normalized bounding-box highlights via `GET /jobs/{job_id}/pages/{page_number}/locate` (native `pdfplumber` with Tesseract OCR fallback).
9. **Trade-Agnostic Submittal & Spec Compliance (`submittal_spec_verifier`, `csi_trades.py`, `spec_schedule.py`)** — Verifies construction submittals and manufacturer cut sheets across all CSI MasterFormat divisions (00–49: tile, stone/marble, HVAC, plumbing, electrical, concrete, glazing, fire suppression, and finishes) using an isolated `engineering` unit domain (imperial fractions, 2D/3D dimensions, pressure/flow, electrical, acoustic, DCOF/PEI ratings, and ASTM/ANSI/ASHRAE/UL/NFPA codes), substitution/deviation guards, and optional external Project Spec / Finish Schedule attachments (`.json`, `.csv`, `.xlsx`).
10. **Local MCP Server & Reversible Entity Masking (`mcp_server.py`, `core/masking.py`, `adapters/llm_client.py`)** — Exposes `list_profiles`, `reconcile_document`, `list_recent_jobs`, `get_job_audit_trail`, and `compare_quote_jobs` over zero-dependency `stdio` JSON-RPC 2.0 (`doc-reconcile mcp`). Automatically masks outbound emails, phones, SSNs/EINs, and street addresses on `MODEL_PROFILE=frontier` runs, unmasks structured outputs before deterministic verification, and logs only `masked_entity_count` to `audit_events`.

## Benchmark Scorecard (28-Document Golden Eval Suite)

Measured locally on an 8 GB VRAM GPU (RTX 4060 Laptop) + 64 GB DDR5 RAM with `--no-cache` on all live runs. The current 28-document suite enforces both exact status and **reason-level check verification** plus page-level and header-total numeric grounding:

| Metric | Offline CI Replay (28-doc) | `qwen4-fable5` (`llama-swap`, 28-doc) | `qwen2.5-coder:7b` (Ollama, 25-doc†) |
| :--- | :--- | :--- | :--- |
| Exact Status & Reason Accuracy | **28 / 28 (100.00%)** | **28 / 28 (100.00%)** | **24 / 25 (96.00%)†** |
| Critical False Approvals | **0** | **0** | **0** |
| Adversarial Cases Passed (ZIP bomb, prompt injection, Excel DDE) | **4 / 4** | **4 / 4** | **4 / 4** |
| Schema / API Retries | **0** | **0** | **0** |
| Latency (p50 / p95) | **37 ms / 165 ms** | **6.8 s / 12.6 s** | **6.9 s / 11.9 s** |
| Tokens (Prompt / Completion) | — | 31,328 / 7,237 | 22,049 / 7,763 |
| API Cost | **$0.00** | **$0.00** | **$0.00** |

*† Measured on the earlier 25-document baseline prior to adding the 3 real-world Step 3.3 fixtures (`coa_10_separate_units_month_exp`, `quote_10_accubid_per_c_m_clean`, `quote_11_accubid_rel_expired`) and reason-level check assertions. `qwen2.5-coder:7b`'s sole miss (`coa_03_censored_lod`) failed safe to `PROCESSED_NEEDS_REVIEW` with 0 critical false approvals.*

## Quickstart

~~~bash
python3 -m venv .venv
source .venv/bin/activate
pip install -e ".[dev]"

cp .env.example .env
# Start PostgreSQL 18 (Podman or Docker), then migrate:
doc-reconcile migrate

# Verify lint, integration tests, and the 28-document eval suite:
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
doc-reconcile eval --mode live --model-profile local --base-url http://127.0.0.1:9292/v1 --model qwen4-fable5 --no-cache

# Start the FastAPI async job server & local Review Console (open http://127.0.0.1:8000)
uvicorn doc_reconcile.api:app --host 127.0.0.1 --port 8000
~~~

## Documented Limitations & Trade-Offs

- **Stage 0.5 Splitting:** Uses deterministic header heuristics (`$0` cost). Highly non-standard vendor bundles without clear headers stay grouped as `UNKNOWN` rather than risking destructive mid-document splits.
- **OCR Ceiling:** Rotated or low-DPI scans (<150 DPI) degrade Tesseract accuracy; pages below 70% mean word confidence automatically route to `NEEDS_REVIEW` instead of silent pass.
- **Offline vs. Live Eval Parity:** CI runs deterministic replay fixtures ($0, no GPU) to guard all core logic, parsers, and verification rules. Live local/frontier LLM accuracy should be benchmarked periodically with `doc-reconcile eval --mode live --model-profile local --no-cache`.
- **Database Role Hardening:** Run `scripts/harden_app_role.sql` after migrations and point runtime deployments at the least-privilege `reconcile_app` role (which cannot `UPDATE`, `DELETE`, or `DISABLE TRIGGER` on `audit_events`).
- **Local Review Identity:** `POST /jobs/{job_id}/review` records a typed reviewer name for local operational traceability. It does not provide authenticated user login or FDA 21 CFR Part 11 electronic signatures.

## License

Licensed under the GNU Affero General Public License v3.0 (`AGPL-3.0-only`). See [LICENSE](LICENSE) for full terms. Contact the repository owner for commercial licensing inquiries.
