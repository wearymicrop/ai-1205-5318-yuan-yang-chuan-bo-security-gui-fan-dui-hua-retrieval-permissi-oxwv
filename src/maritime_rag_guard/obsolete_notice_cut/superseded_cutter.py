"""Superseded, withdrawn, and half-open window expiration elimination logic."""

from __future__ import annotations

from collections import Counter
from typing import Mapping, Sequence

from maritime_rag_guard.core.maritime_wal import MaritimeGuardError, parse_iso_utc
from maritime_rag_guard.obsolete_notice_cut.contracts import (
    CutCircularNotice,
    EligibleClause,
    ObsoleteCutReport,
)
from maritime_rag_guard.vessel_acl_filter.contracts import AclClauseCandidate

OBSOLETE_STATUSES = frozenset({"SUPERSEDED", "WITHDRAWN", "REVOKED", "EXPIRED"})


def classify_clause_obsolescence(
    candidate: AclClauseCandidate,
    query_ts: str,
    replacement_map: Mapping[str, str],
) -> tuple[bool, str | None, str | None]:
    """Determine if a candidate clause must be cut due to status or half-open UTC bounds."""
    status_upper = candidate.status.strip().upper()
    replacement = replacement_map.get(candidate.circular_id, candidate.superseded_by)

    if status_upper in OBSOLETE_STATUSES or candidate.superseded_by is not None:
        return True, "OBSOLETE_CIRCULAR_CUT", replacement

    if status_upper != "ACTIVE":
        return True, f"INACTIVE_STATUS_{status_upper}", replacement

    target_dt = parse_iso_utc(query_ts)
    start_dt = parse_iso_utc(candidate.effective_from)
    end_dt = parse_iso_utc(candidate.effective_until)
    if not (start_dt <= target_dt < end_dt):
        return True, "OUTSIDE_EFFECTIVE_WINDOW", replacement

    return False, None, None


def summarize_cut_reasons(cuts: Sequence[CutCircularNotice]) -> dict[str, int]:
    """Aggregate cut circular counts by machine-readable cut reason."""
    counts: Counter[str] = Counter()
    for notice in cuts:
        counts[notice.cut_reason] += 1
    return dict(sorted(counts.items()))


def verify_no_obsolete_survivors(
    eligible: Sequence[EligibleClause],
    known_obsolete_ids: Sequence[str],
) -> None:
    """Assert that zero known obsolete circular IDs survived into the retrieval pool."""
    obsolete_set = set(known_obsolete_ids)
    leaked = [c.circular_id for c in eligible if c.circular_id in obsolete_set]
    if leaked:
        raise MaritimeGuardError(
            "OBSOLETE_SURVIVOR_LEAK",
            f"Obsolete circular IDs survived cut gate: {', '.join(sorted(set(leaked)))}",
            {"leaked": sorted(set(leaked))},
        )


def cut_obsolete_candidates(
    candidates: Sequence[AclClauseCandidate],
    query_ts: str,
    replacement_map: Mapping[str, str],
    known_obsolete_ids: Sequence[str] = (),
) -> ObsoleteCutReport:
    """Remove all superseded, withdrawn, and out-of-window clauses prior to scoring."""
    eligible: list[EligibleClause] = []
    cuts: list[CutCircularNotice] = []
    cut_ids: list[str] = []
    diags: list[str] = []

    for item in candidates:
        is_cut, reason, replacement = classify_clause_obsolescence(item, query_ts, replacement_map)
        if is_cut:
            cuts.append(
                CutCircularNotice(
                    circular_id=item.circular_id,
                    clause_id=item.clause_id,
                    status=item.status,
                    cut_reason=reason or "OBSOLETE_CIRCULAR_CUT",
                    replacement_circular_id=replacement,
                )
            )
            if item.circular_id not in cut_ids:
                cut_ids.append(item.circular_id)
            continue

        eligible.append(
            EligibleClause(
                circular_id=item.circular_id,
                society=item.society,
                title=item.title,
                clause_id=item.clause_id,
                text=item.text,
                position_rank=item.position_rank,
                effective_from=item.effective_from,
                effective_until=item.effective_until,
                acl_epoch=item.acl_epoch,
            )
        )

    verify_no_obsolete_survivors(eligible, known_obsolete_ids)
    if cuts:
        diags.append("OBSOLETE_CIRCULAR_CUT")
    empty_after = len(eligible) == 0
    if empty_after:
        diags.append("NO_ACTIVE_CLAUSES_AFTER_CUT")

    return ObsoleteCutReport(
        query_ts=query_ts,
        eligible_clauses=tuple(eligible),
        cut_notices=tuple(cuts),
        cut_circular_ids=tuple(cut_ids),
        empty_after_cut=empty_after,
        diagnostics=tuple(diags),
    )
