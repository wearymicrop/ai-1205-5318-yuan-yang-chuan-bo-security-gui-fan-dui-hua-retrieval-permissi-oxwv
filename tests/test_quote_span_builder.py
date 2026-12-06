"""Unit tests for quote_span_builder (UTF-8 span grounding, obsolete-leak guard, batch invariance)."""

from __future__ import annotations

import unittest

from maritime_rag_guard.core.maritime_wal import MaritimeGuardError
from maritime_rag_guard.hull_hybrid_search.contracts import HybridHit
from maritime_rag_guard.quote_span_builder import QuoteSpanBuilderService


class TestQuoteSpanBuilder(unittest.TestCase):
    """Verify exact UTF-8/character quote slicing and zero-obsolete citation enforcement."""

    def setUp(self) -> None:
        self.svc = QuoteSpanBuilderService()

    def _hit(self, circular_id: str, text: str, terms: tuple[str, ...]) -> HybridHit:
        return HybridHit(
            circular_id=circular_id,
            clause_id="CL-1",
            society="CCS",
            title="Test",
            text=text,
            bm25_score=2.5,
            vector_cosine=0.75,
            bm25_rank=1,
            vector_rank=1,
            rrf_score=0.0327,
            ips_adjusted_score=0.033,
            calibrated_prob=0.9,
            matched_terms=terms,
        )

    def test_fullwidth_and_cjk_quote_span_matches_original_char_and_utf8_bytes(self) -> None:
        """fullwidth 'Ｎｏ．２' matches normalized query 'no.2' with exact original slice."""
        raw = "🚢 Ｎｏ．２辅机滑油主管压力低于 0.22 MPa 时应触发一级报警。其他补充说明。"
        hit = self._hit("CIR-CCS-2026-14", raw, ("no.2", "辅机", "滑油"))
        rep = self.svc.build_quotes([hit], obsolete_circular_ids=())
        self.assertTrue(rep.zero_obsolete_verified)
        q = rep.quotes[0]
        self.assertTrue(q.verified_exact_slice)
        self.assertEqual(raw[q.char_start : q.char_end], q.quoted_text)
        self.assertEqual(
            raw.encode("utf-8")[q.utf8_byte_start : q.utf8_byte_end].decode("utf-8"),
            q.quoted_text,
        )
        self.assertIn("Ｎｏ．２辅机", q.quoted_text)

    def test_obsolete_circular_citation_raises_error_when_leaked(self) -> None:
        hit = self._hit("CIR-CCS-2024-08", "旧通函条款", ("旧通函",))
        with self.assertRaises(MaritimeGuardError) as ctx:
            self.svc.build_quotes([hit], obsolete_circular_ids=("CIR-CCS-2024-08",))
        self.assertEqual(ctx.exception.code, "OBSOLETE_CITATION_LEAK")

    def test_obsolete_leak_audit_mode_records_leaked_id(self) -> None:
        hit = self._hit("CIR-CCS-2024-08", "旧通函条款", ("旧通函",))
        rep = self.svc.build_quotes([hit], obsolete_circular_ids=("CIR-CCS-2024-08",), raise_on_obsolete_leak=False)
        self.assertFalse(rep.zero_obsolete_verified)
        self.assertEqual(rep.obsolete_leak_ids, ("CIR-CCS-2024-08",))

    def test_empty_hits_produces_empty_quotes_cleanly(self) -> None:
        rep = self.svc.build_quotes([], obsolete_circular_ids=("CIR-CCS-2024-08",))
        self.assertTrue(rep.zero_obsolete_verified)
        self.assertEqual(rep.grounding_status, "EMPTY_QUOTES")

    def test_batch_build_quotes_skips_padded_entries_identically(self) -> None:
        """padded batch matches single quote extraction."""
        hit = self._hit("CIR-CCS-2026-14", "辅机滑油压力报警联动备用泵。", ("滑油", "备用泵"))
        single = self.svc.build_quotes([hit], obsolete_circular_ids=())
        batched = self.svc.batch_build_quotes(
            [[hit], []],
            obsolete_circular_ids=(),
            pad_mask=[False, True],
        )
        self.assertEqual(len(batched), 1)
        self.assertEqual(batched[0].quotes[0].quoted_text, single.quotes[0].quoted_text)

    def test_overlap_ratio_scoring_filters_low_overlap_quotes(self) -> None:
        strict_svc = QuoteSpanBuilderService(min_grounded_overlap=0.9)
        hit = self._hit("CIR-CCS-2026-14", "辅机滑油压力正常。", ("辅机", "不存在词"))
        self.assertAlmostEqual(strict_svc.score_overlap("辅机滑油压力正常。", ("辅机", "不存在词")), 0.5)
        rep = strict_svc.build_quotes([hit], obsolete_circular_ids=())
        self.assertEqual(rep.quotes, ())
