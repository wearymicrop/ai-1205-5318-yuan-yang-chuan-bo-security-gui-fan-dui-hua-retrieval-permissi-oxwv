"""Service facade for multi-turn engine troubleshooting dialog normalization."""

from __future__ import annotations

from typing import Sequence

from maritime_rag_guard.engine_dialog_norm.anaphora_normalizer import (
    extract_cjk_subterms,
    normalize_dialog_turns,
    scan_text_with_offsets,
)
from maritime_rag_guard.engine_dialog_norm.contracts import (
    DialogTokenSpan,
    NormalizedDialogBundle,
)


class EngineDialogNormService:
    """Normalizes multi-turn chief-engineer troubleshooting queries with UTF-8 offset safety."""

    def normalize_turns(self, session_id: str, turns: Sequence[str]) -> NormalizedDialogBundle:
        """Tokenize, preserve char/UTF-8 offsets, and expand cross-turn machinery anaphors."""
        return normalize_dialog_turns(session_id=session_id, turns=turns)

    def tokenize_clause(self, clause_text: str) -> tuple[list[DialogTokenSpan], list[str]]:
        """Tokenize a classification circular clause and extract normalized subterms."""
        spans = scan_text_with_offsets(clause_text, turn_index=0)
        terms = extract_cjk_subterms(spans)
        return spans, terms
