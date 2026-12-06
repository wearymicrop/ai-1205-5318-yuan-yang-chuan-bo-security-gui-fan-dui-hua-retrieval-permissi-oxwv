"""Exact UTF-8/character quote slice extractor and zero-obsolete citation verifier."""

from __future__ import annotations

import unicodedata
from typing import Sequence

from maritime_rag_guard.core.maritime_wal import MaritimeGuardError
from maritime_rag_guard.hull_hybrid_search.contracts import HybridHit
from maritime_rag_guard.quote_span_builder.contracts import (
    GroundedQuoteSpan,
    QuoteBundleReport,
)


def _utf8_byte_bounds(text: str, char_start: int, char_end: int) -> tuple[int, int]:
    """Convert Python character indices [char_start, char_end) to exact UTF-8 byte offsets."""
    prefix_bytes = len(text[:char_start].encode("utf-8"))
    slice_bytes = len(text[char_start:char_end].encode("utf-8"))
    return prefix_bytes, prefix_bytes + slice_bytes


def locate_grounded_span(clause_text: str, matched_terms: Sequence[str]) -> tuple[int, int]:
    """Locate tightest original substring window covering matched terms on raw clause text."""
    if not clause_text:
        return 0, 0
    if not matched_terms:
        return 0, len(clause_text)

    norm_chars: list[str] = []
    norm_to_orig: list[int] = []
    for orig_idx, ch in enumerate(clause_text):
        nfkc_piece = unicodedata.normalize("NFKC", ch).lower()
        for sub_ch in nfkc_piece:
            norm_chars.append(sub_ch)
            norm_to_orig.append(orig_idx)
    norm_str = "".join(norm_chars)

    hit_starts: list[int] = []
    hit_ends: list[int] = []
    for term in matched_terms:
        clean_term = unicodedata.normalize("NFKC", term).lower().strip()
        if not clean_term:
            continue
        found = norm_str.find(clean_term)
        if found != -1:
            orig_s = norm_to_orig[found]
            last_norm_idx = found + len(clean_term) - 1
            orig_e = norm_to_orig[last_norm_idx] + 1
            hit_starts.append(orig_s)
            hit_ends.append(orig_e)

    if not hit_starts:
        return 0, len(clause_text)

    span_start = max(0, min(hit_starts))
    span_end = min(len(clause_text), max(hit_ends))
    while span_start > 0 and clause_text[span_start - 1] not in {"。", "；", "\n"}:
        span_start -= 1
    while span_end < len(clause_text) and clause_text[span_end - 1] not in {"。", "；", "\n"}:
        span_end += 1
    return span_start, span_end


def verify_quote_grounding_overlap(quoted_text: str, matched_terms: Sequence[str]) -> float:
    """Measure fraction of matched query terms directly present in the quoted slice."""
    if not matched_terms:
        return 1.0 if quoted_text else 0.0
    norm_quote = unicodedata.normalize("NFKC", quoted_text).lower()
    present = sum(
        1
        for t in matched_terms
        if unicodedata.normalize("NFKC", t).lower().strip() in norm_quote
    )
    return present / float(len(matched_terms))


def build_verified_quotes(
    hits: Sequence[HybridHit],
    obsolete_circular_ids: Sequence[str],
    raise_on_obsolete_leak: bool = True,
    min_overlap: float = 0.0,
) -> QuoteBundleReport:
    """Build exact grounded spans from hybrid hits and enforce zero obsolete circular citation."""
    obsolete_set = set(obsolete_circular_ids)
    leaked: list[str] = []
    quotes: list[GroundedQuoteSpan] = []

    for hit in hits:
        if hit.circular_id in obsolete_set:
            leaked.append(hit.circular_id)
            continue
        c_start, c_end = locate_grounded_span(hit.text, hit.matched_terms)
        b_start, b_end = _utf8_byte_bounds(hit.text, c_start, c_end)
        quoted = hit.text[c_start:c_end]
        byte_verified = hit.text.encode("utf-8")[b_start:b_end].decode("utf-8") == quoted
        overlap = verify_quote_grounding_overlap(quoted, hit.matched_terms)
        if overlap < min_overlap:
            continue
        quotes.append(
            GroundedQuoteSpan(
                circular_id=hit.circular_id,
                clause_id=hit.clause_id,
                char_start=c_start,
                char_end=c_end,
                utf8_byte_start=b_start,
                utf8_byte_end=b_end,
                quoted_text=quoted,
                verified_exact_slice=byte_verified,
                rrf_score=hit.rrf_score,
                calibrated_prob=hit.calibrated_prob,
                matched_terms=hit.matched_terms,
            )
        )

    if leaked and raise_on_obsolete_leak:
        raise MaritimeGuardError(
            "OBSOLETE_CITATION_LEAK",
            f"Obsolete circulars leaked into quote spans: {', '.join(leaked)}",
            {"leaked_ids": leaked},
        )

    status = "GROUNDED_OK" if quotes and not leaked else ("EMPTY_QUOTES" if not leaked else "OBSOLETE_LEAK_DETECTED")
    return QuoteBundleReport(
        quotes=tuple(quotes),
        zero_obsolete_verified=len(leaked) == 0,
        obsolete_leak_ids=tuple(leaked),
        grounding_status=status,
    )
