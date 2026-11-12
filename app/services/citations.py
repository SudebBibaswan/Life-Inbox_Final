"""Citation Validation and No-Answer Guardrails (Guardrails 3 & 4).

Validates that AI-generated citations refer to actual records owned by the authenticated
user, have substantive (non-stopword) textual support, and triggers calibrated no-answer
responses when evidence is insufficient or absent.
"""

from __future__ import annotations

import re
from typing import Any, Dict, List, Optional, Set, Tuple


STOPWORDS = {
    "a", "about", "above", "after", "again", "against", "all", "am", "an", "and",
    "any", "are", "as", "at", "be", "because", "been", "before", "being", "below",
    "between", "both", "but", "by", "could", "did", "do", "does", "doing", "down",
    "during", "each", "few", "for", "from", "further", "had", "has", "have", "having",
    "he", "her", "here", "hers", "herself", "him", "himself", "his", "how", "i",
    "if", "in", "into", "is", "it", "its", "itself", "let", "me", "more", "most",
    "my", "myself", "no", "nor", "not", "of", "off", "on", "once", "only", "or",
    "other", "ought", "our", "ours", "ourselves", "out", "over", "own", "same",
    "she", "should", "so", "some", "such", "than", "that", "the", "their", "theirs",
    "them", "themselves", "then", "there", "these", "they", "this", "those", "through",
    "to", "too", "under", "until", "up", "very", "was", "we", "were", "what",
    "when", "where", "which", "while", "who", "whom", "why", "with", "would", "you",
    "your", "yours", "yourself", "yourselves",
}


def _session():
    import app.database as database
    return database.SessionLocal()


def extract_substantive_tokens(text: str) -> Set[str]:
    """Extract non-stopword alphanumeric tokens of length >= 2."""
    if not text:
        return set()
    tokens = re.findall(r"[a-z0-9']+", text.lower())
    return {t for t in tokens if len(t) >= 2 and t not in STOPWORDS}


def has_substantive_overlap(query: str, evidence: str) -> bool:
    """Accept a real synonym/word-form match without requiring exact spelling."""
    from app.retrieval.meaning import stem, variants

    query_terms = extract_substantive_tokens(query)
    evidence_terms = extract_substantive_tokens(evidence)
    if not query_terms:
        return True
    evidence_stems = {stem(word) for word in evidence_terms}
    for term in query_terms:
        if term in evidence_terms or stem(term) in evidence_stems:
            return True
        if any(candidate in evidence_terms or stem(candidate) in evidence_stems
               for candidate in variants(term)[1:]):
            return True
    return False


class CitationValidationService:
    @classmethod
    def validate_citations(
        cls,
        citations: List[Dict[str, Any]],
        owner_user_id: int,
        question: Optional[str] = None,
        min_substantive_overlap: int = 1,
    ) -> Tuple[List[Dict[str, Any]], List[str]]:
        """Validate citations: checks existence, ownership, and substantive term overlap with question.
        Returns (valid_citations, validation_warnings)."""
        from sqlalchemy import select
        import app.database as database

        if not citations:
            return [], []

        query_substantive = extract_substantive_tokens(question or "")
        item_ids = [c.get("item_id") for c in citations if isinstance(c.get("item_id"), int)]

        if not item_ids:
            return [], ["No valid item IDs found in citations."]

        # Verify items exist and belong to owner_user_id
        with _session() as session:
            valid_items = session.scalars(
                select(database.InboxItemRecord).where(
                    database.InboxItemRecord.id.in_(item_ids),
                    database.InboxItemRecord.owner_user_id == owner_user_id,
                )
            ).all()
            owned_ids = {item.id for item in valid_items}

        validated: List[Dict[str, Any]] = []
        warnings: List[str] = []

        for cite in citations:
            item_id = cite.get("item_id")
            if item_id not in owned_ids:
                warnings.append(f"Citation refers to non-existent or foreign item {item_id}.")
                continue

            # Substantive overlap check if question has substantive tokens
            if query_substantive:
                cite_text = f"{cite.get('title', '')} {cite.get('excerpt', '')}"
                if not has_substantive_overlap(question or "", cite_text):
                    # No substantive overlap: this passage only matched stopwords!
                    warnings.append(
                        f"Citation item {item_id} lacks substantive keyword overlap with question."
                    )
                    continue

            validated.append(cite)

        return validated, warnings

    @classmethod
    def enforce_no_answer_if_unsupported(
        cls,
        payload: Dict[str, Any],
        owner_user_id: int,
        question: str,
    ) -> Dict[str, Any]:
        """Apply citation validation and enforce explicit no-answer fallback if unsupported."""
        citations = payload.get("citations", [])
        if not citations:
            return payload

        valid_citations, warnings = cls.validate_citations(
            citations,
            owner_user_id=owner_user_id,
            question=question,
        )

        if not valid_citations:
            # All citations were invalid, foreign, or lacked substantive overlap!
            return {
                "question": question,
                "answer": "I do not have enough matching information in your inbox to answer that.",
                "confidence": "insufficient",
                "citations": [],
                "answer_kind": "model_generated",
                "mode": payload.get("mode", "extractive_fallback"),
                "validation_warnings": warnings,
            }

        payload["citations"] = valid_citations
        if warnings:
            payload["validation_warnings"] = warnings
        return payload
