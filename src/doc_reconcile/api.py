import logging
import re
import shutil
import threading
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
from datetime import date, datetime
from pathlib import Path
from typing import Annotated, Literal
from urllib.parse import urlsplit
from uuid import UUID, uuid4

import httpx
from fastapi import (
    BackgroundTasks,
    Body,
    FastAPI,
    File,
    Form,
    HTTPException,
    Query,
    UploadFile,
)
from fastapi import Path as ApiPath
from fastapi.responses import HTMLResponse, Response
from psycopg import sql
from psycopg.types.json import Jsonb
from pydantic import BaseModel, Field

from doc_reconcile import __version__
from doc_reconcile.adapters.llm_client import LLMClient
from doc_reconcile.core.config import PROJECT_ROOT, settings
from doc_reconcile.core.db import close_pools, get_connection, run_migrations
from doc_reconcile.core.pipeline import SegmentExtractionRecord, run_pipeline
from doc_reconcile.core.preview import (
    PageLocateResult,
    locate_snippet_boxes,
    render_pdf_page_png,
    resolve_pdf_blob,
)
from doc_reconcile.core.reporting import render_workbook_with_review
from doc_reconcile.core.spec_schedule import (
    MAX_SCHEDULE_BYTES,
    SUPPORTED_SCHEDULE_EXTS,
    load_spec_schedule,
)
from doc_reconcile.core.triage import DEFAULT_MAX_BYTES
from doc_reconcile.profiles.base import ProfileVerificationOutput
from doc_reconcile.profiles.quote_normalizer import (
    AlignedComparisonRow,
    QuoteExtraction,
    compare_quotes,
)
from doc_reconcile.profiles.registry import get_profile, list_profiles
from doc_reconcile.ui import REVIEW_UI_CSS, REVIEW_UI_HTML, REVIEW_UI_JS, UI_CSP_HEADER

logger = logging.getLogger(__name__)

UPLOAD_DIR = PROJECT_ROOT / "cache" / "uploads"
REPORT_DIR = PROJECT_ROOT / "output" / "api_reports"
UPLOAD_CHUNK_BYTES = 65_536
_LOCAL_HOSTS = frozenset(
    {"127.0.0.1", "localhost", "::1", "host.containers.internal", "host.docker.internal"}
)
_SAFE_FILENAME_RE = re.compile(r"[^A-Za-z0-9._-]+")
_LLM_JOB_LOCK = threading.Lock()


def _recover_orphaned_jobs() -> int:
    with get_connection() as conn, conn.transaction():
        cur = conn.execute(
            """
            UPDATE jobs
            SET status = 'FAILED',
                error_message = 'Job interrupted by server restart',
                updated_at = now()
            WHERE status IN ('QUEUED', 'RUNNING');
            """
        )
        return cur.rowcount or 0


def _sweep_stale_uploads() -> int:
    if not UPLOAD_DIR.is_dir():
        return 0
    removed = 0
    for entry in UPLOAD_DIR.iterdir():
        try:
            if entry.is_dir():
                shutil.rmtree(entry)
            else:
                entry.unlink(missing_ok=True)
            removed += 1
        except OSError:
            logger.warning("Failed to remove stale upload artifact: %s", entry)
    return removed


@asynccontextmanager
async def lifespan(_app: FastAPI) -> AsyncIterator[None]:
    run_migrations()
    recovered = _recover_orphaned_jobs()
    if recovered:
        logger.warning("Marked %d orphaned job(s) FAILED on startup", recovered)
    swept = _sweep_stale_uploads()
    if swept:
        logger.warning("Swept %d stale upload artifact(s) on startup", swept)
    yield
    close_pools()


app = FastAPI(title="doc-reconcile-core", version=__version__, lifespan=lifespan)


class JobAcceptedResponse(BaseModel):
    job_id: UUID
    status: str


ReviewDecision = Literal["APPROVED", "REJECTED", "OVERRIDDEN"]


class HumanReviewRequest(BaseModel):
    decision: ReviewDecision
    reviewer: str = Field(..., min_length=1, max_length=120)
    notes: str = Field(default="", max_length=2000)


class HumanReviewEventResponse(BaseModel):
    event_id: int
    job_id: UUID
    decision: ReviewDecision
    reviewer: str
    notes: str
    document_status_at_review: str | None = None
    created_at: datetime


class JobArchiveResponse(BaseModel):
    job_id: UUID
    status: str
    archived_at: datetime | None = None


class JobLifecycleRequest(BaseModel):
    actor: str = Field(default="reviewer", max_length=120)


class BulkArchiveResponse(BaseModel):
    archived_count: int


class AuditEventResponse(BaseModel):
    event_id: int
    document_id: UUID | None = None
    segment_id: UUID | None = None
    event_type: str
    stage: str
    actor: str
    model_id: str | None = None
    latency_ms: int | None = None
    payload: dict[str, object] = Field(default_factory=dict)
    created_at: datetime


class CompareJobsRequest(BaseModel):
    job_ids: list[UUID] = Field(..., min_length=1, max_length=10)
    match_threshold: float = Field(default=0.50, ge=0.1, le=1.0)
    actor: str = Field(default="reviewer", max_length=120)


class ComparedVendorMeta(BaseModel):
    vendor_label: str
    job_id: UUID
    document_id: UUID | None = None
    original_filename: str | None = None
    segment_index: int
    verification_status: str
    review_status: str | None = None


class CompareJobsResponse(BaseModel):
    comparison_id: UUID
    job_ids: list[UUID]
    vendors: list[str]
    vendor_meta: list[ComparedVendorMeta]
    overall_status: str
    rows: list[AlignedComparisonRow]
    report_url: str


class JobSummaryResponse(BaseModel):
    job_id: UUID
    original_filename: str | None = None
    profile: str
    status: str
    document_id: UUID | None = None
    document_status: str | None = None
    triage_reason: str | None = None
    error_message: str | None = None
    has_report: bool = False
    pass_count: int = 0
    fail_count: int = 0
    review_count: int = 0
    review_status: str | None = None
    reviewed_by: str | None = None
    reviewed_at: datetime | None = None
    archived_at: datetime | None = None
    created_at: datetime | None = None
    updated_at: datetime | None = None


class JobStatusResponse(BaseModel):
    job_id: UUID
    original_filename: str | None = None
    profile: str
    status: str
    document_id: UUID | None = None
    document_status: str | None = None
    triage_reason: str | None = None
    segment_count: int = 0
    extraction_count: int = 0
    has_report: bool = False
    report_url: str | None = None
    has_preview: bool = False
    page_count: int | None = None
    error_message: str | None = None
    review_status: str | None = None
    reviewed_by: str | None = None
    reviewed_at: datetime | None = None
    review_notes: str | None = None
    archived_at: datetime | None = None
    created_at: datetime | None = None
    updated_at: datetime | None = None
    extractions: list[SegmentExtractionRecord] = Field(default_factory=list)
    review_history: list[HumanReviewEventResponse] = Field(default_factory=list)


def _resolve_model_for_base_url(base_url: str) -> str | None:
    try:
        resp = httpx.get(f"{base_url}/models", timeout=3.0)
        resp.raise_for_status()
        data = resp.json().get("data") or []
        ids = [
            str(item["id"])
            for item in data
            if isinstance(item, dict) and item.get("id")
        ]
        if not ids:
            return None
        if settings.local_model in ids:
            return settings.local_model
        return ids[0]
    except (httpx.HTTPError, ValueError, TypeError, AttributeError):
        return None


def _validate_local_base_url(base_url: str) -> str:
    cleaned = base_url.strip().rstrip("/")
    parts = urlsplit(cleaned)
    if (
        parts.scheme not in ("http", "https")
        or parts.hostname not in _LOCAL_HOSTS
        or parts.username is not None
        or parts.password is not None
    ):
        raise HTTPException(
            status_code=400,
            detail="base_url override must target a local loopback address (127.0.0.1/localhost)",
        )
    return cleaned


def _safe_download_filename(original_filename: str | None, job_id: UUID) -> str:
    stem = Path(original_filename or str(job_id)).stem
    cleaned = _SAFE_FILENAME_RE.sub("_", stem).strip("._") or str(job_id)
    return f"{cleaned[:80]}_report.xlsx"


def _resolve_verified_report_path(raw_path: str | None) -> Path | None:
    if not raw_path:
        return None
    report_root = REPORT_DIR.resolve()
    candidate = Path(raw_path).resolve()
    if (
        candidate.suffix.lower() != ".xlsx"
        or not candidate.is_relative_to(report_root)
        or not candidate.is_file()
    ):
        return None
    return candidate


def _execute_job(
    job_id: UUID,
    file_path: Path,
    profile: str,
    skip_llm: bool,
    llm_client: LLMClient | None = None,
    base_url: str | None = None,
    model_id: str | None = None,
    reference_date: date | None = None,
    spec_schedule_path: Path | None = None,
) -> None:
    try:
        with get_connection() as conn, conn.transaction():
            conn.execute(
                "UPDATE jobs SET status = 'RUNNING', updated_at = NOW() WHERE id = %s;",
                (job_id,),
            )

        active_client = llm_client
        if active_client is None and not skip_llm and (base_url or model_id):
            resolved_model = model_id or (
                _resolve_model_for_base_url(base_url) if base_url else None
            )
            active_client = LLMClient(
                profile="local",
                base_url=base_url,
                model_id=resolved_model,
            )

        REPORT_DIR.mkdir(parents=True, exist_ok=True)
        out_report = REPORT_DIR / f"{job_id}.xlsx"

        if skip_llm:
            result = run_pipeline(
                file_path=file_path,
                profile=profile,
                actor="api",
                llm_client=active_client,
                skip_llm=True,
                report_path=out_report,
                reference_date=reference_date,
                spec_schedule_path=spec_schedule_path,
            )
        else:
            with _LLM_JOB_LOCK:
                result = run_pipeline(
                    file_path=file_path,
                    profile=profile,
                    actor="api",
                    llm_client=active_client,
                    skip_llm=False,
                    report_path=out_report,
                    reference_date=reference_date,
                    spec_schedule_path=spec_schedule_path,
                )

        saved_report = (
            str(out_report.resolve())
            if result.report_path and out_report.is_file()
            else None
        )
        payload = result.model_dump(mode="json")

        with get_connection() as conn, conn.transaction():
            conn.execute(
                """
                UPDATE jobs
                SET document_id = %s,
                    status = 'COMPLETED',
                    result_json = %s,
                    report_path = %s,
                    updated_at = NOW()
                WHERE id = %s;
                """,
                (result.document_id, Jsonb(payload), saved_report, job_id),
            )
    except Exception as exc:
        logger.exception("Background job %s failed", job_id)
        with get_connection() as conn, conn.transaction():
            conn.execute(
                """
                UPDATE jobs
                SET status = 'FAILED', error_message = %s, updated_at = NOW()
                WHERE id = %s;
                """,
                (str(exc), job_id),
            )
    finally:
        shutil.rmtree(file_path.parent, ignore_errors=True)


@app.get("/", response_class=HTMLResponse)
def review_ui() -> HTMLResponse:
    return HTMLResponse(
        content=REVIEW_UI_HTML,
        headers={
            "Content-Security-Policy": UI_CSP_HEADER,
            "X-Content-Type-Options": "nosniff",
            "Referrer-Policy": "no-referrer",
        },
    )


@app.get("/ui/styles.css")
def review_ui_css() -> Response:
    return Response(
        content=REVIEW_UI_CSS,
        media_type="text/css; charset=utf-8",
        headers={"X-Content-Type-Options": "nosniff"},
    )


@app.get("/ui/app.js")
def review_ui_js() -> Response:
    return Response(
        content=REVIEW_UI_JS,
        media_type="application/javascript; charset=utf-8",
        headers={"X-Content-Type-Options": "nosniff"},
    )


@app.get("/favicon.ico", include_in_schema=False)
def favicon() -> Response:
    return Response(status_code=204)


@app.get("/health")
def health() -> dict[str, str]:
    with get_connection() as conn:
        conn.execute("SELECT 1;")
    return {"status": "ok"}


@app.get("/profiles")
def get_profiles() -> dict[str, object]:
    return {
        "profiles": list_profiles(),
        "default_model_profile": settings.model_profile,
        "default_base_url": settings.ollama_base_url,
        "default_local_model": settings.local_model,
    }


@app.get("/local-models")
def detect_local_models(
    base_url: Annotated[str | None, Query()] = None,
) -> dict[str, object]:
    target = _validate_local_base_url(base_url or settings.ollama_base_url)
    try:
        resp = httpx.get(f"{target}/models", timeout=5.0)
        resp.raise_for_status()
        body = resp.json()
    except (httpx.HTTPError, ValueError, TypeError) as exc:
        raise HTTPException(
            status_code=502,
            detail=f"Failed to query {target}/models: {exc}",
        ) from exc

    models = [
        str(item["id"])
        for item in (body.get("data") or [])
        if isinstance(item, dict) and item.get("id")
    ]
    return {"base_url": target, "models": models}


@app.post("/jobs", status_code=202, response_model=JobAcceptedResponse)
async def create_job(
    background_tasks: BackgroundTasks,
    file: Annotated[UploadFile, File(...)],
    profile: Annotated[str, Form()] = "generic_summary",
    skip_llm: Annotated[bool, Form()] = False,
    base_url: Annotated[str | None, Form()] = None,
    model: Annotated[str | None, Form()] = None,
    spec_schedule: Annotated[UploadFile | None, File()] = None,
) -> JobAcceptedResponse:
    try:
        get_profile(profile)
    except ValueError as exc:
        await file.close()
        raise HTTPException(status_code=400, detail=str(exc)) from exc

    validated_base_url: str | None = None
    if base_url and base_url.strip():
        try:
            validated_base_url = _validate_local_base_url(base_url)
        except HTTPException:
            await file.close()
            raise

    cleaned_model = model.strip() if model and model.strip() else None
    safe_name = Path(file.filename or "upload.bin").name
    upload_subdir = UPLOAD_DIR / uuid4().hex
    upload_subdir.mkdir(parents=True, exist_ok=True)
    dest = upload_subdir / safe_name

    total_written = 0
    try:
        with dest.open("wb") as out:
            while chunk := await file.read(UPLOAD_CHUNK_BYTES):
                total_written += len(chunk)
                if total_written > DEFAULT_MAX_BYTES:
                    raise HTTPException(
                        status_code=413,
                        detail=f"File exceeds max upload limit of {DEFAULT_MAX_BYTES} bytes",
                    )
                out.write(chunk)
    except HTTPException:
        shutil.rmtree(upload_subdir, ignore_errors=True)
        raise
    finally:
        await file.close()

    sched_dest: Path | None = None
    if spec_schedule is not None and spec_schedule.filename:
        try:
            active_prof = get_profile(profile)
            if not getattr(active_prof, "supports_spec_schedule", False):
                raise HTTPException(
                    status_code=400,
                    detail=f"Profile '{profile}' does not accept an external spec_schedule",
                )
            safe_sched_name = Path(spec_schedule.filename).name
            if Path(safe_sched_name).suffix.lower() not in SUPPORTED_SCHEDULE_EXTS:
                raise HTTPException(
                    status_code=400,
                    detail="spec_schedule must be .json, .csv, or .xlsx",
                )
            sched_dest = upload_subdir / f"schedule_{safe_sched_name}"
            sched_written = 0
            with sched_dest.open("wb") as sout:
                while chunk := await spec_schedule.read(UPLOAD_CHUNK_BYTES):
                    sched_written += len(chunk)
                    if sched_written > MAX_SCHEDULE_BYTES:
                        raise HTTPException(
                            status_code=413,
                            detail=f"Spec schedule exceeds {MAX_SCHEDULE_BYTES} byte limit",
                        )
                    sout.write(chunk)
            try:
                load_spec_schedule(sched_dest)
            except (ValueError, OSError) as exc:
                raise HTTPException(status_code=400, detail=f"Invalid spec_schedule: {exc}") from exc
        except HTTPException:
            shutil.rmtree(upload_subdir, ignore_errors=True)
            raise
        finally:
            await spec_schedule.close()
    elif spec_schedule is not None:
        await spec_schedule.close()

    with get_connection() as conn, conn.transaction():
        row = conn.execute(
            """
            INSERT INTO jobs (profile, status, original_filename)
            VALUES (%s, 'QUEUED', %s)
            RETURNING id;
            """,
            (profile, safe_name),
        ).fetchone()
        if row is None:
            raise RuntimeError("Failed to create job record")
        job_id: UUID = row[0]

    custom_client = getattr(app.state, "llm_client_override", None)
    custom_ref_date = getattr(app.state, "reference_date_override", None)
    background_tasks.add_task(
        _execute_job,
        job_id,
        dest,
        profile,
        skip_llm,
        custom_client,
        validated_base_url,
        cleaned_model,
        custom_ref_date,
        spec_schedule_path=sched_dest,
    )
    return JobAcceptedResponse(job_id=job_id, status="QUEUED")


_JOB_LIST_FILTERS = frozenset({"FAILED", "COMPLETED", "NEEDS_ACTION", "SIGNED_OFF"})


@app.get("/jobs", response_model=list[JobSummaryResponse])
def list_jobs(
    limit: Annotated[int, Query(ge=1, le=100)] = 25,
    include_archived: Annotated[bool, Query()] = False,
    archived_only: Annotated[bool, Query()] = False,
    status: Annotated[str | None, Query()] = None,
    q: Annotated[str | None, Query(max_length=120)] = None,
) -> list[JobSummaryResponse]:
    clauses: list[sql.Composable] = []
    params: list[object] = []

    if archived_only:
        clauses.append(sql.SQL("j.archived_at IS NOT NULL"))
    elif not include_archived:
        clauses.append(sql.SQL("j.archived_at IS NULL"))

    if status is not None and status.strip():
        norm_status = status.strip().upper()
        if norm_status not in _JOB_LIST_FILTERS:
            raise HTTPException(
                status_code=400,
                detail=f"Unsupported status filter '{status}'",
            )
        if norm_status == "FAILED":
            clauses.append(sql.SQL("j.status = 'FAILED'"))
        elif norm_status == "COMPLETED":
            clauses.append(sql.SQL("j.status = 'COMPLETED'"))
        elif norm_status == "SIGNED_OFF":
            clauses.append(sql.SQL("j.review_status IS NOT NULL"))
        elif norm_status == "NEEDS_ACTION":
            clauses.append(sql.SQL("j.status = 'COMPLETED' AND j.review_status IS NULL"))

    if q is not None and q.strip():
        like = f"%{q.strip()}%"
        clauses.append(
            sql.SQL("(COALESCE(j.original_filename, '') ILIKE %s OR j.profile ILIKE %s)")
        )
        params.extend([like, like])

    where_clause = (
        sql.SQL("WHERE ") + sql.SQL(" AND ").join(clauses)
        if clauses
        else sql.SQL("")
    )
    params.append(limit)

    query = sql.SQL(
        """
        SELECT j.id, j.original_filename, j.profile, j.status,
               j.document_id, d.status,
               j.result_json->>'status', j.result_json->>'triage_reason',
               j.report_path, j.created_at, j.updated_at,
               j.review_status, j.reviewed_by, j.reviewed_at,
               j.archived_at, j.error_message,
               COALESCE(counts.pass_cnt, 0),
               COALESCE(counts.fail_cnt, 0),
               COALESCE(counts.review_cnt, 0)
        FROM jobs j
        LEFT JOIN documents d ON d.id = j.document_id
        LEFT JOIN LATERAL (
            SELECT
                COUNT(*) FILTER (WHERE chk->>'status' = 'PASS') AS pass_cnt,
                COUNT(*) FILTER (WHERE chk->>'status' = 'FAIL') AS fail_cnt,
                COUNT(*) FILTER (WHERE chk->>'status' = 'NEEDS_REVIEW') AS review_cnt
            FROM jsonb_array_elements(
                CASE
                    WHEN jsonb_typeof(j.result_json->'extractions') = 'array'
                    THEN j.result_json->'extractions'
                    ELSE '[]'::jsonb
                END
            ) AS ext,
            LATERAL jsonb_array_elements(
                CASE
                    WHEN jsonb_typeof(ext->'checks') = 'array'
                    THEN ext->'checks'
                    ELSE '[]'::jsonb
                END
            ) AS chk
        ) counts ON TRUE
        {where_clause}
        ORDER BY j.created_at DESC
        LIMIT %s;
        """
    ).format(where_clause=where_clause)

    with get_connection() as conn:
        rows = conn.execute(query, tuple(params)).fetchall()

    items: list[JobSummaryResponse] = []
    for r in rows:
        doc_status = str(r[6]) if r[6] else r[5]
        triage_reason = str(r[7]) if r[7] else None
        items.append(
            JobSummaryResponse(
                job_id=r[0],
                original_filename=r[1],
                profile=r[2],
                status=r[3],
                document_id=r[4],
                document_status=doc_status,
                triage_reason=triage_reason,
                error_message=r[15],
                has_report=_resolve_verified_report_path(r[8]) is not None,
                pass_count=int(r[16] or 0),
                fail_count=int(r[17] or 0),
                review_count=int(r[18] or 0),
                review_status=r[11],
                reviewed_by=r[12],
                reviewed_at=r[13],
                archived_at=r[14],
                created_at=r[9],
                updated_at=r[10],
            )
        )
    return items


def _resolve_lifecycle_actor(payload: JobLifecycleRequest | None) -> str:
    if payload and payload.actor.strip():
        return payload.actor.strip()
    return "reviewer"


@app.post("/jobs/archive-failed", response_model=BulkArchiveResponse)
def archive_failed_jobs(
    payload: Annotated[JobLifecycleRequest | None, Body()] = None,
) -> BulkArchiveResponse:
    actor = _resolve_lifecycle_actor(payload)
    with get_connection() as conn, conn.transaction():
        rows = conn.execute(
            """
            UPDATE jobs
            SET archived_at = NOW(), updated_at = NOW()
            WHERE status = 'FAILED' AND archived_at IS NULL
            RETURNING id, document_id;
            """
        ).fetchall()
        for jid, doc_id in rows:
            conn.execute(
                """
                INSERT INTO audit_events (document_id, event_type, stage, actor, payload)
                VALUES (%s, 'JOB_ARCHIVED', 'job_lifecycle', %s, %s);
                """,
                (doc_id, actor, Jsonb({"job_id": str(jid), "status": "FAILED", "bulk": True})),
            )
    return BulkArchiveResponse(archived_count=len(rows))


@app.get("/jobs/{job_id}", response_model=JobStatusResponse)
def get_job(job_id: UUID) -> JobStatusResponse:
    with get_connection() as conn:
        row = conn.execute(
            """
            SELECT j.id, j.original_filename, j.profile, j.status,
                   j.document_id, d.status, j.error_message,
                   j.result_json, j.report_path, j.created_at, j.updated_at,
                   j.review_status, j.reviewed_by, j.reviewed_at, j.review_notes,
                   j.archived_at, d.file_sha256, d.page_count
            FROM jobs j
            LEFT JOIN documents d ON d.id = j.document_id
            WHERE j.id = %s;
            """,
            (job_id,),
        ).fetchone()
        if row is None:
            raise HTTPException(status_code=404, detail="Job not found")

        doc_id = row[4]
        res_json = row[7] if isinstance(row[7], dict) else None
        extractions: list[SegmentExtractionRecord] = []
        seg_count = 0
        ext_count = 0
        doc_status = row[5]
        triage_reason: str | None = None

        if res_json is not None:
            doc_status = str(res_json.get("status") or doc_status or "") or None
            triage_reason = (
                str(res_json["triage_reason"])
                if res_json.get("triage_reason")
                else None
            )
            seg_count = int(res_json.get("segment_count") or 0)
            raw_exts = res_json.get("extractions") or []
            if isinstance(raw_exts, list):
                extractions = [
                    SegmentExtractionRecord.model_validate(item) for item in raw_exts
                ]
            ext_count = sum(1 for e in extractions if not e.skipped and not e.error)
        elif doc_id is not None:
            seg_row = conn.execute(
                "SELECT COUNT(*) FROM document_segments WHERE document_id = %s;",
                (doc_id,),
            ).fetchone()
            ext_row = conn.execute(
                "SELECT COUNT(*) FROM extractions WHERE document_id = %s;",
                (doc_id,),
            ).fetchone()
            seg_count = int(seg_row[0]) if seg_row else 0
            ext_count = int(ext_row[0]) if ext_row else 0

        review_rows = conn.execute(
            """
            SELECT id, actor, payload, created_at
            FROM audit_events
            WHERE stage = 'human_review'
              AND payload->>'job_id' = %s
            ORDER BY created_at DESC, id DESC;
            """,
            (str(job_id),),
        ).fetchall()

    review_history: list[HumanReviewEventResponse] = []
    for ev in review_rows:
        ev_payload = ev[2] if isinstance(ev[2], dict) else {}
        decision = str(ev_payload.get("decision") or "")
        if decision not in ("APPROVED", "REJECTED", "OVERRIDDEN"):
            continue
        review_history.append(
            HumanReviewEventResponse(
                event_id=int(ev[0]),
                job_id=job_id,
                decision=decision,  # type: ignore[arg-type]
                reviewer=str(ev[1]),
                notes=str(ev_payload.get("notes") or ""),
                document_status_at_review=(
                    str(ev_payload["document_status_at_review"])
                    if ev_payload.get("document_status_at_review")
                    else None
                ),
                created_at=ev[3],
            )
        )

    verified_report = _resolve_verified_report_path(row[8])
    return JobStatusResponse(
        job_id=row[0],
        original_filename=row[1],
        profile=row[2],
        status=row[3],
        document_id=doc_id,
        document_status=doc_status,
        triage_reason=triage_reason,
        segment_count=seg_count,
        extraction_count=ext_count,
        has_report=verified_report is not None,
        report_url=f"/jobs/{row[0]}/report" if verified_report is not None else None,
        has_preview=resolve_pdf_blob(row[16]) is not None,
        page_count=int(row[17]) if row[17] is not None else None,
        error_message=row[6],
        review_status=row[11],
        reviewed_by=row[12],
        reviewed_at=row[13],
        review_notes=row[14],
        archived_at=row[15],
        created_at=row[9],
        updated_at=row[10],
        extractions=extractions,
        review_history=review_history,
    )


@app.post(
    "/jobs/{job_id}/review",
    response_model=HumanReviewEventResponse,
    status_code=201,
)
def submit_job_review(
    job_id: UUID,
    payload: HumanReviewRequest,
) -> HumanReviewEventResponse:
    reviewer = payload.reviewer.strip()
    notes = payload.notes.strip()
    if not reviewer:
        raise HTTPException(status_code=422, detail="Reviewer name is required")
    if payload.decision in ("REJECTED", "OVERRIDDEN") and len(notes) < 10:
        raise HTTPException(
            status_code=422,
            detail=(
                f"Decision {payload.decision} requires a rationale of at least "
                "10 characters"
            ),
        )

    with get_connection() as conn, conn.transaction():
        row = conn.execute(
            """
            SELECT j.status, j.document_id, d.status, j.result_json,
                   j.review_status, j.archived_at
            FROM jobs j
            LEFT JOIN documents d ON d.id = j.document_id
            WHERE j.id = %s
            FOR UPDATE OF j;
            """,
            (job_id,),
        ).fetchone()
        if row is None:
            raise HTTPException(status_code=404, detail="Job not found")

        job_status, doc_id, db_doc_status, res_json, prev_review, archived_at = row
        if archived_at is not None:
            raise HTTPException(
                status_code=409,
                detail="Cannot review an archived job; restore it first",
            )
        if job_status != "COMPLETED":
            raise HTTPException(
                status_code=409,
                detail=(
                    f"Cannot review job in status {job_status}; "
                    "job must be COMPLETED"
                ),
            )

        doc_status = (
            str(res_json.get("status") or db_doc_status or "") or None
            if isinstance(res_json, dict)
            else db_doc_status
        )
        if payload.decision == "APPROVED" and doc_status in (
            "PROCESSED_FAIL",
            "MANUAL_REVIEW",
        ):
            raise HTTPException(
                status_code=409,
                detail=(
                    f"Cannot APPROVE a job with status {doc_status}; "
                    "use OVERRIDDEN with rationale or REJECTED"
                ),
            )

        audit_payload = {
            "job_id": str(job_id),
            "decision": payload.decision,
            "notes": notes,
            "document_status_at_review": doc_status,
            "previous_review_status": prev_review,
        }
        ev_row = conn.execute(
            """
            INSERT INTO audit_events (document_id, event_type, stage, actor, payload)
            VALUES (%s, %s, 'human_review', %s, %s)
            RETURNING id, created_at;
            """,
            (
                doc_id,
                f"HUMAN_REVIEW_{payload.decision}",
                reviewer,
                Jsonb(audit_payload),
            ),
        ).fetchone()
        if ev_row is None:
            raise RuntimeError("Failed to insert human review audit event")

        event_id, reviewed_at = int(ev_row[0]), ev_row[1]
        conn.execute(
            """
            UPDATE jobs
            SET review_status = %s,
                reviewed_by = %s,
                reviewed_at = %s,
                review_notes = %s,
                updated_at = now()
            WHERE id = %s;
            """,
            (payload.decision, reviewer, reviewed_at, notes, job_id),
        )

    return HumanReviewEventResponse(
        event_id=event_id,
        job_id=job_id,
        decision=payload.decision,
        reviewer=reviewer,
        notes=notes,
        document_status_at_review=doc_status,
        created_at=reviewed_at,
    )


@app.get("/jobs/{job_id}/audit", response_model=list[AuditEventResponse])
def get_job_audit_trail(job_id: UUID) -> list[AuditEventResponse]:
    with get_connection() as conn:
        job_row = conn.execute(
            "SELECT document_id FROM jobs WHERE id = %s;",
            (job_id,),
        ).fetchone()
        if job_row is None:
            raise HTTPException(status_code=404, detail="Job not found")
        doc_id = job_row[0]

        if doc_id is not None:
            rows = conn.execute(
                """
                SELECT id, document_id, segment_id, event_type, stage,
                       actor, model_id, latency_ms, payload, created_at
                FROM audit_events
                WHERE (
                    document_id = %s
                    AND stage NOT IN ('human_review', 'job_lifecycle')
                ) OR (
                    stage IN ('human_review', 'job_lifecycle')
                    AND payload->>'job_id' = %s
                )
                ORDER BY created_at ASC, id ASC;
                """,
                (doc_id, str(job_id)),
            ).fetchall()
        else:
            rows = conn.execute(
                """
                SELECT id, document_id, segment_id, event_type, stage,
                       actor, model_id, latency_ms, payload, created_at
                FROM audit_events
                WHERE payload->>'job_id' = %s
                ORDER BY created_at ASC, id ASC;
                """,
                (str(job_id),),
            ).fetchall()

    return [
        AuditEventResponse(
            event_id=int(r[0]),
            document_id=r[1],
            segment_id=r[2],
            event_type=str(r[3]),
            stage=str(r[4]),
            actor=str(r[5]),
            model_id=str(r[6]) if r[6] is not None else None,
            latency_ms=int(r[7]) if r[7] is not None else None,
            payload=r[8] if isinstance(r[8], dict) else {},
            created_at=r[9],
        )
        for r in rows
    ]


@app.get("/jobs/{job_id}/report")
def download_job_report(job_id: UUID) -> Response:
    with get_connection() as conn:
        row = conn.execute(
            """
            SELECT original_filename, report_path, review_status,
                   reviewed_by, reviewed_at, review_notes
            FROM jobs
            WHERE id = %s;
            """,
            (job_id,),
        ).fetchone()
        if row is None:
            raise HTTPException(status_code=404, detail="Job not found")

        review_rows = conn.execute(
            """
            SELECT id, actor, payload, created_at
            FROM audit_events
            WHERE stage = 'human_review'
              AND payload->>'job_id' = %s
            ORDER BY created_at DESC, id DESC;
            """,
            (str(job_id),),
        ).fetchall()

    report_file = _resolve_verified_report_path(row[1])
    if report_file is None:
        raise HTTPException(status_code=404, detail="No workbook report available for this job")

    review_history: list[dict[str, object]] = []
    for ev in review_rows:
        ev_payload = ev[2] if isinstance(ev[2], dict) else {}
        decision = str(ev_payload.get("decision") or "")
        if decision not in ("APPROVED", "REJECTED", "OVERRIDDEN"):
            continue
        review_history.append(
            {
                "event_id": int(ev[0]),
                "decision": decision,
                "reviewer": str(ev[1]),
                "document_status_at_review": ev_payload.get("document_status_at_review"),
                "created_at": ev[3],
                "notes": str(ev_payload.get("notes") or ""),
            }
        )

    xlsx_bytes = render_workbook_with_review(
        report_file,
        review_status=row[2],
        reviewed_by=row[3],
        reviewed_at=row[4],
        review_notes=row[5],
        review_history=review_history,
    )
    download_name = _safe_download_filename(row[0], job_id)
    return Response(
        content=xlsx_bytes,
        media_type="application/vnd.openxmlformats-officedocument.spreadsheetml.sheet",
        headers={
            "Content-Disposition": f'attachment; filename="{download_name}"',
            "X-Content-Type-Options": "nosniff",
        },
    )


@app.post("/jobs/{job_id}/archive", response_model=JobArchiveResponse)
def archive_job(
    job_id: UUID,
    payload: Annotated[JobLifecycleRequest | None, Body()] = None,
) -> JobArchiveResponse:
    actor = _resolve_lifecycle_actor(payload)
    with get_connection() as conn, conn.transaction():
        row = conn.execute(
            """
            SELECT status, document_id, archived_at
            FROM jobs
            WHERE id = %s
            FOR UPDATE;
            """,
            (job_id,),
        ).fetchone()
        if row is None:
            raise HTTPException(status_code=404, detail="Job not found")
        job_status, doc_id, existing_archived_at = row
        if job_status in ("QUEUED", "RUNNING"):
            raise HTTPException(
                status_code=409,
                detail=f"Cannot archive job in status {job_status}",
            )
        if existing_archived_at is not None:
            return JobArchiveResponse(
                job_id=job_id,
                status=job_status,
                archived_at=existing_archived_at,
            )

        updated = conn.execute(
            """
            UPDATE jobs
            SET archived_at = NOW(), updated_at = NOW()
            WHERE id = %s
            RETURNING archived_at;
            """,
            (job_id,),
        ).fetchone()
        assert updated is not None
        archived_at = updated[0]
        conn.execute(
            """
            INSERT INTO audit_events (document_id, event_type, stage, actor, payload)
            VALUES (%s, 'JOB_ARCHIVED', 'job_lifecycle', %s, %s);
            """,
            (doc_id, actor, Jsonb({"job_id": str(job_id), "status": job_status})),
        )
    return JobArchiveResponse(job_id=job_id, status=job_status, archived_at=archived_at)


@app.post("/jobs/{job_id}/restore", response_model=JobArchiveResponse)
def restore_job(
    job_id: UUID,
    payload: Annotated[JobLifecycleRequest | None, Body()] = None,
) -> JobArchiveResponse:
    actor = _resolve_lifecycle_actor(payload)
    with get_connection() as conn, conn.transaction():
        row = conn.execute(
            """
            SELECT status, document_id, archived_at
            FROM jobs
            WHERE id = %s
            FOR UPDATE;
            """,
            (job_id,),
        ).fetchone()
        if row is None:
            raise HTTPException(status_code=404, detail="Job not found")
        job_status, doc_id, existing_archived_at = row
        if existing_archived_at is not None:
            conn.execute(
                """
                UPDATE jobs
                SET archived_at = NULL, updated_at = NOW()
                WHERE id = %s;
                """,
                (job_id,),
            )
            conn.execute(
                """
                INSERT INTO audit_events (document_id, event_type, stage, actor, payload)
                VALUES (%s, 'JOB_RESTORED', 'job_lifecycle', %s, %s);
                """,
                (doc_id, actor, Jsonb({"job_id": str(job_id), "status": job_status})),
            )
    return JobArchiveResponse(job_id=job_id, status=job_status, archived_at=None)


@app.post("/compare/jobs", response_model=CompareJobsResponse)
def compare_quote_jobs(payload: CompareJobsRequest) -> CompareJobsResponse:
    ordered_ids: list[UUID] = []
    seen: set[UUID] = set()
    for jid in payload.job_ids:
        if jid not in seen:
            seen.add(jid)
            ordered_ids.append(jid)

    with get_connection() as conn:
        rows = conn.execute(
            """
            SELECT id, original_filename, profile, status,
                   document_id, result_json, review_status
            FROM jobs
            WHERE id = ANY(%s);
            """,
            (ordered_ids,),
        ).fetchall()

    by_id = {r[0]: r for r in rows}
    missing = [str(jid) for jid in ordered_ids if jid not in by_id]
    if missing:
        raise HTTPException(
            status_code=404,
            detail=f"Job(s) not found: {', '.join(missing)}",
        )

    collected: list[tuple[str, QuoteExtraction, ProfileVerificationOutput]] = []
    vendor_meta: list[ComparedVendorMeta] = []
    used_labels: set[str] = set()

    for jid in ordered_ids:
        _, orig_name, profile, job_status, doc_id, res_json, rev_status = by_id[jid]
        if profile != "quote_normalizer":
            raise HTTPException(
                status_code=400,
                detail=f"Job {jid} uses profile '{profile}'; comparison requires 'quote_normalizer'",
            )
        if job_status != "COMPLETED" or not isinstance(res_json, dict):
            raise HTTPException(
                status_code=409,
                detail=f"Job {jid} is in status '{job_status}'; all compared jobs must be COMPLETED",
            )

        raw_exts = res_json.get("extractions") or []
        valid_records: list[SegmentExtractionRecord] = []
        if isinstance(raw_exts, list):
            for item in raw_exts:
                rec = SegmentExtractionRecord.model_validate(item)
                if (
                    not rec.skipped
                    and not rec.error
                    and rec.data is not None
                    and rec.verification_status is not None
                ):
                    valid_records.append(rec)

        if not valid_records:
            raise HTTPException(
                status_code=400,
                detail=f"Job {jid} ({orig_name or jid}) has no verified quote segments to compare",
            )

        stem = Path(orig_name or str(jid)).stem
        for rec in valid_records:
            quote = QuoteExtraction.model_validate(rec.data)
            base_label = (quote.vendor_name or stem).strip() or stem
            label = base_label
            if label in used_labels:
                label = f"{base_label} ({stem})"
            idx = 2
            while label in used_labels:
                label = f"{base_label} ({stem} #{idx})"
                idx += 1
            used_labels.add(label)

            ver_out = ProfileVerificationOutput(
                overall_status=rec.verification_status or "NEEDS_REVIEW",
                checks=rec.checks,
            )
            collected.append((label, quote, ver_out))
            vendor_meta.append(
                ComparedVendorMeta(
                    vendor_label=label,
                    job_id=jid,
                    document_id=doc_id,
                    original_filename=orig_name,
                    segment_index=rec.segment_index,
                    verification_status=ver_out.overall_status,
                    review_status=rev_status,
                )
            )

    if len(collected) < 2:
        raise HTTPException(
            status_code=400,
            detail=(
                "Comparison requires at least 2 verified quote segments. "
                "Select 2+ quote jobs or 1 multi-quote bundle."
            ),
        )

    comparison_id = uuid4()
    REPORT_DIR.mkdir(parents=True, exist_ok=True)
    out_path = REPORT_DIR / f"compare_{comparison_id}.xlsx"
    cmp_result = compare_quotes(
        collected,
        output_path=out_path,
        match_threshold=payload.match_threshold,
    )

    actor = payload.actor.strip() or "reviewer"
    with get_connection() as conn, conn.transaction():
        conn.execute(
            """
            INSERT INTO audit_events (document_id, event_type, stage, actor, payload)
            VALUES (NULL, 'QUOTE_COMPARISON_RUN', 'compare', %s, %s);
            """,
            (
                actor,
                Jsonb(
                    {
                        "comparison_id": str(comparison_id),
                        "job_ids": [str(jid) for jid in ordered_ids],
                        "vendors": cmp_result.vendors,
                        "row_count": len(cmp_result.rows),
                        "overall_status": cmp_result.overall_status,
                        "match_threshold": payload.match_threshold,
                    }
                ),
            ),
        )

    return CompareJobsResponse(
        comparison_id=comparison_id,
        job_ids=ordered_ids,
        vendors=cmp_result.vendors,
        vendor_meta=vendor_meta,
        overall_status=cmp_result.overall_status,
        rows=cmp_result.rows,
        report_url=f"/compare/{comparison_id}/report",
    )


@app.get("/compare/{comparison_id}/report")
def download_comparison_report(comparison_id: UUID) -> Response:
    candidate = _resolve_verified_report_path(str(REPORT_DIR / f"compare_{comparison_id}.xlsx"))
    if candidate is None:
        raise HTTPException(status_code=404, detail="Comparison workbook not found")
    return Response(
        content=candidate.read_bytes(),
        media_type="application/vnd.openxmlformats-officedocument.spreadsheetml.sheet",
        headers={
            "Content-Disposition": (
                f'attachment; filename="quote_comparison_{str(comparison_id)[:8]}.xlsx"'
            ),
            "X-Content-Type-Options": "nosniff",
        },
    )


def _resolve_job_pdf_blob(job_id: UUID) -> Path:
    with get_connection() as conn:
        row = conn.execute(
            """
            SELECT j.id, d.file_sha256
            FROM jobs j
            LEFT JOIN documents d ON d.id = j.document_id
            WHERE j.id = %s;
            """,
            (job_id,),
        ).fetchone()
    if row is None:
        raise HTTPException(status_code=404, detail="Job not found")
    blob = resolve_pdf_blob(row[1])
    if blob is None:
        raise HTTPException(
            status_code=404,
            detail="PDF preview is unavailable for this job (not a PDF or ingested before blob storage)",
        )
    return blob


@app.get("/jobs/{job_id}/pages/{page_number}")
def get_job_page_image(
    job_id: UUID,
    page_number: Annotated[int, ApiPath(ge=1, le=500)],
) -> Response:
    blob = _resolve_job_pdf_blob(job_id)
    try:
        png_bytes, _page_count = render_pdf_page_png(blob, page_number)
    except ValueError as exc:
        raise HTTPException(status_code=404, detail=str(exc)) from exc
    return Response(
        content=png_bytes,
        media_type="image/png",
        headers={
            "X-Content-Type-Options": "nosniff",
            "Cache-Control": "private, max-age=300",
        },
    )


@app.get("/jobs/{job_id}/pages/{page_number}/locate", response_model=PageLocateResult)
def locate_job_page_citation(
    job_id: UUID,
    page_number: Annotated[int, ApiPath(ge=1, le=500)],
    snippet: Annotated[str, Query(max_length=500)] = "",
    actual: Annotated[str | None, Query(max_length=200)] = None,
) -> PageLocateResult:
    blob = _resolve_job_pdf_blob(job_id)
    try:
        return locate_snippet_boxes(
            blob,
            page_number,
            snippet=snippet,
            actual=actual,
        )
    except ValueError as exc:
        raise HTTPException(status_code=404, detail=str(exc)) from exc
