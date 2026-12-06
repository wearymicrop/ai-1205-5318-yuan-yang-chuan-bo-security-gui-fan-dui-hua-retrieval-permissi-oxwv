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
            allowed_vessel_classes=("CONTAINER_PANAMAX", "BULK_CAPESIZE", "LNG_MEMBRANE"),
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

    def test_parallel_release_for_disjoint_vessel_class_is_allowed(self) -> None:
        """Same society, overlapping window, but a vessel class nobody else serves: must register."""
        rec = self.svc.register_circular(
            circular_id="CIR-CCS-2026-RORO",
            society="CCS",
            title="Parallel RORO Release",
            status="ACTIVE",
            superseded_by=None,
            effective_from="2026-09-01T00:00:00Z",
            effective_until="2027-09-01T00:00:00Z",
            allowed_vessel_classes=("RORO_PCTC",),
            required_endorsement="ENGINE_CHIEF_CLASS1",
            clauses=(CircularClause("RORO-1", "汽车船并行版本"),),
        )
        self.assertEqual(rec.circular_id, "CIR-CCS-2026-RORO")

    def test_wildcard_scope_still_conflicts_with_parallel_release(self) -> None:
        """A wildcard vessel scope intersects every class, so parallel windows still conflict."""
        with self.assertRaises(MaritimeGuardError) as ctx:
            self.svc.register_circular(
                circular_id="CIR-CCS-WILDCARD",
                society="CCS",
                title="Wildcard Overlap",
                status="ACTIVE",
                superseded_by=None,
                effective_from="2026-09-01T00:00:00Z",
                effective_until="2027-06-01T00:00:00Z",
                allowed_vessel_classes=("*",),
                required_endorsement="NONE",
                clauses=(),
            )
        self.assertEqual(ctx.exception.code, "CIRCULAR_WINDOW_OVERLAP")

    def test_closed_old_circular_never_blocks_same_scope_successor(self) -> None:
        """A superseded/expired circular whose window overlaps in calendar time must not block."""
        self.svc.register_circular(
            circular_id="CIR-LR-OLD",
            society="LR",
            title="Expired LR Rule",
            status="EXPIRED",
            superseded_by=None,
            effective_from="2025-01-01T00:00:00Z",
            effective_until="2026-11-01T00:00:00Z",
            allowed_vessel_classes=("CONTAINER_PANAMAX",),
            required_endorsement="NONE",
            clauses=(CircularClause("LR-OLD", "过期旧版"),),
        )
        rec = self.svc.register_circular(
            circular_id="CIR-LR-NEW",
            society="LR",
            title="New LR Rule",
            status="ACTIVE",
            superseded_by=None,
            effective_from="2026-09-01T00:00:00Z",
            effective_until="2027-09-01T00:00:00Z",
            allowed_vessel_classes=("CONTAINER_PANAMAX",),
            required_endorsement="NONE",
            clauses=(CircularClause("LR-NEW", "同范围新版"),),
        )
        self.assertEqual(rec.circular_id, "CIR-LR-NEW")

    def test_narrowed_successor_scope_rejected_without_mutating_old(self) -> None:
        """A successor dropping vessel classes served by the old version must be refused."""
        self.svc.register_circular(
            circular_id="CIR-CCS-NARROW",
            society="CCS",
            title="Narrow Successor",
            status="ACTIVE",
            superseded_by=None,
            effective_from="2028-01-01T00:00:00Z",
            effective_until="2030-01-01T00:00:00Z",
            allowed_vessel_classes=("CONTAINER_PANAMAX",),
            required_endorsement="ENGINE_CHIEF_CLASS1",
            clauses=(CircularClause("NARROW-1", "缩窄继任"),),
        )
        with self.assertRaises(MaritimeGuardError) as ctx:
            self.svc.supersede_circular("CIR-CCS-2026-14", "CIR-CCS-NARROW", expected_lock_version=1)
        self.assertEqual(ctx.exception.code, "SUPERSEDE_SCOPE_GAP")
        self.assertIn("LNG_MEMBRANE", ctx.exception.context["uncovered_vessel_classes"])
        # The old version must remain the sole basis for the dropped classes.
        untouched = self.svc.get_circular("CIR-CCS-2026-14")
        self.assertEqual(untouched.status, "ACTIVE")
        self.assertIsNone(untouched.superseded_by)
        self.assertEqual(untouched.lock_version, 1)

    def test_unknown_successor_rejected_without_mutating_old(self) -> None:
        """Superseding toward a missing successor leaves the old circular fully intact."""
        with self.assertRaises(MaritimeGuardError) as ctx:
            self.svc.supersede_circular("CIR-CCS-2026-14", "CIR-MISSING", expected_lock_version=1)
        self.assertEqual(ctx.exception.code, "SUCCESSOR_CIRCULAR_NOT_FOUND")
        untouched = self.svc.get_circular("CIR-CCS-2026-14")
        self.assertEqual(untouched.status, "ACTIVE")
        self.assertIsNone(untouched.superseded_by)
        self.assertEqual(untouched.lock_version, 1)

    def test_cross_society_supersession_rejected(self) -> None:
        with self.assertRaises(MaritimeGuardError) as ctx:
            self.svc.supersede_circular("CIR-CCS-2026-14", "CIR-DNV-2026-03", expected_lock_version=1)
        self.assertEqual(ctx.exception.code, "SUPERSEDE_SOCIETY_MISMATCH")
        untouched = self.svc.get_circular("CIR-CCS-2026-14")
        self.assertEqual(untouched.status, "ACTIVE")

    def test_resolve_applicable_versions_scopes_by_vessel_and_time(self) -> None:
        """Resolution closes over vessel scope, lifecycle state, and the half-open UTC window."""
        # Parallel RORO release must not leak into a container-ship resolution.
        self.svc.register_circular(
            circular_id="CIR-CCS-2026-RORO",
            society="CCS",
            title="Parallel RORO Release",
            status="ACTIVE",
            superseded_by=None,
            effective_from="2026-08-01T00:00:00Z",
            effective_until="2027-08-01T00:00:00Z",
            allowed_vessel_classes=("RORO_PCTC",),
            required_endorsement="ENGINE_CHIEF_CLASS1",
            clauses=(CircularClause("RORO-1", "汽车船并行版本"),),
        )
        resolution = self.svc.resolve_applicable_versions(
            vessel_class="CONTAINER_PANAMAX",
            query_ts="2026-12-05T11:00:00Z",
            society="CCS",
        )
        self.assertTrue(resolution.has_applicable_version)
        self.assertEqual(resolution.applicable_circular_ids, ("CIR-CCS-2026-14",))

        roro = self.svc.resolve_applicable_versions("RORO_PCTC", "2026-12-05T11:00:00Z", society="CCS")
        self.assertEqual(roro.applicable_circular_ids, ("CIR-CCS-2026-RORO",))

        # Half-open end boundary: query at effective_until yields no applicable version.
        expired = self.svc.resolve_applicable_versions(
            "CONTAINER_PANAMAX", "2028-01-01T00:00:00Z", society="CCS"
        )
        self.assertFalse(expired.has_applicable_version)
        self.assertEqual(expired.applicable_circular_ids, ())

    def test_resolve_applicable_versions_follows_replacement_chain(self) -> None:
        """After supersession the successor, not the closed old version, resolves as applicable."""
        self.svc.register_circular(
            circular_id="CIR-CCS-2028-01",
            society="CCS",
            title="2028 Revision",
            status="ACTIVE",
            superseded_by=None,
            effective_from="2028-01-01T00:00:00Z",
            effective_until="2030-01-01T00:00:00Z",
            allowed_vessel_classes=("CONTAINER_PANAMAX", "BULK_CAPESIZE", "LNG_MEMBRANE"),
            required_endorsement="ENGINE_CHIEF_CLASS1",
            clauses=(CircularClause("CCS-28-1", "辅机滑油新规"),),
        )
        self.svc.supersede_circular("CIR-CCS-2026-14", "CIR-CCS-2028-01", expected_lock_version=1)
        resolution = self.svc.resolve_applicable_versions(
            "LNG_MEMBRANE", "2028-06-01T00:00:00Z", society="CCS"
        )
        self.assertEqual(resolution.applicable_circular_ids, ("CIR-CCS-2028-01",))
        # The previously sole LNG basis is no longer active and must not resolve.
        ids = {c.circular_id for c in self.svc.list_circulars()}
        self.assertIn("CIR-CCS-2026-14", ids)
