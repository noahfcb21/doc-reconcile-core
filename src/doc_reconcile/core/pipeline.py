from datetime import date
from pathlib import Path
from uuid import UUID

from psycopg.types.json import Jsonb
from pydantic import BaseModel, Field

from doc_reconcile.adapters.llm_client import LLMClient, StructuredExtractionError
from doc_reconcile.core.db import get_connection
from doc_reconcile.core.extract import extract_document
from doc_reconcile.core.ingest import ingest_document
from doc_reconcile.core.preview import store_pdf_blob
from doc_reconcile.core.reporting import ReportSheet, write_verification_workbook
from doc_reconcile.core.spec_schedule import SpecSchedule, load_spec_schedule
from doc_reconcile.core.splitter import split_extracted_document
from doc_reconcile.core.triage import triage_document
from doc_reconcile.core.verify import CheckStatus, VerificationCheck
from doc_reconcile.profiles.base import Citation
from doc_reconcile.profiles.registry import GenericSegmentSummary, get_profile

__all__ = [
    "Citation",
    "GenericSegmentSummary",
    "PipelineResult",
    "SegmentExtractionRecord",
    "run_pipeline",
]


class SegmentExtractionRecord(BaseModel):
    segment_id: UUID | None = None
    segment_index: int
    detected_type: str
    skipped: bool = False
    skip_reason: str | None = None
    cache_hit: bool = False
    model_id: str | None = None
    attempts: int = 0
    prompt_tokens: int = 0
    completion_tokens: int = 0
    data: dict[str, object] | None = None
    verification_status: CheckStatus | None = None
    checks: list[VerificationCheck] = Field(default_factory=list)
    error: str | None = None


class PipelineResult(BaseModel):
    document_id: UUID
    is_duplicate: bool
    status: str
    triage_reason: str | None = None
    segment_count: int = 0
    report_path: str | None = None
    extractions: list[SegmentExtractionRecord] = Field(default_factory=list)


def run_pipeline(
    file_path: Path,
    profile: str = "generic_summary",
    actor: str = "system",
    llm_client: LLMClient | None = None,
    skip_llm: bool = False,
    report_path: Path | None = None,
    reference_date: date | None = None,
    spec_schedule_path: Path | None = None,
) -> PipelineResult:
    active_profile = get_profile(profile)
    loaded_schedule: SpecSchedule | None = None
    if spec_schedule_path is not None:
        if not getattr(active_profile, 'supports_spec_schedule', False):
            raise ValueError(f"Profile '{profile}' does not accept an external spec_schedule")
        loaded_schedule = load_spec_schedule(spec_schedule_path)
    ing = ingest_document(file_path, actor=actor)
    tri = triage_document(file_path, document_id=ing.document_id, actor=actor)

    if tri.status != "TRIAGED_OK":
        return PipelineResult(
            document_id=ing.document_id,
            is_duplicate=ing.is_duplicate,
            status=tri.status,
            triage_reason=tri.reason,
        )

    store_pdf_blob(file_path, ing.file_sha256)
    extracted = extract_document(file_path)
    segments = split_extracted_document(extracted, document_id=ing.document_id, actor=actor)

    client = None if skip_llm else (llm_client or LLMClient())
    records: list[SegmentExtractionRecord] = []
    any_fail = False
    any_review = extracted.needs_review
    summary_rows: list[tuple[str, object]] = [
        ("Document ID", str(ing.document_id)),
        ("Source File", Path(file_path).name),
        ("SHA-256", ing.file_sha256),
        ("Duplicate", str(ing.is_duplicate)),
    ]
    report_sheets: list[ReportSheet] = []

    for seg in segments:
        if seg.skip_extraction:
            records.append(
                SegmentExtractionRecord(
                    segment_id=seg.segment_id,
                    segment_index=seg.segment_index,
                    detected_type=seg.detected_type,
                    skipped=True,
                    skip_reason="BOILERPLATE_SEGMENT",
                )
            )
            continue

        if (
            active_profile.accepted_segment_types is not None
            and seg.detected_type not in active_profile.accepted_segment_types
        ):
            records.append(
                SegmentExtractionRecord(
                    segment_id=seg.segment_id,
                    segment_index=seg.segment_index,
                    detected_type=seg.detected_type,
                    skipped=True,
                    skip_reason="SEGMENT_TYPE_NOT_MATCHED",
                )
            )
            continue

        if skip_llm or client is None:
            records.append(
                SegmentExtractionRecord(
                    segment_id=seg.segment_id,
                    segment_index=seg.segment_index,
                    detected_type=seg.detected_type,
                    skipped=True,
                    skip_reason="SKIP_LLM",
                )
            )
            continue

        try:
            res = client.extract_structured(
                segment_text=seg.combined_text(),
                segment_sha256=seg.segment_sha256,
                system_prompt=active_profile.system_prompt,
                response_model=active_profile.response_model,
            )
            payload_json = res.parsed.model_dump(mode="json")
            if loaded_schedule is not None:
                ver_out = active_profile.verify(
                    res.parsed,
                    seg,
                    reference_date=reference_date,
                    spec_schedule=loaded_schedule,  # type: ignore[call-arg]
                )
            else:
                ver_out = active_profile.verify(
                    res.parsed, seg, reference_date=reference_date
                )

            if ver_out.overall_status == "FAIL":
                any_fail = True
            elif ver_out.overall_status == "NEEDS_REVIEW":
                any_review = True

            pass_cnt = sum(1 for c in ver_out.checks if c.status == "PASS")
            fail_cnt = sum(1 for c in ver_out.checks if c.status == "FAIL")
            rev_cnt = sum(1 for c in ver_out.checks if c.status == "NEEDS_REVIEW")
            checks_dump = [c.model_dump(mode="json") for c in ver_out.checks]

            with get_connection() as conn, conn.transaction():
                ext_row = conn.execute(
                    """
                    INSERT INTO extractions (
                        document_id, segment_id, profile, model_id, cache_hit,
                        extracted_json, prompt_tokens, completion_tokens, latency_ms
                    )
                    VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s)
                    RETURNING id;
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
                ).fetchone()
                ext_id = ext_row[0] if ext_row is not None else None

                conn.execute(
                    """
                    INSERT INTO verifications (
                        document_id, segment_id, extraction_id, profile,
                        overall_status, pass_count, fail_count, review_count, checks_json
                    )
                    VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s);
                    """,
                    (
                        ing.document_id,
                        seg.segment_id,
                        ext_id,
                        profile,
                        ver_out.overall_status,
                        pass_cnt,
                        fail_cnt,
                        rev_cnt,
                        Jsonb(checks_dump),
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
                                "masked_entity_count": res.masked_entity_count,
                            }
                        ),
                    ),
                )
                conn.execute(
                    """
                    INSERT INTO audit_events (
                        document_id, segment_id, event_type, stage, actor, payload
                    )
                    VALUES (%s, %s, 'VERIFICATION_COMPLETED', 'verify', %s, %s);
                    """,
                    (
                        ing.document_id,
                        seg.segment_id,
                        actor,
                        Jsonb(
                            {
                                "profile": profile,
                                "overall_status": ver_out.overall_status,
                                "pass_count": pass_cnt,
                                "fail_count": fail_cnt,
                                "review_count": rev_cnt,
                            }
                        ),
                    ),
                )

            summary_rows.extend(ver_out.summary_fields)
            for sheet in ver_out.report_sheets:
                suffix = f" S{seg.segment_index}" if len(segments) > 1 else ""
                report_sheets.append(
                    sheet.model_copy(update={"title": f"{sheet.title}{suffix}"[:31]})
                )

            records.append(
                SegmentExtractionRecord(
                    segment_id=seg.segment_id,
                    segment_index=seg.segment_index,
                    detected_type=seg.detected_type,
                    cache_hit=res.cache_hit,
                    model_id=res.model_id,
                    attempts=res.attempts,
                    prompt_tokens=res.prompt_tokens,
                    completion_tokens=res.completion_tokens,
                    data=payload_json,
                    verification_status=ver_out.overall_status,
                    checks=ver_out.checks,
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

    if skip_llm:
        final_status = "EXTRACTED_NEEDS_REVIEW" if any_review else "EXTRACTED"
    elif any_fail:
        final_status = "PROCESSED_FAIL"
    elif any_review:
        final_status = "PROCESSED_NEEDS_REVIEW"
    else:
        final_status = "PROCESSED"

    with get_connection() as conn, conn.transaction():
        conn.execute(
            "UPDATE documents SET status = %s WHERE id = %s;",
            (final_status, ing.document_id),
        )

    written_report: str | None = None
    if report_path is not None:
        written = write_verification_workbook(
            dest=report_path,
            summary_rows=summary_rows,
            sheets=report_sheets,
        )
        written_report = str(written)

    return PipelineResult(
        document_id=ing.document_id,
        is_duplicate=ing.is_duplicate,
        status=final_status,
        segment_count=len(segments),
        report_path=written_report,
        extractions=records,
    )
