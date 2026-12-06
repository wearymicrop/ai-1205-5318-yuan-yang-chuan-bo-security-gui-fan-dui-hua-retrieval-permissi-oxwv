"""Service facade for pre-retrieval vessel ACL pruning."""

from __future__ import annotations

from typing import Sequence

from maritime_rag_guard.circular_rev_index.contracts import CircularRecord
from maritime_rag_guard.vessel_acl_filter.acl_pruner import prune_circulars_by_acl
from maritime_rag_guard.vessel_acl_filter.contracts import (
    AclFilterResult,
    VesselAccessContext,
)


class VesselAclFilterService:
    """Enforces vessel-class and endorsement ACL boundaries prior to retrieval scoring."""

    def filter_candidates(
        self,
        circulars: Sequence[CircularRecord],
        vessel_class: str,
        endorsements: Sequence[str],
        allowed_societies: Sequence[str] = (),
        acl_epoch: int = 1,
    ) -> AclFilterResult:
        """Prune unauthorized circulars before BM25/vector candidate scoring."""
        ctx = VesselAccessContext(
            vessel_class=vessel_class.strip().upper(),
            endorsements=tuple(e.strip().upper() for e in endorsements),
            allowed_societies=tuple(s.strip().upper() for s in allowed_societies),
            acl_epoch=acl_epoch,
        )
        return prune_circulars_by_acl(circulars, ctx)

    def batch_filter(
        self,
        circulars: Sequence[CircularRecord],
        contexts: Sequence[VesselAccessContext],
    ) -> list[AclFilterResult]:
        """Evaluate ACL pruning independently for each vessel access context."""
        return [prune_circulars_by_acl(circulars, ctx) for ctx in contexts]
