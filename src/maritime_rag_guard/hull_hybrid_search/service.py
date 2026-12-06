"""Service facade for RRF hybrid retrieval and numerically stable probability calibration."""

from __future__ import annotations

from typing import Sequence

from maritime_rag_guard.core.maritime_wal import MaritimeGuardPolicy
from maritime_rag_guard.hull_hybrid_search.contracts import (
    BatchSearchEntry,
    HybridSearchReport,
)
from maritime_rag_guard.hull_hybrid_search.rrf_retriever import (
    execute_batch_rrf_search,
    execute_rrf_hybrid_search,
    stable_logsumexp,
    stable_softmax,
)
from maritime_rag_guard.obsolete_notice_cut.contracts import EligibleClause


class HullHybridSearchService:
    """Executes post-ACL, post-obsolete-cut hybrid BM25 + vector RRF retrieval."""

    def __init__(self, policy: MaritimeGuardPolicy | None = None) -> None:
        self.policy = policy or MaritimeGuardPolicy()

    def search(
        self,
        query_terms: Sequence[str],
        candidates: Sequence[EligibleClause],
        bm25_scale: float = 1.0,
        vector_scale: float = 1.0,
    ) -> HybridSearchReport:
        """Rank eligible clauses with RRF fusion and IPS position bias correction."""
        return execute_rrf_hybrid_search(
            query_terms=query_terms,
            candidates=candidates,
            rrf_k=self.policy.rrf_k,
            bm25_k1=self.policy.bm25_k1,
            bm25_b=self.policy.bm25_b,
            ips_position_decay=self.policy.ips_position_decay,
            top_k=self.policy.top_k_clauses,
            softmax_temperature=self.policy.softmax_temperature,
            bm25_scale=bm25_scale,
            vector_scale=vector_scale,
        )

    def search_batch(
        self,
        entries: Sequence[BatchSearchEntry],
        candidates: Sequence[EligibleClause],
    ) -> dict[str, HybridSearchReport]:
        """Run batch search ignoring padded query slots to preserve batch=1 invariance."""
        return execute_batch_rrf_search(
            entries=entries,
            candidates=candidates,
            rrf_k=self.policy.rrf_k,
            bm25_k1=self.policy.bm25_k1,
            bm25_b=self.policy.bm25_b,
            ips_position_decay=self.policy.ips_position_decay,
            top_k=self.policy.top_k_clauses,
            softmax_temperature=self.policy.softmax_temperature,
        )

    def calibrate_logits(self, logits: Sequence[float]) -> tuple[float, list[float]]:
        """Expose max-shifted LogSumExp and Softmax for extreme logit verification."""
        return stable_logsumexp(logits), stable_softmax(logits, temperature=self.policy.softmax_temperature)
