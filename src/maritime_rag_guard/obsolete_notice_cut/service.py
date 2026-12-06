"""Service facade for eliminating obsolete or expired classification circulars."""

from __future__ import annotations

from typing import Mapping, Sequence

from maritime_rag_guard.circular_rev_index.service import CircularRevIndexService
from maritime_rag_guard.obsolete_notice_cut.contracts import ObsoleteCutReport
from maritime_rag_guard.obsolete_notice_cut.superseded_cutter import (
    cut_obsolete_candidates,
    summarize_cut_reasons,
)
from maritime_rag_guard.vessel_acl_filter.contracts import AclClauseCandidate


class ObsoleteNoticeCutService:
    """Eliminates superseded and expired circulars using active revision chain metadata."""

    def __init__(self, rev_index: CircularRevIndexService) -> None:
        self.rev_index = rev_index

    def cut_candidates(
        self,
        acl_candidates: Sequence[AclClauseCandidate],
        query_ts: str,
        replacement_override: Mapping[str, str] | None = None,
    ) -> ObsoleteCutReport:
        """Filter out superseded, withdrawn, and out-of-window clauses prior to retrieval."""
        summary = self.rev_index.chain_summary()
        rep_map = dict(summary.replacement_map)
        if replacement_override:
            rep_map.update(replacement_override)
        records_by_id = {c.circular_id: c for c in self.rev_index.list_circulars()}
        return cut_obsolete_candidates(
            candidates=acl_candidates,
            query_ts=query_ts,
            replacement_map=rep_map,
            known_obsolete_ids=summary.obsolete_ids,
            records_by_id=records_by_id,
        )

    def summarize_cuts(self, report: ObsoleteCutReport) -> dict[str, int]:
        """Return counts of cut notices grouped by reason code."""
        return summarize_cut_reasons(report.cut_notices)
