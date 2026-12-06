"""Classification circular revision chain registry, UTC windows, and ACL epoch versioning."""

from maritime_rag_guard.circular_rev_index.contracts import (
    AclEpochState,
    CircularClause,
    CircularRecord,
    CircularOverlapDiagnostic,
    RevisionChainSummary,
)
from maritime_rag_guard.circular_rev_index.service import CircularRevIndexService

__all__ = [
    "AclEpochState",
    "CircularClause",
    "CircularOverlapDiagnostic",
    "CircularRecord",
    "CircularRevIndexService",
    "RevisionChainSummary",
]
