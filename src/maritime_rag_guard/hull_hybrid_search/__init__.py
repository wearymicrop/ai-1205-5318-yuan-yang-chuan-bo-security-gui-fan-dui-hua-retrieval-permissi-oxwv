"""RRF hybrid search, IPS position debiasing, stable LogSumExp, and batch invariance."""

from maritime_rag_guard.hull_hybrid_search.contracts import (
    BatchSearchEntry,
    HybridHit,
    HybridSearchReport,
)
from maritime_rag_guard.hull_hybrid_search.service import HullHybridSearchService

__all__ = [
    "BatchSearchEntry",
    "HullHybridSearchService",
    "HybridHit",
    "HybridSearchReport",
]
