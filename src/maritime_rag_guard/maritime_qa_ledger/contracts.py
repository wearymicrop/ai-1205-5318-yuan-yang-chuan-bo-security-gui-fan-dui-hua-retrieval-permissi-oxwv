"""Data contracts for traceable troubleshooting basis sheets and revision replay audits."""

from __future__ import annotations

from dataclasses import asdict, dataclass, field
from typing import Any


@dataclass(frozen=True)
class TroubleshootingBasisSheet:
    """Traceable troubleshooting evidence sheet grounded in ACL-permitted active circulars."""

    sheet_id: str
    session_id: str
    vessel_class: str
    endorsements: tuple[str, ...]
    query_ts: str
    acl_epoch: int
    guard_digest: str
    cache_hit: bool
    evicted_stale_cache: int
    expanded_query_terms: tuple[str, ...]
    anaphora_resolutions: tuple[dict[str, Any], ...]
    pruned_circular_ids: tuple[str, ...]
    cut_obsolete_ids: tuple[str, ...]
    citations: tuple[dict[str, Any], ...]
    zero_obsolete_verified: bool
    sheet_status: str
    diagnostics: tuple[str, ...] = field(default_factory=tuple)
    applicable_circular_ids: tuple[str, ...] = field(default_factory=tuple)

    def to_dict(self) -> dict[str, Any]:
        payload = asdict(self)
        payload["endorsements"] = list(self.endorsements)
        payload["expanded_query_terms"] = list(self.expanded_query_terms)
        payload["anaphora_resolutions"] = list(self.anaphora_resolutions)
        payload["pruned_circular_ids"] = list(self.pruned_circular_ids)
        payload["cut_obsolete_ids"] = list(self.cut_obsolete_ids)
        payload["citations"] = list(self.citations)
        payload["diagnostics"] = list(self.diagnostics)
        payload["applicable_circular_ids"] = list(self.applicable_circular_ids)
        return payload


@dataclass(frozen=True)
class SheetReplayComparison:
    """Comparison between a recorded WAL basis sheet and current circular/ACL state."""

    sheet_id: str
    recorded_acl_epoch: int
    replayed_acl_epoch: int
    recorded_citations_digest: str
    replayed_citations_digest: str
    citations_match: bool
    drift_status: str
    newly_cut_circulars: tuple[str, ...] = field(default_factory=tuple)

    def to_dict(self) -> dict[str, Any]:
        payload = asdict(self)
        payload["newly_cut_circulars"] = list(self.newly_cut_circulars)
        return payload
