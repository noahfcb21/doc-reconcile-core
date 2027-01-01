"""Trade-agnostic Construction Submittal & Spec Compliance profile (CSI Div 00-49)."""

import re
from datetime import date

from pydantic import BaseModel, Field

from doc_reconcile.core.csi_trades import resolve_csi_trade
from doc_reconcile.core.reporting import ReportSheet
from doc_reconcile.core.spec_schedule import SpecSchedule, SpecScheduleItem
from doc_reconcile.core.splitter import DocumentSegment
from doc_reconcile.core.verify import (
    VerificationCheck,
    aggregate_status,
    check_engineering_spec,
    extract_numeric_tokens,
    verify_citation_in_text,
    verify_numeric_in_text,
)
from doc_reconcile.profiles.base import Citation, ProfileVerificationOutput

SUBMITTAL_SYSTEM_PROMPT = (
    "You are a strict construction submittal and specification extraction engine "
    "covering all CSI MasterFormat trades (Divisions 00-49: concrete, masonry, metals, "
    "millwork, waterproofing, glazing, doors, tile, stone/marble, ceilings, flooring, "
    "paint, fire suppression, plumbing, HVAC, electrical, communications, sitework). "
    "Extract ONLY facts explicitly written in the document. Never invent missing values; "
    "return null when absent. For standalone manufacturer cut sheets that do not list a "
    "project specification column, set specified_value to null and extract all technical "
    "product properties into submitted_value. Copy values verbatim with their exact "
    "printed units or fractions (for example '3/4 in', '20 mm', '>= 0.42 DCOF', '2,500 CFM', "
    "'ASTM C373'). Set is_substitution=true if the document mentions substitution, alternate "
    "product, or equal, or manufacturer deviation. Provide an exact page number and verbatim "
    "citation_snippet for every requirement row."
)

_RAW_DEVIATION_RE = re.compile(
    r"\b("
    r"substitution\s+request|proposed\s+substitution|or\s+equal|alternate\s+product|"
    r"deviation\s+from\s+spec|exception(?:s)?\s+taken|does\s+not\s+comply|"
    r"non[\-\s]compliant|not\s+compliant|variance\s+request|"
    r"revise\s+and\s+resubmit|rejected\s+as\s+submitted"
    r")\b",
    re.IGNORECASE,
)


def detect_raw_submittal_deviation_signals(raw_text: str) -> list[str]:
    hits: list[str] = []
    seen: set[str] = set()
    for m in _RAW_DEVIATION_RE.finditer(raw_text or ""):
        token = " ".join(m.group(1).upper().split())
        if token not in seen:
            seen.add(token)
            hits.append(token)
    return hits


def _norm_company(raw: str | None) -> str:
    if not raw:
        return ""
    cleaned = re.sub(
        r"\b(inc|llc|ltd|corp|corporation|co|company|industries|manufacturing|mfg|products|usa)\b",
        "",
        raw.lower(),
    )
    return " ".join(re.findall(r"[a-z0-9]+", cleaned))


def _norm_key(raw: str | None) -> str:
    if not raw:
        return ""
    return "".join(re.findall(r"[a-z0-9]+", raw.lower()))


def _param_tokens(raw: str | None) -> set[str]:
    if not raw:
        return set()
    return {t for t in re.findall(r"[a-z0-9]+", raw.lower()) if len(t) > 1}


def _match_schedule_item(
    schedule: SpecSchedule,
    extracted: "SubmittalExtraction",
) -> SpecScheduleItem | None:
    ext_tag = _norm_key(extracted.item_tag)
    if ext_tag:
        for item in schedule.items:
            if _norm_key(item.item_tag) == ext_tag:
                return item

    ext_sec = _norm_key(resolve_csi_trade(extracted.spec_section).section_code or extracted.spec_section)
    if ext_sec:
        sec_matches = [
            item
            for item in schedule.items
            if _norm_key(resolve_csi_trade(item.spec_section).section_code or item.spec_section) == ext_sec
        ]
        if len(sec_matches) == 1:
            return sec_matches[0]

    if len(schedule.items) == 1:
        return schedule.items[0]
    return None


def _find_matching_extracted_req(
    target_param: str,
    extracted_reqs: list["SubmittalRequirement"],
    used_indices: set[int],
) -> tuple[int, "SubmittalRequirement"] | None:
    target_key = _norm_key(target_param)
    for idx, req in enumerate(extracted_reqs):
        if idx in used_indices:
            continue
        if _norm_key(req.parameter) == target_key:
            return idx, req

    target_toks = _param_tokens(target_param)
    best_idx: int | None = None
    best_score = 0.0
    for idx, req in enumerate(extracted_reqs):
        if idx in used_indices:
            continue
        req_toks = _param_tokens(req.parameter)
        if not target_toks or not req_toks:
            continue
        overlap = len(target_toks & req_toks)
        if overlap == 0:
            continue
        score = (2.0 * overlap) / (len(target_toks) + len(req_toks))
        if score > best_score:
            best_score = score
            best_idx = idx

    if best_idx is not None and best_score >= 0.50:
        return best_idx, extracted_reqs[best_idx]
    return None


class SubmittalRequirement(BaseModel):
    parameter: str
    specified_value: str | None = None
    submitted_value: str | None = None
    shared_unit: str | None = None
    citation_page: int | None = Field(default=None, ge=1)
    citation_snippet: str | None = None


class SubmittalExtraction(BaseModel):
    submittal_number: str | None = None
    spec_section: str | None = None
    trade_or_division: str | None = None
    item_tag: str | None = None
    product_name: str | None = None
    specified_manufacturer: str | None = None
    submitted_manufacturer: str | None = None
    model_or_sku: str | None = None
    subcontractor: str | None = None
    warranty_terms: str | None = None
    lead_time: str | None = None
    is_substitution: bool = False
    substitution_allowed: bool | None = None
    deviations_noted: list[str] = Field(default_factory=list)
    requirements: list[SubmittalRequirement] = Field(default_factory=list)
    citations: list[Citation] = Field(default_factory=list)


class SubmittalSpecVerifierProfile:
    name = "submittal_spec_verifier"
    system_prompt = SUBMITTAL_SYSTEM_PROMPT
    response_model = SubmittalExtraction
    accepted_segment_types: frozenset[str] | None = frozenset({"SUBMITTAL", "UNKNOWN"})
    supports_spec_schedule = True

    def verify(
        self,
        extracted: BaseModel,
        segment: DocumentSegment,
        reference_date: date | None = None,
        spec_schedule: SpecSchedule | None = None,
    ) -> ProfileVerificationOutput:
        _ = reference_date
        if not isinstance(extracted, SubmittalExtraction):
            raise TypeError(f"Expected SubmittalExtraction, got {type(extracted).__name__}")

        checks: list[VerificationCheck] = []
        page_text_by_num = {p.page_number: p.combined_text() for p in segment.pages}
        page_tokens_by_num = {
            num: extract_numeric_tokens(txt) for num, txt in page_text_by_num.items()
        }

        matched_schedule: SpecScheduleItem | None = None
        if spec_schedule is not None:
            matched_schedule = _match_schedule_item(spec_schedule, extracted)
            if matched_schedule is not None:
                checks.append(
                    VerificationCheck(
                        check_name="schedule:item_match",
                        status="PASS",
                        expected=matched_schedule.item_tag or matched_schedule.spec_section or "single_item",
                        actual=extracted.item_tag or extracted.spec_section or "matched",
                    )
                )
            else:
                checks.append(
                    VerificationCheck(
                        check_name="schedule:item_match",
                        status="NEEDS_REVIEW",
                        actual=extracted.item_tag or extracted.spec_section,
                        reason="SCHEDULE_ITEM_NOT_MATCHED",
                    )
                )

        effective_spec_section = (
            extracted.spec_section
            or (matched_schedule.spec_section if matched_schedule else None)
        )
        effective_trade_hint = (
            extracted.trade_or_division
            or (matched_schedule.trade_or_division if matched_schedule else None)
        )
        effective_spec_mfr = (
            (matched_schedule.specified_manufacturer if matched_schedule else None)
            or extracted.specified_manufacturer
        )
        effective_sub_allowed = (
            matched_schedule.substitution_allowed
            if (matched_schedule and matched_schedule.substitution_allowed is not None)
            else extracted.substitution_allowed
        )

        trade_info = resolve_csi_trade(
            spec_section=effective_spec_section,
            trade_hint=effective_trade_hint,
        )

        # 1. Submittal identity checks
        for field_name, val in (
            ("product_name", extracted.product_name),
            ("submitted_manufacturer", extracted.submitted_manufacturer),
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

        if trade_info.division_code is not None:
            checks.append(
                VerificationCheck(
                    check_name="trade:csi_classification",
                    status="PASS",
                    actual=trade_info.display_label,
                )
            )
        else:
            checks.append(
                VerificationCheck(
                    check_name="trade:csi_classification",
                    status="NEEDS_REVIEW",
                    actual=trade_info.display_label,
                    reason="UNSPECIFIED_CSI_SECTION",
                )
            )

        # 2. Manufacturer & substitution guard
        spec_mfr = _norm_company(effective_spec_mfr)
        sub_mfr = _norm_company(extracted.submitted_manufacturer)
        mfr_mismatch = bool(
            spec_mfr
            and sub_mfr
            and spec_mfr != sub_mfr
            and spec_mfr not in sub_mfr
            and sub_mfr not in spec_mfr
        )
        if mfr_mismatch or extracted.is_substitution:
            sub_status = "FAIL" if effective_sub_allowed is False else "NEEDS_REVIEW"
            reason = (
                "UNAPPROVED_SUBSTITUTION_PROHIBITED"
                if effective_sub_allowed is False
                else "MANUFACTURER_OR_PRODUCT_SUBSTITUTION"
            )
            checks.append(
                VerificationCheck(
                    check_name="compliance:substitution",
                    status=sub_status,
                    expected=effective_spec_mfr or "Basis of Design",
                    actual=extracted.submitted_manufacturer or extracted.product_name,
                    reason=reason,
                )
            )
        elif spec_mfr and sub_mfr:
            checks.append(
                VerificationCheck(
                    check_name="compliance:manufacturer",
                    status="PASS",
                    expected=effective_spec_mfr,
                    actual=extracted.submitted_manufacturer,
                )
            )

        if extracted.deviations_noted:
            checks.append(
                VerificationCheck(
                    check_name="compliance:stated_deviations",
                    status="NEEDS_REVIEW",
                    actual="; ".join(extracted.deviations_noted[:5]),
                    reason="SUBMITTAL_CONTAINS_DEVIATIONS",
                )
            )

        def _ground_requirement_check(
            spec_check: VerificationCheck,
            *,
            spec_val: str | None,
            sub_val: str | None,
            cit_page: int | None,
            cit_snippet: str | None,
            spec_is_external: bool,
        ) -> None:
            spec_check.citation_page = cit_page
            spec_check.citation_snippet = cit_snippet

            if cit_page is None or not (cit_snippet or "").strip():
                if spec_check.status == "PASS":
                    spec_check.status = "NEEDS_REVIEW"
                    spec_check.reason = "MISSING_CITATION"
                else:
                    prev = spec_check.reason or ""
                    spec_check.reason = f"{prev};MISSING_CITATION".strip(";")
                return

            raw_page = page_text_by_num.get(cit_page)
            if not verify_citation_in_text(cit_snippet, raw_page):
                if spec_check.status == "PASS":
                    spec_check.status = "NEEDS_REVIEW"
                    spec_check.reason = "UNGROUNDED_CITATION"
                else:
                    prev = spec_check.reason or ""
                    spec_check.reason = f"{prev};UNGROUNDED_CITATION".strip(";")
            if raw_page is not None:
                page_toks = page_tokens_by_num.get(cit_page, set())
                spec_ok = (
                    True
                    if spec_is_external
                    else verify_numeric_in_text(spec_val, raw_page, page_tokens=page_toks)
                )
                sub_ok = verify_numeric_in_text(sub_val, raw_page, page_tokens=page_toks)
                if not (spec_ok and sub_ok):
                    if spec_check.status == "PASS":
                        spec_check.status = "NEEDS_REVIEW"
                        spec_check.reason = "UNGROUNDED_NUMERIC"
                    else:
                        prev = spec_check.reason or ""
                        spec_check.reason = f"{prev};UNGROUNDED_NUMERIC".strip(";")

        # 3. Deterministic parameter-by-parameter verification
        req_rows: list[list[object]] = []
        used_ext_indices: set[int] = set()

        if matched_schedule is not None:
            for sched_req in matched_schedule.requirements:
                hit = _find_matching_extracted_req(
                    sched_req.parameter, extracted.requirements, used_ext_indices
                )
                if hit is None:
                    miss_status = "FAIL" if sched_req.required else "NEEDS_REVIEW"
                    miss_chk = VerificationCheck(
                        check_name=f"submittal_spec:{sched_req.parameter}",
                        status=miss_status,
                        expected=sched_req.specified_value,
                        actual=None,
                        reason="MISSING_SCHEDULE_PARAMETER",
                    )
                    checks.append(miss_chk)
                    req_rows.append(
                        [
                            sched_req.parameter,
                            sched_req.specified_value,
                            "",
                            miss_chk.status,
                            miss_chk.reason or "",
                            "",
                            "",
                        ]
                    )
                    continue

                ext_idx, ext_item = hit
                used_ext_indices.add(ext_idx)
                spec_check = check_engineering_spec(
                    parameter=sched_req.parameter,
                    spec_raw=sched_req.specified_value,
                    submitted_raw=ext_item.submitted_value,
                    shared_unit=sched_req.shared_unit or ext_item.shared_unit,
                )
                _ground_requirement_check(
                    spec_check,
                    spec_val=sched_req.specified_value,
                    sub_val=ext_item.submitted_value,
                    cit_page=ext_item.citation_page,
                    cit_snippet=ext_item.citation_snippet,
                    spec_is_external=True,
                )
                checks.append(spec_check)
                req_rows.append(
                    [
                        sched_req.parameter,
                        sched_req.specified_value,
                        ext_item.submitted_value or "",
                        spec_check.status,
                        spec_check.reason or "",
                        ext_item.citation_page or "",
                        ext_item.citation_snippet or "",
                    ]
                )

        # Verify self-contained PDF requirements not already consumed by the external schedule
        remaining_reqs = [
            item
            for idx, item in enumerate(extracted.requirements)
            if idx not in used_ext_indices
            and (matched_schedule is None or (item.specified_value or "").strip())
        ]
        if not req_rows and not remaining_reqs:
            checks.append(
                VerificationCheck(
                    check_name="requirements_table",
                    status="NEEDS_REVIEW",
                    reason="NO_SPEC_REQUIREMENTS_EXTRACTED",
                )
            )
        else:
            for item in remaining_reqs:
                spec_check = check_engineering_spec(
                    parameter=item.parameter,
                    spec_raw=item.specified_value,
                    submitted_raw=item.submitted_value,
                    shared_unit=item.shared_unit,
                )
                _ground_requirement_check(
                    spec_check,
                    spec_val=item.specified_value,
                    sub_val=item.submitted_value,
                    cit_page=item.citation_page,
                    cit_snippet=item.citation_snippet,
                    spec_is_external=False,
                )
                checks.append(spec_check)
                req_rows.append(
                    [
                        item.parameter,
                        item.specified_value or "",
                        item.submitted_value or "",
                        spec_check.status,
                        spec_check.reason or "",
                        item.citation_page or "",
                        item.citation_snippet or "",
                    ]
                )

        # 4. Document-level citation grounding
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

        # 5. Raw-text omission guard for deviations / substitutions / rejections
        raw_signals = detect_raw_submittal_deviation_signals(segment.combined_text())
        already_flagged = (
            extracted.is_substitution
            or bool(extracted.deviations_noted)
            or any(c.status in ("FAIL", "NEEDS_REVIEW") for c in checks)
        )
        if raw_signals and not already_flagged:
            checks.append(
                VerificationCheck(
                    check_name="raw_text_guard:deviation_signal",
                    status="NEEDS_REVIEW",
                    actual=", ".join(raw_signals[:5]),
                    reason="UNEXTRACTED_DEVIATION_OR_SUBSTITUTION_SIGNAL",
                )
            )

        overall = aggregate_status(checks)
        summary_fields: list[tuple[str, object]] = [
            ("Profile", self.name),
            ("CSI Trade / Division", trade_info.display_label),
            ("Spec Section", trade_info.section_code or effective_spec_section or ""),
            ("Submittal #", extracted.submittal_number or ""),
            ("Item / Finish Tag", extracted.item_tag or (matched_schedule.item_tag if matched_schedule else "") or ""),
            ("Product / Model", extracted.product_name or extracted.model_or_sku or ""),
            ("Manufacturer", extracted.submitted_manufacturer or ""),
            ("Subcontractor", extracted.subcontractor or ""),
            ("Spec Schedule", spec_schedule.source_filename if spec_schedule else "Self-Contained PDF"),
            ("Substitution Flag", str(extracted.is_substitution)),
            ("Overall Status", overall),
        ]
        report_sheets = [
            ReportSheet(
                title="Submittal Compliance",
                headers=[
                    "Parameter",
                    "Specified",
                    "Submitted",
                    "Status",
                    "Reason",
                    "Citation Page",
                    "Citation Snippet",
                ],
                rows=req_rows,
                status_col_index=3,
            )
        ]
        return ProfileVerificationOutput(
            overall_status=overall,
            checks=checks,
            summary_fields=summary_fields,
            report_sheets=report_sheets,
        )
