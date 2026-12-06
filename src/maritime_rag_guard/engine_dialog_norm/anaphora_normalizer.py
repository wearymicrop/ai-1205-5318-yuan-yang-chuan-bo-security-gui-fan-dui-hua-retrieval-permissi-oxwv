"""Character/UTF-8 byte offset scanner and multi-turn marine machinery anaphora resolver."""

from __future__ import annotations

import unicodedata
from typing import Sequence

from maritime_rag_guard.engine_dialog_norm.contracts import (
    AnaphoraLink,
    DialogTokenSpan,
    NormalizedDialogBundle,
    TurnParseResult,
)

MACHINERY_ANTECEDENTS: tuple[str, ...] = (
    "辅机",
    "主机",
    "滑油泵",
    "备用滑油泵",
    "滑油滤器",
    "滤筒",
    "压缩机",
    "干气密封",
    "锅炉",
    "分油机",
    "esd阀",
    "旁通阀",
    "lube",
    "purifier",
    "compressor",
)

ANAPHORA_MARKERS: tuple[str, ...] = (
    "它的",
    "它",
    "该泵",
    "该机",
    "该阀",
    "该滤器",
    "上述通函",
    "its",
    "it",
)


def _is_cjk_char(ch: str) -> bool:
    code = ord(ch)
    return (
        0x4E00 <= code <= 0x9FFF
        or 0x3400 <= code <= 0x4DBF
        or 0xF900 <= code <= 0xFAFF
    )


def _is_combining(ch: str) -> bool:
    return unicodedata.category(ch).startswith("M")


def _is_ascii_or_fullwidth_word(ch: str) -> bool:
    if _is_cjk_char(ch):
        return False
    nfkc = unicodedata.normalize("NFKC", ch)
    if not nfkc:
        return False
    return nfkc.isalnum() or ch in {"_", "-", ".", "．"}


def _build_char_to_byte_table(text: str) -> list[int]:
    """Build exact UTF-8 byte cumulative offsets for every Python char index 0..len(text)."""
    offsets = [0]
    acc = 0
    for ch in text:
        acc += len(ch.encode("utf-8"))
        offsets.append(acc)
    return offsets


def scan_text_with_offsets(text: str, turn_index: int = 0) -> list[DialogTokenSpan]:
    """Tokenize text while preserving exact original [char_start, char_end) and UTF-8 byte offsets."""
    byte_table = _build_char_to_byte_table(text)
    tokens: list[DialogTokenSpan] = []
    n = len(text)
    idx = 0

    while idx < n:
        ch = text[idx]
        if ch.isspace() or unicodedata.category(ch).startswith(("Z", "C")):
            idx += 1
            continue

        if _is_cjk_char(ch):
            # Capture contiguous CJK word chunks (max 4 chars) plus unigram/bigram sub-spans?
            # Emit contiguous CJK sequence and sub-keywords when longer than 2 chars, preserving offsets.
            start = idx
            while idx < n and _is_cjk_char(text[idx]):
                idx += 1
            end = idx
            surface = text[start:end]
            norm = unicodedata.normalize("NFKC", surface).lower()
            tokens.append(
                DialogTokenSpan(
                    turn_index=turn_index,
                    raw_surface=surface,
                    normalized_term=norm,
                    char_start=start,
                    char_end=end,
                    utf8_byte_start=byte_table[start],
                    utf8_byte_end=byte_table[end],
                    kind="CJK_SPAN",
                )
            )
            continue

        if _is_ascii_or_fullwidth_word(ch) or _is_combining(ch):
            start = idx
            idx += 1
            while idx < n and (_is_ascii_or_fullwidth_word(text[idx]) or _is_combining(text[idx])):
                idx += 1
            # Strip trailing punctuation dots if not followed by digit
            end = idx
            while end > start and text[end - 1] in {".", "．"}:
                end -= 1
            if end == start:
                end = idx
            surface = text[start:end]
            norm = unicodedata.normalize("NFKC", surface).lower().strip(".")
            if norm:
                kind = "NUMERIC" if any(c.isdigit() for c in norm) and not any(c.isalpha() for c in norm) else "ALNUM"
                tokens.append(
                    DialogTokenSpan(
                        turn_index=turn_index,
                        raw_surface=surface,
                        normalized_term=norm,
                        char_start=start,
                        char_end=end,
                        utf8_byte_start=byte_table[start],
                        utf8_byte_end=byte_table[end],
                        kind=kind,
                    )
                )
            continue

        # Skip standalone punctuation or emojis cleanly without distorting downstream offsets
        idx += 1

    return tokens


def extract_cjk_subterms(tokens: Sequence[DialogTokenSpan]) -> list[str]:
    """Derive 2-char CJK bi-grams alongside full normalized tokens for crisp BM25 matching."""
    terms: list[str] = []
    seen: set[str] = set()
    for tok in tokens:
        norm = tok.normalized_term
        if norm and norm not in seen:
            terms.append(norm)
            seen.add(norm)
        if tok.kind == "CJK_SPAN" and len(norm) >= 2:
            for i in range(len(norm) - 1):
                bg = norm[i : i + 2]
                if bg not in seen:
                    terms.append(bg)
                    seen.add(bg)
    return terms


def normalize_dialog_turns(session_id: str, turns: Sequence[str]) -> NormalizedDialogBundle:
    """Normalize multi-turn marine dialog, align UTF-8 offsets, and expand anaphora."""
    turn_results: list[TurnParseResult] = []
    antecedent_history: list[tuple[int, str, str]] = []
    all_anaphors: list[AnaphoraLink] = []
    merged_terms: list[str] = []
    merged_seen: set[str] = set()

    for t_idx, raw_text in enumerate(turns):
        tokens = scan_text_with_offsets(raw_text, turn_index=t_idx)
        base_terms = extract_cjk_subterms(tokens)

        # Record machinery antecedents appearing in this turn
        lower_nfkc = unicodedata.normalize("NFKC", raw_text).lower()
        for ant in MACHINERY_ANTECEDENTS:
            if ant in lower_nfkc:
                antecedent_history.append((t_idx, ant, ant))

        # Detect anaphors in current turn and bind to most recent prior antecedent
        links: list[AnaphoraLink] = []
        expanded: list[str] = list(base_terms)
        for marker in ANAPHORA_MARKERS:
            pos = lower_nfkc.find(marker)
            if pos == -1:
                continue
            # Find matching character span in raw_text via token or substring scan
            raw_pos = raw_text.lower().find(marker)
            c_start = raw_pos if raw_pos >= 0 else 0
            c_end = c_start + len(marker) if raw_pos >= 0 else 0
            prior = [a for a in antecedent_history if a[0] < t_idx]
            if not prior and antecedent_history:
                prior = antecedent_history
            if prior:
                src_turn, ant_surf, ant_norm = prior[-1]
                link = AnaphoraLink(
                    turn_index=t_idx,
                    anaphor_surface=marker,
                    char_start=c_start,
                    char_end=c_end,
                    antecedent_surface=ant_surf,
                    antecedent_normalized=ant_norm,
                    source_turn_index=src_turn,
                )
                links.append(link)
                all_anaphors.append(link)
                if ant_norm not in expanded:
                    expanded.append(ant_norm)
                break

        for term in expanded:
            if term not in merged_seen:
                merged_terms.append(term)
                merged_seen.add(term)

        turn_results.append(
            TurnParseResult(
                turn_index=t_idx,
                original_text=raw_text,
                tokens=tuple(tokens),
                anaphora_links=tuple(links),
                expanded_terms=tuple(expanded),
            )
        )

    distinct_antecedents: list[str] = []
    for _, _, norm_ant in antecedent_history:
        if norm_ant not in distinct_antecedents:
            distinct_antecedents.append(norm_ant)

    return NormalizedDialogBundle(
        session_id=session_id,
        turns=tuple(turn_results),
        query_terms=tuple(merged_terms),
        antecedent_entities=tuple(distinct_antecedents),
        anaphora_links=tuple(all_anaphors),
    )
