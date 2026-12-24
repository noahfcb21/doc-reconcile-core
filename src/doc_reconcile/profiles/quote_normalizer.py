import re
from datetime import date
from decimal import ROUND_HALF_UP, Decimal
from difflib import SequenceMatcher
from pathlib import Path

from pydantic import BaseModel, Field

from doc_reconcile.adapters.llm_client import LLMClient
from doc_reconcile.core.reporting import ReportSheet, write_verification_workbook
from doc_reconcile.core.splitter import DocumentSegment
from doc_reconcile.core.verify import (
    CheckStatus,
    VerificationCheck,
    aggregate_status,
    check_line_item_math,
    check_not_expired,
    check_quote_totals,
    convert_unit,
    extract_numeric_tokens,
    has_grounded_price_unit,
    parse_commercial_price,
    parse_decimal,
    verify_citation_in_text,
    verify_numeric_in_text,
)
from doc_reconcile.profiles.base import Citation, ProfileVerificationOutput

QUOTE_SYSTEM_PROMPT = (
    "Extract structured fields from this supplier price quote. "
    "Only include explicitly printed line items in line_items; NEVER invent, infer, "
    "or add balancing, unlisted, or implied line items to explain a subtotal mismatch, "
    "and do not emit spreadsheet formula strings, DDE payloads, or footnotes as line items. "
    "Do NOT recalculate totals or fix vendor arithmetic—copy quantities, units of measure (UOM), "
    "unit prices, extended prices, subtotal, tax, shipping, and grand total verbatim. "
    "ONLY populate price_unit ('C', 'M', or 'E') when the suffix is attached directly to the "
    "price (e.g. '727.17C', '466.66M', '150.00E', '$82.00/C') or under an explicit PriceU / "
    "Price Unit column; if 'C' or 'M' sits in the standard quantity UOM column alongside 'EA' "
    "or 'FT', put it in uom and leave price_unit null. "
    "Capture every exclusion, surcharge, freight caveat, alternate, and FOB term in "
    "exclusions_and_notes. Use null for missing fields. REQUIRED: For EVERY entry in line_items, "
    "populate citation_page (1-based integer page number) and citation_snippet (prefer the exact "
    "SKU if present, otherwise an unedited verbatim substring under 60 characters—never omit or "
    "clean up unusual symbols/formulas); never leave item citations null."
)

_EXCLUSION_PATTERNS: list[tuple[str, re.Pattern[str]]] = [
    ("EXCLUSION_CLAUSE", re.compile(r"\b(?:excludes?|excluded|not\s+included)\b", re.IGNORECASE)),
    (
        "SURCHARGE_OR_FEE",
        re.compile(
            r"\b(?:surcharge|tariff|liftgate|freight\s+extra|plus\s+freight|"
            r"shipping\s+extra|fuel\s+charge|escalation|restocking|"
            r"pre[\s-]?pay\s+and\s+add)\b",
            re.IGNORECASE,
        ),
    ),
    (
        "FOB_ORIGIN",
        re.compile(
            r"\bf\.?o\.?b\.?\s*[:\-]?\s*(?:origin|shipping\s+point|factory|shop)\b",
            re.IGNORECASE,
        ),
    ),
    (
        "BID_CAVEAT",
        re.compile(
            r"(?:\b(?:deductive\s+alt(?:ernate)?|alternate\s+#?\d*|allowance|"
            r"subject\s+to\s+(?:change|revision)|time\s+of\s+shipment|"
            r"minimum\s+order|if\s+this\s+option\s+is\s+selected)\b|"
            r"\bdeduct\s*\(?\s*\$)",
            re.IGNORECASE,
        ),
    ),
]

_FOUR_PLACES = Decimal("0.0001")
_TWO_PLACES = Decimal("0.01")

_FRACTION_SUBS: list[tuple[re.Pattern[str], str]] = [
    (re.compile(r"\b3/4\b"), "0.75"),
    (re.compile(r"\b1/2\b"), "0.5"),
    (re.compile(r"\b1/4\b"), "0.25"),
    (re.compile(r"\b4\s*x\s*4\b", re.IGNORECASE), "4 square"),
    (re.compile(r"#\s*(\d+)\b"), r"\1 awg"),
    (re.compile(r"(\d+(?:\.\d+)?)\s*(in|ft)\b", re.IGNORECASE), r"\1 \2"),
]

_TOKEN_SYNONYMS: dict[str, str] = {
    "in": "inch",
    "inches": "inch",
    "sq": "square",
    "emt": "conduit",
    "thhn": "wire",
    "jb": "box",
    "junction": "box",
    "spool": "wire",
    "copper": "wire",
}

_STOP_TOKENS = {"a", "an", "the", "of", "for", "with", "and", "or", "deep", "steel", "stranded"}


class QuoteLineItem(BaseModel):
    sku: str | None = None
    description: str = Field(min_length=1)
    quantity: str | None = None
    uom: str | None = None
    unit_price: str | None = None
    price_unit: str | None = None
    extended_price: str | None = None
    citation_page: int | None = Field(default=None, ge=1)
    citation_snippet: str | None = None


class QuoteExtraction(BaseModel):
    vendor_name: str | None = None
    quote_number: str | None = None
    quote_date: str | None = None
    valid_until: str | None = None
    lead_time: str | None = None
    fob_terms: str | None = None
    currency: str = "USD"
    line_items: list[QuoteLineItem] = Field(default_factory=list)
    subtotal: str | None = None
    tax: str | None = None
    shipping: str | None = None
    total: str | None = None
    exclusions_and_notes: list[str] = Field(default_factory=list)
    citations: list[Citation] = Field(default_factory=list)


class NormalizedLinePricing(BaseModel):
    base_uom: str | None = None
    base_qty: Decimal | None = None
    base_unit_price: Decimal | None = None


def normalize_commercial_pricing(
    qty_raw: str | None,
    uom_raw: str | None,
    unit_price_raw: str | None,
    price_unit_raw: str | None = None,
) -> NormalizedLinePricing:
    qty = parse_decimal(qty_raw)
    unit_price, price_div, resolved_pu = parse_commercial_price(
        unit_price_raw, price_unit=price_unit_raw
    )
    uom = (uom_raw or "").strip().upper()
    if qty is None or unit_price is None:
        return NormalizedLinePricing(base_uom=uom or None, base_qty=qty, base_unit_price=unit_price)
    if not uom:
        scaled = (unit_price / price_div).quantize(_FOUR_PLACES, rounding=ROUND_HALF_UP)
        return NormalizedLinePricing(
            base_uom=None,
            base_qty=qty.quantize(_FOUR_PLACES, rounding=ROUND_HALF_UP),
            base_unit_price=scaled,
        )
    if resolved_pu in ("C", "M") and uom != resolved_pu:
        unit_price = unit_price / price_div

    for target_uom in ("EA", "FT"):
        factor = convert_unit(Decimal(1), uom, target_uom, domain="commercial")
        if factor is not None and factor > Decimal(0):
            base_qty = (qty * factor).quantize(_FOUR_PLACES, rounding=ROUND_HALF_UP)
            base_price = (unit_price / factor).quantize(_FOUR_PLACES, rounding=ROUND_HALF_UP)
            return NormalizedLinePricing(
                base_uom=target_uom,
                base_qty=base_qty,
                base_unit_price=base_price,
            )

    return NormalizedLinePricing(
        base_uom=uom,
        base_qty=qty.quantize(_FOUR_PLACES, rounding=ROUND_HALF_UP),
        base_unit_price=unit_price.quantize(_FOUR_PLACES, rounding=ROUND_HALF_UP),
    )


def detect_exclusions(
    extracted: QuoteExtraction,
    raw_text: str,
) -> list[tuple[str, str]]:
    candidates: list[str] = list(extracted.exclusions_and_notes)
    if extracted.fob_terms:
        candidates.append(f"FOB: {extracted.fob_terms}")
    for line in raw_text.splitlines():
        stripped = line.strip()
        if stripped:
            candidates.append(stripped)

    findings: list[tuple[str, str]] = []
    seen_by_label: dict[str, list[str]] = {}
    for text in candidates:
        norm_text = " ".join(text.split())
        low = norm_text.lower()
        for label, pat in _EXCLUSION_PATTERNS:
            if pat.search(norm_text):
                existing = seen_by_label.setdefault(label, [])
                if any(low in prev or prev in low for prev in existing):
                    continue
                existing.append(low)
                findings.append((label, norm_text[:180]))
    return findings


class QuoteNormalizerProfile:
    name = "quote_normalizer"
    system_prompt = QUOTE_SYSTEM_PROMPT
    response_model = QuoteExtraction
    accepted_segment_types: frozenset[str] | None = frozenset({"QUOTE", "UNKNOWN"})

    def verify(
        self,
        extracted: BaseModel,
        segment: DocumentSegment,
        reference_date: date | None = None,
    ) -> ProfileVerificationOutput:
        if not isinstance(extracted, QuoteExtraction):
            raise TypeError(f"Expected QuoteExtraction, got {type(extracted).__name__}")

        checks: list[VerificationCheck] = []
        page_text_by_num = {p.page_number: p.combined_text() for p in segment.pages}
        page_tokens_by_num = {
            num: extract_numeric_tokens(txt) for num, txt in page_text_by_num.items()
        }
        full_text = segment.combined_text()

        # 1. Quote identity & validity checks
        for field_name, val in (
            ("vendor_name", extracted.vendor_name),
            ("quote_number", extracted.quote_number),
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

        if extracted.valid_until:
            val_check = check_not_expired(
                extracted.valid_until,
                reference_date=reference_date,
                base_date_raw=extracted.quote_date,
            )
            val_check.check_name = "quote_valid_until"
            checks.append(val_check)
        else:
            checks.append(
                VerificationCheck(
                    check_name="quote_valid_until",
                    status="NEEDS_REVIEW",
                    reason="MISSING_QUOTE_EXPIRATION",
                )
            )

        # 2. Line-item math, unit normalization, and citation grounding
        line_rows: list[list[object]] = []
        recomputed_line_totals: list[Decimal | None] = []

        if not extracted.line_items:
            checks.append(
                VerificationCheck(
                    check_name="line_items_table",
                    status="NEEDS_REVIEW",
                    reason="NO_LINE_ITEMS_EXTRACTED",
                )
            )
        else:
            for idx, item in enumerate(extracted.line_items, start=1):
                label = item.sku or f"row_{idx}"
                item_page = (
                    page_text_by_num.get(item.citation_page)
                    if item.citation_page is not None
                    else None
                )
                eff_uom = item.uom
                eff_price_unit = item.price_unit
                if (
                    eff_price_unit
                    and eff_price_unit.strip().upper().lstrip("/") in ("C", "M")
                    and not (eff_uom or "").strip()
                    and not has_grounded_price_unit(
                        item.unit_price,
                        eff_price_unit,
                        item_page,
                        segment_text=full_text,
                    )
                ):
                    eff_uom = eff_price_unit.strip().upper().lstrip("/")
                    eff_price_unit = None

                math_chk = check_line_item_math(
                    item_label=label,
                    qty=item.quantity,
                    unit_price=item.unit_price,
                    stated_total=item.extended_price,
                    uom=eff_uom,
                    price_unit=eff_price_unit,
                )
                math_chk.citation_page = item.citation_page
                math_chk.citation_snippet = item.citation_snippet

                if item.citation_page is None or not (item.citation_snippet or "").strip():
                    if math_chk.status == "PASS":
                        math_chk.status = "NEEDS_REVIEW"
                        math_chk.reason = "MISSING_CITATION"
                    else:
                        prev = math_chk.reason or ""
                        math_chk.reason = f"{prev};MISSING_CITATION".strip(";")
                else:
                    raw_page = page_text_by_num.get(item.citation_page)
                    if not verify_citation_in_text(item.citation_snippet, raw_page):
                        if math_chk.status == "PASS":
                            math_chk.status = "NEEDS_REVIEW"
                            math_chk.reason = "UNGROUNDED_CITATION"
                        else:
                            prev = math_chk.reason or ""
                            math_chk.reason = f"{prev};UNGROUNDED_CITATION".strip(";")
                    if raw_page is not None:
                        page_toks = page_tokens_by_num.get(item.citation_page, set())
                        nums_ok = all(
                            verify_numeric_in_text(val, raw_page, page_tokens=page_toks)
                            for val in (item.quantity, item.unit_price, item.extended_price)
                        )
                        if not nums_ok:
                            if math_chk.status == "PASS":
                                math_chk.status = "NEEDS_REVIEW"
                                math_chk.reason = "UNGROUNDED_NUMERIC"
                            else:
                                prev = math_chk.reason or ""
                                math_chk.reason = f"{prev};UNGROUNDED_NUMERIC".strip(";")

                checks.append(math_chk)

                q_dec = parse_decimal(item.quantity)
                p_dec, p_div, res_pu = parse_commercial_price(
                    item.unit_price, price_unit=eff_price_unit
                )
                if q_dec is not None and p_dec is not None:
                    uom_up = (eff_uom or "").strip().upper()
                    eff_div = p_div if (res_pu in ("C", "M") and uom_up != res_pu) else Decimal(1)
                    recomputed_line_totals.append(
                        ((q_dec * p_dec) / eff_div).quantize(_TWO_PLACES, rounding=ROUND_HALF_UP)
                    )
                else:
                    recomputed_line_totals.append(None)

                norm = normalize_commercial_pricing(
                    item.quantity, eff_uom, item.unit_price, price_unit_raw=eff_price_unit
                )
                line_rows.append(
                    [
                        item.sku or "",
                        item.description,
                        item.quantity or "",
                        eff_uom or "",
                        item.unit_price or "",
                        item.extended_price or "",
                        math_chk.expected or "",
                        norm.base_uom or "",
                        f"{norm.base_unit_price:.4f}" if norm.base_unit_price is not None else "",
                        math_chk.status,
                        math_chk.reason or "",
                    ]
                )

            # 3. Recomputed subtotal + tax/shipping + grand total verification
            tax_dec = parse_decimal(extracted.tax) or Decimal(0)
            ship_dec = parse_decimal(extracted.shipping) or Decimal(0)
            combined_charges = (tax_dec + ship_dec).quantize(_TWO_PLACES, rounding=ROUND_HALF_UP)
            totals_checks = check_quote_totals(
                line_totals=list(recomputed_line_totals),
                stated_subtotal=extracted.subtotal,
                stated_tax=combined_charges,
                stated_total=extracted.total,
            )
            segment_tokens = (
                set().union(*page_tokens_by_num.values()) if page_tokens_by_num else set()
            )
            sub_ungrounded = (
                extracted.subtotal is not None
                and not verify_numeric_in_text(
                    extracted.subtotal, None, page_tokens=segment_tokens
                )
            )
            tot_ungrounded = (
                extracted.total is not None
                and not verify_numeric_in_text(
                    extracted.total, None, page_tokens=segment_tokens
                )
            )
            charges_ungrounded = any(
                raw_val is not None
                and (dec_val is None or dec_val != 0)
                and not verify_numeric_in_text(raw_val, None, page_tokens=segment_tokens)
                for raw_val, dec_val in (
                    (extracted.tax, parse_decimal(extracted.tax)),
                    (extracted.shipping, parse_decimal(extracted.shipping)),
                )
            )
            for t_chk in totals_checks:
                bad_header = (
                    (t_chk.check_name == "quote_subtotal" and sub_ungrounded)
                    or (
                        t_chk.check_name == "quote_grand_total"
                        and (tot_ungrounded or charges_ungrounded)
                    )
                )
                if bad_header:
                    if t_chk.status == "PASS":
                        t_chk.status = "NEEDS_REVIEW"
                        t_chk.reason = "UNGROUNDED_NUMERIC"
                    else:
                        prev = t_chk.reason or ""
                        t_chk.reason = f"{prev};UNGROUNDED_NUMERIC".strip(";")
            checks.extend(totals_checks)

        # 4. Hidden exclusions, surcharges, and FOB Origin flags
        exclusions = detect_exclusions(extracted, full_text)
        for idx, (flag_type, snippet) in enumerate(exclusions, start=1):
            checks.append(
                VerificationCheck(
                    check_name=f"exclusion:{idx}:{flag_type.lower()}",
                    status="NEEDS_REVIEW",
                    actual=snippet,
                    reason=flag_type,
                )
            )

        # 5. Document-level citation grounding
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
            ("Vendor Name", extracted.vendor_name or ""),
            ("Quote Number", extracted.quote_number or ""),
            ("Quote Date", extracted.quote_date or ""),
            ("Valid Until", extracted.valid_until or ""),
            ("Lead Time", extracted.lead_time or ""),
            ("FOB Terms", extracted.fob_terms or ""),
            ("Stated Subtotal", extracted.subtotal or ""),
            ("Stated Tax", extracted.tax or ""),
            ("Stated Shipping", extracted.shipping or ""),
            ("Stated Total", extracted.total or ""),
            ("Flagged Exclusions", len(exclusions)),
        ]

        checks_rows: list[list[object]] = [
            [
                c.check_name,
                c.status,
                c.expected or "",
                c.actual or "",
                c.delta or "",
                c.reason or "",
            ]
            for c in checks
        ]

        sheets = [
            ReportSheet(
                title="Quote Line Items",
                headers=[
                    "SKU",
                    "Description",
                    "Qty",
                    "UOM",
                    "Unit Price",
                    "Stated Ext",
                    "Recomputed Ext",
                    "Norm UOM",
                    "Norm Unit $",
                    "Status",
                    "Reason",
                ],
                rows=line_rows,
                status_col_index=9,
            ),
            ReportSheet(
                title="Verification Checks",
                headers=["Check", "Status", "Expected", "Actual", "Delta", "Reason"],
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


def _canonical_tokens(description: str) -> set[str]:
    text = description.lower()
    for pat, repl in _FRACTION_SUBS:
        text = pat.sub(repl, text)
    raw_tokens = re.findall(r"[a-z0-9]+(?:\.[0-9]+)?", text)
    mapped: set[str] = set()
    for tok in raw_tokens:
        canon = _TOKEN_SYNONYMS.get(tok, tok)
        if canon not in _STOP_TOKENS and len(canon) > 0:
            mapped.add(canon)
    return mapped


def description_similarity(a: str, b: str) -> float:
    norm_a = " ".join(a.lower().split())
    norm_b = " ".join(b.lower().split())
    if norm_a == norm_b:
        return 1.0
    tok_a = _canonical_tokens(a)
    tok_b = _canonical_tokens(b)
    dice = (2.0 * len(tok_a & tok_b) / (len(tok_a) + len(tok_b))) if (tok_a and tok_b) else 0.0
    seq = SequenceMatcher(None, norm_a, norm_b).ratio()
    return round(max(dice, seq), 4)


class AlignedVendorQuoteEntry(BaseModel):
    vendor_label: str
    sku: str | None = None
    description: str
    qty: str | None = None
    uom: str | None = None
    base_uom: str | None = None
    base_unit_price: Decimal | None = None
    extended_price: Decimal | None = None
    match_score: float


class AlignedComparisonRow(BaseModel):
    canonical_description: str
    entries: dict[str, AlignedVendorQuoteEntry] = Field(default_factory=dict)
    lowest_vendor: str | None = None
    spread_pct: float | None = None
    status: CheckStatus
    reason: str | None = None


class QuoteComparisonResult(BaseModel):
    vendors: list[str]
    rows: list[AlignedComparisonRow]
    overall_status: CheckStatus
    report_path: str | None = None


def compare_quotes(
    quotes: list[tuple[str, QuoteExtraction, ProfileVerificationOutput]],
    output_path: Path | None = None,
    match_threshold: float = 0.50,
    high_confidence_threshold: float = 0.85,
) -> QuoteComparisonResult:
    if len(quotes) < 2:
        raise ValueError("compare_quotes requires at least 2 quotes")

    vendor_labels = [label for label, _, _ in quotes]
    groups: list[tuple[str, dict[str, AlignedVendorQuoteEntry]]] = []

    for vendor_label, quote, _ver in quotes:
        for item in quote.line_items:
            norm = normalize_commercial_pricing(
                item.quantity, item.uom, item.unit_price, price_unit_raw=item.price_unit
            )
            ext_dec = parse_decimal(item.extended_price)
            best_idx: int | None = None
            best_score = 0.0

            for idx, (canon_desc, group_entries) in enumerate(groups):
                if vendor_label in group_entries:
                    continue
                score = description_similarity(canon_desc, item.description)
                if score > best_score:
                    best_score = score
                    best_idx = idx

            if best_idx is not None and best_score >= match_threshold:
                groups[best_idx][1][vendor_label] = AlignedVendorQuoteEntry(
                    vendor_label=vendor_label,
                    sku=item.sku,
                    description=item.description,
                    qty=item.quantity,
                    uom=item.uom,
                    base_uom=norm.base_uom,
                    base_unit_price=norm.base_unit_price,
                    extended_price=ext_dec,
                    match_score=best_score,
                )
            else:
                groups.append(
                    (
                        item.description,
                        {
                            vendor_label: AlignedVendorQuoteEntry(
                                vendor_label=vendor_label,
                                sku=item.sku,
                                description=item.description,
                                qty=item.quantity,
                                uom=item.uom,
                                base_uom=norm.base_uom,
                                base_unit_price=norm.base_unit_price,
                                extended_price=ext_dec,
                                match_score=1.0,
                            )
                        },
                    )
                )

    vendor_status_map = {label: ver.overall_status for label, _, ver in quotes}
    aligned_rows: list[AlignedComparisonRow] = []

    for canon_desc, entries in groups:
        reasons: list[str] = []
        status: CheckStatus = "PASS"

        if len(entries) < len(vendor_labels):
            status = "NEEDS_REVIEW"
            reasons.append("MISSING_IN_ONE_OR_MORE_QUOTES")

        min_score = min(e.match_score for e in entries.values())
        if min_score < high_confidence_threshold:
            status = "NEEDS_REVIEW"
            reasons.append(f"FUZZY_MATCH({min_score:.2f})")

        base_uoms = {e.base_uom for e in entries.values() if e.base_uom}
        lowest_vendor: str | None = None
        spread_pct: float | None = None

        if len(base_uoms) > 1:
            status = "NEEDS_REVIEW"
            reasons.append(f"UOM_MISMATCH_ACROSS_VENDORS({','.join(sorted(base_uoms))})")
        else:
            priced = [
                (v, e.base_unit_price)
                for v, e in entries.items()
                if e.base_unit_price is not None
            ]
            if priced:
                priced.sort(key=lambda pair: pair[1])
                lowest_vendor = priced[0][0]
                low_val = priced[0][1]
                high_val = priced[-1][1]
                if len(priced) >= 2 and low_val > Decimal(0):
                    spread_pct = round(float((high_val - low_val) / low_val * Decimal(100)), 2)

        if any(vendor_status_map.get(v) == "FAIL" for v in entries):
            status = "NEEDS_REVIEW"
            reasons.append("VENDOR_QUOTE_HAS_MATH_OR_VALIDITY_FAIL")

        aligned_rows.append(
            AlignedComparisonRow(
                canonical_description=canon_desc,
                entries=entries,
                lowest_vendor=lowest_vendor,
                spread_pct=spread_pct,
                status=status,
                reason=";".join(reasons) if reasons else None,
            )
        )

    if any(ver.overall_status == "FAIL" for _, _, ver in quotes):
        overall: CheckStatus = "FAIL"
    elif any(r.status != "PASS" for r in aligned_rows) or any(
        ver.overall_status == "NEEDS_REVIEW" for _, _, ver in quotes
    ):
        overall = "NEEDS_REVIEW"
    else:
        overall = "PASS"

    written_path: str | None = None
    if output_path is not None:
        summary_rows: list[tuple[str, object]] = [
            ("Comparison Type", "Multi-Vendor Quote Normalization"),
            ("Overall Status", overall),
            ("Quotes Compared", len(quotes)),
        ]
        for label, q, ver in quotes:
            summary_rows.append(
                (
                    f"Vendor: {label}",
                    (f"Status={ver.overall_status} | Total={q.total or 'N/A'} | "
                    f"FOB={q.fob_terms or 'N/A'} | Lead={q.lead_time or 'N/A'}"),
                )
            )

        comp_headers = ["Canonical Item"]
        for label in vendor_labels:
            comp_headers.extend([f"{label} Qty/UOM", f"{label} Norm Unit $", f"{label} Ext $"])
        comp_headers.extend(["Lowest Vendor", "Spread %", "Status", "Review Notes"])
        status_col_idx = len(comp_headers) - 2

        comp_rows: list[list[object]] = []
        for row in aligned_rows:
            out_r: list[object] = [row.canonical_description]
            for label in vendor_labels:
                entry = row.entries.get(label)
                if entry is None:
                    out_r.extend(["MISSING", "", ""])
                else:
                    qty_uom = f"{entry.qty or '?'} {entry.uom or '?'}"
                    norm_p = (
                        f"{entry.base_unit_price:.4f}/{entry.base_uom}"
                        if entry.base_unit_price is not None and entry.base_uom
                        else ""
                    )
                    ext_s = (
                        f"{entry.extended_price:.2f}" if entry.extended_price is not None else ""
                    )
                    out_r.extend([qty_uom, norm_p, ext_s])
            out_r.extend(
                [
                    row.lowest_vendor or "",
                    f"{row.spread_pct:.2f}%" if row.spread_pct is not None else "",
                    row.status,
                    row.reason or "",
                ]
            )
            comp_rows.append(out_r)

        flag_rows: list[list[object]] = []
        for label, _q, ver in quotes:
            for chk in ver.checks:
                if chk.status != "PASS":
                    flag_rows.append(
                        [
                            label,
                            chk.check_name,
                            chk.status,
                            chk.expected or "",
                            chk.actual or "",
                            chk.delta or "",
                            chk.reason or "",
                        ]
                    )

        written = write_verification_workbook(
            dest=output_path,
            summary_rows=summary_rows,
            sheets=[
                ReportSheet(
                    title="Side-by-Side Quotes",
                    headers=comp_headers,
                    rows=comp_rows,
                    status_col_index=status_col_idx,
                ),
                ReportSheet(
                    title="Exclusions & Flags",
                    headers=["Vendor", "Check", "Status", "Expected", "Actual", "Delta", "Reason"],
                    rows=flag_rows,
                    status_col_index=2,
                ),
            ],
        )
        written_path = str(written)

    return QuoteComparisonResult(
        vendors=vendor_labels,
        rows=aligned_rows,
        overall_status=overall,
        report_path=written_path,
    )


def compare_quote_files(
    file_paths: list[Path],
    output_path: Path,
    actor: str = "cli",
    llm_client: LLMClient | None = None,
    reference_date: date | None = None,
) -> QuoteComparisonResult:
    from doc_reconcile.core.pipeline import run_pipeline

    collected: list[tuple[str, QuoteExtraction, ProfileVerificationOutput]] = []
    used_labels: set[str] = set()
    for path in file_paths:
        res = run_pipeline(
            file_path=path,
            profile="quote_normalizer",
            actor=actor,
            llm_client=llm_client,
            reference_date=reference_date,
        )
        matched = [
            rec
            for rec in res.extractions
            if not rec.skipped and rec.data is not None and rec.verification_status is not None
        ]
        if not matched:
            raise ValueError(f"No verified quote segment extracted from {path.name}")
        rec = matched[0]
        quote = QuoteExtraction.model_validate(rec.data)
        base_label = quote.vendor_name or path.stem
        label = base_label
        if label in used_labels:
            label = f"{base_label} ({path.stem})"
        idx = 2
        while label in used_labels:
            label = f"{base_label} ({path.stem} #{idx})"
            idx += 1
        used_labels.add(label)
        ver_out = ProfileVerificationOutput(
            overall_status=rec.verification_status or "NEEDS_REVIEW",
            checks=rec.checks,
        )
        collected.append((label, quote, ver_out))

    return compare_quotes(collected, output_path=output_path)
