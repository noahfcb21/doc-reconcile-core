import hashlib
import re
from uuid import UUID

from psycopg.types.json import Jsonb
from pydantic import BaseModel, Field

from doc_reconcile.core.db import get_connection
from doc_reconcile.core.extract import ExtractedDocument, ExtractedPage

_CONTINUED_RE = re.compile(r"\b(?:continued|cont\.?|cont'd)\b", re.IGNORECASE)
_PAGE_OF_RE = re.compile(r"\bpage\s+(\d+)\s+of\s+(\d+)\b", re.IGNORECASE)

_ANCHOR_PATTERNS = [
    re.compile(
        r"\b(?:quote\s*(?:no|num|number|ref|#)|quotation\s*(?:no|#)|"
        r"proposal\s*(?:no|num|number|#))\s*[:#-]?\s*([A-Z0-9][A-Z0-9._-]{1,30})",
        re.IGNORECASE,
    ),
    re.compile(
        r"\b(?:rental\s+)?quote\s*#?\s*([0-9][A-Z0-9._-]{2,30})",
        re.IGNORECASE,
    ),
    re.compile(
        r"\b(?:invoice\s*(?:no|num|number|#))\s*[:#-]?\s*([A-Z0-9][A-Z0-9._-]{1,30})",
        re.IGNORECASE,
    ),
    re.compile(
        r"\b(?:lot\s*(?:no|num|number|#)|batch\s*(?:no|#))\s*[:#-]?\s*([A-Z0-9][A-Z0-9._-]{1,30})",
        re.IGNORECASE,
    ),
    re.compile(
        r"\b(?:submittal\s*(?:no|num|number|id|#)|transmittal\s*(?:no|#))\s*[:#-]?\s*([A-Z0-9][A-Z0-9._-]{1,30})",
        re.IGNORECASE,
    ),
]

_TYPE_RULES: list[tuple[str, re.Pattern[str]]] = [
    (
        "TERMS_AND_CONDITIONS",
        re.compile(
            r"\b(?:terms\s*(?:and|&)\s*conditions|conditions\s+of\s+sale|general\s+terms)\b",
            re.IGNORECASE,
        ),
    ),
    (
        "COA",
        re.compile(r"\b(?:certificate\s+of\s+analysis|cert\.?\s+of\s+analysis)\b", re.IGNORECASE),
    ),
    (
        "PACKING_SLIP",
        re.compile(r"\b(?:packing\s+slip|packing\s+list|bill\s+of\s+lading)\b", re.IGNORECASE),
    ),
    (
        "INVOICE",
        re.compile(r"\b(?:tax\s+invoice|commercial\s+invoice|invoice\s*(?:no|num|number|#))\b", re.IGNORECASE),
    ),
    (
        "QUOTE",
        re.compile(
            r"\b(?:vendor\s+quote|quotation|quote\s*(?:no|num|number|ref|#)|"
            r"quote\s+[0-9][A-Z0-9-]{2,}|rental\s+quote|price\s+quote|sales\s+quote|"
            r"change\s+proposal|proposal\s*/\s*contract|proposal\s*(?:no|num|number|#))\b",
            re.IGNORECASE,
        ),
    ),
    (
        "SUBMITTAL",
        re.compile(
            r"\b(?:submittal\s*(?:no|num|number|package|sheet|log|cover|#)|"
            r"material\s+submittal|product\s+submittal|shop\s+drawing(?:s)?|"
            r"product\s+data\s+sheet|technical\s+data\s+sheet|cut\s+sheet|"
            r"spec(?:ification)?\s+section\s+\d{2}[\s.\-]?\d{2}|"
            r"csi\s+(?:section|division)\s+\d{2})\b",
            re.IGNORECASE,
        ),
    ),
]


class PageHeaderSignal(BaseModel):
    detected_type: str
    anchor_id: str | None = None
    is_continued: bool = False
    page_in_doc: int | None = None
    page_total: int | None = None


class DocumentSegment(BaseModel):
    segment_id: UUID | None = None
    segment_index: int
    page_start: int
    page_end: int
    detected_type: str
    anchor_id: str | None = None
    segment_sha256: str
    skip_extraction: bool = False
    needs_review: bool = False
    pages: list[ExtractedPage] = Field(default_factory=list)

    def combined_text(self) -> str:
        chunks = [f"=== PAGE {p.page_number} ===\n{p.combined_text()}" for p in self.pages]
        return "\n\n".join(chunks)


def classify_page_header(page: ExtractedPage) -> PageHeaderSignal:
    lines = [ln.strip() for ln in page.combined_text().splitlines() if ln.strip()]
    header = "\n".join(lines[:15])[:1200]

    is_continued = bool(_CONTINUED_RE.search(header))

    page_in_doc: int | None = None
    page_total: int | None = None
    if m := _PAGE_OF_RE.search(header):
        page_in_doc = int(m.group(1))
        page_total = int(m.group(2))

    anchor_id: str | None = None
    for pat in _ANCHOR_PATTERNS:
        if m := pat.search(header):
            anchor_id = m.group(1).upper()
            break

    detected_type = "UNKNOWN"
    for doc_type, pat in _TYPE_RULES:
        if pat.search(header):
            detected_type = doc_type
            break

    if (
        detected_type == "UNKNOWN"
        and page.extraction_method == "xlsx_openpyxl"
        and "unit price" in header.lower()
    ):
        detected_type = "QUOTE"

    return PageHeaderSignal(
        detected_type=detected_type,
        anchor_id=anchor_id,
        is_continued=is_continued,
        page_in_doc=page_in_doc,
        page_total=page_total,
    )


def _compute_segment_sha256(pages: list[ExtractedPage]) -> str:
    canonical = "\n\n---PAGE---\n\n".join(p.combined_text() for p in pages)
    return hashlib.sha256(canonical.encode("utf-8")).hexdigest()


def split_extracted_document(
    extracted: ExtractedDocument,
    document_id: UUID | None = None,
    actor: str = "system",
) -> list[DocumentSegment]:
    if not extracted.pages:
        return []

    groups: list[tuple[list[ExtractedPage], str, str | None]] = []

    for page in extracted.pages:
        sig = classify_page_header(page)

        if not groups:
            groups.append(([page], sig.detected_type, sig.anchor_id))
            continue

        cur_pages, cur_type, cur_anchor = groups[-1]
        should_split = False

        if sig.page_in_doc == 1 and sig.page_total is not None:
            should_split = True
        elif sig.is_continued or (sig.page_in_doc is not None and sig.page_in_doc > 1):
            should_split = sig.detected_type not in ("UNKNOWN", cur_type) and cur_type != "UNKNOWN"
        elif sig.detected_type != "UNKNOWN":
            if cur_type == "UNKNOWN":
                if sig.detected_type == "TERMS_AND_CONDITIONS":
                    should_split = True
                else:
                    cur_type = sig.detected_type
                    cur_anchor = cur_anchor or sig.anchor_id
                    groups[-1] = (cur_pages, cur_type, cur_anchor)
            elif sig.detected_type != cur_type or (sig.anchor_id is not None and sig.anchor_id != cur_anchor):
                should_split = True

        if should_split:
            groups.append(([page], sig.detected_type, sig.anchor_id))
        else:
            cur_pages.append(page)

    segments: list[DocumentSegment] = []
    for idx, (seg_pages, seg_type, seg_anchor) in enumerate(groups):
        segments.append(
            DocumentSegment(
                segment_index=idx,
                page_start=seg_pages[0].page_number,
                page_end=seg_pages[-1].page_number,
                detected_type=seg_type,
                anchor_id=seg_anchor,
                segment_sha256=_compute_segment_sha256(seg_pages),
                skip_extraction=(seg_type == "TERMS_AND_CONDITIONS"),
                needs_review=any(p.needs_review for p in seg_pages),
                pages=seg_pages,
            )
        )

    if document_id is not None:
        _persist_segments(document_id, extracted, segments, actor=actor)

    return segments


def _persist_segments(
    document_id: UUID,
    extracted: ExtractedDocument,
    segments: list[DocumentSegment],
    actor: str,
) -> None:
    doc_status = "EXTRACTED_NEEDS_REVIEW" if extracted.needs_review else "EXTRACTED"

    with get_connection() as conn, conn.transaction():
        cur = conn.execute(
            "UPDATE documents SET status = %s WHERE id = %s;",
            (doc_status, document_id),
        )
        if cur.rowcount != 1:
            raise LookupError(f"Document {document_id} not found during segment persistence")

        for seg in segments:
            row = conn.execute(
                """
                INSERT INTO document_segments (
                    document_id, segment_index, page_start, page_end, segment_sha256, detected_type
                )
                VALUES (%s, %s, %s, %s, %s, %s)
                ON CONFLICT (document_id, segment_index) DO UPDATE
                SET page_start = EXCLUDED.page_start,
                    page_end = EXCLUDED.page_end,
                    segment_sha256 = EXCLUDED.segment_sha256,
                    detected_type = EXCLUDED.detected_type
                RETURNING id;
                """,
                (
                    document_id,
                    seg.segment_index,
                    seg.page_start,
                    seg.page_end,
                    seg.segment_sha256,
                    seg.detected_type,
                ),
            ).fetchone()
            if row is None:
                raise RuntimeError(f"Failed to persist segment {seg.segment_index}")
            seg.segment_id = row[0]

            conn.execute(
                """
                INSERT INTO audit_events (document_id, segment_id, event_type, stage, actor, payload)
                VALUES (%s, %s, 'SEGMENT_CREATED', 'split', %s, %s);
                """,
                (
                    document_id,
                    seg.segment_id,
                    actor,
                    Jsonb(
                        {
                            "segment_index": seg.segment_index,
                            "page_start": seg.page_start,
                            "page_end": seg.page_end,
                            "detected_type": seg.detected_type,
                            "anchor_id": seg.anchor_id,
                            "skip_extraction": seg.skip_extraction,
                            "needs_review": seg.needs_review,
                            "methods": [p.extraction_method for p in seg.pages],
                            "ocr_confidences": [p.ocr_confidence for p in seg.pages],
                        }
                    ),
                ),
            )

        conn.execute(
            """
            INSERT INTO audit_events (document_id, event_type, stage, actor, latency_ms, payload)
            VALUES (%s, 'EXTRACTION_COMPLETED', 'extract', %s, %s, %s);
            """,
            (
                document_id,
                actor,
                extracted.latency_ms,
                Jsonb(
                    {
                        "page_count": len(extracted.pages),
                        "ocr_page_count": extracted.ocr_page_count,
                        "segment_count": len(segments),
                        "needs_review": extracted.needs_review,
                    }
                ),
            ),
        )
