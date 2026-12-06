"""Guard digest computation, basis sheet assembly, and revision replay comparison."""

from __future__ import annotations

import json
from typing import Any, Mapping, Sequence

from maritime_rag_guard.core.maritime_wal import canonical_digest
from maritime_rag_guard.engine_dialog_norm.contracts import NormalizedDialogBundle
from maritime_rag_guard.hull_hybrid_search.contracts import HybridSearchReport
from maritime_rag_guard.maritime_qa_ledger.contracts import (
    SheetReplayComparison,
    TroubleshootingBasisSheet,
)
from maritime_rag_guard.obsolete_notice_cut.contracts import ObsoleteCutReport
from maritime_rag_guard.quote_span_builder.contracts import QuoteBundleReport
from maritime_rag_guard.vessel_acl_filter.contracts import AclFilterResult


def build_guard_digest(
    engine_revision: str,
    acl_epoch: int,
    rev_chain_digest: str,
    policy_digest: str,
) -> str:
    """Compute composite guard digest invalidating stale caches on ACL or revision changes."""
    return canonical_digest(
        {
            "engine_revision": engine_revision,
            "acl_epoch": int(acl_epoch),
            "rev_chain_digest": rev_chain_digest,
            "policy_digest": policy_digest,
        }
    )


def build_cache_key(
    guard_digest: str,
    vessel_class: str,
    endorsements: Sequence[str],
    query_ts: str,
    turns: Sequence[str],
) -> str:
    """Compute deterministic basis cache key bound to guard_digest and caller context."""
    return canonical_digest(
        {
            "guard_digest": guard_digest,
            "vessel_class": vessel_class.strip().upper(),
            "endorsements": sorted(e.strip().upper() for e in endorsements),
            "query_ts": query_ts,
            "turns": list(turns),
        }
    )


def assemble_basis_sheet(
    sheet_id: str,
    dialog: NormalizedDialogBundle,
    acl_res: AclFilterResult,
    cut_res: ObsoleteCutReport,
    search_res: HybridSearchReport,
    quote_res: QuoteBundleReport,
    guard_digest: str,
    query_ts: str,
    cache_hit: bool,
    evicted_stale_cache: int,
    applicable_circular_ids: Sequence[str] = (),
) -> TroubleshootingBasisSheet:
    """Assemble TroubleshootingBasisSheet with explicit diagnostics and zero-obsolete proof."""
    diags: list[str] = []
    for item in (
        *acl_res.diagnostics,
        *cut_res.diagnostics,
        *search_res.diagnostics,
    ):
        if item not in diags:
            diags.append(item)

    if acl_res.empty_pool:
        sheet_status = "DENIED_ACL_EMPTY"
    elif cut_res.empty_after_cut:
        sheet_status = "NO_ACTIVE_CIRCULARS"
    elif search_res.empty_result or not quote_res.quotes:
        sheet_status = "NO_RELEVANT_CLAUSE_HIT"
    else:
        sheet_status = "EVIDENCE_GROUNDED"

    return TroubleshootingBasisSheet(
        sheet_id=sheet_id,
        session_id=dialog.session_id,
        vessel_class=acl_res.context.vessel_class,
        endorsements=acl_res.context.endorsements,
        query_ts=query_ts,
        acl_epoch=acl_res.context.acl_epoch,
        guard_digest=guard_digest,
        cache_hit=cache_hit,
        evicted_stale_cache=evicted_stale_cache,
        expanded_query_terms=dialog.query_terms,
        anaphora_resolutions=tuple(a.to_dict() for a in dialog.anaphora_links),
        pruned_circular_ids=tuple(p.circular_id for p in acl_res.pruned_circulars),
        cut_obsolete_ids=cut_res.cut_circular_ids,
        citations=tuple(q.to_dict() for q in quote_res.quotes),
        zero_obsolete_verified=quote_res.zero_obsolete_verified,
        sheet_status=sheet_status,
        diagnostics=tuple(diags),
        applicable_circular_ids=tuple(applicable_circular_ids),
    )


def compare_sheet_replay(
    recorded_row: Mapping[str, Any],
    replayed_sheet: TroubleshootingBasisSheet,
) -> SheetReplayComparison:
    """Compare recorded WAL basis sheet against replayed output after potential revisions."""
    recorded_payload = json.loads(str(recorded_row["sheet_json"]))
    recorded_cite_ids = {c["circular_id"] for c in recorded_payload.get("citations", [])}
    replayed_cite_ids = {c["circular_id"] for c in replayed_sheet.citations}
    newly_cut = tuple(sorted(recorded_cite_ids - replayed_cite_ids))

    replayed_digest = canonical_digest(list(replayed_sheet.citations))
    recorded_digest = str(recorded_row["citations_digest"])
    citations_match = (
        recorded_digest == replayed_digest
        and int(recorded_row["acl_epoch"]) == replayed_sheet.acl_epoch
    )

    if citations_match:
        drift = "EXACT_REPLAY_MATCH"
    elif newly_cut:
        drift = "REVISION_CUT_DRIFT"
    else:
        drift = "ACL_OR_RANK_DRIFT"

    return SheetReplayComparison(
        sheet_id=str(recorded_row["sheet_id"]),
        recorded_acl_epoch=int(recorded_row["acl_epoch"]),
        replayed_acl_epoch=replayed_sheet.acl_epoch,
        recorded_citations_digest=recorded_digest,
        replayed_citations_digest=replayed_digest,
        citations_match=citations_match,
        drift_status=drift,
        newly_cut_circulars=newly_cut,
    )
