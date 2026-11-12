"""Keyword + lightweight semantic retrieval (local, no vector DB)."""

from __future__ import annotations

import json
import logging
import math
import os
import re
from app.engineering.telemetry import observed
from collections import Counter
from dataclasses import dataclass
from typing import Optional

from app.retrieval.documents import TextPassage, _tokenize, load_passages
from app.retrieval.meaning import significant_tokens, stem, variants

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


def _ask_segments(passages: list[TextPassage]) -> list[TextPassage]:
    """Split long or multi-person notes into source-exact segments while preserving short cohesive notes."""
    from dataclasses import replace

    output = []
    for passage in passages:
        parts = [part.strip() for part in re.split(r"(?<=[.!?])\s+|;\s+", passage.passage) if part.strip()]
        if len(parts) <= 1:
            output.append(passage)
            continue
        # Keep short cohesive single-subject notes whole so cross-sentence context (e.g. contact info + fact)
        # is never stripped when redacting or answering, while splitting multi-person / longer notes cleanly.
        proper_names = set(re.findall(r"(?<!^)(?<![.!?]\s)\b([A-Z][a-z]{2,})\b", passage.passage))
        if len(passage.passage) <= 240 and len(parts) <= 2 and len(proper_names) <= 1:
            output.append(passage)
            continue
        output.extend(replace(passage, passage=part) for part in parts)
    return output


def _embedding_scores(query: str, candidates: list[TextPassage]) -> Optional[list[float]]:
    """Rerank a small local candidate set only after an explicit opt-in."""
    enabled = os.getenv("LIFE_INBOX_ENABLE_EMBEDDINGS", "").strip().lower() in {"1", "true", "yes"}
    if not enabled:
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

        if not llm.ollama_embeddings_available() and not os.getenv("OPENAI_API_KEY", "").strip():
            return None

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
    query_plan: Optional[dict] = None,
) -> list[RankedPassage]:
    q = query.strip()
    if not q:
        return []
    # Filler words otherwise dilute short, useful queries such as "what did I
    # do with Rahul?" into a weak match for the one term that matters.
    query_tokens = significant_tokens(q)
    passages = load_passages(
        item_type=item_type,
        processing_status=processing_status,
        item_id=item_id,
        created_after=created_after,
        created_before=created_before,
    )
    if not passages:
        return []
    resolved_people = []
    matched_rel_items: set[int] = set()
    if query_plan:
        from app.retrieval.understanding import person_names
        # Project/team queries use the title as a retrieval anchor, not as a
        # person constraint. Treating it as a person removes the assignment
        # sentences that do not repeat the project name.
        if query_plan.get("intent") not in {"project_people", "project_responsibilities"}:
            resolved_people = person_names(query_plan, passages)
        passages = _ask_segments(passages)
        try:
            from app.database import get_current_owner_id
            from app.services.relationships import query_relationships_for_ask
            owner_id = get_current_owner_id()
            if owner_id is not None:
                matched_rel_items = {
                    rel["source_item_id"]
                    for rel in query_relationships_for_ask(owner_id, q, resolved_people, query_plan)
                    if rel.get("source_item_id") is not None
                }
        except Exception:
            matched_rel_items = set()

    vectors, _, _ = _build_tfidf_vectors(passages)
    query_vec: Counter[str] = Counter()
    for token in query_tokens:
        query_vec[token] += 1.0
        for alt in variants(token)[1:]:
            query_vec[alt] += 0.6

    local: list[RankedPassage] = []
    for passage, vec in zip(passages, vectors):
        kw = _keyword_score(query_tokens, passage)
        from app.services.extraction import matches_entity
        if matches_entity(q, passage.extraction, passage.passage):
            kw = max(kw, 1.0)
        sem = _cosine(query_vec, vec)
        score = 0.55 * kw + 0.45 * sem
        if score >= min_score * 0.8:
            sk = (passage.source_kind or "").lower()
            if sk.startswith("note correction"):
                score += 0.18
            elif sk.startswith("conflict resolution"):
                score += 0.15
            elif sk.startswith("status update"):
                score += 0.10
            elif sk.startswith("note update"):
                score += 0.04
        if query_plan:
            from app.retrieval.understanding import relationship_score
            score = relationship_score(
                RankedPassage(score, passage, kw, sem), query_plan, resolved_people
            )
        if score >= 0 and passage.item_id in matched_rel_items:
            score += 0.16
        local.append(
            RankedPassage(
                score=score,
                passage=passage,
                keyword_score=kw,
                semantic_score=sem,
            )
        )
    local.sort(key=lambda row: row.score, reverse=True)
    # Promise direction is a hard retrieval constraint only when a matching
    # direction exists. If it does not, keep the opposite-direction source so
    # Ask can explicitly correct the user rather than pretending there is no
    # evidence at all.
    if query_plan and resolved_people:
        direction = query_plan.get("relationship")
        names = [re.escape(name.casefold()) for name in resolved_people]
        if direction in {"user_to_person", "person_to_user"}:
            def _is_expected(row):
                text = row.passage.passage.casefold()
                if direction == "user_to_person":
                    return any(re.search(rf"\b(?:i|we)\b.{{0,30}}\bpromised\b.{{0,30}}\b{name}\b", text) for name in names)
                return any(
                    re.search(rf"\b{name}\b.{{0,30}}\bpromised\b", text)
                    and not re.search(rf"\b(?:i|we)\b.{{0,30}}\bpromised\b.{{0,30}}\b{name}\b", text)
                    for name in names
                )
            if any(_is_expected(row) for row in local):
                for row in local:
                    if not _is_expected(row):
                        row.score = -1.0
                local = [row for row in local if row.score >= 0]
                local.sort(key=lambda row: row.score, reverse=True)
    embedding_scores = _embedding_scores(q, [row.passage for row in local[:32]])
    if embedding_scores is not None:
        for row, embedding_score in zip(local, embedding_scores):
            row.embedding_score = embedding_score
            row.score = 0.35 * row.keyword_score + 0.20 * row.semantic_score + 0.45 * embedding_score
    ranked = [row for row in local if row.score >= min_score]
    ranked.sort(key=lambda row: row.score, reverse=True)
    if query_plan:
        from app.engineering.telemetry import emit
        emit("operation", "ask.retrieval", status="success", operation="ask_entity_retrieval",
             outcome=query_plan.get("intent", "memory_lookup"), candidate_count=len(passages),
             result_count=len(ranked[:limit]), filter_count=int(bool(resolved_people)) + int(bool(query_plan.get("task_only"))))
    return ranked[:limit]
