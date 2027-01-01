"""Deterministic, reversible local entity masking for outbound frontier LLM prompts.

Masks sensitive contact and tax identifiers (emails, formatted phone numbers,
SSNs/EINs, and street addresses) while preserving prices, dates, SKUs, and CSI codes.
"""

import re
from dataclasses import dataclass, field

_ENTITY_PATTERNS: list[tuple[str, re.Pattern[str]]] = [
    (
        "EMAIL",
        re.compile(r"\b[A-Za-z0-9._%+\-]+@[A-Za-z0-9.\-]+\.[A-Za-z]{2,}\b"),
    ),
    (
        "TAXID",
        re.compile(r"\b(?:\d{3}-\d{2}-\d{4}|\d{2}-\d{7})\b"),
    ),
    (
        "PHONE",
        re.compile(
            r"(?<!\d)(?:\+?1[\s.\-])?(?:\(\d{3}\)|\d{3})[\s.\-]\d{3}[\s.\-]\d{4}(?!\d)"
        ),
    ),
    (
        "ADDR",
        re.compile(
            r"\b\d{1,6}\s+[A-Z0-9][A-Za-z0-9.\-]{0,24}(?:\s+[A-Za-z0-9.\-]{1,24}){0,3}\s+"
            r"(?:Street|St\.?|Avenue|Ave\.?|Road|Rd\.?|Boulevard|Blvd\.?|Drive|Dr\.?|"
            r"Lane|Ln\.?|Way|Parkway|Pkwy\.?|Pike|Court|Ct\.?|Place|Pl\.?|Terrace|Ter\.?|Circle|Cir\.?)"
            r"(?:\s+(?:NW|NE|SW|SE))?"
            r"(?:,?\s*(?:Suite|Ste\.?|Unit|Apt\.?)\s*[A-Z0-9\-]+)?\b",
            re.IGNORECASE,
        ),
    ),
]


@dataclass
class EntityMaskMap:
    token_to_original: dict[str, str] = field(default_factory=dict)
    original_to_token: dict[str, str] = field(default_factory=dict)
    counts_by_type: dict[str, int] = field(default_factory=dict)

    @property
    def total_masked(self) -> int:
        return len(self.token_to_original)

    def unmask_text(self, text: str) -> str:
        if not text or not self.token_to_original:
            return text
        out = text
        # Replace longer tokens first to avoid partial prefix collisions
        for token in sorted(self.token_to_original, key=len, reverse=True):
            if token in out:
                out = out.replace(token, self.token_to_original[token])
        return out

    def unmask_object(self, obj: object) -> object:
        if not self.token_to_original:
            return obj
        if isinstance(obj, str):
            return self.unmask_text(obj)
        if isinstance(obj, list):
            return [self.unmask_object(item) for item in obj]
        if isinstance(obj, dict):
            return {k: self.unmask_object(v) for k, v in obj.items()}
        return obj


def mask_sensitive_entities(
    text: str,
    extra_terms: list[str] | None = None,
) -> tuple[str, EntityMaskMap]:
    """Replace sensitive entities with deterministic reversible tokens."""
    mask_map = EntityMaskMap()
    if not text:
        return text, mask_map

    def _register(entity_type: str, raw_value: str) -> str:
        existing = mask_map.original_to_token.get(raw_value)
        if existing is not None:
            return existing
        idx = mask_map.counts_by_type.get(entity_type, 0) + 1
        mask_map.counts_by_type[entity_type] = idx
        token = f"__{entity_type}_{idx}__"
        mask_map.original_to_token[raw_value] = token
        mask_map.token_to_original[token] = raw_value
        return token

    masked = text
    if extra_terms:
        for term in sorted({t.strip() for t in extra_terms if t and t.strip()}, key=len, reverse=True):
            pat = re.compile(re.escape(term), re.IGNORECASE)
            masked = pat.sub(lambda m: _register("TERM", m.group(0)), masked)

    for entity_type, pattern in _ENTITY_PATTERNS:
        masked = pattern.sub(lambda m, et=entity_type: _register(et, m.group(0)), masked)

    return masked, mask_map
