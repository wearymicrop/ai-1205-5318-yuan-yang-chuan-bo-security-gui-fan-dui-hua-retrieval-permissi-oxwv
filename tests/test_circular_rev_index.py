"""Unit tests for circular_rev_index (half-open UTC windows, revision cycles, CAS locks)."""

from __future__ import annotations

import tempfile
import unittest
from pathlib import Path

from maritime_rag_guard.circular_rev_index import CircularClause, CircularRevIndexService
from maritime_rag_guard.core.maritime_wal import MaritimeGuardError, MaritimeWalVault


class TestCircularRevIndex(unittest.TestCase):
    """Verify half-open circular validity windows, cycle checks, and CAS optimistic locking."""

    def setUp(self) -> None:
        self.tmp = tempfile.TemporaryDirectory()
        self.vault = MaritimeWalVault(Path(self.tmp.name) / "rev.sqlite3")
        self.svc = CircularRevIndexService(self.vault)
        self.svc.ensure_seed_corpus()

    def tearDown(self) -> None:
        self.tmp.cleanup()

    def test_adjacent_half_open_circular_windows_allowed(self) -> None:
        """[2026-07-01, 2028-01-01) and [2028-01-01, 2030-01-01) do NOT overlap."""
        rec = self.svc.register_circular(
            circular_id="CIR-CCS-2028-01",
            society="CCS",
            title="2028 Revision",
            status="ACTIVE",
            superseded_by=None,
            effective_from="2028-01-01T00:00:00Z",
            effective_until="2030-01-01T00:00:00Z",
            allowed_vessel_classes=("CONTAINER_PANAMAX",),
            required_endorsement="ENGINE_CHIEF_CLASS1",
            clauses=(CircularClause("CCS-28-1", "辅机滑油新规"),),
        )
        self.assertEqual(rec.circular_id, "CIR-CCS-2028-01")

    def test_overlapping_circular_windows_rejected(self) -> None:
        """overlapping [effective_from, effective_until) raises CIRCULAR_WINDOW_OVERLAP."""
        with self.assertRaises(MaritimeGuardError) as ctx:
            self.svc.register_circular(
                circular_id="CIR-CCS-BAD",
                society="CCS",
                title="Overlap",
                status="ACTIVE",
                superseded_by=None,
                effective_from="2026-09-01T00:00:00Z",
                effective_until="2027-06-01T00:00:00Z",
                allowed_vessel_classes=("CONTAINER_PANAMAX",),
                required_endorsement="ENGINE_CHIEF_CLASS1",
                clauses=(CircularClause("BAD-1", "交叠测试"),),
            )
        self.assertEqual(ctx.exception.code, "CIRCULAR_WINDOW_OVERLAP")

    def test_revision_supersede_cycle_detected_and_blocked(self) -> None:
        """superseding CIR-CCS-2026-14 -> CIR-CCS-2024-08 closes a cycle."""
        with self.assertRaises(MaritimeGuardError) as ctx:
            self.svc.supersede_circular(
                old_circular_id="CIR-CCS-2026-14",
                new_circular_id="CIR-CCS-2024-08",
                expected_lock_version=1,
            )
        self.assertEqual(ctx.exception.code, "CIRCULAR_REVISION_CYCLE")

    def test_stale_acl_epoch_lock_rejected_without_mutation(self) -> None:
        """stale expected_lock_version raises STALE_ACL_VERSION_CONFLICT."""
        before = self.svc.get_acl_epoch().acl_epoch
        with self.assertRaises(MaritimeGuardError) as ctx:
            self.svc.bump_acl_epoch(expected_lock_version=99)
        self.assertEqual(ctx.exception.code, "STALE_ACL_VERSION_CONFLICT")
        self.assertEqual(self.svc.get_acl_epoch().acl_epoch, before)

    def test_supersede_circular_bumps_acl_epoch_and_chain_digest(self) -> None:
        before_summary = self.svc.chain_summary()
        self.svc.register_circular(
            circular_id="CIR-CCS-2028-01",
            society="CCS",
            title="2028 Revision",
            status="ACTIVE",
            superseded_by=None,
            effective_from="2028-01-01T00:00:00Z",
            effective_until="2030-01-01T00:00:00Z",
            allowed_vessel_classes=("CONTAINER_PANAMAX",),
            required_endorsement="ENGINE_CHIEF_CLASS1",
            clauses=(CircularClause("CCS-28-1", "辅机滑油新规"),),
        )
        res = self.svc.supersede_circular("CIR-CCS-2026-14", "CIR-CCS-2028-01", expected_lock_version=1)
        self.assertGreater(res["acl_epoch"], before_summary.acl_epoch)
        after_summary = self.svc.chain_summary()
        self.assertNotEqual(before_summary.rev_chain_digest, after_summary.rev_chain_digest)
        self.assertEqual(after_summary.replacement_map["CIR-CCS-2024-08"], "CIR-CCS-2028-01")

    def test_invalid_reversed_window_raises_error(self) -> None:
        with self.assertRaises(MaritimeGuardError) as ctx:
            self.svc.register_circular(
                circular_id="CIR-REV-TIME",
                society="LR",
                title="Reversed",
                status="ACTIVE",
                superseded_by=None,
                effective_from="2027-01-01T00:00:00Z",
                effective_until="2026-01-01T00:00:00Z",
                allowed_vessel_classes=("*",),
                required_endorsement="NONE",
                clauses=(),
            )
        self.assertEqual(ctx.exception.code, "INVALID_CIRCULAR_WINDOW")
