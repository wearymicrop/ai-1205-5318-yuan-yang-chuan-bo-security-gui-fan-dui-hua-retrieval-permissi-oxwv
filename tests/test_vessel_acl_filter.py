"""Unit tests for vessel_acl_filter (pre-retrieval vessel class & endorsement pruning)."""

from __future__ import annotations

import tempfile
import unittest
from pathlib import Path

from maritime_rag_guard.circular_rev_index import CircularRevIndexService
from maritime_rag_guard.core.maritime_wal import MaritimeWalVault
from maritime_rag_guard.vessel_acl_filter import VesselAccessContext, VesselAclFilterService


class TestVesselAclFilter(unittest.TestCase):
    """Verify pre-retrieval vessel-class/endorsement pruning and empty candidate protection."""

    def setUp(self) -> None:
        self.tmp = tempfile.TemporaryDirectory()
        self.vault = MaritimeWalVault(Path(self.tmp.name) / "acl.sqlite3")
        self.rev = CircularRevIndexService(self.vault)
        self.circulars = self.rev.ensure_seed_corpus()
        self.svc = VesselAclFilterService()

    def tearDown(self) -> None:
        self.tmp.cleanup()

    def test_container_chief_prunes_lng_only_dnv_circular_before_search(self) -> None:
        res = self.svc.filter_candidates(
            self.circulars,
            vessel_class="CONTAINER_PANAMAX",
            endorsements=("ENGINE_CHIEF_CLASS1",),
        )
        permitted_circs = {c.circular_id for c in res.permitted_clauses}
        pruned_circs = {p.circular_id: p.prune_reason for p in res.pruned_circulars}
        self.assertNotIn("CIR-DNV-2026-03", permitted_circs)
        self.assertEqual(pruned_circs["CIR-DNV-2026-03"], "VESSEL_CLASS_DENIED")

    def test_lng_without_igf_endorsement_pruned_by_endorsement(self) -> None:
        res = self.svc.filter_candidates(
            self.circulars,
            vessel_class="LNG_MEMBRANE",
            endorsements=("ENGINE_CHIEF_CLASS1",),
        )
        pruned = {p.circular_id: p.prune_reason for p in res.pruned_circulars}
        self.assertEqual(pruned["CIR-DNV-2026-03"], "ENDORSEMENT_MISSING")

    def test_lng_with_igf_and_chief_endorsements_accesses_all_three(self) -> None:
        res = self.svc.filter_candidates(
            self.circulars,
            vessel_class="LNG_MEMBRANE",
            endorsements=("ENGINE_CHIEF_CLASS1", "IGF_ADV_ENDORSEMENT"),
        )
        self.assertEqual(len(res.pruned_circulars), 0)
        self.assertFalse(res.empty_pool)

    def test_insufficient_endorsement_triggers_empty_candidate_pool_code(self) -> None:
        """zero permitted clauses returns ACL_EMPTY_CANDIDATE_POOL safely."""
        res = self.svc.filter_candidates(
            self.circulars,
            vessel_class="BULK_CAPESIZE",
            endorsements=("ENGINE_WATCH_CLASS2",),
        )
        self.assertTrue(res.empty_pool)
        self.assertEqual(res.status_code, "ACL_EMPTY_CANDIDATE_POOL")
        self.assertIn("ACL_EMPTY_CANDIDATE_POOL", res.diagnostics)

    def test_society_scope_filter_denies_other_societies(self) -> None:
        res = self.svc.filter_candidates(
            self.circulars,
            vessel_class="LNG_MEMBRANE",
            endorsements=("ENGINE_CHIEF_CLASS1", "IGF_ADV_ENDORSEMENT"),
            allowed_societies=("DNV",),
        )
        permitted_socs = {c.society for c in res.permitted_clauses}
        self.assertEqual(permitted_socs, {"DNV"})

    def test_batch_filter_matches_single_context_filtering(self) -> None:
        ctx_a = VesselAccessContext("CONTAINER_PANAMAX", ("ENGINE_CHIEF_CLASS1",))
        ctx_b = VesselAccessContext("BULK_CAPESIZE", ("ENGINE_WATCH_CLASS2",))
        batch = self.svc.batch_filter(self.circulars, [ctx_a, ctx_b])
        self.assertFalse(batch[0].empty_pool)
        self.assertTrue(batch[1].empty_pool)
