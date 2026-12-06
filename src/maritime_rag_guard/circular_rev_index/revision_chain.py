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
) -> list[CircularOverlapDiagnostic]:
    """Detect half-open [effective_from, effective_until) overlaps within same society."""
    c_start = parse_iso_utc(effective_from)
    c_end = parse_iso_utc(effective_until)
    if c_end <= c_start:
        raise MaritimeGuardError(
            "INVALID_CIRCULAR_WINDOW",
            f"effective_until ({effective_until}) must be after effective_from ({effective_from})",
            {"circular_id": candidate_id},
        )
    overlaps: list[CircularOverlapDiagnostic] = []
    for item in existing_circulars:
        if item.circular_id == candidate_id or item.society != society:
            continue
        e_start = parse_iso_utc(item.effective_from)
        e_end = parse_iso_utc(item.effective_until)
        lo = max(c_start, e_start)
        hi = min(c_end, e_end)
        if lo < hi:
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
