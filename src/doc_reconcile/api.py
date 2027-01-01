import logging
import re
import shutil
import threading
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
from datetime import date, datetime
from pathlib import Path
from typing import Annotated
from urllib.parse import urlsplit
from uuid import UUID, uuid4

import httpx
from fastapi import (
    BackgroundTasks,
    FastAPI,
    File,
    Form,
    HTTPException,
    Query,
    UploadFile,
)
from fastapi.responses import FileResponse, HTMLResponse, Response
from psycopg.types.json import Jsonb
from pydantic import BaseModel, Field

from doc_reconcile import __version__
from doc_reconcile.adapters.llm_client import LLMClient
from doc_reconcile.core.config import PROJECT_ROOT, settings
from doc_reconcile.core.db import close_pools, get_connection, run_migrations
from doc_reconcile.core.pipeline import SegmentExtractionRecord, run_pipeline
from doc_reconcile.core.triage import DEFAULT_MAX_BYTES
from doc_reconcile.profiles.registry import get_profile, list_profiles
from doc_reconcile.ui import REVIEW_UI_HTML, REVIEW_UI_JS, UI_CSP_HEADER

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


@asynccontextmanager
async def lifespan(_app: FastAPI) -> AsyncIterator[None]:
    run_migrations()
    recovered = _recover_orphaned_jobs()
    if recovered:
        logger.warning("Marked %d orphaned job(s) FAILED on startup", recovered)
    yield
    close_pools()


app = FastAPI(title="doc-reconcile-core", version=__version__, lifespan=lifespan)


class JobAcceptedResponse(BaseModel):
    job_id: UUID
    status: str


class JobSummaryResponse(BaseModel):
    job_id: UUID
    original_filename: str | None = None
    profile: str
    status: str
    document_id: UUID | None = None
    document_status: str | None = None
    triage_reason: str | None = None
    has_report: bool = False
    pass_count: int = 0
    fail_count: int = 0
    review_count: int = 0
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
    error_message: str | None = None
    created_at: datetime | None = None
    updated_at: datetime | None = None
    extractions: list[SegmentExtractionRecord] = Field(default_factory=list)


def _resolve_model_for_base_url(base_url: str) -> str | None:
    try:
        resp = httpx.get(f"{base_url}/models", timeout=3.0)
        resp.raise_for_status()
        data = resp.json().get("data") or []
        for item in data:
            if isinstance(item, dict) and item.get("id"):
                return str(item["id"])
    except (httpx.HTTPError, ValueError, TypeError, AttributeError):
        return None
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


def _count_checks(result_json: dict[str, object] | None) -> tuple[int, int, int]:
    if not isinstance(result_json, dict):
        return 0, 0, 0
    p_cnt = 0
    f_cnt = 0
    r_cnt = 0
    extractions = result_json.get("extractions")
    if isinstance(extractions, list):
        for ext in extractions:
            if not isinstance(ext, dict):
                continue
            checks = ext.get("checks")
            if not isinstance(checks, list):
                continue
            for chk in checks:
                if not isinstance(chk, dict):
                    continue
                st = chk.get("status")
                if st == "PASS":
                    p_cnt += 1
                elif st == "FAIL":
                    f_cnt += 1
                elif st == "NEEDS_REVIEW":
                    r_cnt += 1
    return p_cnt, f_cnt, r_cnt


def _execute_job(
    job_id: UUID,
    file_path: Path,
    profile: str,
    skip_llm: bool,
    llm_client: LLMClient | None = None,
    base_url: str | None = None,
    model_id: str | None = None,
    reference_date: date | None = None,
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


@app.get("/ui/app.js")
def review_ui_js() -> Response:
    return Response(
        content=REVIEW_UI_JS,
        media_type="application/javascript; charset=utf-8",
        headers={"X-Content-Type-Options": "nosniff"},
    )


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
    )
    return JobAcceptedResponse(job_id=job_id, status="QUEUED")


@app.get("/jobs", response_model=list[JobSummaryResponse])
def list_jobs(
    limit: Annotated[int, Query(ge=1, le=100)] = 25,
) -> list[JobSummaryResponse]:
    with get_connection() as conn:
        rows = conn.execute(
            """
            SELECT j.id, j.original_filename, j.profile, j.status,
                   j.document_id, d.status, j.result_json, j.report_path,
                   j.created_at, j.updated_at
            FROM jobs j
            LEFT JOIN documents d ON d.id = j.document_id
            ORDER BY j.created_at DESC
            LIMIT %s;
            """,
            (limit,),
        ).fetchall()

    items: list[JobSummaryResponse] = []
    for r in rows:
        res_json = r[6] if isinstance(r[6], dict) else None
        p_cnt, f_cnt, r_cnt = _count_checks(res_json)
        doc_status = (
            str(res_json["status"])
            if res_json and res_json.get("status")
            else r[5]
        )
        triage_reason = (
            str(res_json["triage_reason"])
            if res_json and res_json.get("triage_reason")
            else None
        )
        items.append(
            JobSummaryResponse(
                job_id=r[0],
                original_filename=r[1],
                profile=r[2],
                status=r[3],
                document_id=r[4],
                document_status=doc_status,
                triage_reason=triage_reason,
                has_report=_resolve_verified_report_path(r[7]) is not None,
                pass_count=p_cnt,
                fail_count=f_cnt,
                review_count=r_cnt,
                created_at=r[8],
                updated_at=r[9],
            )
        )
    return items


@app.get("/jobs/{job_id}", response_model=JobStatusResponse)
def get_job(job_id: UUID) -> JobStatusResponse:
    with get_connection() as conn:
        row = conn.execute(
            """
            SELECT j.id, j.original_filename, j.profile, j.status,
                   j.document_id, d.status, j.error_message,
                   j.result_json, j.report_path, j.created_at, j.updated_at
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
        error_message=row[6],
        created_at=row[9],
        updated_at=row[10],
        extractions=extractions,
    )


@app.get("/jobs/{job_id}/report")
def download_job_report(job_id: UUID) -> FileResponse:
    with get_connection() as conn:
        row = conn.execute(
            "SELECT original_filename, report_path FROM jobs WHERE id = %s;",
            (job_id,),
        ).fetchone()
    if row is None:
        raise HTTPException(status_code=404, detail="Job not found")

    report_file = _resolve_verified_report_path(row[1])
    if report_file is None:
        raise HTTPException(status_code=404, detail="No workbook report available for this job")

    download_name = _safe_download_filename(row[0], job_id)
    return FileResponse(
        path=report_file,
        filename=download_name,
        media_type="application/vnd.openxmlformats-officedocument.spreadsheetml.sheet",
        headers={"X-Content-Type-Options": "nosniff"},
    )
