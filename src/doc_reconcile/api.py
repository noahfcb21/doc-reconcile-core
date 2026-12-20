import logging
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
from pathlib import Path
from typing import Annotated
from uuid import UUID, uuid4

from fastapi import BackgroundTasks, FastAPI, File, Form, HTTPException, UploadFile
from pydantic import BaseModel

from doc_reconcile.adapters.llm_client import LLMClient
from doc_reconcile.core.config import PROJECT_ROOT
from doc_reconcile.core.db import close_pools, get_connection, run_migrations
from doc_reconcile.core.pipeline import run_pipeline
from doc_reconcile.core.triage import DEFAULT_MAX_BYTES
from doc_reconcile.profiles.registry import get_profile

logger = logging.getLogger(__name__)

UPLOAD_DIR = PROJECT_ROOT / "cache" / "uploads"
UPLOAD_CHUNK_BYTES = 65_536


@asynccontextmanager
async def lifespan(_app: FastAPI) -> AsyncIterator[None]:
    run_migrations()
    yield
    close_pools()


app = FastAPI(title="doc-reconcile-core", version="0.1.0", lifespan=lifespan)


class JobAcceptedResponse(BaseModel):
    job_id: UUID
    status: str


class JobStatusResponse(BaseModel):
    job_id: UUID
    profile: str
    status: str
    document_id: UUID | None = None
    document_status: str | None = None
    segment_count: int = 0
    extraction_count: int = 0
    error_message: str | None = None


def _execute_job(
    job_id: UUID,
    file_path: Path,
    profile: str,
    skip_llm: bool,
    llm_client: LLMClient | None = None,
) -> None:
    try:
        with get_connection() as conn, conn.transaction():
            conn.execute(
                "UPDATE jobs SET status = 'RUNNING', updated_at = NOW() WHERE id = %s;",
                (job_id,),
            )

        result = run_pipeline(
            file_path=file_path,
            profile=profile,
            actor="api",
            llm_client=llm_client,
            skip_llm=skip_llm,
        )

        with get_connection() as conn, conn.transaction():
            conn.execute(
                """
                UPDATE jobs
                SET document_id = %s, status = 'COMPLETED', updated_at = NOW()
                WHERE id = %s;
                """,
                (result.document_id, job_id),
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
        file_path.unlink(missing_ok=True)


@app.get("/health")
def health() -> dict[str, str]:
    with get_connection() as conn:
        conn.execute("SELECT 1;")
    return {"status": "ok"}


@app.post("/jobs", status_code=202, response_model=JobAcceptedResponse)
async def create_job(
    background_tasks: BackgroundTasks,
    file: Annotated[UploadFile, File(...)],
    profile: Annotated[str, Form()] = "generic_summary",
    skip_llm: Annotated[bool, Form()] = False,
) -> JobAcceptedResponse:
    try:
        get_profile(profile)
    except ValueError as exc:
        await file.close()
        raise HTTPException(status_code=400, detail=str(exc)) from exc

    safe_name = Path(file.filename or "upload.bin").name
    UPLOAD_DIR.mkdir(parents=True, exist_ok=True)
    dest = UPLOAD_DIR / f"{uuid4().hex}_{safe_name}"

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
        dest.unlink(missing_ok=True)
        raise
    finally:
        await file.close()

    with get_connection() as conn, conn.transaction():
        row = conn.execute(
            """
            INSERT INTO jobs (profile, status)
            VALUES (%s, 'QUEUED')
            RETURNING id;
            """,
            (profile,),
        ).fetchone()
        if row is None:
            raise RuntimeError("Failed to create job record")
        job_id: UUID = row[0]

    custom_client = getattr(app.state, "llm_client_override", None)
    background_tasks.add_task(_execute_job, job_id, dest, profile, skip_llm, custom_client)
    return JobAcceptedResponse(job_id=job_id, status="QUEUED")


@app.get("/jobs/{job_id}", response_model=JobStatusResponse)
def get_job(job_id: UUID) -> JobStatusResponse:
    with get_connection() as conn:
        row = conn.execute(
            """
            SELECT j.id, j.profile, j.status, j.document_id, d.status, j.error_message
            FROM jobs j
            LEFT JOIN documents d ON d.id = j.document_id
            WHERE j.id = %s;
            """,
            (job_id,),
        ).fetchone()
        if row is None:
            raise HTTPException(status_code=404, detail="Job not found")

        doc_id = row[3]
        seg_count = 0
        ext_count = 0
        if doc_id is not None:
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

    return JobStatusResponse(
        job_id=row[0],
        profile=row[1],
        status=row[2],
        document_id=doc_id,
        document_status=row[4],
        segment_count=seg_count,
        extraction_count=ext_count,
        error_message=row[5],
    )
