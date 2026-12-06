"""Unit tests for maritime_qa_ledger (cache eviction, zero obsolete guarantee, WAL replay)."""

from __future__ import annotations

import tempfile
import unittest
from pathlib import Path

from maritime_rag_guard.circular_rev_index import CircularClause
from maritime_rag_guard.cli import MaritimeGuardPipeline
from maritime_rag_guard.core.maritime_wal import MaritimeGuardError


class TestMaritimeQaLedger(unittest.TestCase):
    """Verify full QA basis sheet assembly, cache invalidation on ACL/revision change, and replay."""

    def setUp(self) -> None:
        self.tmp = tempfile.TemporaryDirectory()
        self.pipeline = MaritimeGuardPipeline(Path(self.tmp.name) / "qa.sqlite3")

    def tearDown(self) -> None:
        self.tmp.cleanup()

    def test_troubleshoot_grounds_active_circular_and_cuts_superseded(self) -> None:
        sheet = self.pipeline.qa_ledger.troubleshoot(
            session_id="qa-1",
            vessel_class="CONTAINER_PANAMAX",
            endorsements=("ENGINE_CHIEF_CLASS1",),
            turns=("Ｎｏ．２辅机 滑油压力低于 0.22 MPa", "它的备用滑油泵没起动"),
            query_ts="2026-12-05T11:00:00Z",
        )
        self.assertEqual(sheet.sheet_status, "EVIDENCE_GROUNDED")
        self.assertTrue(sheet.zero_obsolete_verified)
        self.assertIn("CIR-CCS-2024-08", sheet.cut_obsolete_ids)
        cited_circulars = {c["circular_id"] for c in sheet.citations}
        self.assertNotIn("CIR-CCS-2024-08", cited_circulars)
        self.assertIn("CIR-CCS-2026-14", cited_circulars)

    def test_repeat_query_hits_cache_until_acl_epoch_bumps(self) -> None:
        """bumping ACL epoch evicts stale basis cache automatically."""
        args = dict(
            session_id="qa-cache",
            vessel_class="CONTAINER_PANAMAX",
            endorsements=("ENGINE_CHIEF_CLASS1",),
            turns=("辅机滑油压力低于 0.22 MPa",),
            query_ts="2026-12-05T11:00:00Z",
        )
        s1 = self.pipeline.qa_ledger.troubleshoot(**args)
        s2 = self.pipeline.qa_ledger.troubleshoot(**args)
        self.assertFalse(s1.cache_hit)
        self.assertTrue(s2.cache_hit)

        epoch = self.pipeline.rev_index.get_acl_epoch()
        self.pipeline.rev_index.bump_acl_epoch(epoch.lock_version)
        s3 = self.pipeline.qa_ledger.troubleshoot(**args)
        self.assertFalse(s3.cache_hit)
        self.assertGreaterEqual(s3.evicted_stale_cache, 1)

    def test_exact_replay_matches_recorded_citations_digest(self) -> None:
        sheet = self.pipeline.qa_ledger.troubleshoot(
            session_id="qa-replay-ok",
            vessel_class="CONTAINER_PANAMAX",
            endorsements=("ENGINE_CHIEF_CLASS1",),
            turns=("双联滑油滤器压差高于 0.08 MPa",),
            query_ts="2026-12-05T11:00:00Z",
        )
        comp = self.pipeline.qa_ledger.replay_sheet(sheet.sheet_id)
        self.assertTrue(comp.citations_match)
        self.assertEqual(comp.drift_status, "EXACT_REPLAY_MATCH")

    def test_superseding_cited_circular_triggers_revision_cut_drift_on_replay(self) -> None:
        sheet = self.pipeline.qa_ledger.troubleshoot(
            session_id="qa-replay-drift",
            vessel_class="CONTAINER_PANAMAX",
            endorsements=("ENGINE_CHIEF_CLASS1",),
            turns=("辅机滑油主管压力低于 0.22 MPa",),
            query_ts="2026-12-05T11:00:00Z",
        )
        self.pipeline.rev_index.register_circular(
            circular_id="CIR-CCS-2028-01",
            society="CCS",
            title="New 2028 Rule",
            status="ACTIVE",
            superseded_by=None,
            effective_from="2028-01-01T00:00:00Z",
            effective_until="2030-01-01T00:00:00Z",
            allowed_vessel_classes=("CONTAINER_PANAMAX", "BULK_CAPESIZE", "LNG_MEMBRANE"),
            required_endorsement="ENGINE_CHIEF_CLASS1",
            clauses=(CircularClause("CCS-28-1", "辅机滑油新规"),),
        )
        self.pipeline.rev_index.supersede_circular("CIR-CCS-2026-14", "CIR-CCS-2028-01", expected_lock_version=1)
        comp = self.pipeline.qa_ledger.replay_sheet(sheet.sheet_id)
        self.assertFalse(comp.citations_match)
        self.assertEqual(comp.drift_status, "REVISION_CUT_DRIFT")
        self.assertIn("CIR-CCS-2026-14", comp.newly_cut_circulars)

    def test_denied_acl_emits_zero_citations_and_denied_status(self) -> None:
        sheet = self.pipeline.qa_ledger.troubleshoot(
            session_id="qa-acl-deny",
            vessel_class="BULK_CAPESIZE",
            endorsements=("ENGINE_WATCH_CLASS2",),
            turns=("LNG 压缩机干气密封氮气吹扫",),
            query_ts="2026-12-05T11:00:00Z",
        )
        self.assertEqual(sheet.sheet_status, "DENIED_ACL_EMPTY")
        self.assertEqual(sheet.citations, ())
        self.assertTrue(sheet.zero_obsolete_verified)

    def test_replay_missing_sheet_raises_not_found(self) -> None:
        with self.assertRaises(MaritimeGuardError) as ctx:
            self.pipeline.qa_ledger.replay_sheet("mqa-nonexistent")
        self.assertEqual(ctx.exception.code, "SHEET_NOT_FOUND")
