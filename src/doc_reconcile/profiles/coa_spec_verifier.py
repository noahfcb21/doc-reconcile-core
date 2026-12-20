from datetime import date

from pydantic import BaseModel, Field

from doc_reconcile.core.reporting import ReportSheet
from doc_reconcile.core.splitter import DocumentSegment
from doc_reconcile.core.verify import (
    VerificationCheck,
    aggregate_status,
    check_not_expired,
    check_numeric_spec,
    parse_iso_date,
    verify_citation_in_text,
)
from doc_reconcile.profiles.base import Citation, ProfileVerificationOutput

COA_SYSTEM_PROMPT = (
    "Extract structured fields from this biotech reagent Certificate of Analysis (CoA). "
    "Do NOT decide pass or fail—only copy the exact specification string and measured result "
    "string verbatim, preserving units and operators (e.g., '< 0.05 EU/mL', '7.30 - 7.50'). "
    "Use null for missing fields. Include exact page numbers and verbatim snippets as citations."
)

ALCOA_DISCLAIMER = (
    "ALCOA+-inspired portfolio & decision-support output only — "
    "NOT FDA 21 CFR Part 11 validated GxP software. Human QA review required."
)


class CoATestResult(BaseModel):
    parameter: str = Field(min_length=1)
    specification: str | None = None
    measured_value: str | None = None
    citation_page: int | None = Field(default=None, ge=1)
    citation_snippet: str | None = None


class CoAExtraction(BaseModel):
    product_name: str | None = None
    catalog_number: str | None = None
    lot_number: str | None = None
    manufacturer: str | None = None
    release_date: str | None = None
    expiration_date: str | None = None
    qa_signoff: str | None = None
    test_results: list[CoATestResult] = Field(default_factory=list)
    citations: list[Citation] = Field(default_factory=list)


class CoASpecVerifierProfile:
    name = "coa_spec_verifier"
    system_prompt = COA_SYSTEM_PROMPT
    response_model = CoAExtraction
    accepted_segment_types: frozenset[str] | None = frozenset({"COA", "UNKNOWN"})

    def verify(
        self,
        extracted: BaseModel,
        segment: DocumentSegment,
        reference_date: date | None = None,
    ) -> ProfileVerificationOutput:
        if not isinstance(extracted, CoAExtraction):
            raise TypeError(f"Expected CoAExtraction, got {type(extracted).__name__}")

        checks: list[VerificationCheck] = []
        page_text_by_num = {p.page_number: p.combined_text() for p in segment.pages}

        # 1. Mandatory reagent identity checks
        for field_name, val in (
            ("product_name", extracted.product_name),
            ("lot_number", extracted.lot_number),
        ):
            if val and val.strip():
                checks.append(
                    VerificationCheck(
                        check_name=f"identity:{field_name}",
                        status="PASS",
                        actual=val.strip(),
                    )
                )
            else:
                checks.append(
                    VerificationCheck(
                        check_name=f"identity:{field_name}",
                        status="NEEDS_REVIEW",
                        reason="MISSING_REQUIRED_FIELD",
                    )
                )

        if extracted.qa_signoff and extracted.qa_signoff.strip():
            checks.append(
                VerificationCheck(
                    check_name="identity:qa_signoff",
                    status="PASS",
                    actual=extracted.qa_signoff.strip(),
                )
            )
        else:
            checks.append(
                VerificationCheck(
                    check_name="identity:qa_signoff",
                    status="NEEDS_REVIEW",
                    reason="MISSING_QA_SIGNOFF",
                )
            )

        # 2. Expiration and release-vs-expiration chronology checks
        exp_check = check_not_expired(extracted.expiration_date, reference_date=reference_date)
        checks.append(exp_check)

        rel_date = parse_iso_date(extracted.release_date)
        exp_date = parse_iso_date(extracted.expiration_date)
        if rel_date is not None and exp_date is not None and rel_date > exp_date:
            checks.append(
                VerificationCheck(
                    check_name="date_chronology",
                    status="FAIL",
                    expected=f"release <= {exp_date.isoformat()}",
                    actual=rel_date.isoformat(),
                    reason="RELEASE_AFTER_EXPIRATION",
                )
            )

        # 3. Individual assay parameter checks (must have >= 1 test)
        assay_rows: list[list[object]] = []
        if not extracted.test_results:
            checks.append(
                VerificationCheck(
                    check_name="assay_table",
                    status="NEEDS_REVIEW",
                    reason="NO_TEST_PARAMETERS_EXTRACTED",
                )
            )
        else:
            for item in extracted.test_results:
                spec_check = check_numeric_spec(
                    parameter=item.parameter,
                    spec_raw=item.specification,
                    measured_raw=item.measured_value,
                    domain="scientific",
                )
                spec_check.citation_page = item.citation_page
                spec_check.citation_snippet = item.citation_snippet

                if item.citation_page is not None and item.citation_snippet:
                    raw_page = page_text_by_num.get(item.citation_page)
                    if not verify_citation_in_text(item.citation_snippet, raw_page):
                        if spec_check.status == "PASS":
                            spec_check.status = "NEEDS_REVIEW"
                            spec_check.reason = "UNGROUNDED_CITATION"
                        else:
                            prev = spec_check.reason or ""
                            spec_check.reason = f"{prev};UNGROUNDED_CITATION".strip(";")

                checks.append(spec_check)
                assay_rows.append(
                    [
                        item.parameter,
                        item.specification or "",
                        item.measured_value or "",
                        spec_check.status,
                        spec_check.reason or "",
                        item.citation_page or "",
                        item.citation_snippet or "",
                    ]
                )

        # 4. Document-level citation grounding check
        for idx, cit in enumerate(extracted.citations, start=1):
            raw_page = page_text_by_num.get(cit.page)
            if not verify_citation_in_text(cit.snippet, raw_page):
                checks.append(
                    VerificationCheck(
                        check_name=f"citation:{idx}",
                        status="NEEDS_REVIEW",
                        actual=cit.snippet,
                        reason="UNGROUNDED_CITATION",
                        citation_page=cit.page,
                        citation_snippet=cit.snippet,
                    )
                )

        if segment.needs_review:
            checks.append(
                VerificationCheck(
                    check_name="ocr_quality",
                    status="NEEDS_REVIEW",
                    reason="LOW_OCR_CONFIDENCE_PAGE",
                )
            )

        overall = aggregate_status(checks)
        summary_fields: list[tuple[str, object]] = [
            ("Profile", self.name),
            ("Overall Status", overall),
            ("Product Name", extracted.product_name or ""),
            ("Catalog Number", extracted.catalog_number or ""),
            ("Lot Number", extracted.lot_number or ""),
            ("Manufacturer", extracted.manufacturer or ""),
            ("Release Date", extracted.release_date or ""),
            ("Expiration Date", extracted.expiration_date or ""),
            ("QA Sign-Off", extracted.qa_signoff or ""),
            ("Compliance Notice", ALCOA_DISCLAIMER),
        ]

        checks_rows: list[list[object]] = [
            [
                c.check_name,
                c.status,
                c.expected or "",
                c.actual or "",
                c.reason or "",
                c.citation_page or "",
                c.citation_snippet or "",
            ]
            for c in checks
        ]

        sheets = [
            ReportSheet(
                title="CoA Assays",
                headers=[
                    "Parameter",
                    "Specification",
                    "Measured",
                    "Status",
                    "Reason",
                    "Page",
                    "Citation",
                ],
                rows=assay_rows,
                status_col_index=3,
            ),
            ReportSheet(
                title="Verification Checks",
                headers=[
                    "Check",
                    "Status",
                    "Expected",
                    "Actual",
                    "Reason",
                    "Page",
                    "Citation",
                ],
                rows=checks_rows,
                status_col_index=1,
            ),
        ]

        return ProfileVerificationOutput(
            overall_status=overall,
            checks=checks,
            summary_fields=summary_fields,
            report_sheets=sheets,
        )
