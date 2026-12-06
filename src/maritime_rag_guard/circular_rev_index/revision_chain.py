"""Revision chain cycle checking, half-open UTC window arbitration, and digest builder."""

from __future__ import annotations

import json
from typing import Mapping, Sequence

from maritime_rag_guard.circular_rev_index.contracts import (
    CircularClause,
    CircularOverlapDiagnostic,
    CircularRecord,
)
from maritime_rag_guard.core.maritime_wal import (
    MaritimeGuardError,
    canonical_digest,
    parse_iso_utc,
)

# Circular lifecycle states whose validity window is already closed. Such records may
# never block a new release, even when their historical window intersects in time.
CLOSED_LIFECYCLE_STATUSES = frozenset({"SUPERSEDED", "WITHDRAWN", "REVOKED", "EXPIRED"})


def normalize_vessel_classes(classes: Sequence[str]) -> frozenset[str]:
    """Normalize vessel-class scope tokens to an upper-case set, preserving the wildcard."""
    return frozenset(str(v).strip().upper() for v in classes if str(v).strip())


def vessel_scopes_intersect(left: Sequence[str], right: Sequence[str]) -> bool:
    """Return True when two vessel-class scopes share at least one applicable class.

    The ``*`` wildcard matches every vessel class, mirroring the ACL pruning rule.
    """
    left_set = normalize_vessel_classes(left)
    right_set = normalize_vessel_classes(right)
    if "*" in left_set or "*" in right_set:
        return True
    return bool(left_set & right_set)


def vessel_scope_gap(covered_scope: Sequence[str], required_scope: Sequence[str]) -> tuple[str, ...]:
    """Return vessel classes in ``required_scope`` not covered by ``covered_scope``.

    A wildcard-covered scope satisfies every concrete required class.
    """
    covered = normalize_vessel_classes(covered_scope)
    if "*" in covered:
        return ()
    return tuple(sorted(normalize_vessel_classes(required_scope) - covered))


def compute_circular_digest(
    circular_id: str,
    society: str,
    status: str,
    superseded_by: str | None,
    effective_from: str,
    effective_until: str,
    allowed_vessel_classes: Sequence[str],
    required_endorsement: str,
    clauses: Sequence[CircularClause],
) -> str:
    """Compute canonical SHA-256 digest of a classification circular."""
    return canonical_digest(
        {
            "circular_id": circular_id,
            "society": society,
            "status": status,
            "superseded_by": superseded_by,
            "effective_from": effective_from,
            "effective_until": effective_until,
            "allowed_vessel_classes": sorted(allowed_vessel_classes),
            "required_endorsement": required_endorsement,
            "clauses": [c.to_dict() for c in clauses],
        }
    )


def detect_circular_window_overlap(
    candidate_id: str,
    society: str,
    effective_from: str,
    effective_until: str,
    existing_circulars: Sequence[CircularRecord],
    candidate_vessel_classes: Sequence[str] = (),
) -> list[CircularOverlapDiagnostic]:
    """Detect half-open [effective_from, effective_until) overlaps within the same scope.

    Scope closure rule: only circulars of the same society whose vessel-class scopes
    intersect can conflict. Parallel releases for different vessel classes therefore
    never block one another, and circulars whose lifecycle is already closed
    (superseded/withdrawn/revoked/expired) cannot block a successor release.
    """
    c_start = parse_iso_utc(effective_from)
    c_end = parse_iso_utc(effective_until)
    if c_end <= c_start:
        raise MaritimeGuardError(
            "INVALID_CIRCULAR_WINDOW",
            f"effective_until ({effective_until}) must be after effective_from ({effective_from})",
            {"circular_id": candidate_id},
        )
    candidate_scope = normalize_vessel_classes(candidate_vessel_classes)
    overlaps: list[CircularOverlapDiagnostic] = []
    for item in existing_circulars:
        if item.circular_id == candidate_id or item.society != society:
            continue
        # Different vessel classes may run parallel revisions without colliding.
        if candidate_scope and not vessel_scopes_intersect(candidate_scope, item.allowed_vessel_classes):
            continue
        e_start = parse_iso_utc(item.effective_from)
        e_end = parse_iso_utc(item.effective_until)
        lo = max(c_start, e_start)
        hi = min(c_end, e_end)
        # No actual half-open interval intersection: adjacent windows only touch at a
        # boundary, and a window already ended before the candidate starts cannot block
        # a new release even when its lifecycle flag lags behind reality.
        if lo >= hi:
            continue
        # A closed old version must never block a same-scope successor release, even when
        # its historical window overlaps the new one in calendar time.
        if item.status.strip().upper() in CLOSED_LIFECYCLE_STATUSES:
            continue
        overlaps.append(
            CircularOverlapDiagnostic(
                candidate_circular_id=candidate_id,
                conflicting_circular_id=item.circular_id,
                society=society,
                overlap_start=lo.isoformat().replace("+00:00", "Z"),
                overlap_end=hi.isoformat().replace("+00:00", "Z"),
            )
        )
    return overlaps


def detect_supersede_cycle(
    candidate_id: str,
    superseded_by: str | None,
    existing_links: Mapping[str, str | None],
) -> list[str] | None:
    """Check whether adding candidate_id -> superseded_by closes a revision cycle."""
    if superseded_by is None:
        return None
    if superseded_by == candidate_id:
        return [candidate_id, candidate_id]
    links = dict(existing_links)
    links[candidate_id] = superseded_by
    path = [candidate_id]
    seen = {candidate_id}
    curr: str | None = superseded_by
    while curr is not None:
        path.append(curr)
        if curr in seen:
            idx = path.index(curr)
            return path[idx:]
        seen.add(curr)
        curr = links.get(curr)
    return None


def resolve_terminal_replacement(
    circular_id: str,
    records_by_id: Mapping[str, CircularRecord],
) -> str | None:
    """Walk acyclic superseded_by links to the latest active replacement circular ID."""
    visited: set[str] = {circular_id}
    curr = records_by_id[circular_id].superseded_by if circular_id in records_by_id else None
    last_valid: str | None = None
    while curr is not None and curr not in visited:
        visited.add(curr)
        last_valid = curr
        rec = records_by_id.get(curr)
        if rec is None or rec.superseded_by is None:
            break
        curr = rec.superseded_by
    return last_valid


def hydrate_circular_record(row: Mapping[str, object]) -> CircularRecord:
    """Convert SQLite classification_circulars row into CircularRecord."""
    allowed = tuple(str(c) for c in json.loads(str(row["allowed_classes_json"])))
    raw_clauses = json.loads(str(row["clauses_json"]))
    clauses = tuple(
        CircularClause(
            clause_id=str(c["clause_id"]),
            text=str(c["text"]),
            position_rank=int(c.get("position_rank", 1)),
        )
        for c in raw_clauses
    )
    return CircularRecord(
        circular_id=str(row["circular_id"]),
        society=str(row["society"]),
        title=str(row["title"]),
        status=str(row["status"]),
        lock_version=int(row["lock_version"]),
        superseded_by=str(row["superseded_by"]) if row.get("superseded_by") is not None else None,
        effective_from=str(row["effective_from"]),
        effective_until=str(row["effective_until"]),
        allowed_vessel_classes=allowed,
        required_endorsement=str(row["required_endorsement"]),
        clauses=clauses,
        rev_digest=str(row["rev_digest"]),
    )


def is_circular_applicable_to_vessel(
    record: CircularRecord,
    vessel_class: str,
    query_dt: object | None = None,
) -> bool:
    """Return True when the record's vessel scope covers the caller's vessel class.

    When ``query_dt`` (a parsed UTC datetime) is supplied, the half-open
    ``[effective_from, effective_until)`` window must also cover the query instant.
    """
    allowed = normalize_vessel_classes(record.allowed_vessel_classes)
    vessel_norm = vessel_class.strip().upper()
    if "*" not in allowed and vessel_norm not in allowed:
        return False
    if query_dt is not None:
        start_dt = parse_iso_utc(record.effective_from)
        end_dt = parse_iso_utc(record.effective_until)
        if not (start_dt <= query_dt < end_dt):
            return False
    return True


def is_circular_effective_at(
    record: CircularRecord,
    query_ts: str,
    obsolete_statuses: frozenset[str] = frozenset({"SUPERSEDED", "WITHDRAWN", "REVOKED", "EXPIRED"}),
) -> bool:
    """Return True when the record is ACTIVE, not superseded, and inside its UTC window."""
    if record.status.strip().upper() in obsolete_statuses or record.superseded_by is not None:
        return False
    if record.status.strip().upper() != "ACTIVE":
        return False
    target_dt = parse_iso_utc(query_ts)
    start_dt = parse_iso_utc(record.effective_from)
    end_dt = parse_iso_utc(record.effective_until)
    return start_dt <= target_dt < end_dt


def resolve_applicable_circulars(
    records: Sequence[CircularRecord],
    vessel_class: str,
    query_ts: str,
    society: str | None = None,
) -> list[CircularRecord]:
    """Resolve the effective circular versions applicable to a vessel class at query time.

    The directory is closed over the vessel-class scope: only ACTIVE, non-superseded
    circulars whose scope covers ``vessel_class`` and whose half-open UTC window contains
    ``query_ts`` are returned. Parallel circulars from disjoint scopes never interfere,
    and closed old versions never shadow the current successor. Results are ordered
    newest effective window first, then circular ID for deterministic output.
    """
    target_dt = parse_iso_utc(query_ts)
    society_norm = society.strip().upper() if society else None
    applicable = [
        rec
        for rec in records
        if (society_norm is None or rec.society.strip().upper() == society_norm)
        and is_circular_effective_at(rec, query_ts)
        and is_circular_applicable_to_vessel(rec, vessel_class, target_dt)
    ]
    applicable.sort(
        key=lambda rec: (parse_iso_utc(rec.effective_from), rec.circular_id),
        reverse=True,
    )
    return applicable
