"""Service facade for grounded quote span extraction and zero-obsolete citation verification."""

from __future__ import annotations

from typing import Sequence

from maritime_rag_guard.hull_hybrid_search.contracts import HybridHit
from maritime_rag_guard.quote_span_builder.contracts import QuoteBundleReport
from maritime_rag_guard.quote_span_builder.span_grounder import (
    build_verified_quotes,
    verify_quote_grounding_overlap,
)


class QuoteSpanBuilderService:
    """Produces character/UTF-8 offset-verified quote spans with obsolete-citation guards."""

    def __init__(self, min_grounded_overlap: float = 0.0) -> None:
        self.min_grounded_overlap = min_grounded_overlap

    def build_quotes(
        self,
        hits: Sequence[HybridHit],
        obsolete_circular_ids: Sequence[str],
        raise_on_obsolete_leak: bool = True,
    ) -> QuoteBundleReport:
        """Extract exact grounded quote spans and verify zero obsolete circular citations."""
        return build_verified_quotes(
            hits=hits,
            obsolete_circular_ids=obsolete_circular_ids,
            raise_on_obsolete_leak=raise_on_obsolete_leak,
            min_overlap=self.min_grounded_overlap,
        )

    def batch_build_quotes(
        self,
        hit_batches: Sequence[Sequence[HybridHit]],
        obsolete_circular_ids: Sequence[str],
        pad_mask: Sequence[bool] | None = None,
    ) -> list[QuoteBundleReport]:
        """Build quote bundles independently across non-padded query results."""
        reports: list[QuoteBundleReport] = []
        for idx, hits in enumerate(hit_batches):
            if pad_mask is not None and idx < len(pad_mask) and pad_mask[idx]:
                continue
            reports.append(self.build_quotes(hits, obsolete_circular_ids, raise_on_obsolete_leak=True))
        return reports

    def score_overlap(self, quoted_text: str, matched_terms: Sequence[str]) -> float:
        """Compute lexical overlap ratio between quoted text and matched query terms."""
        return verify_quote_grounding_overlap(quoted_text, matched_terms)
