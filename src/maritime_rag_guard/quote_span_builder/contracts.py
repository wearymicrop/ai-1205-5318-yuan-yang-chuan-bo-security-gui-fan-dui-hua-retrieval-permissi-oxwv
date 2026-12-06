"""Data contracts for verified circular quote spans and zero-obsolete citation proof."""

from __future__ import annotations

from dataclasses import asdict, dataclass, field
from typing import Any


@dataclass(frozen=True)
class GroundedQuoteSpan:
    """Exact character and UTF-8 byte quote anchored inside an active classification clause."""

    circular_id: str
    clause_id: str
    char_start: int
    char_end: int
    utf8_byte_start: int
    utf8_byte_end: int
    quoted_text: str
    verified_exact_slice: bool
    rrf_score: float
    calibrated_prob: float
    matched_terms: tuple[str, ...]

    def to_dict(self) -> dict[str, Any]:
        payload = asdict(self)
        payload["matched_terms"] = list(self.matched_terms)
        return payload


@dataclass(frozen=True)
class QuoteBundleReport:
    """Grounded citation bundle asserting zero obsolete circular references."""

    quotes: tuple[GroundedQuoteSpan, ...]
    zero_obsolete_verified: bool
    obsolete_leak_ids: tuple[str, ...] = field(default_factory=tuple)
    grounding_status: str = "GROUNDED_OK"

    def to_dict(self) -> dict[str, Any]:
        return {
            "quotes": [q.to_dict() for q in self.quotes],
            "zero_obsolete_verified": self.zero_obsolete_verified,
            "obsolete_leak_ids": list(self.obsolete_leak_ids),
            "grounding_status": self.grounding_status,
        }
