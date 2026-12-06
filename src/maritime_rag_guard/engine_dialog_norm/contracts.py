"""Data contracts for multi-turn dialog tokens, UTF-8 byte/char offsets, and anaphora links."""

from __future__ import annotations

from dataclasses import asdict, dataclass, field
from typing import Any


@dataclass(frozen=True)
class DialogTokenSpan:
    """Token anchored to exact original character and UTF-8 byte offsets prior to NFKC."""

    turn_index: int
    raw_surface: str
    normalized_term: str
    char_start: int
    char_end: int
    utf8_byte_start: int
    utf8_byte_end: int
    kind: str

    def to_dict(self) -> dict[str, Any]:
        return asdict(self)


@dataclass(frozen=True)
class AnaphoraLink:
    """Resolved cross-turn pronoun or definite-NP reference to an engine antecedent."""

    turn_index: int
    anaphor_surface: str
    char_start: int
    char_end: int
    antecedent_surface: str
    antecedent_normalized: str
    source_turn_index: int

    def to_dict(self) -> dict[str, Any]:
        return asdict(self)


@dataclass(frozen=True)
class TurnParseResult:
    """Normalized representation of a single troubleshooting conversation turn."""

    turn_index: int
    original_text: str
    tokens: tuple[DialogTokenSpan, ...]
    anaphora_links: tuple[AnaphoraLink, ...]
    expanded_terms: tuple[str, ...]

    def to_dict(self) -> dict[str, Any]:
        return {
            "turn_index": self.turn_index,
            "original_text": self.original_text,
            "tokens": [t.to_dict() for t in self.tokens],
            "anaphora_links": [a.to_dict() for a in self.anaphora_links],
            "expanded_terms": list(self.expanded_terms),
        }


@dataclass(frozen=True)
class NormalizedDialogBundle:
    """Full normalized multi-turn dialog query terms with exact offset provenance."""

    session_id: str
    turns: tuple[TurnParseResult, ...]
    query_terms: tuple[str, ...]
    antecedent_entities: tuple[str, ...]
    anaphora_links: tuple[AnaphoraLink, ...] = field(default_factory=tuple)

    def to_dict(self) -> dict[str, Any]:
        return {
            "session_id": self.session_id,
            "turns": [t.to_dict() for t in self.turns],
            "query_terms": list(self.query_terms),
            "antecedent_entities": list(self.antecedent_entities),
            "anaphora_links": [a.to_dict() for a in self.anaphora_links],
        }
