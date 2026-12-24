import zlib
from pathlib import Path
from uuid import UUID
from zipfile import BadZipFile, ZipFile

from openpyxl import load_workbook
from openpyxl.utils.exceptions import InvalidFileException
from psycopg.types.json import Jsonb
from pydantic import BaseModel
from pypdf import PdfReader
from pypdf.errors import PyPdfError

from doc_reconcile.core.db import get_connection

DEFAULT_MAX_BYTES = 25 * 1024 * 1024  # 25 MB
DEFAULT_MAX_PAGES = 50
DEFAULT_MAX_XLSX_ENTRIES = 500
DEFAULT_MAX_XLSX_UNCOMPRESSED_BYTES = 50 * 1024 * 1024  # 50 MB
ALLOWED_EXTENSIONS = {".pdf", ".xlsx"}
PDF_MAGIC = b"%PDF-"
ZIP_MAGIC = b"PK\x03\x04"


class TriageResult(BaseModel):
    document_id: UUID | None = None
    filename: str
    file_type: str
    byte_size: int
    page_count: int | None = None
    was_owner_encrypted: bool = False
    status: str  # TRIAGED_OK or MANUAL_REVIEW
    reason: str | None = None


def _record_triage(result: TriageResult, actor: str) -> None:
    if result.document_id is None:
        return

    event_type = "TRIAGE_PASSED" if result.status == "TRIAGED_OK" else "TRIAGE_MANUAL_REVIEW"
    payload = {
        "filename": result.filename,
        "file_type": result.file_type,
        "byte_size": result.byte_size,
        "page_count": result.page_count,
        "was_owner_encrypted": result.was_owner_encrypted,
        "reason": result.reason,
    }

    with get_connection() as conn, conn.transaction():
        cur = conn.execute(
            """
            UPDATE documents
            SET page_count = %s, status = %s
            WHERE id = %s;
            """,
            (result.page_count, result.status, result.document_id),
        )
        if cur.rowcount != 1:
            raise LookupError(f"Document {result.document_id} not found during triage")

        conn.execute(
            """
            INSERT INTO audit_events (document_id, event_type, stage, actor, payload)
            VALUES (%s, %s, 'triage', %s, %s);
            """,
            (result.document_id, event_type, actor, Jsonb(payload)),
        )


def triage_document(
    file_path: Path,
    document_id: UUID | None = None,
    actor: str = "system",
    max_bytes: int = DEFAULT_MAX_BYTES,
    max_pages: int = DEFAULT_MAX_PAGES,
    max_xlsx_entries: int = DEFAULT_MAX_XLSX_ENTRIES,
    max_xlsx_uncompressed_bytes: int = DEFAULT_MAX_XLSX_UNCOMPRESSED_BYTES,
) -> TriageResult:
    path = Path(file_path)
    if not path.is_file():
        raise FileNotFoundError(f"Input file not found: {path}")

    ext = path.suffix.lower()
    byte_size = path.stat().st_size

    def finish(
        status: str,
        reason: str | None = None,
        page_count: int | None = None,
        was_owner_encrypted: bool = False,
    ) -> TriageResult:
        res = TriageResult(
            document_id=document_id,
            filename=path.name,
            file_type=ext.lstrip(".") or "unknown",
            byte_size=byte_size,
            page_count=page_count,
            was_owner_encrypted=was_owner_encrypted,
            status=status,
            reason=reason,
        )
        _record_triage(res, actor=actor)
        return res

    if ext not in ALLOWED_EXTENSIONS:
        return finish("MANUAL_REVIEW", reason="UNSUPPORTED_FORMAT")

    if byte_size == 0:
        return finish("MANUAL_REVIEW", reason="EMPTY_FILE")

    if byte_size > max_bytes:
        return finish("MANUAL_REVIEW", reason="FILE_TOO_LARGE")

    with path.open("rb") as f:
        header = f.read(1024)

    if ext == ".pdf":
        if PDF_MAGIC not in header:
            return finish("MANUAL_REVIEW", reason="INVALID_PDF_MAGIC")

        try:
            reader = PdfReader(str(path), strict=False)
        except (PyPdfError, OSError, ValueError):
            return finish("MANUAL_REVIEW", reason="CORRUPT_PDF")

        was_owner_encrypted = False
        if reader.is_encrypted:
            try:
                decrypted = reader.decrypt("")
            except (PyPdfError, NotImplementedError, OSError, ValueError):
                return finish("MANUAL_REVIEW", reason="ENCRYPTED_PDF")
            if decrypted == 0:
                return finish("MANUAL_REVIEW", reason="ENCRYPTED_PDF")
            was_owner_encrypted = True

        try:
            page_count = len(reader.pages)
        except (PyPdfError, OSError, ValueError):
            return finish("MANUAL_REVIEW", reason="CORRUPT_PDF")

        if page_count == 0:
            return finish("MANUAL_REVIEW", reason="EMPTY_PDF", page_count=0)

        if page_count > max_pages:
            return finish(
                "MANUAL_REVIEW",
                reason="PAGE_LIMIT_EXCEEDED",
                page_count=page_count,
                was_owner_encrypted=was_owner_encrypted,
            )

        return finish(
            "TRIAGED_OK",
            page_count=page_count,
            was_owner_encrypted=was_owner_encrypted,
        )

    # .xlsx magic-byte & ZIP-bomb guard before invoking openpyxl
    if not header.startswith(ZIP_MAGIC):
        return finish("MANUAL_REVIEW", reason="INVALID_XLSX_MAGIC")

    try:
        with ZipFile(path, "r") as zf:
            infos = zf.infolist()
            if len(infos) > max_xlsx_entries:
                return finish("MANUAL_REVIEW", reason="XLSX_ZIP_BOMB_RISK")
            if sum(info.file_size for info in infos) > max_xlsx_uncompressed_bytes:
                return finish("MANUAL_REVIEW", reason="XLSX_ZIP_BOMB_RISK")
            names = {info.filename for info in infos}
            if "[Content_Types].xml" not in names:
                return finish("MANUAL_REVIEW", reason="CORRUPT_XLSX")

            actual_uncompressed = 0
            for info in infos:
                if info.is_dir():
                    continue
                if info.flag_bits & 0x1:
                    return finish("MANUAL_REVIEW", reason="ENCRYPTED_XLSX")
                with zf.open(info, "r") as member:
                    while chunk := member.read(65_536):
                        actual_uncompressed += len(chunk)
                        if actual_uncompressed > max_xlsx_uncompressed_bytes:
                            return finish("MANUAL_REVIEW", reason="XLSX_ZIP_BOMB_RISK")
    except RuntimeError:
        return finish("MANUAL_REVIEW", reason="ENCRYPTED_XLSX")
    except (BadZipFile, OSError, ValueError, zlib.error):
        return finish("MANUAL_REVIEW", reason="CORRUPT_XLSX")

    wb = None
    try:
        wb = load_workbook(filename=path, read_only=True, data_only=True)
        sheet_count = len(wb.sheetnames)
    except (InvalidFileException, BadZipFile, KeyError, OSError, ValueError, zlib.error):
        return finish("MANUAL_REVIEW", reason="CORRUPT_XLSX")
    finally:
        if wb is not None:
            wb.close()

    if sheet_count == 0:
        return finish("MANUAL_REVIEW", reason="EMPTY_XLSX", page_count=0)

    return finish("TRIAGED_OK", page_count=sheet_count)
