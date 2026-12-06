"""Classification circular revision chain registry, UTC windows, and ACL epoch versioning."""

from maritime_rag_guard.circular_rev_index.contracts import (
    AclEpochState,
    ApplicableVersion,
    ApplicableVersionResolution,
    CircularClause,
    CircularOverlapDiagnostic,
    CircularRecord,
    RevisionChainSummary,
)
from maritime_rag_guard.circular_rev_index.service import CircularRevIndexService

__all__ = [
    "AclEpochState",
    "ApplicableVersion",
    "ApplicableVersionResolution",
    "CircularClause",
    "CircularOverlapDiagnostic",
    "CircularRecord",
    "CircularRevIndexService",
    "RevisionChainSummary",
]
