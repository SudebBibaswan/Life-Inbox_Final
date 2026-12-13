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
        *,
        exclude_item_id: Optional[int] = None,
        include_tasks: bool = True,
        use_llm: bool = True,
    ) -> Dict[str, Any]:
        """Analyze input text before saving to categorize decision and detect duplicates, updates, corrections, and conflicts."""
        import app.database as database
        from sqlalchemy import select
        from app.services.duplicate import DuplicateDetectionService

        text = (raw_text or "").strip()
        if not text:
            return {
                "decision": "NEW_INFORMATION",
                "assessment_category": "NEW_INFORMATION",
                "confidence": 1.0,
                "confidence_label": "high",
                "similarity_score": 0.0,
                "is_invalid_date": False,
                "matching_entities": [],
                "matching_dates": [],
                "matching_activities": [],
                "evidence": [],
                "recommended_action": "save_new",
                "llm_used": False,
            }

        # --- STEP 1: DATE VALIDATION ---
        date_val = DateValidationService.validate_date_time_expression(text)
        if not date_val.is_valid and date_val.error_message:
            expr = date_val.original_expression or text
            return {
                "decision": "TASK_OR_REMINDER",
                "assessment_category": "INVALID_DATE",
                "confidence": 1.0,
                "confidence_label": "high",
                "similarity_score": 0.0,
                "is_invalid_date": True,
                "date_error_message": date_val.error_message,
                "extracted_date": expr,
                "warning": date_val.error_message,
                "explanation": date_val.error_message,
                "evidence": [date_val.error_message],
                "recommended_action": "fix_date",
                "llm_used": False,
            }

        # --- STEP 2: EXPLICIT UPDATE COMMAND ("Add an update to my [Project]: [Content]") ---
        explicit_upd = extract_explicit_update(text)
        if explicit_upd:
            proj_name, upd_body = explicit_upd
            proj_tokens = {stem_token(t) for t in tokenize_text(proj_name)}
            with database.SessionLocal() as session:
                q = (
                    select(database.InboxItemRecord)
                    .where(database.InboxItemRecord.owner_user_id == owner_user_id)
                    .order_by(database.InboxItemRecord.id.desc())
                    .limit(200)
                )
                if exclude_item_id is not None:
                    q = q.where(database.InboxItemRecord.id != exclude_item_id)
                user_items = session.scalars(q).all()
                matching_items = []
                for item in user_items:
                    item_title = item.title or (item.raw_text or "").split("\n")[0]
                    item_title_tokens = {stem_token(t) for t in tokenize_text(item_title)}
                    if proj_tokens and (
                        proj_tokens <= item_title_tokens
                        or calculate_jaccard_similarity(proj_tokens, item_title_tokens) >= 0.4
                    ):
                        matching_items.append(item)

                if len(matching_items) == 1:
                    m = matching_items[0]
                    m_title = m.title or (m.raw_text or "").split("\n")[0]
                    return {
                        "decision": "EXISTING_NOTE_UPDATE",
                        "assessment_category": "EXISTING_INFORMATION_UPDATE",
                        "confidence": 0.95,
                        "confidence_label": "high",
                        "similarity_score": 0.95,
                        "is_invalid_date": False,
                        "extracted_date": date_val.resolved_date.isoformat() if date_val.resolved_date else None,
                        "suggested_parent_id": m.id,
                        "suggested_parent_title": m_title,
                        "suggested_parent_snippet": (m.title or m.raw_text or "")[:120],
                        "suggested_update_type": "update",
                        "update_content": upd_body,
                        "explanation": f"Update intended for '{m_title}'.",
                        "evidence": [f"Explicit update targeting '{m_title}'"],
                        "recommended_action": "append_update",
                        "candidate_items": [database._item_to_dict(m)],
                        "matching_entities": [],
                        "matching_dates": [],
                        "matching_activities": [],
                        "llm_used": False,
                    }
                if len(matching_items) > 1:
                    return {
                        "decision": "AMBIGUOUS_INTENT",
                        "assessment_category": "AMBIGUOUS_INTENT",
                        "confidence": 0.8,
                        "confidence_label": "medium",
                        "similarity_score": 0.8,
                        "is_invalid_date": False,
                        "extracted_date": date_val.resolved_date.isoformat() if date_val.resolved_date else None,
                        "explanation": f"Multiple existing notes match '{proj_name}'. Which one would you like to update?",
                        "evidence": [f"Matches {len(matching_items)} notes with '{proj_name}'"],
                        "recommended_action": "choose_target_note",
                        "candidate_items": [database._item_to_dict(m) for m in matching_items[:5]],
                        "matching_entities": [],
                        "matching_dates": [],
                        "matching_activities": [],
                        "llm_used": False,
                    }

        # --- STEP 3: UNIFIED 4-STAGE DUPLICATE / UPDATE / CORRECTION / CONFLICT ANALYSIS ---
        analysis = DuplicateDetectionService.analyze_against_library(
            text,
            owner_user_id,
            exclude_item_id=exclude_item_id,
            include_tasks=include_tasks,
            use_llm=use_llm,
        )

        # Preserve historical TASK_OR_REMINDER classification cue when new info isn't matching an existing record
        if analysis.get("assessment_category") == "NEW_INFORMATION" and any(
            re.search(pat, text, re.IGNORECASE) for pat in (r"\bremind\b", r"\btodo\b", r"\bdue\b")
        ):
            analysis["decision"] = "TASK_OR_REMINDER"

        return analysis
