"""Data contracts for classification circulars, clauses, revision chains, and ACL epochs."""

from __future__ import annotations

from dataclasses import asdict, dataclass, field
from typing import Any


@dataclass(frozen=True)
class CircularClause:
    """Single enforceable clause inside a classification society circular."""

    clause_id: str
    text: str
    position_rank: int = 1

    def to_dict(self) -> dict[str, Any]:
        return asdict(self)


@dataclass(frozen=True)
class CircularRecord:
    """Versioned classification circular with half-open validity bounds and vessel ACL."""

    circular_id: str
    society: str
    title: str
    status: str
    lock_version: int
    superseded_by: str | None
    effective_from: str
    effective_until: str
    allowed_vessel_classes: tuple[str, ...]
    required_endorsement: str
    clauses: tuple[CircularClause, ...]
    rev_digest: str

    def to_dict(self) -> dict[str, Any]:
        return {
            "circular_id": self.circular_id,
            "society": self.society,
            "title": self.title,
            "status": self.status,
            "lock_version": self.lock_version,
            "superseded_by": self.superseded_by,
            "effective_from": self.effective_from,
            "effective_until": self.effective_until,
            "allowed_vessel_classes": list(self.allowed_vessel_classes),
            "required_endorsement": self.required_endorsement,
            "clauses": [c.to_dict() for c in self.clauses],
            "rev_digest": self.rev_digest,
        }


@dataclass(frozen=True)
class CircularOverlapDiagnostic:
    """Diagnostic reported when two circulars in the same society family overlap in time."""

    candidate_circular_id: str
    conflicting_circular_id: str
    society: str
    overlap_start: str
    overlap_end: str
    reason_code: str = "CIRCULAR_WINDOW_OVERLAP"

    def to_dict(self) -> dict[str, Any]:
        return asdict(self)


@dataclass(frozen=True)
class AclEpochState:
    """Current ACL epoch and optimistic lock version persisted in WAL."""

    namespace: str
    acl_epoch: int
    lock_version: int
    updated_at: str

    def to_dict(self) -> dict[str, Any]:
        return asdict(self)


@dataclass(frozen=True)
class RevisionChainSummary:
    """Global revision chain snapshot and aggregate SHA-256 digest."""

    acl_epoch: int
    rev_chain_digest: str
    active_ids: tuple[str, ...]
    obsolete_ids: tuple[str, ...]
    replacement_map: dict[str, str] = field(default_factory=dict)

    def to_dict(self) -> dict[str, Any]:
        return {
            "acl_epoch": self.acl_epoch,
            "rev_chain_digest": self.rev_chain_digest,
            "active_ids": list(self.active_ids),
            "obsolete_ids": list(self.obsolete_ids),
            "replacement_map": dict(self.replacement_map),
        }


@dataclass(frozen=True)
class ApplicableVersion:
    """One effective circular version applicable to a vessel class at a query instant."""

    circular_id: str
    society: str
    title: str
    status: str
    effective_from: str
    effective_until: str
    allowed_vessel_classes: tuple[str, ...]
    required_endorsement: str
    clause_ids: tuple[str, ...]
    superseded_by: str | None = None

    def to_dict(self) -> dict[str, Any]:
        return {
            "circular_id": self.circular_id,
            "society": self.society,
            "title": self.title,
            "status": self.status,
            "effective_from": self.effective_from,
            "effective_until": self.effective_until,
            "allowed_vessel_classes": list(self.allowed_vessel_classes),
            "required_endorsement": self.required_endorsement,
            "clause_ids": list(self.clause_ids),
            "superseded_by": self.superseded_by,
        }


@dataclass(frozen=True)
class ApplicableVersionResolution:
    """Scope-closed resolution of the circular versions governing a vessel at query time."""

    vessel_class: str
    query_ts: str
    society: str | None
    applicable_versions: tuple[ApplicableVersion, ...]
    applicable_circular_ids: tuple[str, ...]
    has_applicable_version: bool
    status_code: str = "APPLICABLE_VERSION_RESOLVED"

    def to_dict(self) -> dict[str, Any]:
        return {
            "vessel_class": self.vessel_class,
            "query_ts": self.query_ts,
            "society": self.society,
            "applicable_versions": [v.to_dict() for v in self.applicable_versions],
            "applicable_circular_ids": list(self.applicable_circular_ids),
            "has_applicable_version": self.has_applicable_version,
            "status_code": self.status_code,
        }
