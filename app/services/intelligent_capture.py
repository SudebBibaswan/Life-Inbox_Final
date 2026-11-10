"""Intelligent Capture Engine.

Unified pipeline for input classification, semantic duplicate detection,
impossible date validation, and contextual note updates.
"""

from __future__ import annotations

import re
import unicodedata
from typing import Any, Dict, List, Optional, Set, Tuple

from app.services.date_validation import DateValidationService
from app.services.duplicate import (
    calculate_jaccard_similarity,
    compute_normalized_hash,
    normalize_text_for_hash,
    tokenize_text,
)


INTENT_BASE_MAP = {
    "watched": "watch",
    "viewed": "watch",
    "saw": "watch",
    "see": "watch",
    "view": "watch",
    "purchase": "buy",
    "purchased": "buy",
    "bought": "buy",
    "called": "call",
    "phoned": "call",
    "phone": "call",
    "ring": "call",
    "rang": "call",
    "completed": "complete",
    "finished": "complete",
    "finish": "complete",
    "start": "start",
    "started": "start",
    "begin": "start",
    "began": "start",
    "commence": "start",
    "commenced": "start",
}

CONVERSATIONAL_PREFIXES = [
    r"^(?:please\s+)?remind\s+me\s+to\s+",
    r"^(?:please\s+)?remember\s+to\s+",
    r"^(?:i\s+)?want\s+to\s+",
    r"^(?:i\s+)?need\s+to\s+",
    r"^(?:i\s+)?plan\s+to\s+",
    r"^(?:i\s+)?have\s+to\s+",
    r"^(?:i\s+)?should\s+",
    r"^(?:don't\s+forget\s+to\s+)",
    r"^(?:todo:\s*)",
    r"^(?:task:\s*)",
    r"^(?:note:\s*)",
]

PAST_TENSE_WORDS = {
    "watched", "called", "bought", "completed", "did", "finished", "spoke",
    "sent", "met", "visited", "interviewed", "conducted", "attended", "reviewed",
    "yesterday", "last week", "earlier", "already", "done"
}

FUTURE_INTENT_WORDS = {
    "watch", "call", "buy", "complete", "do", "finish", "speak", "send",
    "meet", "visit", "interview", "conduct", "attend", "review",
    "tomorrow", "next", "later", "tonight", "remind", "plan"
}

PROGRESS_WORDS = {
    "completed", "finished", "interviewed", "conducted", "tested", "released",
    "stage", "phase", "progress", "update", "milestone", "decided", "results",
    "participating", "interested", "feedback", "drafted", "shipped", "interview"
}

TEMPORAL_FILLERS = {
    "yesterday", "tomorrow", "today", "tonight", "daily", "soon",
    "last", "week", "next", "later", "earlier", "already", "morning",
    "afternoon", "evening", "night", "monday", "tuesday", "wednesday",
    "thursday", "friday", "saturday", "sunday",
    "i", "me", "my", "myself", "we", "us", "our", "you", "your", "he",
    "him", "his", "she", "her", "they", "them", "their", "a", "an", "the"
}

COMMON_TITLE_WORDS = {
    "project", "plan", "note", "stage", "draft", "test", "summary",
    "list", "and", "the", "for", "with", "strategy", "research"
}


def stem_token(word: str) -> str:
    """Stem a single word token (handles plurals and suffixes)."""
    w = word.lower().strip(" '\".,;:!?")
    if len(w) > 3 and w.endswith("ies"):
        return w[:-3] + "y"
    if len(w) > 3 and w.endswith("es"):
        return w[:-2]
    if len(w) > 3 and w.endswith("s") and not w.endswith("ss"):
        return w[:-1]
    return w


def canonical_intent_tokens(text: str) -> Set[str]:
    """Extract set of core intent tokens, mapping base forms and stripping conversational prefixes & temporal words."""
    norm = normalize_text_for_hash(text)
    for pat in CONVERSATIONAL_PREFIXES:
        norm = re.sub(pat, "", norm).strip()
    words = [stem_token(w) for w in re.findall(r"\b[\w']+\b", norm.lower())]
    words = [INTENT_BASE_MAP.get(w, w) for w in words]
    tokens = {w for w in words if w not in TEMPORAL_FILLERS and len(w) > 1}
    return tokens


def extract_explicit_update(text: str) -> Optional[Tuple[str, str]]:
    """Detect phrases like 'Add an update to my [Project]: [Content]' or 'Update [Project]: [Content]'."""
    pat = r"(?:add\s+(?:an\s+)?update\s+to\s+(?:my\s+)?|update\s+)([^:\n]+):\s*(.+)"
    m = re.match(pat, text.strip(), re.IGNORECASE | re.DOTALL)
    if m:
        target_name = m.group(1).strip()
        update_content = m.group(2).strip()
        return target_name, update_content
    return None


class IntelligentCaptureService:
    @classmethod
    def analyze_capture(
        cls,
        raw_text: str,
        owner_user_id: int,
    ) -> Dict[str, Any]:
        """Analyze input text before saving to categorize decision and detect duplicates/updates."""
        import app.database as database
        from sqlalchemy import select

        text = (raw_text or "").strip()
        if not text:
            return {
                "decision": "NEW_INFORMATION",
                "confidence": 1.0,
                "is_invalid_date": False,
            }

        # --- STEP 1: DATE VALIDATION ---
        date_val = DateValidationService.validate_date_time_expression(text)
        if not date_val.is_valid and date_val.error_message:
            expr = date_val.original_expression or text
            return {
                "decision": "TASK_OR_REMINDER",
                "confidence": 1.0,
                "is_invalid_date": True,
                "date_error_message": date_val.error_message,
                "extracted_date": expr,
                "warning": date_val.error_message,
                "explanation": date_val.error_message,
            }

        # --- STEP 2: EXACT DUPLICATE CHECK ---
        input_norm = normalize_text_for_hash(text)
        input_hash = compute_normalized_hash(text)
        input_tokens = tokenize_text(text)
        input_intent_tokens = canonical_intent_tokens(text)

        with database.SessionLocal() as session:
            user_items = session.scalars(
                select(database.InboxItemRecord)
                .where(database.InboxItemRecord.owner_user_id == owner_user_id)
                .order_by(database.InboxItemRecord.id.desc())
                .limit(200)
            ).all()

            # Exact duplicate check via content_hash or exact normalization
            for item in user_items:
                item_text = item.raw_text or item.extracted_text or ""
                item_hash = item.content_hash or compute_normalized_hash(item_text)
                if input_hash and item_hash == input_hash and getattr(item, "allow_duplicate", 0) == 0:
                    return {
                        "decision": "EXACT_DUPLICATE",
                        "confidence": 1.0,
                        "is_invalid_date": False,
                        "suggested_parent_id": item.id,
                        "suggested_parent_title": item.title or (item_text.split("\n")[0][:60] if item_text else f"Item {item.id}"),
                        "suggested_parent_snippet": (item.title or item_text)[:120],
                        "warning": "This note already exists in your Life Inbox.",
                        "candidate_items": [database._item_to_dict(item)],
                    }

            # --- STEP 3: EXPLICIT UPDATE INTENT ---
            explicit_upd = extract_explicit_update(text)
            if explicit_upd:
                proj_name, upd_body = explicit_upd
                proj_tokens = {stem_token(t) for t in tokenize_text(proj_name)}
                matching_items = []
                for item in user_items:
                    item_title = item.title or (item.raw_text or "").split("\n")[0]
                    item_title_tokens = {stem_token(t) for t in tokenize_text(item_title)}
                    if proj_tokens and (proj_tokens <= item_title_tokens or calculate_jaccard_similarity(proj_tokens, item_title_tokens) >= 0.4):
                        matching_items.append(item)

                if len(matching_items) == 1:
                    m = matching_items[0]
                    m_title = m.title or (m.raw_text or "").split("\n")[0]
                    return {
                        "decision": "EXISTING_NOTE_UPDATE",
                        "confidence": 0.95,
                        "is_invalid_date": False,
                        "suggested_parent_id": m.id,
                        "suggested_parent_title": m_title,
                        "suggested_parent_snippet": (m.title or m.raw_text or "")[:120],
                        "update_content": upd_body,
                        "explanation": f"Update intended for '{m_title}'.",
                        "candidate_items": [database._item_to_dict(m)],
                    }
                elif len(matching_items) > 1:
                    return {
                        "decision": "AMBIGUOUS_INTENT",
                        "confidence": 0.8,
                        "is_invalid_date": False,
                        "explanation": f"Multiple existing notes match '{proj_name}'. Which one would you like to update?",
                        "candidate_items": [database._item_to_dict(m) for m in matching_items[:5]],
                    }

            # --- STEP 4: SEMANTIC DUPLICATE VS RELATED-BUT-DISTINCT ---
            for item in user_items:
                item_text = item.raw_text or item.extracted_text or ""
                item_intent_tokens = canonical_intent_tokens(item_text)
                item_title = item.title or item_text.split("\n")[0][:60]

                # Match if intent tokens are non-empty and identical
                if input_intent_tokens and item_intent_tokens and input_intent_tokens == item_intent_tokens:
                    input_words = set(normalize_text_for_hash(text).split())
                    item_words = set(normalize_text_for_hash(item_text).split())

                    is_input_past = bool(input_words & PAST_TENSE_WORDS)
                    is_item_past = bool(item_words & PAST_TENSE_WORDS)
                    is_input_future = bool(input_words & FUTURE_INTENT_WORDS)
                    is_item_future = bool(item_words & FUTURE_INTENT_WORDS)

                    # 1. Past vs Future distinction (e.g. "Watch Doraemon" vs "Watched Doraemon yesterday")
                    if (is_input_past and not is_item_past) or (is_item_past and not is_input_past):
                        return {
                            "decision": "RELATED_BUT_DISTINCT",
                            "confidence": 0.9,
                            "is_invalid_date": False,
                            "suggested_parent_id": item.id,
                            "suggested_parent_title": item_title,
                            "suggested_parent_snippet": (item.title or item_text)[:120],
                            "explanation": "One statement is an intention/task and the other is a completed past event.",
                            "candidate_items": [database._item_to_dict(item)],
                        }

                    # 2. Direction/Role distinction (e.g. "Call Rahul" vs "Rahul called me")
                    if ("called me" in input_norm and "call" in normalize_text_for_hash(item_text)) or \
                       ("called me" in normalize_text_for_hash(item_text) and "call" in input_norm):
                        return {
                            "decision": "RELATED_BUT_DISTINCT",
                            "confidence": 0.9,
                            "is_invalid_date": False,
                            "suggested_parent_id": item.id,
                            "suggested_parent_title": item_title,
                            "suggested_parent_snippet": (item.title or item_text)[:120],
                            "explanation": "Different interaction roles (incoming call vs outgoing call).",
                            "candidate_items": [database._item_to_dict(item)],
                        }

                    # Canonical intent matches without distinct role/tense -> Semantic Duplicate!
                    return {
                        "decision": "SEMANTIC_DUPLICATE",
                        "confidence": 0.95,
                        "is_invalid_date": False,
                        "suggested_parent_id": item.id,
                        "suggested_parent_title": item_title,
                        "suggested_parent_snippet": (item.title or item_text)[:120],
                        "warning": f"This looks like something you've already saved: \"{item_title}\"",
                        "candidate_items": [database._item_to_dict(item)],
                    }

            # --- STEP 5: CONTEXTUAL PROJECT / NOTE UPDATE DETECTION ---
            input_tokens_stemmed = {stem_token(t) for t in input_tokens}
            matching_projects: List[Tuple[int, float, Any, str]] = []

            for item in user_items:
                item_text = item.raw_text or item.extracted_text or ""
                item_title = item.title or item_text.split("\n")[0].strip()
                item_title_tokens = {stem_token(t) for t in tokenize_text(item_title)}
                distinctive_title_tokens = {t for t in item_title_tokens if t not in COMMON_TITLE_WORDS and len(t) > 2}

                if distinctive_title_tokens:
                    overlap = input_tokens_stemmed & distinctive_title_tokens
                    if overlap:
                        overlap_count = len(overlap)
                        score = overlap_count / len(distinctive_title_tokens)
                        matching_projects.append((overlap_count, score, item, item_title))

            if matching_projects:
                matching_projects.sort(key=lambda x: (x[0], x[1]), reverse=True)
                top_count = matching_projects[0][0]
                strong_matches = [m for m in matching_projects if m[0] == top_count and top_count >= 1]

                # If multiple distinct notes match the project context
                if len(strong_matches) > 1 and top_count >= 2:
                    return {
                        "decision": "AMBIGUOUS_INTENT",
                        "confidence": 0.85,
                        "is_invalid_date": False,
                        "explanation": "Multiple existing notes match this context. Which one would you like to update?",
                        "candidate_items": [database._item_to_dict(m[2]) for m in strong_matches[:5]],
                    }
                elif strong_matches and matching_projects[0][1] >= 0.25:
                    best_match_item = strong_matches[0][2]
                    best_match_title = strong_matches[0][3]
                    return {
                        "decision": "EXISTING_NOTE_UPDATE",
                        "confidence": round(matching_projects[0][1], 2),
                        "is_invalid_date": False,
                        "suggested_parent_id": best_match_item.id,
                        "suggested_parent_title": best_match_title,
                        "suggested_parent_snippet": (best_match_item.title or best_match_item.raw_text or "")[:120],
                        "explanation": f"Does this belong to existing note: \"{best_match_title}\"?",
                        "candidate_items": [database._item_to_dict(best_match_item)],
                    }

            # --- STEP 6: DEFAULT CLASSIFICATION ---
            if any(re.search(pat, text, re.IGNORECASE) for pat in [r"\bremind\b", r"\btodo\b", r"\bdue\b"]):
                return {
                    "decision": "TASK_OR_REMINDER",
                    "confidence": 0.9,
                    "is_invalid_date": False,
                }

            return {
                "decision": "NEW_INFORMATION",
                "confidence": 1.0,
                "is_invalid_date": False,
            }
