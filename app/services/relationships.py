"""Unified Relationship Detection, Entity Disambiguation, and Contextual Lifecycle Engine.

Converts saved notes, updates, Feature 1/2 extractions, topics, and tasks into
typed, directional, provenance-grounded relationships scoped strictly to one owner.
"""

from __future__ import annotations

import hashlib
import json
import re
from datetime import datetime, timezone
from typing import Any, Optional

from sqlalchemy import and_, or_, select

RELATION_TYPES = frozenset(
    {
        "USER_PROMISED_TO_PERSON",
        "PERSON_PROMISED_TO_USER",
        "USER_WAITING_FOR_PERSON",
        "PERSON_WAITING_FOR_USER",
        "PERSON_RESPONSIBLE_FOR_ACTION",
        "USER_ASSIGNED_ACTION_TO_PERSON",
        "USER_NEED_TO_FOLLOW_UP_WITH_PERSON",
        "USER_MET_PERSON",
        "USER_WORKING_ON_PROJECT",
        "PERSON_ASSOCIATED_WITH_PROJECT",
        "USER_COLLABORATING_WITH_PERSON",
        "TASK_BELONGS_TO_PROJECT",
        "TASK_DERIVED_FROM_NOTE",
        "TASK_DEPENDS_ON",
        "TASK_BLOCKED_BY_PERSON",
        "DECISION_BELONGS_TO_PROJECT",
        "DECISION_HAS_REASON",
        "DECISION_REJECTED_ALTERNATIVE",
        "DECISION_MADE_BY_PERSON",
        "USER_ATTENDED_EVENT",
        "PERSON_ATTENDED_EVENT",
        "PERSON_INVITED_USER",
        "USER_ACCEPTED_INVITATION",
        "USER_PROPOSED_EVENT",
        "EVENT_RELATED_TO_PROJECT",
        "NOTE_RELATED_TO_PROJECT",
    }
)

RELATION_STATUSES = frozenset(
    {"ACTIVE", "COMPLETED", "RESOLVED", "SUPERSEDED", "CANCELLED", "UNCERTAIN", "INVALIDATED"}
)

PERSON_SPECIFIC_RE = re.compile(r"^[A-Z][a-z'’-]+(?:\s+[A-Z][a-z'’-]+)+$")
PAREN_QUALIFIER_RE = re.compile(r"\(([^)]+)\)|<([^>]+@[^>]+)>|\bfrom\s+[A-Z][a-z]+\b")
EMAIL_RE = re.compile(r"[\w.+-]+@[\w-]+\.[\w.-]+")
UNCERTAINTY_RE = re.compile(
    r"\?|\b(?:maybe|perhaps|might|could we|should we|not sure|whether|undecided|considering|if we|think(?:ing)? about|tentative|option(?:s)?)\b",
    re.I,
)
NAME_TOKEN = r"[A-Z][a-zA-Z'’-]{1,32}(?:\s+[A-Z][a-zA-Z'’-]{1,32}){0,2}"
NOT_PERSON_NAMES = frozenset(
    {
        "i", "we", "you", "they", "he", "she", "it", "the", "a", "an", "this", "that", "these", "those",
        "maybe", "perhaps", "please", "today", "tomorrow", "yesterday", "tonight", "weekend", "morning",
        "evening", "afternoon", "monday", "tuesday", "wednesday", "thursday", "friday", "saturday",
        "sunday", "january", "february", "march", "april", "may", "june", "july", "august", "september",
        "october", "november", "december", "note", "notes", "update", "task", "project", "meeting",
        "subscription", "financial", "market", "proposal", "report", "pricing", "decision", "reason",
        "alternative", "however", "because", "since", "after", "before", "while", "until", "during",
        "also", "still", "already", "received", "finished", "completed", "shared", "sent", "submitted",
        "follow", "waiting", "promised", "agreed", "committed", "decided", "selected", "chose", "went",
        "need", "must", "should", "user", "team", "everyone", "someone", "anyone", "nobody",
    }
)
PROJECT_STOPWORDS = frozenset(
    {"the", "this", "that", "my", "our", "your", "a", "an", "work", "home", "life", "today", "tomorrow", "meeting"}
)
DELIVERY_VERBS_RE = re.compile(
    r"\b(?:shared|sent|delivered|provided|uploaded|submitted|finished|completed|done|received|got)\b",
    re.I,
)
DEPENDENCY_STOPWORDS = frozenset(
    {"the", "a", "an", "to", "for", "of", "on", "with", "is", "are", "was", "will", "be", "can", "not", "today"}
)


def _now() -> str:
    return datetime.now(timezone.utc).isoformat()


def normalize_label(value: str) -> str:
    return re.sub(r"\s+", " ", re.sub(r"[^\w\s@()'-]+", " ", (value or "").casefold())).strip()


def _clean_phrase(value: str) -> str:
    return re.sub(r"\s+", " ", (value or "").strip(" \t\r\n.,;:!?\"'")).strip()


def _valid_person_name(name: str) -> bool:
    cleaned = _clean_phrase(name)
    if not cleaned or len(cleaned) < 2 or cleaned.startswith("["):
        return False
    tokens = [t.strip("()") for t in cleaned.split() if t.strip("()")]
    if not tokens:
        return False
    if all(t.casefold() in NOT_PERSON_NAMES for t in tokens):
        return False
    return tokens[0].casefold() not in NOT_PERSON_NAMES


def _split_people_list(fragment: str) -> list[str]:
    parts = re.split(r"\s*,\s*|\s+\band\b\s+", fragment)
    out = []
    for part in parts:
        cleaned = _clean_phrase(part)
        if not cleaned or cleaned.casefold() in {"i", "me", "we", "us"}:
            continue
        match = re.match(rf"^({NAME_TOKEN})$", cleaned)
        if match and _valid_person_name(match.group(1)):
            out.append(match.group(1))
    return out


def split_sentences(text: str) -> list[str]:
    chunks = []
    for raw_line in (text or "").splitlines():
        line = raw_line.strip()
        if not line:
            continue
        if line.startswith("[Updated"):
            # Keep timestamped update header stripped only as marker when splitting content.
            line = re.sub(r"^\[Updated[^\]]*\]\s*", "", line).strip()
        parts = re.split(r"(?<=[.!?])\s+(?=[A-Z0-9\[])|;\s+", line)
        chunks.extend(p.strip() for p in parts if p.strip())
    return chunks


def _is_specific_person(name: str) -> bool:
    cleaned = _clean_phrase(name)
    if EMAIL_RE.search(cleaned) or PAREN_QUALIFIER_RE.search(cleaned):
        return True
    tokens = [t for t in re.split(r"\s+", cleaned) if t]
    return len(tokens) >= 2 and all(len(t) >= 2 for t in tokens)


def _first_name(name: str) -> str:
    tokens = normalize_label(name).split()
    return tokens[0] if tokens else ""


def resolve_entity_node(
    session,
    owner_id: int,
    entity_type: str,
    display_name: str,
    *,
    item_id: Optional[int] = None,
    topic_id: Optional[int] = None,
    task_id: Optional[int] = None,
    explicit_disambiguated: bool = False,
):
    """Resolve an owner-scoped entity node cleanly without blindly merging first-name people."""
    from app import database as db

    cleaned = _clean_phrase(display_name)[:200] or entity_type.title()
    norm = normalize_label(cleaned)
    now = _now()

    if entity_type == "user":
        canonical_key = "user:self"
        existing = session.scalars(
            select(db.EntityNodeRecord).where(
                db.EntityNodeRecord.owner_user_id == owner_id,
                db.EntityNodeRecord.canonical_key == canonical_key,
            )
        ).first()
        if existing is not None:
            return existing
        node = db.EntityNodeRecord(
            owner_user_id=owner_id,
            entity_type="user",
            display_name="User",
            normalized_name="user",
            canonical_key=canonical_key,
            ambiguity_status="resolved",
            created_at=now,
            updated_at=now,
        )
        session.add(node)
        session.flush()
        return node

    if entity_type == "task" and task_id is not None:
        canonical_key = f"task:{task_id}"
        existing = session.scalars(
            select(db.EntityNodeRecord).where(
                db.EntityNodeRecord.owner_user_id == owner_id,
                db.EntityNodeRecord.canonical_key == canonical_key,
            )
        ).first()
        if existing is not None:
            existing.display_name = cleaned
            existing.normalized_name = norm
            existing.updated_at = now
            return existing
        node = db.EntityNodeRecord(
            owner_user_id=owner_id,
            entity_type="task",
            display_name=cleaned,
            normalized_name=norm,
            canonical_key=canonical_key,
            task_id=task_id,
            item_id=item_id,
            ambiguity_status="resolved",
            created_at=now,
            updated_at=now,
        )
        session.add(node)
        session.flush()
        return node

    if entity_type in {"project", "topic"}:
        topics = session.scalars(
            select(db.TopicRecord).where(
                db.TopicRecord.owner_user_id == owner_id,
                db.TopicRecord.archived == 0,
            )
        ).all()
        matched_topic = None
        if topic_id is not None:
            matched_topic = next((t for t in topics if t.id == topic_id), None)
        if matched_topic is None:
            non_default = [t for t in topics if t.name not in db.DEFAULT_TOPIC_NAMES]
            matched_topic = next((t for t in non_default if normalize_label(t.name) == norm), None)
        canonical_key = f"topic:{matched_topic.id}" if matched_topic else f"project:{norm}"
        existing = session.scalars(
            select(db.EntityNodeRecord).where(
                db.EntityNodeRecord.owner_user_id == owner_id,
                db.EntityNodeRecord.canonical_key == canonical_key,
            )
        ).first()
        if existing is not None:
            if matched_topic and not existing.topic_id:
                existing.topic_id = matched_topic.id
            existing.updated_at = now
            return existing
        node = db.EntityNodeRecord(
            owner_user_id=owner_id,
            entity_type="project",
            display_name=matched_topic.name if matched_topic else cleaned,
            normalized_name=normalize_label(matched_topic.name) if matched_topic else norm,
            canonical_key=canonical_key,
            topic_id=matched_topic.id if matched_topic else None,
            ambiguity_status="resolved",
            created_at=now,
            updated_at=now,
        )
        session.add(node)
        session.flush()
        return node

    if entity_type == "person":
        specific = explicit_disambiguated or _is_specific_person(cleaned)
        if specific:
            canonical_key = f"person:{norm}"
            existing = session.scalars(
                select(db.EntityNodeRecord).where(
                    db.EntityNodeRecord.owner_user_id == owner_id,
                    db.EntityNodeRecord.canonical_key == canonical_key,
                )
            ).first()
            if existing is not None:
                return existing
            node = db.EntityNodeRecord(
                owner_user_id=owner_id,
                entity_type="person",
                display_name=cleaned,
                normalized_name=norm,
                canonical_key=canonical_key,
                ambiguity_status="resolved",
                created_at=now,
                updated_at=now,
            )
            session.add(node)
            session.flush()
            return node

        # First-name-only person mention: DO NOT merge across different notes!
        # Reuse only within the exact same source item so repeat mentions in one note stay unified,
        # while separate notes preserve ambiguity rather than falsely merging two different people.
        existing = session.scalars(
            select(db.EntityNodeRecord).where(
                db.EntityNodeRecord.owner_user_id == owner_id,
                db.EntityNodeRecord.entity_type == "person",
                db.EntityNodeRecord.normalized_name == norm,
                db.EntityNodeRecord.item_id == item_id,
                db.EntityNodeRecord.canonical_key.is_(None),
            )
        ).first()
        if existing is not None:
            return existing
        node = db.EntityNodeRecord(
            owner_user_id=owner_id,
            entity_type="person",
            display_name=cleaned,
            normalized_name=norm,
            canonical_key=None,
            item_id=item_id,
            ambiguity_status="unresolved_identity",
            created_at=now,
            updated_at=now,
        )
        session.add(node)
        session.flush()
        return node

    if entity_type in {"organisation", "resource"}:
        canonical_key = f"{entity_type}:{norm}"
        existing = session.scalars(
            select(db.EntityNodeRecord).where(
                db.EntityNodeRecord.owner_user_id == owner_id,
                db.EntityNodeRecord.canonical_key == canonical_key,
            )
        ).first()
        if existing is not None:
            return existing
        node = db.EntityNodeRecord(
            owner_user_id=owner_id,
            entity_type=entity_type,
            display_name=cleaned,
            normalized_name=norm,
            canonical_key=canonical_key,
            ambiguity_status="resolved",
            created_at=now,
            updated_at=now,
        )
        session.add(node)
        session.flush()
        return node

    # Item-bound concepts: note, decision, action, event, reason, alternative.
    scope_prefix = f"{entity_type}:{item_id or 0}:{norm[:80]}"
    existing = session.scalars(
        select(db.EntityNodeRecord).where(
            db.EntityNodeRecord.owner_user_id == owner_id,
            db.EntityNodeRecord.canonical_key == scope_prefix,
        )
    ).first()
    if existing is not None:
        return existing
    node = db.EntityNodeRecord(
        owner_user_id=owner_id,
        entity_type=entity_type,
        display_name=cleaned,
        normalized_name=norm,
        canonical_key=scope_prefix,
        item_id=item_id,
        ambiguity_status="resolved",
        created_at=now,
        updated_at=now,
    )
    session.add(node)
    session.flush()
    return node


def _known_projects_for_item(session, owner_id: int, text: str) -> list[str]:
    from app import database as db

    found: list[str] = []
    seen: set[str] = set()

    def _add(raw_name: str) -> None:
        cleaned = _clean_phrase(raw_name)
        if not cleaned or len(cleaned) < 2:
            return
        norm = normalize_label(cleaned)
        if not norm or norm in PROJECT_STOPWORDS or norm in seen:
            return
        seen.add(norm)
        found.append(cleaned)

    # 1. Explicit "<Project Name> project" or "for/on the <Project> project"
    for match in re.finditer(
        r"\b([A-Z][A-Za-z0-9'&-]+(?:\s+[A-Z0-9][A-Za-z0-9'&-]+){0,3})\s+project\b",
        text,
    ):
        cand = _clean_phrase(match.group(1))
        # Strip leading verbs/prepositions accidentally caught by title case at start of sentence
        cand = re.sub(r"^(?:The|For|On|About|In|At|With)\s+", "", cand).strip()
        if cand and cand.casefold() not in NOT_PERSON_NAMES:
            _add(cand)

    # 2. Match existing owner custom topics or previously seen project entities verbatim in text.
    custom_topics = session.scalars(
        select(db.TopicRecord.name).where(
            db.TopicRecord.owner_user_id == owner_id,
            db.TopicRecord.archived == 0,
            ~db.TopicRecord.name.in_(db.DEFAULT_TOPIC_NAMES),
        )
    ).all()
    existing_projects = session.scalars(
        select(db.EntityNodeRecord.display_name).where(
            db.EntityNodeRecord.owner_user_id == owner_id,
            db.EntityNodeRecord.entity_type == "project",
        )
    ).all()
    for name in [*custom_topics, *existing_projects]:
        if re.search(rf"(?<!\w){re.escape(name)}(?!\w)", text, re.I):
            _add(name)

    # 3. Match "for/on/at/attended the <Capitalized Project> meeting/pricing/launch"
    for match in re.finditer(
        r"\b(?:for|on|at|in)\s+(?:the\s+)?([A-Z][A-Za-z0-9'&-]+(?:\s+[A-Z0-9][A-Za-z0-9'&-]+){0,2})(?=\s+(?:project|meeting|pricing|launch|workstream|deck|presentation)\b|[.,;!?]|$)"
        r"|\battended\s+(?:the\s+)?([A-Z][A-Za-z0-9'&-]+(?:\s+[A-Z0-9][A-Za-z0-9'&-]+){0,2})\s+meeting\b",
        text,
    ):
        cand = _clean_phrase(match.group(1) or match.group(2) or "")
        if cand and _valid_person_name(cand) and cand.casefold() not in PROJECT_STOPWORDS:
            _add(cand)
    return found


def _sentence_project(sentence: str, projects: list[str]) -> Optional[str]:
    for proj in projects:
        if re.search(rf"(?<!\w){re.escape(proj)}(?!\w)", sentence, re.I):
            return proj
    return None


def extract_rule_candidates(
    text: str,
    *,
    projects: list[str],
    source_item_id: int,
    item_tasks: Optional[list] = None,
) -> list[dict[str, Any]]:
    """Conservative sentence-by-sentence explicit relationship detector."""
    candidates: list[dict[str, Any]] = []
    sentences = split_sentences(text)
    default_project = projects[0] if len(projects) == 1 else None
    last_decision: Optional[str] = None
    last_decision_project: Optional[str] = None

    for proj in projects:
        candidates.append(
            {
                "relation_type": "NOTE_RELATED_TO_PROJECT",
                "source_type": "note",
                "source_label": f"Note #{source_item_id}",
                "target_type": "project",
                "target_label": proj,
                "status": "ACTIVE",
                "basis": "explicit",
                "confidence": 0.9,
                "evidence": text[:280],
                "context_project": proj,
            }
        )

    for sent in sentences:
        uncertain = bool(UNCERTAINTY_RE.search(sent))
        proj = _sentence_project(sent, projects) or default_project

        # Adjacent decision rationale: e.g. "Subscription pricing was selected for Masters Union." followed by
        # "The reason was predictable recurring revenue."
        if last_decision:
            reason_match = re.match(
                r"^(?:the\s+reason\s+(?:was|is)|reason\s*[:\-]|because\s+|due\s+to\s+)(.+)$",
                sent,
                re.I,
            )
            if reason_match:
                reason_text = _clean_phrase(reason_match.group(1))
                if reason_text:
                    candidates.append(
                        {
                            "relation_type": "DECISION_HAS_REASON",
                            "source_type": "decision",
                            "source_label": last_decision,
                            "target_type": "reason",
                            "target_label": reason_text[:220],
                            "status": "UNCERTAIN" if uncertain else "ACTIVE",
                            "basis": "explicit",
                            "confidence": 0.6 if uncertain else 0.92,
                            "evidence": sent,
                            "context_project": proj or last_decision_project,
                        }
                    )
                last_decision = None
                continue

        last_decision = None
        last_decision_project = None

        # A. Tentative / speculative proposed social or group activity ("Maybe Rahul and I should play kabaddi this weekend.")
        prop_m = re.search(
            rf"\b(?:maybe|perhaps|might|should)\s+(?:({NAME_TOKEN})\s+and\s+i|i\s+and\s+({NAME_TOKEN}))\s+(?:should|could|might)?\s*(?:play|meet|go|do|try|visit|catch up|plan)?\s*([^.!?]+)?",
            sent,
            re.I,
        )
        if prop_m and uncertain:
            person = _clean_phrase(prop_m.group(1) or prop_m.group(2) or "")
            activity = _clean_phrase(sent)
            candidates.append(
                {
                    "relation_type": "USER_PROPOSED_EVENT",
                    "source_type": "user",
                    "source_label": "User",
                    "target_type": "event",
                    "target_label": activity[:180],
                    "role": f"tentative with {person}" if _valid_person_name(person) else "tentative",
                    "status": "UNCERTAIN",
                    "basis": "explicit",
                    "confidence": 0.55,
                    "evidence": sent,
                    "context_project": proj,
                }
            )
            if _valid_person_name(person):
                candidates.append(
                    {
                        "relation_type": "USER_COLLABORATING_WITH_PERSON",
                        "source_type": "user",
                        "source_label": "User",
                        "target_type": "person",
                        "target_label": person,
                        "role": "tentative suggestion",
                        "status": "UNCERTAIN",
                        "basis": "explicit",
                        "confidence": 0.52,
                        "evidence": sent,
                        "context_project": proj,
                    }
                )
            continue

        # B. Ambiguous discussion / brainstorming without decisions or commitments
        disc_m = re.search(
            r"\b(?:discussed|brainstormed|talked about|chatted about)\s+([^.!?]+)",
            sent,
            re.I,
        )
        if disc_m and not re.search(r"\b(?:decided|selected|chose|promised|will send|will share|agreed to)\b", sent, re.I):
            lead_people = re.match(r"^([^.!?]+?)\s+(?:discussed|brainstormed|talked|chatted)\b", sent)
            attendees = _split_people_list(lead_people.group(1)) if lead_people else []
            for p_m in re.finditer(rf"\bwith\s+({NAME_TOKEN}(?:,\s*{NAME_TOKEN})*(?:\s+and\s+{NAME_TOKEN})?)", sent):
                attendees.extend(_split_people_list(p_m.group(1)))
            event_label = _clean_phrase(sent)[:160]
            candidates.append(
                {
                    "relation_type": "USER_ATTENDED_EVENT",
                    "source_type": "user",
                    "source_label": "User",
                    "target_type": "event",
                    "target_label": event_label,
                    "role": "discussion",
                    "status": "UNCERTAIN" if "?" in sent else "ACTIVE",
                    "basis": "explicit",
                    "confidence": 0.85,
                    "evidence": sent,
                    "context_project": proj,
                }
            )
            if proj:
                candidates.append(
                    {
                        "relation_type": "EVENT_RELATED_TO_PROJECT",
                        "source_type": "event",
                        "source_label": event_label,
                        "target_type": "project",
                        "target_label": proj,
                        "status": "ACTIVE",
                        "basis": "explicit",
                        "confidence": 0.88,
                        "evidence": sent,
                        "context_project": proj,
                    }
                )
            for person in dict.fromkeys(attendees):
                candidates.append(
                    {
                        "relation_type": "PERSON_ATTENDED_EVENT",
                        "source_type": "person",
                        "source_label": person,
                        "target_type": "event",
                        "target_label": event_label,
                        "role": "participant",
                        "status": "ACTIVE",
                        "basis": "explicit",
                        "confidence": 0.85,
                        "evidence": sent,
                        "context_project": proj,
                    }
                )
            continue

        # C. Multi-person meeting attendance ("Nisha, Rahul, and Dev attended the Masters Union meeting.")
        att_m = re.match(
            r"^(.+?)\s+(?:attended|joined|were\s+(?:at|in))\s+(?:the\s+)?([^.!?]+)$",
            sent,
        )
        if att_m:
            attendees = _split_people_list(att_m.group(1))
            event_label = _clean_phrase(att_m.group(2))[:160]
            if attendees:
                for person in attendees:
                    candidates.append(
                        {
                            "relation_type": "PERSON_ATTENDED_EVENT",
                            "source_type": "person",
                            "source_label": person,
                            "target_type": "event",
                            "target_label": event_label,
                            "role": "attendee",
                            "status": "ACTIVE",
                            "basis": "explicit",
                            "confidence": 0.92,
                            "evidence": sent,
                            "context_project": proj,
                        }
                    )
                if re.search(r"\b(?:i|me|we|us)\b", att_m.group(1), re.I):
                    candidates.append(
                        {
                            "relation_type": "USER_ATTENDED_EVENT",
                            "source_type": "user",
                            "source_label": "User",
                            "target_type": "event",
                            "target_label": event_label,
                            "role": "attendee",
                            "status": "ACTIVE",
                            "basis": "explicit",
                            "confidence": 0.92,
                            "evidence": sent,
                            "context_project": proj,
                        }
                    )
                if proj:
                    candidates.append(
                        {
                            "relation_type": "EVENT_RELATED_TO_PROJECT",
                            "source_type": "event",
                            "source_label": event_label,
                            "target_type": "project",
                            "target_label": proj,
                            "status": "ACTIVE",
                            "basis": "explicit",
                            "confidence": 0.9,
                            "evidence": sent,
                            "context_project": proj,
                        }
                    )
            continue

        # D. Commitments — preserve exact direction!
        u2p = re.search(
            rf"\b(?:i|we)\s+(?:have\s+)?(?:promised|committed(?:\s+to)?|agreed(?:\s+to\s+send|\s+with)?)\s+({NAME_TOKEN})(?:\s+(?:to|(?:that\s+)?(?:i|we)(?:'d|'ll|\s+would|\s+will)?)\s+(.+))?$",
            sent,
            re.I,
        )
        if u2p and _valid_person_name(u2p.group(1)):
            person = _clean_phrase(u2p.group(1))
            detail = _clean_phrase(u2p.group(2) or sent)[:110]
            candidates.append(
                {
                    "relation_type": "USER_PROMISED_TO_PERSON",
                    "source_type": "user",
                    "source_label": "User",
                    "target_type": "person",
                    "target_label": person,
                    "role": detail,
                    "status": "UNCERTAIN" if uncertain else "ACTIVE",
                    "basis": "explicit",
                    "confidence": 0.6 if uncertain else 0.94,
                    "evidence": sent,
                    "context_project": proj,
                }
            )
            if proj:
                candidates.append(
                    {
                        "relation_type": "USER_WORKING_ON_PROJECT",
                        "source_type": "user",
                        "source_label": "User",
                        "target_type": "project",
                        "target_label": proj,
                        "status": "ACTIVE",
                        "basis": "inferred",
                        "confidence": 0.8,
                        "evidence": sent,
                        "context_project": proj,
                    }
                )
            continue

        p2u = re.search(
            rf"^({NAME_TOKEN})\s+(?:promised|agreed|committed)\s+(?:me|us|to\s+me|to\s+us)?\s*(?:to\s+|that\s+\w+\s+will\s+|that\s+they\s+will\s+)?(.+)?$",
            sent,
            re.I,
        )
        if p2u and _valid_person_name(p2u.group(1)):
            person = _clean_phrase(p2u.group(1))
            action = _clean_phrase(p2u.group(2) or "")
            candidates.append(
                {
                    "relation_type": "PERSON_PROMISED_TO_USER",
                    "source_type": "person",
                    "source_label": person,
                    "target_type": "user",
                    "target_label": "User",
                    "role": action[:110] if action else "promised deliverable",
                    "status": "UNCERTAIN" if uncertain else "ACTIVE",
                    "basis": "explicit",
                    "confidence": 0.6 if uncertain else 0.94,
                    "evidence": sent,
                    "context_project": proj,
                }
            )
            if action:
                candidates.append(
                    {
                        "relation_type": "PERSON_RESPONSIBLE_FOR_ACTION",
                        "source_type": "person",
                        "source_label": person,
                        "target_type": "action",
                        "target_label": action[:180],
                        "role": "promised",
                        "status": "UNCERTAIN" if uncertain else "ACTIVE",
                        "basis": "explicit",
                        "confidence": 0.6 if uncertain else 0.92,
                        "evidence": sent,
                        "context_project": proj,
                    }
                )
            continue

        # E. Waiting-for / Follow-up
        w_person = re.search(
            rf"\b(?:i(?:\s+am|'m)?\s+|we(?:\s+are|'re)?\s+)?waiting\s+(?:for|on)\s+({NAME_TOKEN})(?:\s+(?:to|for)\s+(.+))?$",
            sent,
            re.I,
        )
        if w_person and _valid_person_name(w_person.group(1)):
            person = _clean_phrase(w_person.group(1))
            deliverable = _clean_phrase(w_person.group(2) or "")
            candidates.append(
                {
                    "relation_type": "USER_WAITING_FOR_PERSON",
                    "source_type": "user",
                    "source_label": "User",
                    "target_type": "person",
                    "target_label": person,
                    "role": deliverable[:110] if deliverable else "pending response",
                    "status": "UNCERTAIN" if uncertain else "ACTIVE",
                    "basis": "explicit",
                    "confidence": 0.6 if uncertain else 0.94,
                    "evidence": sent,
                    "context_project": proj,
                }
            )
            if deliverable:
                candidates.append(
                    {
                        "relation_type": "PERSON_RESPONSIBLE_FOR_ACTION",
                        "source_type": "person",
                        "source_label": person,
                        "target_type": "action",
                        "target_label": deliverable[:180],
                        "role": "awaited deliverable",
                        "status": "ACTIVE",
                        "basis": "explicit",
                        "confidence": 0.88,
                        "evidence": sent,
                        "context_project": proj,
                    }
                )
            continue

        p_wait_u = re.search(
            rf"^({NAME_TOKEN})\s+(?:is|are)\s+waiting\s+(?:for|on)\s+(?:me|us)(?:\s+(?:for|to)\s+(.+))?$",
            sent,
            re.I,
        )
        if p_wait_u and _valid_person_name(p_wait_u.group(1)):
            person = _clean_phrase(p_wait_u.group(1))
            detail = _clean_phrase(p_wait_u.group(2) or "")
            candidates.append(
                {
                    "relation_type": "PERSON_WAITING_FOR_USER",
                    "source_type": "person",
                    "source_label": person,
                    "target_type": "user",
                    "target_label": "User",
                    "role": detail[:110] if detail else "waiting on user",
                    "status": "ACTIVE",
                    "basis": "explicit",
                    "confidence": 0.93,
                    "evidence": sent,
                    "context_project": proj,
                }
            )
            continue

        follow_m = re.search(
            rf"\b(?:need to\s+|must\s+|remember to\s+|should\s+)?follow\s+up\s+with\s+({NAME_TOKEN})(?:\s+(?:about|on|for)\s+(.+))?$",
            sent,
            re.I,
        )
        if follow_m and _valid_person_name(follow_m.group(1)):
            person = _clean_phrase(follow_m.group(1))
            detail = _clean_phrase(follow_m.group(2) or "")
            candidates.append(
                {
                    "relation_type": "USER_NEED_TO_FOLLOW_UP_WITH_PERSON",
                    "source_type": "user",
                    "source_label": "User",
                    "target_type": "person",
                    "target_label": person,
                    "role": detail[:110] if detail else "follow-up",
                    "status": "UNCERTAIN" if uncertain else "ACTIVE",
                    "basis": "explicit",
                    "confidence": 0.62 if uncertain else 0.9,
                    "evidence": sent,
                    "context_project": proj,
                }
            )

        # F. Person invited / User accepted
        inv_m = re.search(
            rf"^({NAME_TOKEN})\s+(?:invited|asked)\s+(?:me|us)\s+(?:to|for)\s+(.+)$",
            sent,
            re.I,
        )
        if inv_m and _valid_person_name(inv_m.group(1)):
            person = _clean_phrase(inv_m.group(1))
            event = _clean_phrase(inv_m.group(2))
            candidates.append(
                {
                    "relation_type": "PERSON_INVITED_USER",
                    "source_type": "person",
                    "source_label": person,
                    "target_type": "user",
                    "target_label": "User",
                    "role": event[:110],
                    "status": "ACTIVE",
                    "basis": "explicit",
                    "confidence": 0.92,
                    "evidence": sent,
                    "context_project": proj,
                }
            )
            continue

        # G. Task / deliverable dependencies & blockers
        dep_m = re.search(
            r"^(.+?)\s+(?:depend(?:s)?\s+on|is\s+blocked\s+by|requires|waits\s+for)\s+(?:the\s+)?(.+)$",
            sent,
            re.I,
        )
        if dep_m:
            src = _clean_phrase(dep_m.group(1))
            tgt = _clean_phrase(dep_m.group(2))
            if src and tgt and not re.match(r"^(?:it|this|that)\b", src, re.I):
                candidates.append(
                    {
                        "relation_type": "TASK_DEPENDS_ON",
                        "source_type": "task",
                        "source_label": src[:180],
                        "target_type": "resource",
                        "target_label": tgt[:180],
                        "role": "dependency",
                        "status": "ACTIVE",
                        "basis": "explicit",
                        "confidence": 0.92,
                        "evidence": sent,
                        "context_project": proj,
                    }
                )
                if proj:
                    candidates.append(
                        {
                            "relation_type": "TASK_BELONGS_TO_PROJECT",
                            "source_type": "task",
                            "source_label": src[:180],
                            "target_type": "project",
                            "target_label": proj,
                            "status": "ACTIVE",
                            "basis": "inferred" if proj != _sentence_project(sent, projects) else "explicit",
                            "confidence": 0.86,
                            "evidence": sent,
                            "context_project": proj,
                        }
                    )
                continue

        blk_person = re.search(
            rf"\b(?:can(?:not|'t)\s+(?:complete|submit|finish|finalize|send)\s+(.+?))\s+until\s+({NAME_TOKEN})\s+(?:sends|shares|provides|delivers)\s+(?:the\s+)?(.+)$",
            sent,
            re.I,
        )
        if blk_person and _valid_person_name(blk_person.group(2)):
            task_part = _clean_phrase(blk_person.group(1))
            person = _clean_phrase(blk_person.group(2))
            deliverable = _clean_phrase(blk_person.group(3))
            candidates.extend(
                [
                    {
                        "relation_type": "TASK_BLOCKED_BY_PERSON",
                        "source_type": "task",
                        "source_label": task_part[:180],
                        "target_type": "person",
                        "target_label": person,
                        "role": f"awaiting {deliverable}"[:110],
                        "status": "ACTIVE",
                        "basis": "explicit",
                        "confidence": 0.94,
                        "evidence": sent,
                        "context_project": proj,
                    },
                    {
                        "relation_type": "TASK_DEPENDS_ON",
                        "source_type": "task",
                        "source_label": task_part[:180],
                        "target_type": "resource",
                        "target_label": deliverable[:180],
                        "role": "blocker",
                        "status": "ACTIVE",
                        "basis": "explicit",
                        "confidence": 0.93,
                        "evidence": sent,
                        "context_project": proj,
                    },
                    {
                        "relation_type": "USER_WAITING_FOR_PERSON",
                        "source_type": "user",
                        "source_label": "User",
                        "target_type": "person",
                        "target_label": person,
                        "role": deliverable[:110],
                        "status": "ACTIVE",
                        "basis": "explicit",
                        "confidence": 0.9,
                        "evidence": sent,
                        "context_project": proj,
                    },
                ]
            )
            continue

        # H. Explicit person responsibility ("Rahul will send the financial deck.", "Ankit is contributing research.")
        resp_m = re.match(
            rf"^({NAME_TOKEN})\s+(?:will\s+(?:send|share|prepare|submit|handle|lead|review|deliver|present)|is\s+(?:responsible\s+for|handling|leading|contributing|preparing|presenting|working\s+on))\s+(.+)$",
            sent,
        )
        if resp_m and _valid_person_name(resp_m.group(1)):
            person = _clean_phrase(resp_m.group(1))
            rest = _clean_phrase(resp_m.group(2))
            # Check if phrase ends with project context ("... to the Masters Union project" / "... for Masters Union")
            candidates.append(
                {
                    "relation_type": "PERSON_RESPONSIBLE_FOR_ACTION",
                    "source_type": "person",
                    "source_label": person,
                    "target_type": "action",
                    "target_label": rest[:180],
                    "role": "responsible",
                    "status": "UNCERTAIN" if uncertain else "ACTIVE",
                    "basis": "explicit",
                    "confidence": 0.62 if uncertain else 0.93,
                    "evidence": sent,
                    "context_project": proj,
                }
            )
            if proj:
                candidates.append(
                    {
                        "relation_type": "PERSON_ASSOCIATED_WITH_PROJECT",
                        "source_type": "person",
                        "source_label": person,
                        "target_type": "project",
                        "target_label": proj,
                        "role": rest[:90] if re.search(r"\b(?:contributing|presentation|research|marketing|design)\b", rest, re.I) else "contributor",
                        "status": "ACTIVE",
                        "basis": "explicit",
                        "confidence": 0.9,
                        "evidence": sent,
                        "context_project": proj,
                    }
                )
            continue

        # I. Collaboration & Project association ("I am working with Rahul...", "Met with Nisha and Rahul...")
        collab_m = re.search(
            rf"\b(?:i\s+(?:am|'m)?\s+|we\s+)?(?:work(?:ing)?|collaborat(?:e|ing)|partner(?:ing)?|meet(?:ing)?|met)\s+with\s+({NAME_TOKEN}(?:,\s*{NAME_TOKEN})*(?:\s+and\s+{NAME_TOKEN})?)",
            sent,
            re.I,
        )
        if collab_m:
            people = _split_people_list(collab_m.group(1))
            if people:
                rel_type = "USER_MET_PERSON" if re.search(r"\bmet\b", sent, re.I) else "USER_COLLABORATING_WITH_PERSON"
                for person in people:
                    candidates.append(
                        {
                            "relation_type": rel_type,
                            "source_type": "user",
                            "source_label": "User",
                            "target_type": "person",
                            "target_label": person,
                            "role": proj or ("meeting attendee" if rel_type == "USER_MET_PERSON" else "collaborator"),
                            "status": "ACTIVE",
                            "basis": "explicit",
                            "confidence": 0.9,
                            "evidence": sent,
                            "context_project": proj,
                        }
                    )
                    if proj:
                        candidates.append(
                            {
                                "relation_type": "PERSON_ASSOCIATED_WITH_PROJECT",
                                "source_type": "person",
                                "source_label": person,
                                "target_type": "project",
                                "target_label": proj,
                                "role": "collaborator",
                                "status": "ACTIVE",
                                "basis": "explicit",
                                "confidence": 0.9,
                                "evidence": sent,
                                "context_project": proj,
                            }
                        )
                if proj:
                    candidates.append(
                        {
                            "relation_type": "USER_WORKING_ON_PROJECT",
                            "source_type": "user",
                            "source_label": "User",
                            "target_type": "project",
                            "target_label": proj,
                            "status": "ACTIVE",
                            "basis": "explicit",
                            "confidence": 0.9,
                            "evidence": sent,
                            "context_project": proj,
                        }
                    )

        u_proj = re.search(
            r"\b(?:i\s+(?:am|'m)|we\s+(?:are|'re))\s+(?:working|focusing)\s+on\s+(?:the\s+)?([^.!?]+)$",
            sent,
            re.I,
        )
        if u_proj:
            target_proj = proj or _clean_phrase(re.sub(r"\s+project$", "", u_proj.group(1), flags=re.I))
            if target_proj and target_proj.casefold() not in PROJECT_STOPWORDS:
                candidates.append(
                    {
                        "relation_type": "USER_WORKING_ON_PROJECT",
                        "source_type": "user",
                        "source_label": "User",
                        "target_type": "project",
                        "target_label": target_proj[:160],
                        "status": "ACTIVE",
                        "basis": "explicit",
                        "confidence": 0.92,
                        "evidence": sent,
                        "context_project": target_proj,
                    }
                )

        # J. Decisions, Reasons, and Rejected Alternatives
        lead_prefix_m = re.match(r"^(?:for|regarding|on)\s+(?:the\s+)?([^,]{2,60}?),\s+(.+)$", sent, re.I)
        dec_body = lead_prefix_m.group(2) if lead_prefix_m else sent
        if lead_prefix_m and not proj:
            cand_prefix_proj = _clean_phrase(lead_prefix_m.group(1))
            if cand_prefix_proj and cand_prefix_proj.casefold() not in PROJECT_STOPWORDS:
                proj = cand_prefix_proj

        switch_m = re.match(
            r"^(?:(?:we|i)\s+)?switch(?:ed|ing)?\s+from\s+(.+?)\s+to\s+(.+)$",
            dec_body,
            re.I,
        )
        dec_m = re.search(
            r"(?:^(?:(?:we|i)\s+)?(?:decided|selected|chose|picked|went\s+with|switched\s+to)\s+(?:on\s+|to\s+(?:use\s+|go\s+with\s+)?)?(.+)|^(.+?)\s+was\s+(?:selected|chosen|decided)(?:\s+(?:for|on)\s+(.+))?)$",
            dec_body,
            re.I,
        )
        if (switch_m or dec_m) and not uncertain:
            alt_part = None
            if switch_m:
                alt_part = _clean_phrase(switch_m.group(1))
                raw_dec = _clean_phrase(switch_m.group(2))
            else:
                raw_dec = _clean_phrase(dec_m.group(1) or dec_m.group(2) or dec_body)
                if not proj and dec_m.group(3):
                    cand_proj = _clean_phrase(dec_m.group(3))
                    if cand_proj and cand_proj.casefold() not in PROJECT_STOPWORDS:
                        proj = cand_proj
            dec_part = re.sub(r"^(?:to\s+(?:use|adopt|go\s+with)|use)\s+", "", raw_dec, flags=re.I)
            reason_part = None

            reason_split = re.split(r"\s+\b(?:because\s+of|because|since|due\s+to|for\s+the\s+reason)\b\s+", dec_part, maxsplit=1, flags=re.I)
            if len(reason_split) == 2:
                dec_part, reason_part = _clean_phrase(reason_split[0]), _clean_phrase(reason_split[1])

            if not alt_part:
                alt_split = re.split(r"\s+\b(?:instead of|rather than|over)\b\s+", dec_part, maxsplit=1, flags=re.I)
                if len(alt_split) == 2:
                    dec_part, alt_part = _clean_phrase(alt_split[0]), _clean_phrase(alt_split[1])

            decision_label = _clean_phrase(dec_part)[:180] or _clean_phrase(dec_body)[:180]
            last_decision = decision_label
            last_decision_project = proj

            if proj:
                candidates.append(
                    {
                        "relation_type": "DECISION_BELONGS_TO_PROJECT",
                        "source_type": "decision",
                        "source_label": decision_label,
                        "target_type": "project",
                        "target_label": proj,
                        "status": "ACTIVE",
                        "basis": "explicit",
                        "confidence": 0.92,
                        "evidence": sent,
                        "context_project": proj,
                    }
                )
            if reason_part:
                candidates.append(
                    {
                        "relation_type": "DECISION_HAS_REASON",
                        "source_type": "decision",
                        "source_label": decision_label,
                        "target_type": "reason",
                        "target_label": reason_part[:220],
                        "status": "ACTIVE",
                        "basis": "explicit",
                        "confidence": 0.93,
                        "evidence": sent,
                        "context_project": proj,
                    }
                )
            if alt_part:
                candidates.append(
                    {
                        "relation_type": "DECISION_REJECTED_ALTERNATIVE",
                        "source_type": "decision",
                        "source_label": decision_label,
                        "target_type": "alternative",
                        "target_label": alt_part[:180],
                        "status": "ACTIVE",
                        "basis": "explicit",
                        "confidence": 0.9,
                        "evidence": sent,
                        "context_project": proj,
                    }
                )

    return candidates


def _candidates_from_extraction(extracted: dict, *, source_item_id: int, projects: list[str]) -> list[dict[str, Any]]:
    """Convert Feature 2 extracted objects and LLM-emitted relationships into canonical candidate dicts."""
    if not isinstance(extracted, dict):
        return []
    candidates: list[dict[str, Any]] = []
    default_project = projects[0] if len(projects) == 1 else None

    for rel in extracted.get("relationships", []) or []:
        if not isinstance(rel, dict):
            continue
        rtype = rel.get("relation_type")
        if rtype not in RELATION_TYPES:
            continue
        candidates.append(
            {
                "relation_type": rtype,
                "source_type": rel.get("source_type", "user"),
                "source_label": _clean_phrase(rel.get("source_label", "")),
                "target_type": rel.get("target_type", "project"),
                "target_label": _clean_phrase(rel.get("target_label", "")),
                "role": _clean_phrase(rel.get("role") or "") or None,
                "status": rel.get("status", "ACTIVE") if rel.get("status") in RELATION_STATUSES else "ACTIVE",
                "basis": rel.get("basis", "explicit"),
                "confidence": float(rel.get("confidence", 0.85)),
                "evidence": rel.get("evidence", ""),
                "context_project": default_project,
                "method": "llm",
            }
        )

    for dec in extracted.get("decisions", []) or []:
        if not isinstance(dec, dict):
            continue
        desc = _clean_phrase(dec.get("description", ""))[:180]
        if not desc:
            continue
        proj = _clean_phrase(dec.get("context") or "") or default_project
        st = "UNCERTAIN" if dec.get("status") in {"tentative", "suggested", "unresolved", "uncertain"} else "ACTIVE"
        if proj:
            candidates.append(
                {
                    "relation_type": "DECISION_BELONGS_TO_PROJECT",
                    "source_type": "decision",
                    "source_label": desc,
                    "target_type": "project",
                    "target_label": proj,
                    "status": st,
                    "basis": dec.get("basis", "explicit"),
                    "confidence": float(dec.get("confidence", 0.85)),
                    "evidence": dec.get("evidence", ""),
                    "context_project": proj,
                    "method": "extraction_sync",
                }
            )
        if dec.get("reason"):
            candidates.append(
                {
                    "relation_type": "DECISION_HAS_REASON",
                    "source_type": "decision",
                    "source_label": desc,
                    "target_type": "reason",
                    "target_label": _clean_phrase(dec["reason"])[:220],
                    "status": st,
                    "basis": dec.get("basis", "explicit"),
                    "confidence": float(dec.get("confidence", 0.88)),
                    "evidence": dec.get("evidence", ""),
                    "context_project": proj,
                    "method": "extraction_sync",
                }
            )

    for dep in extracted.get("dependencies", []) or []:
        if not isinstance(dep, dict):
            continue
        desc = _clean_phrase(dep.get("description", ""))
        if not desc:
            continue
        proj = _clean_phrase(dep.get("related_project") or "") or default_project
        candidates.append(
            {
                "relation_type": "TASK_DEPENDS_ON",
                "source_type": "task",
                "source_label": desc[:180],
                "target_type": "resource",
                "target_label": _clean_phrase(dep.get("responsible_person") or desc)[:180],
                "role": "dependency",
                "status": "UNCERTAIN" if dep.get("status") == "uncertain" else "ACTIVE",
                "basis": dep.get("basis", "explicit"),
                "confidence": float(dep.get("confidence", 0.85)),
                "evidence": dep.get("evidence", ""),
                "context_project": proj,
                "method": "extraction_sync",
            }
        )

    for pending in extracted.get("pending_responses", []) or []:
        if not isinstance(pending, dict):
            continue
        person = _clean_phrase(pending.get("responsible_person") or pending.get("recipient") or "")
        if _valid_person_name(person):
            candidates.append(
                {
                    "relation_type": "USER_WAITING_FOR_PERSON",
                    "source_type": "user",
                    "source_label": "User",
                    "target_type": "person",
                    "target_label": person,
                    "role": _clean_phrase(pending.get("description", ""))[:110] or "pending response",
                    "status": "ACTIVE",
                    "basis": pending.get("basis", "explicit"),
                    "confidence": float(pending.get("confidence", 0.85)),
                    "evidence": pending.get("evidence", ""),
                    "context_project": _clean_phrase(pending.get("related_project") or "") or default_project,
                    "method": "extraction_sync",
                }
            )

    for comm in extracted.get("commitments", []) or []:
        if not isinstance(comm, dict):
            continue
        desc = _clean_phrase(comm.get("description", ""))
        ev = comm.get("evidence", "")
        resp = _clean_phrase(comm.get("responsible_person") or "")
        recip = _clean_phrase(comm.get("recipient") or "")
        proj = _clean_phrase(comm.get("related_project") or "") or default_project
        if _valid_person_name(recip) and re.search(r"\b(?:i|we)\b", ev, re.I):
            candidates.append(
                {
                    "relation_type": "USER_PROMISED_TO_PERSON",
                    "source_type": "user",
                    "source_label": "User",
                    "target_type": "person",
                    "target_label": recip,
                    "role": desc[:110],
                    "status": "UNCERTAIN" if comm.get("status") in {"tentative", "uncertain"} else "ACTIVE",
                    "basis": comm.get("basis", "explicit"),
                    "confidence": float(comm.get("confidence", 0.88)),
                    "evidence": ev,
                    "context_project": proj,
                    "method": "extraction_sync",
                }
            )
        elif _valid_person_name(resp):
            candidates.append(
                {
                    "relation_type": "PERSON_PROMISED_TO_USER",
                    "source_type": "person",
                    "source_label": resp,
                    "target_type": "user",
                    "target_label": "User",
                    "role": desc[:110],
                    "status": "UNCERTAIN" if comm.get("status") in {"tentative", "uncertain"} else "ACTIVE",
                    "basis": comm.get("basis", "explicit"),
                    "confidence": float(comm.get("confidence", 0.88)),
                    "evidence": ev,
                    "context_project": proj,
                    "method": "extraction_sync",
                }
            )

    return candidates


def _content_tokens(text: str) -> set[str]:
    return {
        tok
        for tok in re.findall(r"[a-z0-9]{3,}", (text or "").casefold())
        if tok not in DEPENDENCY_STOPWORDS and tok not in NOT_PERSON_NAMES
    }


def _record_history(
    session,
    rel,
    prev_status: Optional[str],
    new_status: str,
    reason: str,
    *,
    triggered_item_id: Optional[int] = None,
    triggered_update_id: Optional[int] = None,
    evidence: Optional[str] = None,
) -> None:
    from app import database as db

    session.add(
        db.RelationshipHistoryRecord(
            owner_user_id=rel.owner_user_id,
            relationship_id=rel.id,
            previous_status=prev_status,
            new_status=new_status,
            reason=reason[:240],
            triggered_by_item_id=triggered_item_id,
            triggered_by_update_id=triggered_update_id,
            evidence_excerpt=(evidence or "")[:300] or None,
            created_at=_now(),
        )
    )


def _apply_cross_note_lifecycle(
    session,
    owner_id: int,
    item_id: int,
    full_text: str,
    active_rels: list,
    updates: Optional[list] = None,
) -> None:
    """Resolve open waiting-for / blocker / dependency links & detect superseded decisions chronologically."""
    from app import database as db

    # 0. Same-item resolution / correction updates attached via contextual updates
    if updates:
        for upd in updates:
            u_text = (getattr(upd, "content", None) or "").strip()
            u_type = (getattr(upd, "update_type", None) or "update").lower()
            if not u_text:
                continue
            if DELIVERY_VERBS_RE.search(u_text) or u_type in {"status_update", "correction"}:
                u_toks = _content_tokens(u_text)
                for same_rel in active_rels:
                    if same_rel.status != "ACTIVE":
                        continue
                    if same_rel.relation_type in {
                        "USER_WAITING_FOR_PERSON",
                        "PERSON_PROMISED_TO_USER",
                        "TASK_BLOCKED_BY_PERSON",
                    } and (DELIVERY_VERBS_RE.search(u_text) or re.search(r"\b(?:received|shared|sent|completed|done|confirmed|arrived)\b", u_text, re.I)):
                        person_name = (
                            same_rel.target_label
                            if same_rel.relation_type in {"USER_WAITING_FOR_PERSON", "TASK_BLOCKED_BY_PERSON"}
                            else same_rel.source_label
                        )
                        person_match = bool(
                            person_name
                            and re.search(rf"(?<!\w){re.escape(_first_name(person_name))}(?!\w)", u_text, re.I)
                        )
                        detail_tokens = _content_tokens(same_rel.role or same_rel.target_label or "")
                        if person_match and (len(u_toks & detail_tokens) >= 1 or not detail_tokens):
                            prev = same_rel.status
                            same_rel.status = "RESOLVED"
                            same_rel.resolved_by_item_id = item_id
                            same_rel.updated_at = _now()
                            _record_history(
                                session,
                                same_rel,
                                prev,
                                "RESOLVED",
                                f"Resolved by contextual update #{getattr(upd, 'id', '')}",
                                triggered_item_id=item_id,
                                evidence=u_text[:300],
                            )
            if u_type in {"correction", "conflict_resolution"} or re.search(
                r"\b(?:switch(?:ed|ing)?|changed|replac(?:ed|ing)|instead of|correction|updated decision)\b",
                u_text,
                re.I,
            ):
                upd_toks = _content_tokens(u_text)
                dec_rels = [r for r in active_rels if r.relation_type.startswith("DECISION_") and r.status == "ACTIVE"]
                for r in dec_rels:
                    r_toks = _content_tokens(r.source_label)
                    # If the update does not reaffirm this decision while modifying/correcting the note's decision
                    if r_toks and not (r_toks <= upd_toks) and r.evidence_excerpt and r.evidence_excerpt[:40] not in u_text:
                        newer = next(
                            (n for n in dec_rels if n.id != r.id and (_content_tokens(n.source_label) & upd_toks)),
                            None,
                        )
                        if newer is not None:
                            prev = r.status
                            r.status = "SUPERSEDED"
                            r.superseded_by_id = newer.id
                            r.updated_at = _now()
                            _record_history(
                                session,
                                r,
                                prev,
                                "SUPERSEDED",
                                f"Superseded by correction/update #{getattr(upd, 'id', '')}",
                                triggered_item_id=item_id,
                                evidence=u_text[:300],
                            )

    sentences = split_sentences(full_text)
    prior_active = session.scalars(
        select(db.RelationshipRecord).where(
            db.RelationshipRecord.owner_user_id == owner_id,
            db.RelationshipRecord.source_item_id != item_id,
            db.RelationshipRecord.is_stale == 0,
            db.RelationshipRecord.dismissed == 0,
            db.RelationshipRecord.status == "ACTIVE",
        )
    ).all()
    if not prior_active:
        return

    for sent in sentences:
        if UNCERTAINTY_RE.search(sent):
            continue
        # 1. Resolution of pending deliverables / promises / dependencies
        if DELIVERY_VERBS_RE.search(sent):
            sent_tokens = _content_tokens(sent)
            for old_rel in prior_active:
                if old_rel.status != "ACTIVE":
                    continue
                if old_rel.relation_type in {
                    "USER_WAITING_FOR_PERSON",
                    "PERSON_PROMISED_TO_USER",
                    "TASK_BLOCKED_BY_PERSON",
                    "PERSON_RESPONSIBLE_FOR_ACTION",
                }:
                    person_name = (
                        old_rel.target_label
                        if old_rel.relation_type in {"USER_WAITING_FOR_PERSON", "TASK_BLOCKED_BY_PERSON"}
                        else old_rel.source_label
                    )
                    detail_tokens = _content_tokens(old_rel.role or old_rel.target_label or "")
                    person_match = bool(
                        person_name
                        and re.search(rf"(?<!\w){re.escape(_first_name(person_name))}(?!\w)", sent, re.I)
                    )
                    overlap = len(sent_tokens & detail_tokens)
                    if person_match and (overlap >= 1 or not detail_tokens):
                        prev = old_rel.status
                        old_rel.status = "RESOLVED"
                        old_rel.resolved_by_item_id = item_id
                        old_rel.updated_at = _now()
                        _record_history(
                            session,
                            old_rel,
                            prev,
                            "RESOLVED",
                            f"Resolved by newer note #{item_id}",
                            triggered_item_id=item_id,
                            evidence=sent,
                        )
                elif old_rel.relation_type == "TASK_DEPENDS_ON":
                    target_tokens = _content_tokens(old_rel.target_label)
                    overlap = len(sent_tokens & target_tokens)
                    if overlap >= max(1, min(2, len(target_tokens))):
                        # Check that delivery specifically completed the dependency (not another blocker statement)
                        if not re.search(r"\b(?:depend|blocked|until|waiting)\b", sent, re.I):
                            prev = old_rel.status
                            old_rel.status = "RESOLVED"
                            old_rel.resolved_by_item_id = item_id
                            old_rel.updated_at = _now()
                            _record_history(
                                session,
                                old_rel,
                                prev,
                                "RESOLVED",
                                f"Dependency satisfied by newer note #{item_id}",
                                triggered_item_id=item_id,
                                evidence=sent,
                            )

    # 2. Decision superseding when newer note explicitly replaces/changes decision on same project or rejected alternative
    change_cue = bool(
        re.search(r"\b(?:switch(?:ed|ing)?|changed|replac(?:ed|ing)|moved away|instead of|updated decision)\b", full_text, re.I)
    )
    if change_cue:
        new_proj_decisions = [r for r in active_rels if r.relation_type == "DECISION_BELONGS_TO_PROJECT" and r.status == "ACTIVE"]
        rejected_alts = [r for r in active_rels if r.relation_type == "DECISION_REJECTED_ALTERNATIVE" and r.status == "ACTIVE"]
        superseded_keys: list[tuple[int, str, Any]] = []
        for old_rel in prior_active:
            if old_rel.status != "ACTIVE" or not old_rel.relation_type.startswith("DECISION_"):
                continue
            by_rel = next(
                (
                    nr
                    for nr in new_proj_decisions
                    if old_rel.relation_type == "DECISION_BELONGS_TO_PROJECT"
                    and normalize_label(old_rel.target_label) == normalize_label(nr.target_label)
                    and normalize_label(old_rel.source_label) != normalize_label(nr.source_label)
                ),
                None,
            )
            if by_rel is None:
                old_toks = _content_tokens(old_rel.source_label)
                by_rel = next(
                    (
                        nr
                        for nr in rejected_alts
                        if len(old_toks & _content_tokens(nr.target_label)) >= max(1, len(_content_tokens(nr.target_label)))
                    ),
                    None,
                )
            if by_rel is not None:
                prev = old_rel.status
                old_rel.status = "SUPERSEDED"
                old_rel.superseded_by_id = by_rel.id
                old_rel.updated_at = _now()
                _record_history(
                    session,
                    old_rel,
                    prev,
                    "SUPERSEDED",
                    f"Superseded by newer decision in note #{item_id}",
                    triggered_item_id=item_id,
                    evidence=by_rel.evidence_excerpt,
                )
                superseded_keys.append((old_rel.source_item_id or 0, normalize_label(old_rel.source_label), by_rel))
        for src_id, dec_norm, by_rel in superseded_keys:
            for sib in prior_active:
                if (
                    sib.status == "ACTIVE"
                    and sib.relation_type.startswith("DECISION_")
                    and (sib.source_item_id or 0) == src_id
                    and normalize_label(sib.source_label) == dec_norm
                ):
                    prev = sib.status
                    sib.status = "SUPERSEDED"
                    sib.superseded_by_id = by_rel.id
                    sib.updated_at = _now()
                    _record_history(
                        session,
                        sib,
                        prev,
                        "SUPERSEDED",
                        f"Superseded by newer decision in note #{item_id}",
                        triggered_item_id=item_id,
                        evidence=by_rel.evidence_excerpt,
                    )


def _relation_key(
    owner_id: int,
    relation_type: str,
    src_type: str,
    src_label: str,
    tgt_type: str,
    tgt_label: str,
    source_item_id: Optional[int],
    source_task_id: Optional[int] = None,
) -> str:
    raw = "|".join(
        [
            str(owner_id),
            relation_type,
            src_type,
            normalize_label(src_label),
            tgt_type,
            normalize_label(tgt_label),
            str(source_item_id or 0),
            str(source_task_id or 0),
        ]
    )
    return hashlib.sha256(raw.encode("utf-8")).hexdigest()[:40]


def sync_item_relationships(
    session,
    item,
    *,
    extracted_data: Optional[dict] = None,
    updates: Optional[list] = None,
    source_version: Optional[str] = None,
    provider: Optional[str] = None,
    model: Optional[str] = None,
    allow_rules_fallback: bool = True,
) -> list:
    """Synchronize owner-scoped entities, semantic relationships, tasks, and cross-note transitions for one item."""
    from app import database as db
    from app.services.classification import _updates as load_updates, source as compute_source

    if item is None:
        return []
    owner_id = item.owner_user_id
    if updates is None:
        updates = load_updates(session, item.id)
    text, current_version = compute_source(item, updates)
    version = source_version or current_version
    if not text.strip():
        return []

    projects = _known_projects_for_item(session, owner_id, text)
    if isinstance(extracted_data, dict):
        for p in extracted_data.get("projects", []) or []:
            if isinstance(p, dict) and p.get("name"):
                name = _clean_phrase(p["name"])
                if name and normalize_label(name) not in {normalize_label(x) for x in projects}:
                    projects.append(name)

    linked_tasks = session.scalars(
        select(db.TaskRecord)
        .join(db.TaskSourceItemRecord, db.TaskSourceItemRecord.task_id == db.TaskRecord.id)
        .where(
            db.TaskSourceItemRecord.item_id == item.id,
            db.TaskRecord.owner_user_id == owner_id,
        )
    ).all()

    candidates: list[dict[str, Any]] = []
    if extracted_data:
        candidates.extend(_candidates_from_extraction(extracted_data, source_item_id=item.id, projects=projects))
    if allow_rules_fallback:
        rule_cands = extract_rule_candidates(
            text, projects=projects, source_item_id=item.id, item_tasks=linked_tasks
        )
        candidates.extend(rule_cands)

    # Link tasks derived from this note + connect tasks to detected projects cleanly
    default_proj = projects[0] if projects else None
    for task in linked_tasks:
        task_status = "COMPLETED" if task.status == db.TASK_COMPLETED else ("CANCELLED" if task.status == db.TASK_DISMISSED else "ACTIVE")
        candidates.append(
            {
                "relation_type": "TASK_DERIVED_FROM_NOTE",
                "source_type": "task",
                "source_label": task.text[:180],
                "target_type": "note",
                "target_label": f"Note #{item.id}",
                "status": task_status,
                "basis": "explicit",
                "confidence": 1.0,
                "evidence": text[:240],
                "source_task_id": task.id,
                "context_project": default_proj,
                "method": "rules",
            }
        )
        if default_proj:
            candidates.append(
                {
                    "relation_type": "TASK_BELONGS_TO_PROJECT",
                    "source_type": "task",
                    "source_label": task.text[:180],
                    "target_type": "project",
                    "target_label": default_proj,
                    "status": task_status,
                    "basis": "explicit",
                    "confidence": 0.92,
                    "evidence": text[:240],
                    "source_task_id": task.id,
                    "context_project": default_proj,
                    "method": "rules",
                }
            )

    # Deduplicate candidates within this run (preferring llm/explicit > inferred/rules)
    by_key: dict[str, dict[str, Any]] = {}
    for cand in candidates:
        rtype = cand.get("relation_type")
        src_label = _clean_phrase(cand.get("source_label", ""))
        tgt_label = _clean_phrase(cand.get("target_label", ""))
        if rtype not in RELATION_TYPES or not src_label or not tgt_label:
            continue
        rkey = _relation_key(
            owner_id,
            rtype,
            cand["source_type"],
            src_label,
            cand["target_type"],
            tgt_label,
            item.id,
            cand.get("source_task_id"),
        )
        prev = by_key.get(rkey)
        if prev is None or (cand.get("method") == "llm" and prev.get("method") != "llm"):
            cand["relation_key"] = rkey
            by_key[rkey] = cand

    now = _now()
    existing_for_item = session.scalars(
        select(db.RelationshipRecord).where(
            db.RelationshipRecord.owner_user_id == owner_id,
            db.RelationshipRecord.source_item_id == item.id,
        )
    ).all()
    existing_by_key = {row.relation_key: row for row in existing_for_item}

    active_rows = []
    for rkey, cand in by_key.items():
        src_node = resolve_entity_node(
            session,
            owner_id,
            cand["source_type"],
            cand["source_label"],
            item_id=item.id,
            task_id=cand.get("source_task_id"),
        )
        tgt_node = resolve_entity_node(
            session,
            owner_id,
            cand["target_type"],
            cand["target_label"],
            item_id=item.id,
            task_id=cand.get("target_task_id"),
        )
        ctx_proj_node = (
            resolve_entity_node(session, owner_id, "project", cand["context_project"], item_id=item.id)
            if cand.get("context_project")
            else None
        )
        existing = existing_by_key.get(rkey)
        if existing is not None:
            if existing.user_corrected or existing.dismissed:
                existing.source_version = version
                existing.is_stale = 0
                active_rows.append(existing)
                continue
            prev_status = existing.status
            new_status = cand.get("status", "ACTIVE")
            # Preserve RESOLVED/COMPLETED/SUPERSEDED transitions already achieved by newer notes!
            if prev_status in {"RESOLVED", "SUPERSEDED", "COMPLETED"} and existing.resolved_by_item_id:
                new_status = prev_status
            existing.source_entity_id = src_node.id
            existing.target_entity_id = tgt_node.id
            existing.context_project_entity_id = ctx_proj_node.id if ctx_proj_node else None
            existing.role = cand.get("role")
            existing.evidence_excerpt = (cand.get("evidence") or "")[:400]
            existing.confidence = float(cand.get("confidence", 0.8))
            existing.basis = cand.get("basis", "explicit")
            existing.extraction_method = cand.get("method") or ("llm" if extracted_data else "rules")
            existing.provider = provider or existing.provider
            existing.model = model or existing.model
            existing.source_version = version
            existing.status = new_status
            existing.is_stale = 0
            existing.updated_at = now
            if prev_status != new_status:
                _record_history(
                    session,
                    existing,
                    prev_status,
                    new_status,
                    "Updated during capture reprocessing",
                    triggered_item_id=item.id,
                    evidence=cand.get("evidence"),
                )
            active_rows.append(existing)
            continue

        new_rel = db.RelationshipRecord(
            owner_user_id=owner_id,
            relation_key=rkey,
            relation_type=cand["relation_type"],
            source_entity_id=src_node.id,
            source_entity_type=cand["source_type"],
            source_label=cand["source_label"][:200],
            target_entity_id=tgt_node.id,
            target_entity_type=cand["target_type"],
            target_label=cand["target_label"][:240],
            role=cand.get("role"),
            context_project_entity_id=ctx_proj_node.id if ctx_proj_node else None,
            source_item_id=item.id,
            source_task_id=cand.get("source_task_id"),
            source_version=version,
            evidence_excerpt=(cand.get("evidence") or "")[:400],
            confidence=float(cand.get("confidence", 0.8)),
            basis=cand.get("basis", "explicit"),
            extraction_method=cand.get("method") or ("llm" if extracted_data else "rules"),
            provider=provider,
            model=model,
            status=cand.get("status", "ACTIVE"),
            is_stale=0,
            created_at=now,
            updated_at=now,
        )
        session.add(new_rel)
        session.flush()
        _record_history(
            session,
            new_rel,
            None,
            new_rel.status,
            "Detected from saved note",
            triggered_item_id=item.id,
            evidence=cand.get("evidence"),
        )
        active_rows.append(new_rel)

    # Invalidate auto-derived relationships from previous versions of THIS edited note that are no longer supported!
    for row in existing_for_item:
        if row.relation_key not in by_key and not row.user_corrected and not row.dismissed:
            if row.status != "INVALIDATED" or row.is_stale == 0:
                prev = row.status
                row.status = "INVALIDATED"
                row.is_stale = 1
                row.updated_at = now
                _record_history(
                    session,
                    row,
                    prev,
                    "INVALIDATED",
                    "Source note was modified and no longer supports this relationship",
                    triggered_item_id=item.id,
                )

    session.flush()
    _apply_cross_note_lifecycle(session, owner_id, item.id, text, active_rows, updates=updates)
    return active_rows


def sync_item_relationships_by_id(item_id: int, owner_user_id: int) -> None:
    """Own-session helper safe to call after commits or edits."""
    from app import database as db

    with db.SessionLocal() as session:
        item = db._owned_item(session, item_id, owner_user_id)
        if item is None:
            return
        sync_item_relationships(session, item)
        session.commit()


def sync_task_relationship_status(session, owner_user_id: int, task_id: int, new_task_status: str) -> None:
    """Keep task relationships aligned with task completion/reopening without losing history."""
    from app import database as db

    target_status = (
        "COMPLETED"
        if new_task_status == db.TASK_COMPLETED
        else ("CANCELLED" if new_task_status == db.TASK_DISMISSED else "ACTIVE")
    )
    rows = session.scalars(
        select(db.RelationshipRecord).where(
            db.RelationshipRecord.owner_user_id == owner_user_id,
            db.RelationshipRecord.source_task_id == task_id,
            db.RelationshipRecord.is_stale == 0,
            db.RelationshipRecord.status != "INVALIDATED",
        )
    ).all()
    now = _now()
    for rel in rows:
        if rel.status != target_status:
            prev = rel.status
            rel.status = target_status
            rel.updated_at = now
            _record_history(
                session,
                rel,
                prev,
                target_status,
                f"Task status changed to {new_task_status}",
            )


def invalidate_relationships_for_deleted_item(session, owner_user_id: int, item_id: int) -> None:
    """Invalidate derived relationships exclusively backed by a deleted note without retaining deleted quotes."""
    from app import database as db

    now = _now()
    owned_rels = session.scalars(
        select(db.RelationshipRecord).where(
            db.RelationshipRecord.owner_user_id == owner_user_id,
            db.RelationshipRecord.source_item_id == item_id,
        )
    ).all()
    for rel in owned_rels:
        prev = rel.status
        rel.status = "INVALIDATED"
        rel.is_stale = 1
        rel.evidence_excerpt = ""
        rel.source_item_id = None
        rel.updated_at = now
        if prev != "INVALIDATED":
            _record_history(
                session,
                rel,
                prev,
                "INVALIDATED",
                "Source note was deleted",
                evidence=None,
            )

    # Restore relationships that had been resolved ONLY by the now-deleted note.
    resolved_by = session.scalars(
        select(db.RelationshipRecord).where(
            db.RelationshipRecord.owner_user_id == owner_user_id,
            db.RelationshipRecord.resolved_by_item_id == item_id,
        )
    ).all()
    for rel in resolved_by:
        prev = rel.status
        rel.resolved_by_item_id = None
        if prev == "RESOLVED":
            rel.status = "ACTIVE"
            rel.updated_at = now
            _record_history(
                session,
                rel,
                prev,
                "ACTIVE",
                "Resolving note was deleted",
            )

    # Clean up item-bound entity nodes no longer referenced by any active relationship.
    candidate_nodes = session.scalars(
        select(db.EntityNodeRecord).where(
            db.EntityNodeRecord.owner_user_id == owner_user_id,
            db.EntityNodeRecord.item_id == item_id,
        )
    ).all()
    for node in candidate_nodes:
        still_used = session.scalars(
            select(db.RelationshipRecord.id).where(
                db.RelationshipRecord.owner_user_id == owner_user_id,
                db.RelationshipRecord.status != "INVALIDATED",
                or_(
                    db.RelationshipRecord.source_entity_id == node.id,
                    db.RelationshipRecord.target_entity_id == node.id,
                ),
            ).limit(1)
        ).first()
        if still_used is None:
            session.delete(node)


def _serialize_relationship(session, rel, *, include_history: bool = False) -> dict:
    from app import database as db

    src_node = session.get(db.EntityNodeRecord, rel.source_entity_id) if rel.source_entity_id else None
    tgt_node = session.get(db.EntityNodeRecord, rel.target_entity_id) if rel.target_entity_id else None
    proj_node = (
        session.get(db.EntityNodeRecord, rel.context_project_entity_id)
        if rel.context_project_entity_id
        else None
    )
    src_item = session.get(db.InboxItemRecord, rel.source_item_id) if rel.source_item_id else None
    history_rows = []
    if include_history:
        rows = session.scalars(
            select(db.RelationshipHistoryRecord)
            .where(
                db.RelationshipHistoryRecord.owner_user_id == rel.owner_user_id,
                db.RelationshipHistoryRecord.relationship_id == rel.id,
            )
            .order_by(db.RelationshipHistoryRecord.created_at.asc(), db.RelationshipHistoryRecord.id.asc())
        ).all()
        history_rows = [
            {
                "id": h.id,
                "previous_status": h.previous_status,
                "new_status": h.new_status,
                "reason": h.reason,
                "triggered_by_item_id": h.triggered_by_item_id,
                "triggered_by_update_id": h.triggered_by_update_id,
                "evidence_excerpt": h.evidence_excerpt,
                "created_at": h.created_at,
            }
            for h in rows
        ]
    return {
        "id": rel.id,
        "relation_type": rel.relation_type,
        "source_entity_id": rel.source_entity_id,
        "source_entity_type": rel.source_entity_type,
        "source_label": rel.source_label,
        "target_entity_id": rel.target_entity_id,
        "target_entity_type": rel.target_entity_type,
        "target_label": rel.target_label,
        "role": rel.role,
        "context_project_entity_id": rel.context_project_entity_id,
        "context_project_name": proj_node.display_name if proj_node else None,
        "source_item_id": rel.source_item_id,
        "source_item_title": db._source_label(src_item) if src_item else None,
        "source_update_id": rel.source_update_id,
        "target_item_id": rel.target_item_id,
        "source_task_id": rel.source_task_id,
        "target_task_id": rel.target_task_id,
        "evidence_excerpt": rel.evidence_excerpt,
        "confidence": rel.confidence,
        "basis": rel.basis,
        "extraction_method": rel.extraction_method,
        "status": rel.status,
        "is_stale": bool(rel.is_stale),
        "user_corrected": bool(rel.user_corrected),
        "user_confirmed": bool(rel.user_confirmed),
        "dismissed": bool(rel.dismissed),
        "superseded_by_id": rel.superseded_by_id,
        "resolved_by_item_id": rel.resolved_by_item_id,
        "source_ambiguity": src_node.ambiguity_status if src_node else None,
        "target_ambiguity": tgt_node.ambiguity_status if tgt_node else None,
        "created_at": rel.created_at,
        "updated_at": rel.updated_at,
        "history": history_rows,
    }


def _active_rel_filter(db, owner_id: int, *, include_stale: bool = False, include_dismissed: bool = False):
    clauses = [
        db.RelationshipRecord.owner_user_id == owner_id,
        db.RelationshipRecord.status != "INVALIDATED",
    ]
    if not include_stale:
        clauses.append(db.RelationshipRecord.is_stale == 0)
    if not include_dismissed:
        clauses.append(db.RelationshipRecord.dismissed == 0)
    return clauses


def get_item_relationships_in_session(
    session,
    owner_id: int,
    item_id: int,
    *,
    include_inactive: bool = False,
    include_history: bool = True,
) -> list[dict]:
    from app import database as db

    stmt = select(db.RelationshipRecord).where(
        db.RelationshipRecord.owner_user_id == owner_id,
        or_(
            db.RelationshipRecord.source_item_id == item_id,
            db.RelationshipRecord.target_item_id == item_id,
            db.RelationshipRecord.resolved_by_item_id == item_id,
        ),
    )
    if not include_inactive:
        stmt = stmt.where(
            db.RelationshipRecord.status != "INVALIDATED",
            db.RelationshipRecord.is_stale == 0,
            db.RelationshipRecord.dismissed == 0,
        )
    rows = session.scalars(stmt.order_by(db.RelationshipRecord.id.asc())).all()
    return [_serialize_relationship(session, r, include_history=include_history) for r in rows]


def summarize_item_relationships(session, owner_id: int, item_id: int) -> Optional[dict]:
    items = get_item_relationships_in_session(session, owner_id, item_id, include_inactive=False, include_history=True)
    if not items:
        return None
    projects = []
    people = []
    dependencies = []
    decisions = []
    tasks = []
    seen_p, seen_proj = set(), set()
    for rel in items:
        if rel["context_project_name"] and rel["context_project_name"].casefold() not in seen_proj:
            seen_proj.add(rel["context_project_name"].casefold())
            projects.append(rel["context_project_name"])
        elif rel["target_entity_type"] == "project" and rel["target_label"].casefold() not in seen_proj:
            seen_proj.add(rel["target_label"].casefold())
            projects.append(rel["target_label"])
        for end_t, end_l, amb in (
            (rel["source_entity_type"], rel["source_label"], rel.get("source_ambiguity")),
            (rel["target_entity_type"], rel["target_label"], rel.get("target_ambiguity")),
        ):
            if end_t == "person" and end_l.casefold() not in seen_p:
                seen_p.add(end_l.casefold())
                people.append({"name": end_l, "role": rel.get("role"), "ambiguity": amb})
        if rel["relation_type"] in {"TASK_DEPENDS_ON", "TASK_BLOCKED_BY_PERSON", "USER_WAITING_FOR_PERSON"}:
            dependencies.append(rel)
        if rel["relation_type"].startswith("DECISION_"):
            decisions.append(rel)
        if rel.get("source_task_id"):
            tasks.append({"id": rel["source_task_id"], "text": rel["source_label"], "status": rel["status"]})
    return {
        "items": items[:12],
        "total": len(items),
        "projects": projects,
        "people": people,
        "dependencies": dependencies,
        "decisions": decisions,
        "tasks": tasks,
        "has_uncertain": any(r["status"] == "UNCERTAIN" for r in items),
    }


def list_relationships_from_db(
    *,
    owner_user_id: Optional[int] = None,
    relation_type: Optional[str] = None,
    status: Optional[str] = None,
    person: Optional[str] = None,
    project: Optional[str] = None,
    include_stale: bool = False,
    include_dismissed: bool = False,
    include_history: bool = True,
    limit: int = 100,
) -> list[dict]:
    from app import database as db

    owner_id = owner_user_id if owner_user_id is not None else db.require_owner_id()
    with db.SessionLocal() as session:
        stmt = select(db.RelationshipRecord).where(
            *_active_rel_filter(db, owner_id, include_stale=include_stale, include_dismissed=include_dismissed)
        )
        if relation_type:
            stmt = stmt.where(db.RelationshipRecord.relation_type == relation_type)
        if status:
            stmt = stmt.where(db.RelationshipRecord.status == status)
        if person:
            p_norm = normalize_label(person)
            stmt = stmt.where(
                or_(
                    and_(db.RelationshipRecord.source_entity_type == "person", db.RelationshipRecord.source_label.ilike(f"%{p_norm}%")),
                    and_(db.RelationshipRecord.target_entity_type == "person", db.RelationshipRecord.target_label.ilike(f"%{p_norm}%")),
                )
            )
        rows = session.scalars(stmt.order_by(db.RelationshipRecord.updated_at.desc(), db.RelationshipRecord.id.desc()).limit(limit)).all()
        out = [_serialize_relationship(session, r, include_history=include_history) for r in rows]
        if project:
            pr_norm = normalize_label(project)
            out = [
                r
                for r in out
                if pr_norm in normalize_label(r.get("context_project_name") or "")
                or (r["target_entity_type"] == "project" and pr_norm in normalize_label(r["target_label"]))
            ]
        return out


def get_project_state(
    project: str,
    *,
    owner_user_id: Optional[int] = None,
    limit: int = 200,
) -> dict:
    """Build a compact, evidence-backed view of one project's current state.

    This is intentionally derived at read time from the relationship graph.  It
    creates no new facts, does not mutate a source note, and automatically
    honours stale/dismissed relationship filtering performed by
    ``list_relationships_from_db``.  Every displayed claim retains the source
    note id and the original evidence excerpt needed to verify it.
    """
    clean_project = _clean_phrase(project)[:120]
    if not clean_project:
        return {
            "project": "",
            "found": False,
            "people": [],
            "decisions": [],
            "commitments": [],
            "blockers": [],
            "open_work": [],
            "recent_evidence": [],
            "sources": [],
        }

    rows = list_relationships_from_db(
        owner_user_id=owner_user_id,
        project=clean_project,
        include_history=False,
        limit=min(max(limit, 1), 200),
    )
    # A capture can express its project link and its commitment/assignment as
    # separate directional relationships.  Once a source note is verified as
    # belonging to this project, include its other active relationships too;
    # this retains the exact same source evidence without guessing a project
    # association from a name alone.
    from app import database as db

    resolved_owner = owner_user_id if owner_user_id is not None else db.require_owner_id()
    raw_sources: dict[int, dict] = {}
    with db.SessionLocal() as session:
        # The graph is enriched asynchronously, so a brand-new capture can
        # mention a project before a PROJECT node exists.  Treat its original
        # text as source evidence, then include any active relationships from
        # that same note.  This makes the card immediately useful without
        # promoting a raw text match into a persisted relationship.
        matching_items = session.scalars(
            select(db.InboxItemRecord)
            .where(
                db.InboxItemRecord.owner_user_id == resolved_owner,
                db.InboxItemRecord.raw_text.is_not(None),
                db.InboxItemRecord.raw_text.ilike(f"%{clean_project}%"),
            )
            .order_by(db.InboxItemRecord.updated_at.desc(), db.InboxItemRecord.id.desc())
            .limit(200)
        ).all()
        raw_sources = {
            item.id: {
                "item_id": item.id,
                "title": db._source_label(item),
                "evidence_excerpt": (item.raw_text or "").strip()[:500],
            }
            for item in matching_items
        }

    project_source_ids = {row["source_item_id"] for row in rows if row.get("source_item_id") is not None}
    project_source_ids.update(raw_sources)
    if project_source_ids:
        with db.SessionLocal() as session:
            related_rows = session.scalars(
                select(db.RelationshipRecord)
                .where(
                    *_active_rel_filter(db, resolved_owner),
                    db.RelationshipRecord.source_item_id.in_(project_source_ids),
                )
                .order_by(db.RelationshipRecord.updated_at.desc(), db.RelationshipRecord.id.desc())
                .limit(200)
            ).all()
            known_ids = {row["id"] for row in rows}
            rows.extend(
                _serialize_relationship(session, row, include_history=False)
                for row in related_rows
                if row.id not in known_ids
            )

    def evidence(rel: dict) -> dict:
        return {
            "relationship_id": rel["id"],
            "relation_type": rel["relation_type"],
            "status": rel["status"],
            "summary": rel["source_label"],
            "detail": rel.get("target_label"),
            "role": rel.get("role"),
            "evidence_excerpt": rel.get("evidence_excerpt"),
            "source_item_id": rel.get("source_item_id"),
            "source_item_title": rel.get("source_item_title"),
            "updated_at": rel.get("updated_at"),
        }

    people: list[dict] = []
    decisions: list[dict] = []
    commitments: list[dict] = []
    blockers: list[dict] = []
    open_work: list[dict] = []
    seen_people: set[str] = set()
    seen_entries: set[tuple[int, str]] = set()

    blocker_types = {"TASK_DEPENDS_ON", "TASK_BLOCKED_BY_PERSON", "USER_WAITING_FOR_PERSON"}
    commitment_types = {"USER_PROMISED_TO_PERSON", "PERSON_PROMISED_TO_USER"}
    open_work_types = {
        "USER_NEED_TO_FOLLOW_UP_WITH_PERSON",
        "PERSON_RESPONSIBLE_FOR_ACTION",
        "USER_ASSIGNED_ACTION_TO_PERSON",
        "TASK_BELONGS_TO_PROJECT",
        "TASK_DERIVED_FROM_NOTE",
    }

    for rel in rows:
        for entity_type, label in (
            (rel.get("source_entity_type"), rel.get("source_label")),
            (rel.get("target_entity_type"), rel.get("target_label")),
        ):
            normalized = normalize_label(label or "")
            if entity_type == "person" and normalized and normalized not in seen_people:
                seen_people.add(normalized)
                people.append({"name": label, "role": rel.get("role"), "source_item_id": rel.get("source_item_id")})

        key = (int(rel["id"]), rel["relation_type"])
        if key in seen_entries:
            continue
        seen_entries.add(key)
        item = evidence(rel)
        relation_type = rel["relation_type"]
        if relation_type == "DECISION_BELONGS_TO_PROJECT":
            decisions.append(item)
        elif relation_type in commitment_types:
            commitments.append(item)
        elif relation_type in blocker_types and rel["status"] in {"ACTIVE", "UNCERTAIN"}:
            blockers.append(item)
        elif relation_type in open_work_types and rel["status"] in {"ACTIVE", "UNCERTAIN"}:
            open_work.append(item)

    recent_evidence = [evidence(rel) for rel in rows[:8]]
    source_by_id: dict[int, dict] = {}
    for rel in rows:
        source_id = rel.get("source_item_id")
        if source_id is not None and source_id not in source_by_id:
            source_by_id[source_id] = {
                "item_id": source_id,
                "title": rel.get("source_item_title"),
                "evidence_excerpt": rel.get("evidence_excerpt"),
            }
    for source_id, source in raw_sources.items():
        source_by_id.setdefault(source_id, source)

    return {
        "project": clean_project,
        "found": bool(rows or raw_sources),
        "people": people[:12],
        "decisions": decisions[:8],
        "commitments": commitments[:8],
        "blockers": blockers[:8],
        "open_work": open_work[:8],
        "recent_evidence": recent_evidence,
        "sources": list(source_by_id.values())[:12],
    }


def get_item_relationships_from_db(item_id: int, *, include_inactive: bool = False) -> Optional[list[dict]]:
    from app import database as db

    owner_id = db.require_owner_id()
    with db.SessionLocal() as session:
        item = db._owned_item(session, item_id, owner_id)
        if item is None:
            return None
        return get_item_relationships_in_session(session, owner_id, item_id, include_inactive=include_inactive)


def update_relationship_in_db(rel_id: int, patch: dict) -> Optional[dict]:
    from app import database as db

    owner_id = db.require_owner_id()
    with db.SessionLocal() as session:
        rel = session.get(db.RelationshipRecord, rel_id)
        if rel is None or rel.owner_user_id != owner_id:
            return None
        now = _now()
        prev_status = rel.status
        if patch.get("status") and patch["status"] in RELATION_STATUSES:
            rel.status = patch["status"]
        if patch.get("relation_type") and patch["relation_type"] in RELATION_TYPES:
            rel.relation_type = patch["relation_type"]
        if "role" in patch and patch["role"] is not None:
            rel.role = _clean_phrase(patch["role"])[:120] or None
        if patch.get("source_label"):
            rel.source_label = _clean_phrase(patch["source_label"])[:200]
            node = resolve_entity_node(session, owner_id, rel.source_entity_type, rel.source_label, item_id=rel.source_item_id, explicit_disambiguated=_is_specific_person(rel.source_label))
            rel.source_entity_id = node.id
        if patch.get("target_label"):
            rel.target_label = _clean_phrase(patch["target_label"])[:240]
            node = resolve_entity_node(session, owner_id, rel.target_entity_type, rel.target_label, item_id=rel.source_item_id, explicit_disambiguated=_is_specific_person(rel.target_label))
            rel.target_entity_id = node.id
        if patch.get("user_confirmed") is True:
            rel.user_confirmed = 1
            if rel.status == "UNCERTAIN" and not patch.get("status"):
                rel.status = "ACTIVE"
        rel.user_corrected = 1
        rel.updated_at = now
        if prev_status != rel.status or patch.get("user_confirmed"):
            _record_history(
                session,
                rel,
                prev_status,
                rel.status,
                "Updated by user",
                triggered_item_id=rel.source_item_id,
            )
        session.commit()
        return _serialize_relationship(session, rel, include_history=True)


def dismiss_relationship_in_db(rel_id: int) -> Optional[dict]:
    from app import database as db

    owner_id = db.require_owner_id()
    with db.SessionLocal() as session:
        rel = session.get(db.RelationshipRecord, rel_id)
        if rel is None or rel.owner_user_id != owner_id:
            return None
        prev = rel.status
        rel.dismissed = 1
        rel.user_corrected = 1
        rel.updated_at = _now()
        _record_history(session, rel, prev, rel.status, "Dismissed by user")
        session.commit()
        return _serialize_relationship(session, rel, include_history=True)


def get_task_relationship_context(session, owner_id: int, task_id: int, source_item_ids: list[int]) -> Optional[dict]:
    """Attach related people, project, dependencies, and commitments to a Task dict."""
    from app import database as db

    clauses = [db.RelationshipRecord.source_task_id == task_id, db.RelationshipRecord.target_task_id == task_id]
    if source_item_ids:
        clauses.append(db.RelationshipRecord.source_item_id.in_(source_item_ids))
    rows = session.scalars(
        select(db.RelationshipRecord).where(
            db.RelationshipRecord.owner_user_id == owner_id,
            db.RelationshipRecord.is_stale == 0,
            db.RelationshipRecord.dismissed == 0,
            db.RelationshipRecord.status != "INVALIDATED",
            or_(*clauses),
        )
    ).all()
    if not rows:
        return None
    serialized = [_serialize_relationship(session, r, include_history=False) for r in rows]
    people, projects, dependencies, commitments = [], [], [], []
    seen_p, seen_proj = set(), set()
    for rel in serialized:
        if rel["context_project_name"] and rel["context_project_name"].casefold() not in seen_proj:
            seen_proj.add(rel["context_project_name"].casefold())
            projects.append(rel["context_project_name"])
        elif rel["target_entity_type"] == "project" and rel["target_label"].casefold() not in seen_proj:
            seen_proj.add(rel["target_label"].casefold())
            projects.append(rel["target_label"])
        for et, el in ((rel["source_entity_type"], rel["source_label"]), (rel["target_entity_type"], rel["target_label"])):
            if et == "person" and el.casefold() not in seen_p:
                seen_p.add(el.casefold())
                people.append(el)
        if rel["relation_type"] in {"TASK_DEPENDS_ON", "TASK_BLOCKED_BY_PERSON", "USER_WAITING_FOR_PERSON"}:
            dependencies.append(
                {
                    "id": rel["id"],
                    "label": rel["target_label"] if rel["relation_type"] != "TASK_BLOCKED_BY_PERSON" else f"Waiting on {rel['target_label']}",
                    "status": rel["status"],
                    "basis": rel["basis"],
                    "source_item_id": rel["source_item_id"],
                }
            )
        if rel["relation_type"] in {"USER_PROMISED_TO_PERSON", "PERSON_PROMISED_TO_USER"}:
            commitments.append(
                {
                    "id": rel["id"],
                    "relation_type": rel["relation_type"],
                    "summary": f"{rel['source_label']} -> {rel['target_label']}" + (f" ({rel['role']})" if rel.get("role") else ""),
                    "status": rel["status"],
                }
            )
    if not (people or projects or dependencies or commitments):
        return None
    return {
        "people": people[:5],
        "projects": projects[:3],
        "dependencies": dependencies[:5],
        "commitments": commitments[:4],
    }


def query_relationships_for_ask(
    owner_id: int,
    question: str,
    people: list[str],
    query_plan: Optional[dict] = None,
) -> list[dict]:
    """Retrieve owner-scoped active/resolved/uncertain relationships matching an Ask query."""
    from app import database as db

    q_lower = (question or "").casefold()
    q_tokens = _content_tokens(question)
    desired_rel = (query_plan or {}).get("relationship")
    with db.SessionLocal() as session:
        rows = session.scalars(
            select(db.RelationshipRecord)
            .where(
                db.RelationshipRecord.owner_user_id == owner_id,
                db.RelationshipRecord.is_stale == 0,
                db.RelationshipRecord.dismissed == 0,
                db.RelationshipRecord.status != "INVALIDATED",
                db.RelationshipRecord.source_item_id.is_not(None),
            )
            .order_by(db.RelationshipRecord.updated_at.desc(), db.RelationshipRecord.id.desc())
            .limit(200)
        ).all()
        scored: list[tuple[float, dict]] = []
        people_cf = {normalize_label(p) for p in people if p}
        for row in rows:
            blob = " ".join(
                str(x or "")
                for x in (row.source_label, row.target_label, row.role, row.evidence_excerpt)
            )
            b_lower = blob.casefold()
            b_tokens = _content_tokens(blob)
            score = float(len(q_tokens & b_tokens)) * 0.35
            if people_cf:
                src_n = normalize_label(row.source_label)
                tgt_n = normalize_label(row.target_label)
                if any(p in src_n or p in tgt_n for p in people_cf):
                    score += 1.0
                elif (query_plan or {}).get("restrict_to_named_people"):
                    continue
            if desired_rel == "user_to_person" and row.relation_type in {"USER_PROMISED_TO_PERSON", "USER_NEED_TO_FOLLOW_UP_WITH_PERSON"}:
                score += 0.9
            elif desired_rel == "person_to_user" and row.relation_type in {"PERSON_PROMISED_TO_USER", "USER_WAITING_FOR_PERSON", "PERSON_RESPONSIBLE_FOR_ACTION"}:
                score += 0.9
            elif desired_rel == "person_assigned_action" and row.relation_type in {"PERSON_RESPONSIBLE_FOR_ACTION", "PERSON_PROMISED_TO_USER", "USER_ASSIGNED_ACTION_TO_PERSON"}:
                score += 0.9
            if any(w in q_lower for w in ("depend", "block", "waiting", "pending")) and row.relation_type in {
                "TASK_DEPENDS_ON", "TASK_BLOCKED_BY_PERSON", "USER_WAITING_FOR_PERSON"
            }:
                score += 0.8
            if any(w in q_lower for w in ("why", "reason", "decid", "decision", "alternative")) and row.relation_type.startswith("DECISION_"):
                score += 0.9
            if score >= 0.35:
                scored.append((score, _serialize_relationship(session, row, include_history=True)))
        scored.sort(key=lambda pair: pair[0], reverse=True)
        return [item for _, item in scored[:12]]


def get_attention_relationships(owner_id: Optional[int] = None) -> dict:
    """Confirmed pending commitments, dependent blockers, follow-ups, and recently resolved blockers for Today."""
    from app import database as db

    resolved_owner = owner_user_id = owner_id if owner_id is not None else db.require_owner_id()
    with db.SessionLocal() as session:
        rows = session.scalars(
            select(db.RelationshipRecord)
            .where(
                db.RelationshipRecord.owner_user_id == resolved_owner,
                db.RelationshipRecord.is_stale == 0,
                db.RelationshipRecord.dismissed == 0,
                db.RelationshipRecord.status != "INVALIDATED",
                db.RelationshipRecord.source_item_id.is_not(None),
                db.RelationshipRecord.relation_type.in_(
                    {
                        "USER_PROMISED_TO_PERSON",
                        "PERSON_PROMISED_TO_USER",
                        "USER_WAITING_FOR_PERSON",
                        "USER_NEED_TO_FOLLOW_UP_WITH_PERSON",
                        "TASK_DEPENDS_ON",
                        "TASK_BLOCKED_BY_PERSON",
                    }
                ),
            )
            .order_by(db.RelationshipRecord.updated_at.desc(), db.RelationshipRecord.id.desc())
            .limit(80)
        ).all()
        out = [_serialize_relationship(session, r, include_history=True) for r in rows]
    pending_commitments = [r for r in out if r["status"] == "ACTIVE" and r["basis"] == "explicit" and r["relation_type"] in {"USER_PROMISED_TO_PERSON", "PERSON_PROMISED_TO_USER"}]
    waiting_or_blocked = [r for r in out if r["status"] == "ACTIVE" and r["relation_type"] in {"USER_WAITING_FOR_PERSON", "TASK_BLOCKED_BY_PERSON", "TASK_DEPENDS_ON"}]
    follow_ups = [r for r in out if r["status"] == "ACTIVE" and r["relation_type"] == "USER_NEED_TO_FOLLOW_UP_WITH_PERSON"]
    resolved_recently = [r for r in out if r["status"] == "RESOLVED"]
    return {
        "pending_commitments": pending_commitments[:8],
        "waiting_or_blocked": waiting_or_blocked[:8],
        "follow_ups": follow_ups[:8],
        "resolved_blockers": resolved_recently[:6],
    }


def get_catch_me_up_summary(owner_id: Optional[int] = None) -> dict:
    """Backend summary contract ready for Catch Me Up (open blockers, resolved blockers, active projects, pending promises)."""
    from app import database as db

    resolved_owner = owner_id if owner_id is not None else db.require_owner_id()
    board = get_attention_relationships(resolved_owner)
    projects = list_relationships_from_db(owner_user_id=resolved_owner, relation_type="DECISION_BELONGS_TO_PROJECT", limit=25)
    saved_places = []
    if owner_id is None:
        # This helper is only exposed to the current owner; never open another
        # owner's saved context while producing a system-wide summary.
        saved_places = db.list_saved_places()
    return {
        **board,
        "recent_project_decisions": projects,
        "saved_places": saved_places,
    }


def get_decisions_summary(owner_id: Optional[int] = None) -> list[dict]:
    """Backend summary contract ready for My Decisions (active, uncertain, superseded decisions with reasons & history)."""
    from app import database as db

    resolved_owner = owner_id if owner_id is not None else db.require_owner_id()
    all_dec = list_relationships_from_db(owner_user_id=resolved_owner, limit=200, include_history=True)
    grouped: dict[tuple[int, str], dict] = {}
    for rel in all_dec:
        if not rel["relation_type"].startswith("DECISION_"):
            continue
        key = (rel["source_item_id"] or 0, normalize_label(rel["source_label"]))
        entry = grouped.setdefault(
            key,
            {
                "decision": rel["source_label"],
                "status": rel["status"],
                "project": rel.get("context_project_name"),
                "reasons": [],
                "alternatives_rejected": [],
                "source_item_id": rel.get("source_item_id"),
                "source_item_title": rel.get("source_item_title"),
                "evidence_excerpt": rel.get("evidence_excerpt"),
                "confidence": rel.get("confidence"),
                "basis": rel.get("basis"),
                "superseded_by_id": rel.get("superseded_by_id"),
                "history": rel.get("history", []),
                "updated_at": rel.get("updated_at"),
            },
        )
        if rel["relation_type"] == "DECISION_BELONGS_TO_PROJECT":
            entry["project"] = rel["target_label"]
            entry["status"] = rel["status"]
        elif rel["relation_type"] == "DECISION_HAS_REASON":
            entry["reasons"].append(rel["target_label"])
        elif rel["relation_type"] == "DECISION_REJECTED_ALTERNATIVE":
            entry["alternatives_rejected"].append(rel["target_label"])
    return list(grouped.values())
