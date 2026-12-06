"""BM25 + hashed dense cosine similarity, RRF rank fusion, IPS debiasing, and stable Softmax."""

from __future__ import annotations

import hashlib
import math
import unicodedata
from collections import Counter
from typing import Sequence

from maritime_rag_guard.hull_hybrid_search.contracts import (
    BatchSearchEntry,
    HybridHit,
    HybridSearchReport,
)
from maritime_rag_guard.obsolete_notice_cut.contracts import EligibleClause

EMBEDDING_DIM = 48


def stable_logsumexp(logits: Sequence[float]) -> float:
    """Compute max-shifted LogSumExp avoiding overflow/underflow for +-500 logits."""
    if not logits:
        return 0.0
    m = max(logits)
    total = sum(math.exp(float(x) - m) for x in logits)
    return m + math.log(max(total, 1e-300))


def stable_softmax(logits: Sequence[float], temperature: float = 1.0) -> list[float]:
    """Compute numerically stable Softmax probabilities via max-shifted LogSumExp."""
    if not logits:
        return []
    t = max(float(temperature), 1e-3)
    scaled = [float(x) / t for x in logits]
    lse = stable_logsumexp(scaled)
    return [math.exp(x - lse) for x in scaled]


def _tokenize_clause_for_retrieval(text: str) -> list[str]:
    """Extract normalized alphanumeric tokens and CJK 2-grams for clause scoring."""
    nfkc = unicodedata.normalize("NFKC", text).lower()
    tokens: list[str] = []
    i = 0
    n = len(nfkc)
    while i < n:
        ch = nfkc[i]
        if ch.isspace():
            i += 1
            continue
        if 0x4E00 <= ord(ch) <= 0x9FFF:
            j = i
            while j < n and 0x4E00 <= ord(nfkc[j]) <= 0x9FFF:
                j += 1
            seg = nfkc[i:j]
            tokens.append(seg)
            for k in range(len(seg) - 1):
                tokens.append(seg[k : k + 2])
            i = j
            continue
        if ch.isalnum() or ch in {".", "-", "_"}:
            j = i
            while j < n and (nfkc[j].isalnum() or nfkc[j] in {".", "-", "_"}):
                j += 1
            tok = nfkc[i:j].strip(".")
            if tok:
                tokens.append(tok)
            i = j
            continue
        i += 1
    return tokens


def project_hashed_embedding(terms: Sequence[str], dim: int = EMBEDDING_DIM) -> list[float]:
    """Project term sequence onto an L2-normalized deterministic hashed dense vector."""
    vec = [0.0] * dim
    for term in terms:
        if not term:
            continue
        for gram_size in (2, 3):
            padded = f"<{term}>"
            slices = [padded[i : i + gram_size] for i in range(max(1, len(padded) - gram_size + 1))]
            for slc in slices:
                digest = hashlib.blake2b(slc.encode("utf-8"), digest_size=4).digest()
                bucket = int.from_bytes(digest[:2], "little") % dim
                sign = 1.0 if (digest[2] & 1) == 0 else -1.0
                vec[bucket] += sign
        full_digest = hashlib.blake2b(term.encode("utf-8"), digest_size=4).digest()
        bucket = int.from_bytes(full_digest[:2], "little") % dim
        vec[bucket] += 1.5
    norm = math.sqrt(sum(v * v for v in vec))
    if norm <= 1e-12:
        return vec
    return [v / norm for v in vec]


def cosine_similarity(vec_a: Sequence[float], vec_b: Sequence[float]) -> float:
    """Compute cosine similarity between two L2-normalized dense vectors."""
    if not vec_a or not vec_b:
        return 0.0
    return sum(a * b for a, b in zip(vec_a, vec_b))


def execute_rrf_hybrid_search(
    query_terms: Sequence[str],
    candidates: Sequence[EligibleClause],
    rrf_k: int = 60,
    bm25_k1: float = 1.4,
    bm25_b: float = 0.75,
    ips_position_decay: float = 0.85,
    top_k: int = 4,
    softmax_temperature: float = 1.0,
    bm25_scale: float = 1.0,
    vector_scale: float = 1.0,
) -> HybridSearchReport:
    """Score ONLY eligible clauses using BM25 + dense cosine fused via RRF and IPS debiasing."""
    if not candidates:
        return HybridSearchReport(
            hits=(),
            candidate_count=0,
            empty_result=True,
            status_code="ACL_OR_REV_EMPTY_POOL",
            rrf_k=rrf_k,
            diagnostics=("ACL_OR_REV_EMPTY_POOL",),
        )

    clean_q_terms = [t.strip().lower() for t in query_terms if t.strip()]
    if not clean_q_terms:
        return HybridSearchReport(
            hits=(),
            candidate_count=len(candidates),
            empty_result=True,
            status_code="EMPTY_RETRIEVAL_HIT",
            rrf_k=rrf_k,
            diagnostics=("EMPTY_QUERY_TERMS",),
        )

    doc_tokens = [_tokenize_clause_for_retrieval(c.text + " " + c.title) for c in candidates]
    doc_freqs: Counter[str] = Counter()
    for toks in doc_tokens:
        doc_freqs.update(set(toks))

    n_docs = len(candidates)
    avg_len = max(sum(len(t) for t in doc_tokens) / float(n_docs), 1.0)
    q_vec = project_hashed_embedding(clean_q_terms)
    q_term_set = set(clean_q_terms)

    scored_rows: list[dict[str, object]] = []
    for idx, clause in enumerate(candidates):
        toks = doc_tokens[idx]
        tf_map = Counter(toks)
        doc_len = max(len(toks), 1)
        bm25_raw = 0.0
        matched: list[str] = []
        for qt in q_term_set:
            tf = tf_map.get(qt, 0)
            if tf <= 0:
                continue
            matched.append(qt)
            df = doc_freqs.get(qt, 0)
            idf = math.log(1.0 + (n_docs - df + 0.5) / (df + 0.5))
            denom = tf + bm25_k1 * (1.0 - bm25_b + bm25_b * (doc_len / avg_len))
            bm25_raw += idf * ((tf * (bm25_k1 + 1.0)) / max(denom, 1e-9))

        d_vec = project_hashed_embedding(toks)
        vec_cos = cosine_similarity(q_vec, d_vec)
        scored_rows.append(
            {
                "clause": clause,
                "bm25_score": bm25_raw * bm25_scale,
                "vector_cosine": vec_cos * vector_scale,
                "matched_terms": tuple(sorted(matched)),
            }
        )

    # Rank independently by BM25 and by dense cosine so score scales cancel out in RRF
    bm25_order = sorted(
        range(len(scored_rows)),
        key=lambda i: (-float(scored_rows[i]["bm25_score"]), candidates[i].clause_id),
    )
    vec_order = sorted(
        range(len(scored_rows)),
        key=lambda i: (-float(scored_rows[i]["vector_cosine"]), candidates[i].clause_id),
    )
    bm25_ranks = {doc_i: rank for rank, doc_i in enumerate(bm25_order, 1)}
    vec_ranks = {doc_i: rank for rank, doc_i in enumerate(vec_order, 1)}

    combined: list[dict[str, object]] = []
    for i, row in enumerate(scored_rows):
        clause = candidates[i]
        r_b = bm25_ranks[i]
        r_v = vec_ranks[i]
        rrf = (1.0 / (rrf_k + r_b)) + (1.0 / (rrf_k + r_v))
        # IPS inverse propensity weighting compensates for original clause display rank bias
        pos_rank = max(1, clause.position_rank)
        propensity = 1.0 / (float(pos_rank) ** ips_position_decay)
        ips_weight = min(1.0 / max(propensity, 0.25), 1.6)
        ips_score = rrf * (0.85 + 0.15 * ips_weight)
        combined.append(
            {
                "clause": clause,
                "bm25_score": float(row["bm25_score"]),
                "vector_cosine": float(row["vector_cosine"]),
                "bm25_rank": r_b,
                "vector_rank": r_v,
                "rrf_score": rrf,
                "ips_adjusted_score": ips_score,
                "matched_terms": row["matched_terms"],
            }
        )

    # Filter to clauses with actual lexical or semantic relevance
    active_combined = [
        item for item in combined if len(item["matched_terms"]) > 0 or float(item["vector_cosine"]) > 0.15
    ]
    if not active_combined:
        return HybridSearchReport(
            hits=(),
            candidate_count=len(candidates),
            empty_result=True,
            status_code="EMPTY_RETRIEVAL_HIT",
            rrf_k=rrf_k,
            diagnostics=("EMPTY_RETRIEVAL_HIT",),
        )

    active_combined.sort(
        key=lambda item: (
            -float(item["ips_adjusted_score"]),
            -float(item["rrf_score"]),
            item["clause"].clause_id,
        )
    )
    top_items = active_combined[: max(1, top_k)]
    logits = [float(item["ips_adjusted_score"]) * 40.0 for item in top_items]
    probs = stable_softmax(logits, temperature=softmax_temperature)

    hits = tuple(
        HybridHit(
            circular_id=item["clause"].circular_id,
            clause_id=item["clause"].clause_id,
            society=item["clause"].society,
            title=item["clause"].title,
            text=item["clause"].text,
            bm25_score=round(float(item["bm25_score"]), 6),
            vector_cosine=round(float(item["vector_cosine"]), 6),
            bm25_rank=int(item["bm25_rank"]),
            vector_rank=int(item["vector_rank"]),
            rrf_score=round(float(item["rrf_score"]), 8),
            ips_adjusted_score=round(float(item["ips_adjusted_score"]), 8),
            calibrated_prob=round(prob, 6),
            matched_terms=item["matched_terms"],
        )
        for item, prob in zip(top_items, probs)
    )
    return HybridSearchReport(
        hits=hits,
        candidate_count=len(candidates),
        empty_result=False,
        status_code="HYBRID_HITS_OK",
        rrf_k=rrf_k,
    )


def execute_batch_rrf_search(
    entries: Sequence[BatchSearchEntry],
    candidates: Sequence[EligibleClause],
    rrf_k: int = 60,
    bm25_k1: float = 1.4,
    bm25_b: float = 0.75,
    ips_position_decay: float = 0.85,
    top_k: int = 4,
    softmax_temperature: float = 1.0,
) -> dict[str, HybridSearchReport]:
    """Run query batch independently per active query, ignoring padded queries."""
    results: dict[str, HybridSearchReport] = {}
    for entry in entries:
        if entry.is_pad:
            continue
        results[entry.query_id] = execute_rrf_hybrid_search(
            query_terms=entry.query_terms,
            candidates=candidates,
            rrf_k=rrf_k,
            bm25_k1=bm25_k1,
            bm25_b=bm25_b,
            ips_position_decay=ips_position_decay,
            top_k=top_k,
            softmax_temperature=softmax_temperature,
        )
    return results
