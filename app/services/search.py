"""Hybrid search engine: SQL metadata pre-filtering + exact phrase bonus + TF-IDF lexical matching + recency decay + relational scoring."""

from __future__ import annotations

import math
from collections import Counter
from dataclasses import dataclass
from datetime import datetime, timezone
from typing import Any, Dict, List, Optional

from sqlalchemy import select
from app.engineering.telemetry import observed

from app.database import InboxItemRecord, SessionLocal, TaskRecord, TaskSourceItemRecord
from app.retrieval.documents import TextPassage, _tokenize, load_passages
from app.retrieval.meaning import stem, variants


@dataclass
class HybridSearchResult:
    item_id: int
    title: str
    passage: str
    item_type: str
    created_at: str
    score: float
    keyword_score: float
    semantic_score: float
    exact_match: bool
    has_active_tasks: bool
    recency_factor: float


class HybridSearchService:
    @staticmethod
    def _recency_decay(created_at_iso: Optional[str], half_life_days: float = 30.0) -> float:
        """Compute an exponential decay multiplier based on item age."""
        if not created_at_iso:
            return 0.5
        try:
            created = datetime.fromisoformat(created_at_iso.replace("Z", "+00:00"))
            now = datetime.now(timezone.utc)
            days = max(0.0, (now - created).total_seconds() / 86400.0)
            # lambda = ln(2) / half_life
            decay_constant = 0.69315 / max(1.0, half_life_days)
            return math.exp(-decay_constant * days)
        except Exception:
            return 0.5

    @classmethod
    @observed("search.hybrid")
    def search(
        cls,
        query: str,
        owner_user_id: int,
        *,
        limit: int = 10,
        offset: int = 0,
        item_type: Optional[str] = None,
        processing_status: Optional[str] = "ready",
        created_after: Optional[str] = None,
        created_before: Optional[str] = None,
        min_score: float = 0.08,
    ) -> Dict[str, Any]:
        """Perform hybrid search combining SQL filtering, exact matching, TF-IDF lexical similarity, recency decay, and relational context."""
        clean_query = query.strip()
        if not clean_query:
            return {"total": 0, "results": [], "limit": limit, "offset": offset}

        query_lower = clean_query.lower()
        query_tokens = _tokenize(query_lower)
        if not query_tokens:
            return {"total": 0, "results": [], "limit": limit, "offset": offset}

        # 1. Load passages scoped strictly to owner
        passages = load_passages(
            item_type=item_type,
            processing_status=processing_status,
            created_after=created_after,
            created_before=created_before,
        )
        if not passages:
            return {"total": 0, "results": [], "limit": limit, "offset": offset}

        # 2. Pre-fetch task relations and semantic relationships for context scoring
        item_ids = [p.item_id for p in passages]
        items_with_tasks = set()
        rels_by_item: dict[int, list[dict]] = {}
        try:
            from app.services.relationships import query_relationships_for_ask
            for rel in query_relationships_for_ask(owner_user_id, clean_query, [], None):
                sid = rel.get("source_item_id")
                if sid is not None:
                    rels_by_item.setdefault(sid, []).append(rel)
        except Exception:
            rels_by_item = {}
        with SessionLocal() as session:
            rows = session.scalars(
                select(TaskSourceItemRecord.item_id)
                .join(TaskRecord, TaskRecord.id == TaskSourceItemRecord.task_id)
                .where(
                    TaskSourceItemRecord.item_id.in_(item_ids),
                    TaskRecord.status == "open",
                    TaskRecord.owner_user_id == owner_user_id,
                )
            ).all()
            items_with_tasks = set(rows)

        # 3. Build TF-IDF vectors
        corpus_size = len(passages)
        doc_tokens = [_tokenize(f"{p.title} {p.passage}".lower()) for p in passages]
        df: Counter[str] = Counter()
        for tokens in doc_tokens:
            df.update(set(tokens))

        def idf(term: str) -> float:
            count = df.get(term, 0)
            return math.log((1 + corpus_size) / (1 + count)) + 1.0

        doc_vectors: List[Counter[str]] = []
        for tokens in doc_tokens:
            tf = Counter(tokens)
            vec: Counter[str] = Counter()
            for t, cnt in tf.items():
                vec[t] = cnt * idf(t)
            doc_vectors.append(vec)

        query_vec: Counter[str] = Counter()
        for t in query_tokens:
            query_vec[t] += 1.0 * idf(t)
            for alt in variants(t)[1:]:
                query_vec[alt] += 0.5 * idf(alt)

        # 4. Score each passage
        candidates: List[HybridSearchResult] = []
        for passage, doc_vec, tokens in zip(passages, doc_vectors, doc_tokens):
            haystack = f"{passage.title} {passage.passage}".lower()

            # Exact phrase match check
            exact_match = query_lower in haystack or (len(query_tokens) > 1 and query_lower in passage.title.lower())

            # Keyword hit ratio
            words_set = set(tokens)
            stems_set = {stem(w) for w in words_set}
            kw_hits = 0.0
            for qt in query_tokens:
                if qt in words_set:
                    kw_hits += 1.0
                elif any(v in words_set or stem(v) in stems_set for v in variants(qt)[1:]):
                    kw_hits += 0.8
            keyword_score = kw_hits / max(1, len(query_tokens))
            from app.services.extraction import matches_entity
            if matches_entity(clean_query, passage.extraction, passage.passage):
                keyword_score = max(keyword_score, 1.0)

            # TF-IDF Cosine similarity
            dot = sum(query_vec[t] * doc_vec.get(t, 0.0) for t in query_vec)
            norm_q = math.sqrt(sum(v * v for v in query_vec.values()))
            norm_d = math.sqrt(sum(v * v for v in doc_vec.values()))
            semantic_score = (dot / (norm_q * norm_d)) if norm_q and norm_d else 0.0

            # Recency factor
            recency = cls._recency_decay(passage.created_at)

            # Relational task presence
            has_tasks = passage.item_id in items_with_tasks

            # Hybrid score synthesis
            base_score = 0.40 * keyword_score + 0.35 * semantic_score
            if exact_match:
                base_score += 0.20
            if has_tasks:
                base_score += 0.05
            if passage.item_id in rels_by_item:
                base_score += 0.10
            # Recency gentle boost (up to +15%)
            final_score = base_score * (0.85 + 0.15 * recency)

            if final_score >= min_score:
                candidates.append(
                    HybridSearchResult(
                        item_id=passage.item_id,
                        title=passage.title,
                        passage=passage.passage,
                        item_type=passage.item_type,
                        created_at=passage.created_at,
                        score=round(final_score, 4),
                        keyword_score=round(keyword_score, 4),
                        semantic_score=round(semantic_score, 4),
                        exact_match=exact_match,
                        has_active_tasks=has_tasks,
                        recency_factor=round(recency, 3),
                    )
                )

        candidates.sort(key=lambda r: r.score, reverse=True)
        total = len(candidates)
        paginated = candidates[offset : offset + limit]
        classifications = {p.item_id: p.classification for p in passages}
        extractions = {p.item_id: p.extraction for p in passages}

        return {
            "total": total,
            "results": [
                {
                    "item_id": r.item_id,
                    "title": r.title,
                    "passage": r.passage,
                    "item_type": r.item_type,
                    "created_at": r.created_at,
                    "score": r.score,
                    "keyword_score": r.keyword_score,
                    "semantic_score": r.semantic_score,
                    "exact_match": r.exact_match,
                    "has_active_tasks": r.has_active_tasks,
                    "recency_factor": r.recency_factor,
                    "classification": classifications.get(r.item_id),
                    "extraction": extractions.get(r.item_id),
                    **({"relationships": rels_by_item[r.item_id][:4]} if r.item_id in rels_by_item else {}),
                }
                for r in paginated
            ],
            "limit": limit,
            "offset": offset,
        }
