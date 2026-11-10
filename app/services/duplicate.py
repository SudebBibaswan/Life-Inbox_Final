"""Duplicate Detection and Warning Guardrail (Guardrail 1).

Detects exact duplicates using normalized SHA-256 hashes and near-duplicates
using token-level Jaccard similarity. Completely user-scoped. Non-blocking.
"""

from __future__ import annotations

import hashlib
import re
import unicodedata
from app.engineering.telemetry import observed
from typing import Any, Dict, List, Optional, Set, Tuple


def _session():
    import app.database as database
    return database.SessionLocal()


def normalize_text_for_hash(text: Optional[str]) -> str:
    """Normalize text consistently for exact duplicate detection without stripping punctuation.
    - Unicode NFKC normalization
    - Line endings to \n
    - Lowercase
    - Horizontal whitespace collapsed
    - Spaces around newlines stripped
    - Repeated newlines collapsed
    - Leading/trailing whitespace stripped
    """
    if not text:
        return ""
    norm = unicodedata.normalize("NFKC", text)
    norm = norm.replace("\r\n", "\n").replace("\r", "\n").lower()
    norm = re.sub(r"[^\S\n]+", " ", norm)
    norm = re.sub(r"\s*\n\s*", "\n", norm)
    norm = re.sub(r"\n+", "\n", norm)
    return norm.strip()


def normalize_text_for_comparison(text: Optional[str]) -> str:
    """Normalize text for exact content hash / comparison."""
    return normalize_text_for_hash(text)


def compute_normalized_hash(text: Optional[str]) -> str:
    """Deterministic SHA-256 hash of normalized text."""
    normalized = normalize_text_for_hash(text)
    if not normalized:
        return ""
    return hashlib.sha256(normalized.encode("utf-8")).hexdigest()


def tokenize_text(text: Optional[str]) -> Set[str]:
    """Extract word tokens from text."""
    if not text:
        return set()
    return set(re.findall(r"\b[\w']+\b", text.lower()))


def calculate_jaccard_similarity(tokens_a: Set[str], tokens_b: Set[str]) -> float:
    """Jaccard similarity between two sets of tokens."""
    if not tokens_a or not tokens_b:
        return 0.0
    intersection = len(tokens_a & tokens_b)
    union = len(tokens_a | tokens_b)
    return intersection / union if union > 0 else 0.0


class DuplicateDetectionService:
    DEFAULT_NOTE_SIMILARITY_THRESHOLD = 0.80
    DEFAULT_TASK_SIMILARITY_THRESHOLD = 0.85

    @classmethod
    @observed("integrity.duplicate.note")
    def check_note_duplicate(
        cls,
        raw_text: str,
        owner_user_id: int,
        threshold: float = DEFAULT_NOTE_SIMILARITY_THRESHOLD,
        exclude_item_id: Optional[int] = None,
    ) -> Dict[str, Any]:
        """Check whether a note is an exact or near duplicate of an existing note owned by owner_user_id."""
        from sqlalchemy import select
        import app.database as database

        if not raw_text or not raw_text.strip():
            return {"is_duplicate": False}

        input_norm = normalize_text_for_hash(raw_text)
        input_hash = compute_normalized_hash(raw_text)
        input_tokens = tokenize_text(raw_text)

        with _session() as session:
            # 1. Exact duplicate check via content_hash where allow_duplicate == 0
            exact_item = None
            if input_hash:
                exact_item = session.scalar(
                    select(database.InboxItemRecord).where(
                        database.InboxItemRecord.owner_user_id == owner_user_id,
                        database.InboxItemRecord.content_hash == input_hash,
                        database.InboxItemRecord.allow_duplicate == 0,
                    ).order_by(database.InboxItemRecord.id.desc())
                )

            if exact_item is not None and (exclude_item_id is None or exact_item.id != exclude_item_id):
                snippet = (exact_item.title or exact_item.raw_text or "")[:120]
                return {
                    "is_duplicate": True,
                    "duplicate_type": "exact",
                    "similarity": 1.0,
                    "matching_item_id": exact_item.id,
                    "matching_item_title": exact_item.title or f"Item {exact_item.id}",
                    "matching_item_snippet": snippet,
                    "matching_item_created_at": exact_item.created_at,
                    "matching_item": database._item_to_dict(exact_item),
                    "warning": "This note already exists in your Life Inbox.",
                }

            # 2. Near-duplicate check via Jaccard token overlap
            if len(input_tokens) >= 3:
                query = select(database.InboxItemRecord).where(
                    database.InboxItemRecord.owner_user_id == owner_user_id,
                )
                if exclude_item_id:
                    query = query.where(database.InboxItemRecord.id != exclude_item_id)

                items = session.scalars(query.order_by(database.InboxItemRecord.id.desc()).limit(200)).all()

                best_match = None
                best_similarity = 0.0

                for item in items:
                    item_text = item.raw_text or item.extracted_text or ""
                    # Fallback exact check for legacy rows
                    item_norm = normalize_text_for_hash(item_text)
                    if item_norm and item_norm == input_norm:
                        snippet = (item.title or item.raw_text or "")[:120]
                        return {
                            "is_duplicate": True,
                            "duplicate_type": "exact",
                            "similarity": 1.0,
                            "matching_item_id": item.id,
                            "matching_item_title": item.title or f"Item {item.id}",
                            "matching_item_snippet": snippet,
                            "matching_item_created_at": item.created_at,
                            "matching_item": database._item_to_dict(item),
                            "warning": "This note already exists in your Life Inbox.",
                        }

                    item_tokens = tokenize_text(item_text)
                    if len(item_tokens) < 3:
                        continue

                    sim = calculate_jaccard_similarity(input_tokens, item_tokens)
                    if sim > best_similarity:
                        best_similarity = sim
                        best_match = item

                if best_similarity >= threshold and best_match is not None:
                    snippet = (best_match.title or best_match.raw_text or "")[:120]
                    return {
                        "is_duplicate": True,
                        "duplicate_type": "near",
                        "similarity": round(best_similarity, 3),
                        "matching_item_id": best_match.id,
                        "matching_item_title": best_match.title or f"Item {best_match.id}",
                        "matching_item_snippet": snippet,
                        "matching_item_created_at": best_match.created_at,
                        "matching_item": database._item_to_dict(best_match),
                        "warning": f'This looks very similar to an existing note: "{snippet}" ({int(best_similarity * 100)}% match).',
                    }

        return {"is_duplicate": False}

    @classmethod
    def check_task_duplicate(
        cls,
        task_text: str,
        owner_user_id: int,
        due_on: Optional[str] = None,
        threshold: float = DEFAULT_TASK_SIMILARITY_THRESHOLD,
        exclude_task_id: Optional[int] = None,
    ) -> Dict[str, Any]:
        """Check whether an active task duplicates an existing active task."""
        from sqlalchemy import select
        import app.database as database

        if not task_text or not task_text.strip():
            return {"is_duplicate": False}

        input_norm = normalize_text_for_hash(task_text)
        input_tokens = tokenize_text(task_text)

        with _session() as session:
            query = select(database.TaskRecord).where(
                database.TaskRecord.owner_user_id == owner_user_id,
                database.TaskRecord.status == database.TASK_OPEN,
            )
            if exclude_task_id:
                query = query.where(database.TaskRecord.id != exclude_task_id)

            active_tasks = session.scalars(query).all()

            for task in active_tasks:
                task_norm = normalize_text_for_hash(task.text)
                if input_norm == task_norm:
                    due_match = (not due_on and not task.due_on) or (due_on and task.due_on and due_on[:10] == task.due_on[:10])
                    if due_match:
                        return {
                            "is_duplicate": True,
                            "duplicate_type": "exact",
                            "similarity": 1.0,
                            "matching_task_id": task.id,
                            "matching_task_text": task.text,
                            "warning": "An active task with this description already exists.",
                        }

                task_tokens = tokenize_text(task.text)
                sim = calculate_jaccard_similarity(input_tokens, task_tokens)
                if sim >= threshold:
                    return {
                        "is_duplicate": True,
                        "duplicate_type": "near",
                        "similarity": round(sim, 3),
                        "matching_task_id": task.id,
                        "matching_task_text": task.text,
                        "warning": "A very similar active task already exists.",
                    }

        return {"is_duplicate": False}
