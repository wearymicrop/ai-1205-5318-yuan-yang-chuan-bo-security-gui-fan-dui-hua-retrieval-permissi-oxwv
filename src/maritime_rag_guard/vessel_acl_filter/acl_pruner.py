"""Pre-retrieval vessel-class, endorsement, and society ACL enforcement."""

from __future__ import annotations

from typing import Sequence

from maritime_rag_guard.circular_rev_index.contracts import CircularRecord
from maritime_rag_guard.vessel_acl_filter.contracts import (
    AclClauseCandidate,
    AclFilterResult,
    AclPrunedRecord,
    VesselAccessContext,
)

ENDORSEMENT_HIERARCHY: dict[str, frozenset[str]] = {
    "ENGINE_CHIEF_CLASS1": frozenset({"ENGINE_CHIEF_CLASS1", "ENGINE_WATCH_CLASS2"}),
    "ENGINE_WATCH_CLASS2": frozenset({"ENGINE_WATCH_CLASS2"}),
    "IGF_ADV_ENDORSEMENT": frozenset({"IGF_ADV_ENDORSEMENT", "IGF_BASIC_ENDORSEMENT"}),
    "IGF_BASIC_ENDORSEMENT": frozenset({"IGF_BASIC_ENDORSEMENT"}),
}


def expand_endorsement_privileges(endorsements: Sequence[str]) -> set[str]:
    """Expand held engineer endorsements according to STCW-like privilege hierarchy."""
    granted: set[str] = set()
    for raw in endorsements:
        key = raw.strip().upper()
        if not key:
            continue
        granted.add(key)
        granted.update(ENDORSEMENT_HIERARCHY.get(key, ()))
    return granted


def check_circular_acl(
    circular: CircularRecord,
    context: VesselAccessContext,
    effective_endorsements: set[str],
) -> str | None:
    """Return pruning reason code if caller lacks access to circular, else None."""
    if context.allowed_societies:
        allowed_soc = {s.upper() for s in context.allowed_societies}
        if circular.society.upper() not in allowed_soc:
            return "SOCIETY_SCOPE_DENIED"

    vessel_norm = context.vessel_class.strip().upper()
    allowed_vessels = {v.upper() for v in circular.allowed_vessel_classes}
    if "*" not in allowed_vessels and vessel_norm not in allowed_vessels:
        return "VESSEL_CLASS_DENIED"

    req_end = circular.required_endorsement.strip().upper()
    if req_end and req_end != "NONE" and req_end not in effective_endorsements:
        return "ENDORSEMENT_MISSING"

    return None


def prune_circulars_by_acl(
    circulars: Sequence[CircularRecord],
    context: VesselAccessContext,
) -> AclFilterResult:
    """Prune unauthorized circulars BEFORE any BM25 or vector retrieval runs."""
    effective_ends = expand_endorsement_privileges(context.endorsements)
    permitted: list[AclClauseCandidate] = []
    pruned: list[AclPrunedRecord] = []

    for circ in circulars:
        deny_reason = check_circular_acl(circ, context, effective_ends)
        if deny_reason is not None:
            pruned.append(
                AclPrunedRecord(
                    circular_id=circ.circular_id,
                    society=circ.society,
                    required_endorsement=circ.required_endorsement,
                    allowed_vessel_classes=circ.allowed_vessel_classes,
                    prune_reason=deny_reason,
                )
            )
            continue

        for clause in circ.clauses:
            permitted.append(
                AclClauseCandidate(
                    circular_id=circ.circular_id,
                    society=circ.society,
                    title=circ.title,
                    status=circ.status,
                    superseded_by=circ.superseded_by,
                    effective_from=circ.effective_from,
                    effective_until=circ.effective_until,
                    clause_id=clause.clause_id,
                    text=clause.text,
                    position_rank=clause.position_rank,
                    acl_epoch=context.acl_epoch,
                    allowed_vessel_classes=circ.allowed_vessel_classes,
                    vessel_class_hint=context.vessel_class.strip().upper(),
                )
            )

    empty_pool = len(permitted) == 0
    diags: list[str] = []
    if empty_pool:
        diags.append("ACL_EMPTY_CANDIDATE_POOL")
    status_code = "ACL_EMPTY_CANDIDATE_POOL" if empty_pool else "ACL_OK"

    return AclFilterResult(
        context=context,
        permitted_clauses=tuple(permitted),
        pruned_circulars=tuple(pruned),
        empty_pool=empty_pool,
        status_code=status_code,
        diagnostics=tuple(diags),
    )
