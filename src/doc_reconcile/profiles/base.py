from datetime import date
from typing import Protocol

from pydantic import BaseModel, Field

from doc_reconcile.core.reporting import ReportSheet
from doc_reconcile.core.splitter import DocumentSegment
from doc_reconcile.core.verify import CheckStatus, VerificationCheck


class Citation(BaseModel):
    page: int = Field(ge=1)
    snippet: str = Field(min_length=1)


class ProfileVerificationOutput(BaseModel):
    overall_status: CheckStatus
    checks: list[VerificationCheck] = Field(default_factory=list)
    summary_fields: list[tuple[str, object]] = Field(default_factory=list)
    report_sheets: list[ReportSheet] = Field(default_factory=list)


class DocumentProfile(Protocol):
    name: str
    system_prompt: str
    response_model: type[BaseModel]
    accepted_segment_types: frozenset[str] | None

    def verify(
        self,
        extracted: BaseModel,
        segment: DocumentSegment,
        reference_date: date | None = None,
    ) -> ProfileVerificationOutput: ...
