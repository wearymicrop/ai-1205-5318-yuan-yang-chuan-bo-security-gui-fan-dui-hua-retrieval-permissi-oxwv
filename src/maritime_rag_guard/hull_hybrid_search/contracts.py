"""Data contracts for RRF hybrid search hits, calibrated relevance probabilities, and batch items."""

from __future__ import annotations

from dataclasses import asdict, dataclass, field
from typing import Any


@dataclass(frozen=True)
class HybridHit:
    """Single post-ACL, non-obsolete clause ranked via RRF + IPS position debiasing."""

    circular_id: str
    clause_id: str
    society: str
    title: str
    text: str
    bm25_score: float
    vector_cosine: float
    bm25_rank: int
    vector_rank: int
    rrf_score: float
    ips_adjusted_score: float
    calibrated_prob: float
    matched_terms: tuple[str, ...]

    def to_dict(self) -> dict[str, Any]:
        payload = asdict(self)
        payload["matched_terms"] = list(self.matched_terms)
        return payload


@dataclass(frozen=True)
class HybridSearchReport:
    """Hybrid search result over ACL-permitted, active classification clauses."""

    hits: tuple[HybridHit, ...]
    candidate_count: int
    empty_result: bool
    status_code: str
    rrf_k: int
    diagnostics: tuple[str, ...] = field(default_factory=tuple)

    def to_dict(self) -> dict[str, Any]:
        return {
            "hits": [h.to_dict() for h in self.hits],
            "candidate_count": self.candidate_count,
            "empty_result": self.empty_result,
            "status_code": self.status_code,
            "rrf_k": self.rrf_k,
            "diagnostics": list(self.diagnostics),
        }


@dataclass(frozen=True)
class BatchSearchEntry:
    """Single item in a padded multi-query batch for batch-invariance testing."""

    query_id: str
    query_terms: tuple[str, ...]
    is_pad: bool = False
