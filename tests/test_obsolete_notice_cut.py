"""Unit tests for obsolete_notice_cut (superseded/expired notice elimination)."""

from __future__ import annotations

import tempfile
import unittest
from pathlib import Path

from maritime_rag_guard.circular_rev_index import CircularClause, CircularRevIndexService
from maritime_rag_guard.core.maritime_wal import MaritimeGuardError, MaritimeWalVault
from maritime_rag_guard.obsolete_notice_cut import ObsoleteNoticeCutService
from maritime_rag_guard.vessel_acl_filter import VesselAclFilterService


class TestObsoleteNoticeCut(unittest.TestCase):
    """Verify superseded, expired, and out-of-window circulars are zero-survivor cut."""

    def setUp(self) -> None:
        self.tmp = tempfile.TemporaryDirectory()
        self.vault = MaritimeWalVault(Path(self.tmp.name) / "cut.sqlite3")
        self.rev = CircularRevIndexService(self.vault)
        self.circulars = self.rev.ensure_seed_corpus()
        self.acl = VesselAclFilterService()
        self.cut = ObsoleteNoticeCutService(self.rev)

    def tearDown(self) -> None:
        self.tmp.cleanup()

    def test_superseded_circular_cut_and_mapped_to_replacement(self) -> None:
        acl_res = self.acl.filter_candidates(self.circulars, "CONTAINER_PANAMAX", ("ENGINE_CHIEF_CLASS1",))
        cut_res = self.cut.cut_candidates(acl_res.permitted_clauses, query_ts="2026-12-05T11:00:00Z")
        self.assertIn("CIR-CCS-2024-08", cut_res.cut_circular_ids)
        eligible_ids = {c.circular_id for c in cut_res.eligible_clauses}
        self.assertNotIn("CIR-CCS-2024-08", eligible_ids)
        self.assertIn("CIR-CCS-2026-14", eligible_ids)
        self.assertEqual(cut_res.cut_notices[0].replacement_circular_id, "CIR-CCS-2026-14")

    def test_half_open_end_boundary_excludes_expired_active_circular(self) -> None:
        """query_ts == effective_until must cut circular under [from, until)."""
        acl_res = self.acl.filter_candidates(self.circulars, "CONTAINER_PANAMAX", ("ENGINE_CHIEF_CLASS1",))
        cut_res = self.cut.cut_candidates(acl_res.permitted_clauses, query_ts="2028-01-01T00:00:00Z")
        self.assertTrue(cut_res.empty_after_cut)
        self.assertIn("CIR-CCS-2026-14", cut_res.cut_circular_ids)

    def test_half_open_start_boundary_includes_circular(self) -> None:
        """query_ts == effective_from is inside [from, until)."""
        acl_res = self.acl.filter_candidates(self.circulars, "CONTAINER_PANAMAX", ("ENGINE_CHIEF_CLASS1",))
        cut_res = self.cut.cut_candidates(acl_res.permitted_clauses, query_ts="2026-07-01T00:00:00Z")
        eligible_ids = {c.circular_id for c in cut_res.eligible_clauses}
        self.assertIn("CIR-CCS-2026-14", eligible_ids)

    def test_empty_acl_input_returns_empty_cut_report_safely(self) -> None:
        """empty ACL candidate pool propagates without errors."""
        cut_res = self.cut.cut_candidates((), query_ts="2026-12-05T11:00:00Z")
        self.assertTrue(cut_res.empty_after_cut)
        self.assertIn("NO_ACTIVE_CLAUSES_AFTER_CUT", cut_res.diagnostics)

    def test_summarize_cuts_groups_by_reason(self) -> None:
        acl_res = self.acl.filter_candidates(self.circulars, "CONTAINER_PANAMAX", ("ENGINE_CHIEF_CLASS1",))
        cut_res = self.cut.cut_candidates(acl_res.permitted_clauses, query_ts="2028-01-01T00:00:00Z")
        summary = self.cut.summarize_cuts(cut_res)
        self.assertEqual(summary["OBSOLETE_CIRCULAR_CUT"], 1)
        self.assertEqual(summary["OUTSIDE_EFFECTIVE_WINDOW"], 2)

    def test_withdrawn_status_cut_even_inside_date_window(self) -> None:
        acl_res = self.acl.filter_candidates(self.circulars, "CONTAINER_PANAMAX", ("ENGINE_CHIEF_CLASS1",))
        # Mutate one candidate to WITHDRAWN to verify status cut inside valid UTC window
        from dataclasses import replace
        withdrawn = replace(acl_res.permitted_clauses[1], status="WITHDRAWN")
        cut_res = self.cut.cut_candidates((withdrawn,), query_ts="2026-12-05T11:00:00Z")
        self.assertTrue(cut_res.empty_after_cut)
        self.assertEqual(cut_res.cut_notices[0].cut_reason, "OBSOLETE_CIRCULAR_CUT")

    def test_scope_gap_supersession_is_refused_so_sole_basis_survives(self) -> None:
        """A narrowed successor must be rejected; the old circular stays applicable for all classes."""
        self.rev.register_circular(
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
            self.rev.supersede_circular("CIR-CCS-2026-14", "CIR-CCS-NARROW", expected_lock_version=1)
        self.assertEqual(ctx.exception.code, "SUPERSEDE_SCOPE_GAP")

        # LNG_MEMBRANE keeps its sole basis because the replacement never happened.
        acl_res = self.acl.filter_candidates(
            self.rev.list_circulars(), "LNG_MEMBRANE", ("ENGINE_CHIEF_CLASS1",)
        )
        cut_res = self.cut.cut_candidates(acl_res.permitted_clauses, query_ts="2026-12-05T11:00:00Z")
        self.assertEqual(
            {c.circular_id for c in cut_res.eligible_clauses},
            {"CIR-CCS-2026-14"},
        )

    def test_cut_notice_drops_replacement_outside_caller_vessel_scope(self) -> None:
        """When a successor does not cover the caller's vessel class, no replacement is advertised."""
        self.rev.register_circular(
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
        # Force the link despite the scope gap via override to validate cutter-side scoping.
        acl_res = self.acl.filter_candidates(
            self.rev.list_circulars(), "LNG_MEMBRANE", ("ENGINE_CHIEF_CLASS1",)
        )
        old_candidates = tuple(c for c in acl_res.permitted_clauses if c.circular_id == "CIR-CCS-2026-14")
        cut_res = self.cut.cut_candidates(
            old_candidates,
            query_ts="2028-06-01T00:00:00Z",
            replacement_override={"CIR-CCS-2026-14": "CIR-CCS-NARROW"},
        )
        notice = next(n for n in cut_res.cut_notices if n.circular_id == "CIR-CCS-2026-14")
        self.assertIsNone(notice.replacement_circular_id)

    def test_full_scope_successor_resolves_for_every_covered_vessel_class(self) -> None:
        self.rev.register_circular(
            circular_id="CIR-CCS-2028-01",
            society="CCS",
            title="Full Scope Successor",
            status="ACTIVE",
            superseded_by=None,
            effective_from="2028-01-01T00:00:00Z",
            effective_until="2030-01-01T00:00:00Z",
            allowed_vessel_classes=("CONTAINER_PANAMAX", "BULK_CAPESIZE", "LNG_MEMBRANE"),
            required_endorsement="ENGINE_CHIEF_CLASS1",
            clauses=(CircularClause("CCS-28-1", "全船型继任"),),
        )
        self.rev.supersede_circular("CIR-CCS-2026-14", "CIR-CCS-2028-01", expected_lock_version=1)
        for vessel in ("CONTAINER_PANAMAX", "BULK_CAPESIZE", "LNG_MEMBRANE"):
            resolution = self.rev.resolve_applicable_versions(
                vessel, "2028-06-01T00:00:00Z", society="CCS"
            )
            self.assertEqual(resolution.applicable_circular_ids, ("CIR-CCS-2028-01",), vessel)
