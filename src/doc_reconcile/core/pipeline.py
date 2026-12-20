from pathlib import Path
from uuid import UUID

from psycopg.types.json import Jsonb
from pydantic import BaseModel, Field

from doc_reconcile.adapters.llm_client import LLMClient, StructuredExtractionError
from doc_reconcile.core.db import get_connection
from doc_reconcile.core.extract import extract_document
from doc_reconcile.core.ingest import ingest_document
from doc_reconcile.core.splitter import split_extracted_document
from doc_reconcile.core.triage import triage_document

GENERIC_SUMMARY_PROMPT = (
    "Extract structured metadata from the provided document segment. "
    "Do not invent values that are not present; use null when unknown. "
    "Include exact page numbers and verbatim text snippets as citations."
)


class Citation(BaseModel):
    page: int = Field(ge=1)
    snippet: str = Field(min_length=1)


class GenericSegmentSummary(BaseModel):
    document_type: str
    issuer_name: str | None = None
    document_date: str | None = None
    reference_id: str | None = None
    key_facts: list[str] = Field(default_factory=list)
    citations: list[Citation] = Field(default_factory=list)


class SegmentExtractionRecord(BaseModel):
    segment_id: UUID | None = None
    segment_index: int
    detected_type: str
    skipped: bool = False
    cache_hit: bool = False
    model_id: str | None = None
    data: dict[str, object] | None = None
    error: str | None = None


class PipelineResult(BaseModel):
    document_id: UUID
    is_duplicate: bool
    status: str
    triage_reason: str | None = None
    segment_count: int = 0
    extractions: list[SegmentExtractionRecord] = Field(default_factory=list)


def run_pipeline(
    file_path: Path,
    profile: str = "generic_summary",
    actor: str = "system",
    llm_client: LLMClient | None = None,
    skip_llm: bool = False,
) -> PipelineResult:
    ing = ingest_document(file_path, actor=actor)
    tri = triage_document(file_path, document_id=ing.document_id, actor=actor)

    if tri.status != "TRIAGED_OK":
        return PipelineResult(
            document_id=ing.document_id,
            is_duplicate=ing.is_duplicate,
            status=tri.status,
            triage_reason=tri.reason,
        )

    extracted = extract_document(file_path)
    segments = split_extracted_document(extracted, document_id=ing.document_id, actor=actor)

    client = None if skip_llm else (llm_client or LLMClient())
    records: list[SegmentExtractionRecord] = []
    any_review = extracted.needs_review

    for seg in segments:
        if seg.skip_extraction or skip_llm or client is None:
            records.append(
                SegmentExtractionRecord(
                    segment_id=seg.segment_id,
                    segment_index=seg.segment_index,
                    detected_type=seg.detected_type,
                    skipped=True,
                )
            )
            continue

        try:
            res = client.extract_structured(
                segment_text=seg.combined_text(),
                segment_sha256=seg.segment_sha256,
                system_prompt=GENERIC_SUMMARY_PROMPT,
                response_model=GenericSegmentSummary,
            )
            payload_json = res.parsed.model_dump(mode="json")

            with get_connection() as conn, conn.transaction():
                conn.execute(
                    """
                    INSERT INTO extractions (
                        document_id, segment_id, profile, model_id, cache_hit,
                        extracted_json, prompt_tokens, completion_tokens, latency_ms
                    )
                    VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s);
                    """,
                    (
                        ing.document_id,
                        seg.segment_id,
                        profile,
                        res.model_id,
                        res.cache_hit,
                        Jsonb(payload_json),
                        res.prompt_tokens,
                        res.completion_tokens,
                        res.latency_ms,
                    ),
                )
                conn.execute(
                    """
                    INSERT INTO audit_events (
                        document_id, segment_id, event_type, stage, actor,
                        model_id, latency_ms, payload
                    )
                    VALUES (
                        %s, %s, 'LLM_EXTRACTION_COMPLETED', 'llm_extract', %s, %s, %s, %s
                    );
                    """,
                    (
                        ing.document_id,
                        seg.segment_id,
                        actor,
                        res.model_id,
                        res.latency_ms,
                        Jsonb(
                            {
                                "profile": profile,
                                "cache_hit": res.cache_hit,
                                "attempts": res.attempts,
                                "prompt_tokens": res.prompt_tokens,
                                "completion_tokens": res.completion_tokens,
                            }
                        ),
                    ),
                )

            records.append(
                SegmentExtractionRecord(
                    segment_id=seg.segment_id,
                    segment_index=seg.segment_index,
                    detected_type=seg.detected_type,
                    cache_hit=res.cache_hit,
                    model_id=res.model_id,
                    data=payload_json,
                )
            )
        except StructuredExtractionError as exc:
            any_review = True
            with get_connection() as conn, conn.transaction():
                conn.execute(
                    """
                    INSERT INTO audit_events (
                        document_id, segment_id, event_type, stage, actor, model_id, payload
                    )
                    VALUES (%s, %s, 'LLM_EXTRACTION_FAILED', 'llm_extract', %s, %s, %s);
                    """,
                    (
                        ing.document_id,
                        seg.segment_id,
                        actor,
                        client.model_id,
                        Jsonb({"profile": profile, "error": str(exc)}),
                    ),
                )
            records.append(
                SegmentExtractionRecord(
                    segment_id=seg.segment_id,
                    segment_index=seg.segment_index,
                    detected_type=seg.detected_type,
                    model_id=client.model_id,
                    error=str(exc),
                )
            )

    final_status = "PROCESSED_NEEDS_REVIEW" if any_review else "PROCESSED"
    if skip_llm:
        final_status = "EXTRACTED_NEEDS_REVIEW" if any_review else "EXTRACTED"

    with get_connection() as conn, conn.transaction():
        conn.execute(
            "UPDATE documents SET status = %s WHERE id = %s;",
            (final_status, ing.document_id),
        )

    return PipelineResult(
        document_id=ing.document_id,
        is_duplicate=ing.is_duplicate,
        status=final_status,
        segment_count=len(segments),
        extractions=records,
    )
