"""Data contracts for obsolete notice elimination and eligible clause survival."""

from __future__ import annotations

from dataclasses import asdict, dataclass, field
from typing import Any


@dataclass(frozen=True)
class CutCircularNotice:
    """Record of an obsolete/superseded/expired circular removed before search."""

    circular_id: str
    clause_id: str
    status: str
    cut_reason: str
    replacement_circular_id: str | None = None

    def to_dict(self) -> dict[str, Any]:
        return asdict(self)


@dataclass(frozen=True)
class EligibleClause:
    """Clause surviving both ACL pruning and obsolete-notice cutting."""

    circular_id: str
    society: str
    title: str
    clause_id: str
    text: str
    position_rank: int
    effective_from: str
    effective_until: str
    acl_epoch: int

    def to_dict(self) -> dict[str, Any]:
        return asdict(self)


@dataclass(frozen=True)
class ObsoleteCutReport:
    """Outcome of obsolete circular removal with zero obsolete survivors."""

    query_ts: str
    eligible_clauses: tuple[EligibleClause, ...]
    cut_notices: tuple[CutCircularNotice, ...]
    cut_circular_ids: tuple[str, ...]
    empty_after_cut: bool
    diagnostics: tuple[str, ...] = field(default_factory=tuple)

    def to_dict(self) -> dict[str, Any]:
        return {
            "query_ts": self.query_ts,
            "eligible_clauses": [c.to_dict() for c in self.eligible_clauses],
            "cut_notices": [n.to_dict() for n in self.cut_notices],
            "cut_circular_ids": list(self.cut_circular_ids),
            "empty_after_cut": self.empty_after_cut,
            "diagnostics": list(self.diagnostics),
        }
