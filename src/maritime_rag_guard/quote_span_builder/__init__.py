"""Grounded span citation builder with UTF-8 offset verification and obsolete guard."""

from maritime_rag_guard.quote_span_builder.contracts import (
    GroundedQuoteSpan,
    QuoteBundleReport,
)
from maritime_rag_guard.quote_span_builder.service import QuoteSpanBuilderService

__all__ = [
    "GroundedQuoteSpan",
    "QuoteBundleReport",
    "QuoteSpanBuilderService",
]
