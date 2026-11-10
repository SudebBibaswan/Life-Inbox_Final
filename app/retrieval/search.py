"""Keyword + lightweight semantic retrieval (local, no vector DB)."""

from __future__ import annotations

import json
import logging
import math
import os
from app.engineering.telemetry import observed
from collections import Counter
from dataclasses import dataclass
from typing import Optional

from app.retrieval.documents import TextPassage, _tokenize, load_passages
from app.retrieval.meaning import stem, variants

logger = logging.getLogger(__name__)


@dataclass
class RankedPassage:
    score: float
    passage: TextPassage
    keyword_score: float
    semantic_score: float
    embedding_score: Optional[float] = None


def _idf(doc_freq: int, corpus_size: int) -> float:
    return math.log((1 + corpus_size) / (1 + doc_freq)) + 1.0


def _build_tfidf_vectors(
    passages: list[TextPassage],
) -> tuple[list[Counter[str]], dict[str, int], int]:
    doc_tokens = [_tokenize(f"{p.title} {p.passage}") for p in passages]
    df: Counter[str] = Counter()
    for tokens in doc_tokens:
        df.update(set(tokens))
    corpus_size = len(passages)
    vectors: list[Counter[str]] = []
    for tokens in doc_tokens:
        tf = Counter(tokens)
        vec: Counter[str] = Counter()
        for term, count in tf.items():
            vec[term] = count * _idf(df[term], corpus_size)
        vectors.append(vec)
    return vectors, dict(df), corpus_size


def _cosine(a: Counter[str], b: Counter[str]) -> float:
    if not a or not b:
        return 0.0
    dot = sum(a[t] * b.get(t, 0) for t in a)
    norm_a = math.sqrt(sum(v * v for v in a.values()))
    norm_b = math.sqrt(sum(v * v for v in b.values()))
    if norm_a == 0 or norm_b == 0:
        return 0.0
    return dot / (norm_a * norm_b)


def _keyword_score(query_tokens: list[str], passage: TextPassage) -> float:
    if not query_tokens:
        return 0.0
    hay = f"{passage.title} {passage.passage}".lower()
    words = set(_tokenize(hay))
    stems = {stem(w) for w in words}
    hits = 0.0
    for token in query_tokens:
        if token in hay:
            hits += 1.0
        elif any(v in words or stem(v) in stems for v in variants(token)[1:]):
            hits += 0.85  # same meaning or another form of the word
    return hits / len(query_tokens)


def _embedding_scores(query: str, candidates: list[TextPassage]) -> Optional[list[float]]:
    """Rerank a small local candidate set only after an explicit opt-in."""
    enabled = os.getenv("LIFE_INBOX_ENABLE_EMBEDDINGS", "").strip().lower() in {"1", "true", "yes"}
    if not enabled or not os.getenv("OPENAI_API_KEY", "").strip():
        return None
    if not candidates:
        return None
    try:
        from app.privacy import ai_enabled, prepare

        if not ai_enabled():
            return None
        texts = [query[:500]] + [
            f"{row.title[:160]}\n{row.passage[:700]}" for row in candidates
        ]
        safe_payload = prepare(
            "search_embeddings",
            json.dumps(texts, ensure_ascii=False),
            items=len(candidates),
            preview=query[:240],
        )
        safe_texts = json.loads(safe_payload)
        from app import llm

        vectors = llm.embed(safe_texts)
        if len(vectors) != len(texts):
            return None
        query_vector = vectors[0]
        q_norm = math.sqrt(sum(value * value for value in query_vector))
        if not q_norm:
            return None
        scores = []
        for vector in vectors[1:]:
            if len(vector) != len(query_vector):
                return None
            norm = math.sqrt(sum(value * value for value in vector))
            score = sum(a * b for a, b in zip(query_vector, vector)) / (q_norm * norm) if norm else 0.0
            scores.append(max(0.0, min(1.0, score)))
        return scores
    except Exception:
        logger.info("Embedding retrieval failed; keeping the local ranking.", exc_info=True)
        return None


@observed("search.passages")
def search_passages(
    query: str,
    *,
    limit: int = 8,
    item_type: Optional[str] = None,
    processing_status: Optional[str] = "ready",
    min_score: float = 0.12,
    item_id: Optional[int] = None,
    created_after: Optional[str] = None,
    created_before: Optional[str] = None,
) -> list[RankedPassage]:
    q = query.strip()
    if not q:
        return []
    query_tokens = _tokenize(q)
    passages = load_passages(
        item_type=item_type,
        processing_status=processing_status,
        item_id=item_id,
        created_after=created_after,
        created_before=created_before,
    )
    if not passages:
        return []

    vectors, _, _ = _build_tfidf_vectors(passages)
    query_vec: Counter[str] = Counter()
    for token in query_tokens:
        query_vec[token] += 1.0
        for alt in variants(token)[1:]:
            query_vec[alt] += 0.6

    local: list[RankedPassage] = []
    for passage, vec in zip(passages, vectors):
        kw = _keyword_score(query_tokens, passage)
        sem = _cosine(query_vec, vec)
        score = 0.55 * kw + 0.45 * sem
        local.append(
            RankedPassage(
                score=score,
                passage=passage,
                keyword_score=kw,
                semantic_score=sem,
            )
        )
    local.sort(key=lambda row: row.score, reverse=True)
    embedding_scores = _embedding_scores(q, [row.passage for row in local[:32]])
    if embedding_scores is not None:
        for row, embedding_score in zip(local, embedding_scores):
            row.embedding_score = embedding_score
            row.score = 0.35 * row.keyword_score + 0.20 * row.semantic_score + 0.45 * embedding_score
    ranked = [row for row in local if row.score >= min_score]
    ranked.sort(key=lambda row: row.score, reverse=True)
    return ranked[:limit]
