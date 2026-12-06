"""Data contracts for pre-retrieval vessel ACL pruning and empty candidate handling."""

from __future__ import annotations

from dataclasses import asdict, dataclass, field
from typing import Any


@dataclass(frozen=True)
class VesselAccessContext:
    """Caller vessel class, engineer endorsements, and allowed society scope."""

    vessel_class: str
    endorsements: tuple[str, ...]
    allowed_societies: tuple[str, ...] = ()
    acl_epoch: int = 1

    def to_dict(self) -> dict[str, Any]:
        return {
            "vessel_class": self.vessel_class,
            "endorsements": list(self.endorsements),
            "allowed_societies": list(self.allowed_societies),
            "acl_epoch": self.acl_epoch,
        }


@dataclass(frozen=True)
class AclPrunedRecord:
    """Audit record describing why a circular was pruned prior to retrieval."""

    circular_id: str
    society: str
    required_endorsement: str
    allowed_vessel_classes: tuple[str, ...]
    prune_reason: str

    def to_dict(self) -> dict[str, Any]:
        payload = asdict(self)
        payload["allowed_vessel_classes"] = list(self.allowed_vessel_classes)
        return payload


@dataclass(frozen=True)
class AclClauseCandidate:
    """Clause permitted to advance past pre-retrieval vessel ACL pruning."""

    circular_id: str
    society: str
    title: str
    status: str
    superseded_by: str | None
    effective_from: str
    effective_until: str
    clause_id: str
    text: str
    position_rank: int
    acl_epoch: int
    allowed_vessel_classes: tuple[str, ...] = ()
    vessel_class_hint: str = ""

    def to_dict(self) -> dict[str, Any]:
        payload = asdict(self)
        payload["allowed_vessel_classes"] = list(self.allowed_vessel_classes)
        return payload


@dataclass(frozen=True)
class AclFilterResult:
    """Pre-retrieval ACL pruning receipt with zero unauthorized leakage."""

    context: VesselAccessContext
    permitted_clauses: tuple[AclClauseCandidate, ...]
    pruned_circulars: tuple[AclPrunedRecord, ...]
    empty_pool: bool
    status_code: str = "ACL_OK"
    diagnostics: tuple[str, ...] = field(default_factory=tuple)

    def to_dict(self) -> dict[str, Any]:
        return {
            "context": self.context.to_dict(),
            "permitted_clauses": [c.to_dict() for c in self.permitted_clauses],
            "pruned_circulars": [p.to_dict() for p in self.pruned_circulars],
            "empty_pool": self.empty_pool,
            "status_code": self.status_code,
            "diagnostics": list(self.diagnostics),
        }
