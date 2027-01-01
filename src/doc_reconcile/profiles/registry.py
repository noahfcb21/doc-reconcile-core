from datetime import date

from pydantic import BaseModel, Field

from doc_reconcile.core.splitter import DocumentSegment
from doc_reconcile.profiles.base import (
    Citation,
    DocumentProfile,
    ProfileVerificationOutput,
)
from doc_reconcile.profiles.coa_spec_verifier import CoASpecVerifierProfile
from doc_reconcile.profiles.quote_normalizer import QuoteNormalizerProfile
from doc_reconcile.profiles.submittal_spec_verifier import SubmittalSpecVerifierProfile

GENERIC_SUMMARY_PROMPT = (
    "Extract structured metadata from the provided document segment. "
    "Do not invent values that are not present; use null when unknown. "
    "Include exact page numbers and verbatim text snippets as citations."
)


class GenericSegmentSummary(BaseModel):
    document_type: str
    issuer_name: str | None = None
    document_date: str | None = None
    reference_id: str | None = None
    key_facts: list[str] = Field(default_factory=list)
    citations: list[Citation] = Field(default_factory=list)


class GenericSummaryProfile:
    name = "generic_summary"
    system_prompt = GENERIC_SUMMARY_PROMPT
    response_model = GenericSegmentSummary
    accepted_segment_types: frozenset[str] | None = None

    def verify(
        self,
        extracted: BaseModel,
        segment: DocumentSegment,
        reference_date: date | None = None,
    ) -> ProfileVerificationOutput:
        _ = (extracted, segment, reference_date)
        return ProfileVerificationOutput(
            overall_status="PASS",
            checks=[],
            summary_fields=[("Profile", self.name), ("Overall Status", "PASS")],
            report_sheets=[],
        )


_PROFILES: dict[str, DocumentProfile] = {
    GenericSummaryProfile.name: GenericSummaryProfile(),
    CoASpecVerifierProfile.name: CoASpecVerifierProfile(),
    QuoteNormalizerProfile.name: QuoteNormalizerProfile(),
    SubmittalSpecVerifierProfile.name: SubmittalSpecVerifierProfile(),
}


def get_profile(name: str) -> DocumentProfile:
    prof = _PROFILES.get(name)
    if prof is None:
        valid = ", ".join(sorted(_PROFILES))
        raise ValueError(f"Unknown profile '{name}'. Available profiles: {valid}")
    return prof


def list_profiles() -> list[str]:
    return sorted(_PROFILES)
