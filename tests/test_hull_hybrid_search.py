"""Unit tests for hull_hybrid_search (RRF scale invariance, stable LogSumExp, empty pool, batch invariance)."""

from __future__ import annotations

import math
import unittest

from maritime_rag_guard.core.maritime_wal import MaritimeGuardPolicy
from maritime_rag_guard.hull_hybrid_search import BatchSearchEntry, HullHybridSearchService
from maritime_rag_guard.obsolete_notice_cut import EligibleClause


class TestHullHybridSearch(unittest.TestCase):
    """Verify RRF fusion scale invariance, LogSumExp precision, empty pools, and batch invariance."""

    def setUp(self) -> None:
        self.svc = HullHybridSearchService(MaritimeGuardPolicy())
        self.clauses = (
            EligibleClause(
                "CIR-CCS-2026-14",
                "CCS",
                "Lube Oil Pressure",
                "CCS-26-14-4.2",
                "辅机滑油主管压力低于 0.22 MPa 时应触发一级报警并自动起动电动备用滑油泵。",
                1,
                "2026-07-01T00:00:00Z",
                "2028-01-01T00:00:00Z",
                1,
            ),
            EligibleClause(
                "CIR-CCS-2026-14",
                "CCS",
                "Lube Oil Filter",
                "CCS-26-14-4.5",
                "若双联滑油滤器压差高于 0.08 MPa，应切换至备用滤筒并检查旁通阀密封。",
                4,
                "2026-07-01T00:00:00Z",
                "2028-01-01T00:00:00Z",
                1,
            ),
        )

    def test_rrf_rank_fusion_invariant_to_1000x_raw_score_scaling(self) -> None:
        """scaling raw BM25 by 1000x leaves RRF score and hit order unchanged."""
        q = ("滑油", "滤器", "压差", "0.08")
        base = self.svc.search(q, self.clauses, bm25_scale=1.0)
        scaled = self.svc.search(q, self.clauses, bm25_scale=1000.0)
        self.assertEqual([h.clause_id for h in base.hits], [h.clause_id for h in scaled.hits])
        self.assertEqual([h.rrf_score for h in base.hits], [h.rrf_score for h in scaled.hits])

    def test_extreme_logits_logsumexp_and_softmax_avoid_nan_inf(self) -> None:
        """extreme logits +-500 compute finite LogSumExp and normalized Softmax."""
        lse, probs = self.svc.calibrate_logits([-500.0, 499.0, 500.0])
        self.assertTrue(math.isfinite(lse))
        self.assertAlmostEqual(lse, 500.0 + math.log(1.0 + math.exp(-1.0) + math.exp(-1000.0)), places=6)
        self.assertTrue(all(math.isfinite(p) for p in probs))
        self.assertAlmostEqual(sum(probs), 1.0, places=9)

    def test_empty_candidate_pool_returns_safe_status_without_crash(self) -> None:
        """empty eligible pool returns ACL_OR_REV_EMPTY_POOL without division by zero."""
        rep = self.svc.search(("滑油", "报警"), ())
        self.assertTrue(rep.empty_result)
        self.assertEqual(rep.status_code, "ACL_OR_REV_EMPTY_POOL")

    def test_unmatched_query_terms_returns_empty_retrieval_hit(self) -> None:
        """query with zero lexical/vector match returns EMPTY_RETRIEVAL_HIT."""
        rep = self.svc.search(("zzzzunmatched999",), self.clauses)
        self.assertTrue(rep.empty_result)
        self.assertEqual(rep.status_code, "EMPTY_RETRIEVAL_HIT")

    def test_batch_one_vs_padded_batch_invariance(self) -> None:
        """batch=1 search matches padded multi-query batch search within 1e-6."""
        q_terms = ("辅机", "滑油", "备用滑油泵")
        single = self.svc.search(q_terms, self.clauses)
        batch_out = self.svc.search_batch(
            [
                BatchSearchEntry("q1", q_terms, is_pad=False),
                BatchSearchEntry("pad-1", (), is_pad=True),
                BatchSearchEntry("pad-2", ("噪声",), is_pad=True),
            ],
            self.clauses,
        )
        self.assertEqual(list(batch_out.keys()), ["q1"])
        for h_s, h_b in zip(single.hits, batch_out["q1"].hits, strict=True):
            self.assertEqual(h_s.clause_id, h_b.clause_id)
            self.assertAlmostEqual(h_s.rrf_score, h_b.rrf_score, places=7)
            self.assertAlmostEqual(h_s.calibrated_prob, h_b.calibrated_prob, places=6)

    def test_ips_position_weight_boosts_lower_position_clause_when_ranks_tie(self) -> None:
        """IPS debiasing boosts position_rank=4 clause over position_rank=1 at equal RRF."""
        rep = self.svc.search(("滑油", "滤器", "压差"), self.clauses)
        self.assertEqual(rep.hits[0].clause_id, "CCS-26-14-4.5")
        self.assertGreater(rep.hits[0].ips_adjusted_score, rep.hits[0].rrf_score)
