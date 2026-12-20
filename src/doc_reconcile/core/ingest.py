import hashlib
from pathlib import Path
from uuid import UUID

from psycopg.types.json import Jsonb
from pydantic import BaseModel

from doc_reconcile.core.db import get_connection


class IngestResult(BaseModel):
    document_id: UUID
    file_sha256: str
    original_filename: str
    byte_size: int
    is_duplicate: bool
    status: str


def compute_sha256(file_path: Path, chunk_size: int = 65_536) -> str:
    hasher = hashlib.sha256()
    with file_path.open("rb") as f:
        while chunk := f.read(chunk_size):
            hasher.update(chunk)
    return hasher.hexdigest()


def ingest_document(file_path: Path, actor: str = "system") -> IngestResult:
    path = Path(file_path)
    if not path.is_file():
        raise FileNotFoundError(f"Input file not found: {path}")

    file_sha256 = compute_sha256(path)
    byte_size = path.stat().st_size

    with get_connection() as conn, conn.transaction():
        row = conn.execute(
            """
            INSERT INTO documents (file_sha256, original_filename, byte_size, status)
            VALUES (%s, %s, %s, 'INGESTED')
            ON CONFLICT (file_sha256) DO NOTHING
            RETURNING id, status;
            """,
            (file_sha256, path.name, byte_size),
        ).fetchone()

        if row is not None:
            doc_id, status = row
            is_duplicate = False
            conn.execute(
                """
                INSERT INTO audit_events (document_id, event_type, stage, actor, payload)
                VALUES (%s, 'DOCUMENT_INGESTED', 'ingest', %s, %s);
                """,
                (
                    doc_id,
                    actor,
                    Jsonb({"filename": path.name, "byte_size": byte_size, "sha256": file_sha256}),
                ),
            )
        else:
            existing = conn.execute(
                "SELECT id, status FROM documents WHERE file_sha256 = %s;",
                (file_sha256,),
            ).fetchone()
            if existing is None:
                raise RuntimeError(f"Expected existing document for sha256={file_sha256}")
            doc_id, status = existing
            is_duplicate = True
            conn.execute(
                """
                INSERT INTO audit_events (document_id, event_type, stage, actor, payload)
                VALUES (%s, 'DUPLICATE_REJECTED', 'ingest', %s, %s);
                """,
                (
                    doc_id,
                    actor,
                    Jsonb({"incoming_filename": path.name, "sha256": file_sha256}),
                ),
            )

    return IngestResult(
        document_id=doc_id,
        file_sha256=file_sha256,
        original_filename=path.name,
        byte_size=byte_size,
        is_duplicate=is_duplicate,
        status=status,
    )
