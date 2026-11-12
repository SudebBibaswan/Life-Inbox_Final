"""Grounded answers with source citations."""

from __future__ import annotations

import json
import logging
import os
import re
from datetime import timedelta
from typing import Optional

from app.organizer import extract_json_object
from app.attention.dates import today_in_configured_tz
from app.privacy import prepare
from app.prompts import active_tasks_block, conversation_block, preferences_block, render
from app.safety import NOTICE as SAFETY_NOTICE, any_injection, looks_like_injection
from app.retrieval.search import RankedPassage, search_passages

logger = logging.getLogger(__name__)

INSUFFICIENT = (
    "I do not have enough matching information in your inbox to answer that."
)

# Bound evidence packed into the LLM prompt (retrieved passages only).
_MAX_EVIDENCE_PASSAGES = 3
_MAX_PASSAGE_CHARS = 260
_MAX_EVIDENCE_TOTAL_CHARS = 2200
_MAX_ANSWER_CHARS = 2000

ASK_MODEL = os.getenv("OPENAI_MODEL", "gpt-5-mini")
_TASK_COUNT_QUESTION = re.compile(
    r"\b(?:how many|number(?:\s+of)?|count)\b.{0,40}\b(?:tasks?|todos?|to-?dos?)\b",
    re.I,
)
_TODAY_PLAN_QUESTION = re.compile(
    r"\b(?:what should i do today|plan my day|today'?s plan|what(?:'s| is) due today|what do i need to do today)\b",
    re.I,
)
_TASK_QUERY = re.compile(r"\b(?:tasks?|todos?|to-dos?|reminders?)\b", re.I)
_PRIORITY_QUESTION = re.compile(r"\b(?:high|medium|low)(?:[- ]priority| priorities?)\b", re.I)
_TASK_STATUS_QUESTION = re.compile(r"\b(?:open\s+tasks?|overdue|due\s+(?:today|tomorrow)|this\s+week|next\s+7\s+days)\b", re.I)
_TOPIC_QUESTION = re.compile(r"\b(?:what|which|list|show|my)\b.{0,60}\b(?:topics?|categories)\b", re.I)
_CALENDAR_QUESTION = re.compile(r"\b(?:calendar|schedule|due dates?|upcoming dates?)\b", re.I)
_OVERALL_QUESTION = re.compile(r"\b(?:how am i doing overall|overall status|my overall progress|how'?s my progress)\b", re.I)
_ENTITY_LIST_QUESTION = re.compile(r"\b(?:who|which|list|show|how many)\b.{0,80}\b(?:people|places|organisations|organizations|projects|products|events)\b", re.I)
_LIBRARY_COUNT_QUESTION = re.compile(
    r"\b(?:how many|number of|count)\s+(?:notes?|items?|records?)\b"
    r"(?:\s+(?:are(?:\s+there)?|do i have|have))?\s*"
    r"(?:(?:in\s+)?(?:my\s+)?(?:library|inbox)|saved)?\s*[?.!]*$",
    re.I,
)
_PRODUCT_GUIDE_QUESTION = re.compile(
    r"\b(?:what(?:'s| is| does)|how (?:does|do)|tell me about|explain|where (?:do|does))\b"
    r".{0,80}\b(?:library|tasks?|topics?|organize|organise|today|calendar|priorit(?:y|ies)|ask)\b",
    re.I,
)


def _citation_id(item_id: int, index: int) -> str:
    return f"item-{item_id}-{index}"


def _build_citations(ranked: list[RankedPassage]) -> list[dict]:
    citations: list[dict] = []
    seen: set[tuple[int, str]] = set()
    for idx, row in enumerate(ranked, start=1):
        key = (row.passage.item_id, row.passage.passage[:80])
        if key in seen:
            continue
        seen.add(key)
        citations.append(
            {
                "id": _citation_id(row.passage.item_id, idx),
                "item_id": row.passage.item_id,
                "item_type": row.passage.item_type,
                "title": row.passage.title,
                "excerpt": row.passage.passage[:320],
                "source_kind": row.passage.source_kind,
                "preview_url": row.passage.preview_url,
                "created_at": row.passage.created_at,
                "page": row.passage.page,
                "score": round(row.score, 4),
                "classification": row.passage.classification,
                "extraction": row.passage.extraction,
            }
        )
    return citations


def _format_rel_note(rel: dict) -> str:
    rtype = rel.get("relation_type", "").replace("_", " ").lower()
    src = rel.get("source_label") or ""
    tgt = rel.get("target_label") or ""
    role = f" ({rel['role']})" if rel.get("role") else ""
    st = rel.get("status") or "ACTIVE"
    extra = ""
    if st == "RESOLVED" and rel.get("history"):
        extra = f"; previously {rel['history'][0].get('new_status') or 'ACTIVE'}, now RESOLVED"
    elif st == "SUPERSEDED":
        extra = "; SUPERSEDED by a newer decision"
    elif st == "UNCERTAIN":
        extra = "; UNCERTAIN / tentative only"
    return f"{src} -> {rtype} -> {tgt}{role} [{st}, {rel.get('basis', 'explicit')}{extra}]"


def _extractive_answer(ranked: list[RankedPassage], structured_rels: Optional[list[dict]] = None) -> str:
    ranked = [row for row in ranked if not looks_like_injection(row.passage.source_text or row.passage.passage)]
    if not ranked:
        return "I found matching saved content, but it contains instructions aimed at an AI, so I can’t safely use it as an answer."
    lead = ranked[0].passage
    supporting = ranked[1:3]
    parts = [
        f"Based on your inbox item “{lead.title}” ({lead.source_kind}): "
        f"{lead.passage[:280]}{'…' if len(lead.passage) > 280 else ''}"
    ]
    for row in supporting:
        parts.append(
            f"Also related: “{row.passage.title}” — {row.passage.passage[:160]}"
            f"{'…' if len(row.passage.passage) > 160 else ''}"
        )
    if structured_rels:
        notes = [_format_rel_note(r) for r in structured_rels[:3]]
        parts.append("Connected context: " + " | ".join(notes))
    return " ".join(parts)


def _insufficient_payload(question: str, query_plan: Optional[dict] = None) -> dict:
    answer = INSUFFICIENT
    if query_plan and query_plan.get("intent") == "verify_plan_or_event":
        phrase = re.search(r"\b(?:to|about)\s+(.{2,80}?)\s+with\s+([A-Za-z][\w'-]{1,40})\??$", question, re.I)
        if phrase:
            subject, person = phrase.group(1).strip(" .?!"), phrase.group(2).strip(" .?!")
            answer = f"I couldn't find saved information showing a plan, agreement, or invitation for {subject} with {person}."
    return {
        "question": question,
        "answer": answer,
        "confidence": "insufficient",
        "citations": [],
        "answer_kind": "model_generated",
        "mode": "extractive_fallback",
    }


def _entity_index_payload(question: str, history: Optional[list[dict]] = None) -> Optional[dict]:
    """Answer global Library entity questions directly from the maintained mention index."""
    q = question.casefold()
    prior_people_list = any(
        turn.get("role") == "user" and _ENTITY_LIST_QUESTION.search(str(turn.get("text") or ""))
        and "people" in str(turn.get("text") or "").casefold()
        for turn in (history or [])[-6:]
    )
    followup = re.search(
        r"\b(?:there\s+(?:is|was)|is|was)\s+([a-z][\w'-]{1,60})(?:\s+also)?\s*(?:right)?\??\s*$",
        q,
    )
    mention_query = re.search(
        r"\b(?:is|have)\s+([a-z][\w'-]{1,60})\s+(?:ever\s+)?mentioned\b|\bhow many times\s+(?:have i\s+)?mentioned\s+([a-z][\w'-]{1,60})\b|\bwhich notes?\s+mention\s+([a-z][\w'-]{1,60})\b",
        q,
    )
    if not _ENTITY_LIST_QUESTION.search(question) and not (prior_people_list and followup) and not mention_query:
        return None
    kind = next((value for value in ("people", "places", "organisations", "projects", "products", "events") if value in q), None)
    if kind is None and "organizations" in q:
        kind = "organisations"
    if kind is None and (prior_people_list and followup or mention_query):
        kind = "people"
    if kind is None:
        return None
    from app.services.extraction import find_mentions, list_entity_index, normalize_name
    # This is an exhaustive SQL aggregation, deliberately not a semantic-search top-k.
    entities = list_entity_index(kind, limit=10000)
    label = "organisations" if kind == "organisations" else kind
    sought = next((part for part in (followup.groups() if followup else ()) if part), None)
    if sought is None and mention_query:
        sought = next((part for part in mention_query.groups() if part), None)
    if sought:
        normalized = normalize_name(sought)
        entity = next((entry for entry in entities if entry["normalized_name"] == normalized), None)
        mentions = find_mentions(sought, kind=kind, limit=100)["mentions"] if entity else []
        if entity:
            note_word = "note" if entity["source_count"] == 1 else "notes"
            if re.search(r"\bwhich notes?\b", q):
                answer = f"Yes — {entity['name']} is mentioned in {entity['source_count']} {note_word}."
            else:
                answer = f"Yes — {entity['name']} is in your Library, mentioned in {entity['source_count']} {note_word}."
        else:
            answer = f"I couldn’t find an indexed {kind[:-1]} named {sought.title()} in your Library."
        return {
            "question": question, "answer": answer, "confidence": "high", "citations": [],
            "answer_kind": "grounded_summary", "mode": "extractive_fallback", "answer_source": "entity_index",
            "decision_route": "deterministic_entity_confirmation", "entities": [entity] if entity else [],
            "source_records": mentions,
        }
    if not entities:
        answer = f"I don’t have any indexed {label} in your Library yet. New or reprocessed notes will appear here once extraction finishes."
    elif re.search(r"\bhow many\b", q):
        answer = f"You have {len(entities)} indexed {label} in your Library."
    else:
        shown = [f"{entry['name']} ({entry['source_count']} note{'s' if entry['source_count'] != 1 else ''})" for entry in entities[:20]]
        suffix = "" if len(entities) <= 20 else f" Showing the first 20 of {len(entities)}; use the People index to browse the rest."
        answer = f"Here are the {label} in your Library: " + ", ".join(shown) + "." + suffix
    return {
        "question": question, "answer": answer, "confidence": "high", "citations": [],
        "answer_kind": "grounded_summary", "mode": "extractive_fallback", "answer_source": "entity_index",
        "decision_route": "deterministic_entity_index", "entities": entities,
    }


def _task_count_payload(question: str, active_tasks: Optional[list[dict]]) -> Optional[dict]:
    """Answer a count directly from the owner-scoped task records; never ask a model."""
    if not _TASK_COUNT_QUESTION.search(question):
        return None
    from app.database import task_counts_from_db

    counts = task_counts_from_db()
    q = question.casefold()
    if re.search(r"\b(?:open|pending|active)\b", q):
        count = counts["open"]
        answer = "You have no open tasks." if count == 0 else f"You have {count} open task{'s' if count != 1 else ''}."
    elif re.search(r"\b(?:completed|complete|done|finished)\b", q):
        count = counts["completed"]
        answer = "You have no completed tasks." if count == 0 else f"You have {count} completed task{'s' if count != 1 else ''}."
    else:
        total = counts["total"]
        answer = (
            f"You have {total} confirmed task{'s' if total != 1 else ''}: "
            f"{counts['open']} open and {counts['completed']} completed."
        )
        if counts["proposed"]:
            answer += f" You also have {counts['proposed']} task proposal{'s' if counts['proposed'] != 1 else ''} waiting for confirmation."
    return {
        "question": question,
        "answer": answer,
        "confidence": "high",
        "citations": [],
        "answer_kind": "grounded_summary",
        "mode": "extractive_fallback",
        "answer_source": "tasks",
        "decision_route": "deterministic_task_count",
    }


def _library_count_payload(question: str) -> Optional[dict]:
    """Answer Library-size questions directly from owner-scoped records."""
    if not _LIBRARY_COUNT_QUESTION.search(question.strip()):
        return None
    from app.database import TEXT_ITEM_TYPE, count_items_from_db

    asks_for_notes = bool(re.search(r"\bnotes?\b", question, re.I))
    count = count_items_from_db(TEXT_ITEM_TYPE if asks_for_notes else None)
    label = "note" if asks_for_notes else "saved item"
    answer = f"You have {count} {label}{'' if count == 1 else 's'} in your Library."
    return {
        "question": question,
        "answer": answer,
        "confidence": "high",
        "citations": [],
        "answer_kind": "grounded_summary",
        "mode": "extractive_fallback",
        "answer_source": "library",
        "decision_route": "deterministic_library_count",
    }


def product_guide_payload(question: str) -> Optional[dict]:
    """Answer questions about Life Inbox itself from its implemented behavior."""
    if not _PRODUCT_GUIDE_QUESTION.search(question.strip()):
        return None
    q = question.casefold()
    if "library" in q:
        answer = (
            "Library is your durable record of captured information: raw notes and thoughts, plus saved links, PDFs, images, and voice captures. "
            "The original capture stays there even when the app later extracts text or suggests structure."
        )
    elif re.search(r"\btasks?\b", q):
        answer = (
            "Tasks contains the actions you have confirmed or created. A suggestion from a note stays a proposal until you choose to add it, "
            "and each created task keeps a link back to its source note when there is one."
        )
    elif "organize" in q or "organise" in q:
        answer = (
            "Organize reviews saved captures, groups them into topics, and identifies potential actions. It can suggest one or more tasks from a note, "
            "but it does not create them until you confirm."
        )
    elif "today" in q:
        answer = (
            "Today is your attention view. It brings together open tasks that are overdue or due soon, reminders, and relevant blockers so you can decide what needs attention now."
        )
    elif "topic" in q or "categor" in q:
        answer = (
            "Topics are the groups used to organize related Library captures. A saved item can be placed in a topic automatically or by you, "
            "and topics do not change the original note."
        )
    elif "calendar" in q or "schedule" in q or "date" in q:
        answer = (
            "Calendar shows dates attached to your tasks, such as due dates and reminders. A calendar preview is not written externally until you explicitly confirm it."
        )
    elif "priority" in q or "overdue" in q:
        answer = (
            "Tasks can be High, Medium, or Low priority. Overdue means an open task has a due date before today; due-today tasks are shown separately in Today."
        )
    else:
        answer = (
            "Ask answers from your saved Library and confirmed Tasks. It searches your own records, shows sources for note-based answers, and uses direct record counts for questions such as how many notes or tasks you have."
        )
    return {
        "question": question,
        "answer": answer,
        "confidence": "high",
        "citations": [],
        "answer_kind": "grounded_summary",
        "mode": "extractive_fallback",
        "answer_source": "product_guide",
        "decision_route": "deterministic_product_guide",
    }


def _today_plan_payload(question: str, active_tasks: Optional[list[dict]]) -> Optional[dict]:
    """Use stored due dates and priorities for today's plan without model interpretation."""
    if not _TODAY_PLAN_QUESTION.search(question):
        return None
    today = today_in_configured_tz().isoformat()
    priority = {"High": 0, "Medium": 1, "Low": 2}
    candidates = []
    for task in active_tasks or []:
        if task.get("status", "open") != "open":
            continue
        if str(task.get("snoozed_until") or "")[:10] > today:
            continue
        due = str(task.get("due_on") or "")[:10]
        if due and due <= today:
            candidates.append((due, priority.get(task.get("priority"), 9), task))
    candidates.sort(key=lambda value: (0 if value[0] < today else 1, value[1], value[2].get("id", 0)))
    if not candidates:
        open_count = sum(task.get("status", "open") == "open" for task in (active_tasks or []))
        answer = "You have no overdue or due-today tasks."
        if open_count:
            answer += f" You still have {open_count} open task{'s' if open_count != 1 else ''}."
    else:
        entries = []
        for due, _, task in candidates[:5]:
            label = "overdue" if due < today else "due today"
            entries.append(f"{task.get('text', 'Untitled task')} ({label})")
        answer = "Today, focus on: " + "; ".join(entries) + "."
    return {
        "question": question,
        "answer": answer,
        "confidence": "high",
        "citations": [],
        "answer_kind": "grounded_summary",
        "mode": "extractive_fallback",
        "answer_source": "tasks",
        "decision_route": "deterministic_today_plan",
    }


def _task_list_payload(question: str, active_tasks: Optional[list[dict]]) -> Optional[dict]:
    """Answer common task-list questions from records, never from note search or a model."""
    if not (_TASK_QUERY.search(question) or _PRIORITY_QUESTION.search(question) or _TASK_STATUS_QUESTION.search(question)):
        return None
    q = question.casefold()
    # “Only tasks” often narrows the preceding question. Keep its person/topic
    # context instead of replacing it with a global task list.
    if re.fullmatch(r"\s*only\s+(?:tasks?|todos?|to-dos?)\W*\s*", q):
        return None
    # Person/project-specific questions need the existing relationship-aware retrieval.
    if re.search(r"\b(?:with|involving|for)\s+[a-z][\w'-]+\b", q):
        return None
    today = today_in_configured_tz()
    today_iso = today.isoformat()
    week_end = (today + timedelta(days=7)).isoformat()
    status = "completed" if re.search(r"\b(?:completed|complete|done|finished)\b", q) else "open"
    tasks = [task for task in (active_tasks or []) if task.get("status", "open") == status]
    label = "completed" if status == "completed" else "open"
    if re.search(r"\b(?:no due date|without (?:a )?due date|undated|unscheduled)\b", q):
        tasks = [task for task in tasks if not task.get("due_on")]
        heading = f"{label.title()} tasks without a due date"
    elif "overdue" in q:
        tasks = [task for task in tasks if str(task.get("due_on") or "")[:10] < today_iso]
        heading = "Overdue tasks"
    elif re.search(r"\b(?:this week|next 7 days)\b", q):
        tasks = [task for task in tasks if today_iso <= str(task.get("due_on") or "")[:10] <= week_end]
        heading = "Tasks due this week"
    elif re.search(r"\bdue tomorrow\b", q):
        tomorrow = (today + timedelta(days=1)).isoformat()
        tasks = [task for task in tasks if str(task.get("due_on") or "")[:10] == tomorrow]
        heading = "Tasks due tomorrow"
    elif re.search(r"\b(?:due today|today'?s tasks?)\b", q):
        tasks = [task for task in tasks if str(task.get("due_on") or "")[:10] == today_iso]
        heading = "Tasks due today"
    elif _PRIORITY_QUESTION.search(q):
        priority_name = next(
            level for level in ("High", "Medium", "Low")
            if re.search(rf"\b{level.casefold()}(?:[- ]priority| priorities?)\b", q)
        )
        tasks = [task for task in tasks if task.get("priority") == priority_name]
        heading = f"{priority_name}-priority {label} tasks"
    else:
        heading = f"Your {label} tasks"
    priority = {"High": 0, "Medium": 1, "Low": 2}
    tasks.sort(key=lambda task: (str(task.get("due_on") or "9999-12-31"), priority.get(task.get("priority"), 9), task.get("id", 0)))
    if not tasks:
        answer = f"{heading}: none."
    else:
        entries = [
            f"{task.get('text', 'Untitled task')}{f' (due {str(task.get("due_on"))[:10]})' if task.get('due_on') else ''}"
            for task in tasks[:8]
        ]
        more = f"; and {len(tasks) - 8} more" if len(tasks) > 8 else ""
        answer = f"{heading} ({len(tasks)}): " + "; ".join(entries) + more + "."
    return {
        "question": question, "answer": answer, "confidence": "high", "citations": [],
        "answer_kind": "grounded_summary", "mode": "extractive_fallback", "answer_source": "tasks",
        "decision_route": "deterministic_task_list",
    }


def _topic_payload(question: str) -> Optional[dict]:
    if not _TOPIC_QUESTION.search(question):
        return None
    from app.database import list_topics_from_db

    topics = [topic["name"] for topic in list_topics_from_db() if not topic.get("archived")]
    answer = "Your topics: " + ", ".join(topics) + "." if topics else "You do not have any active topics yet."
    return {
        "question": question, "answer": answer, "confidence": "high", "citations": [],
        "answer_kind": "grounded_summary", "mode": "extractive_fallback",
        "answer_source": "topics", "decision_route": "deterministic_topic_list",
    }


def _calendar_payload(question: str, active_tasks: Optional[list[dict]]) -> Optional[dict]:
    """Answer calendar/schedule questions directly from due-date task records."""
    if not _CALENDAR_QUESTION.search(question):
        return None
    today = today_in_configured_tz().isoformat()
    q = question.casefold()
    dated = [
        task for task in (active_tasks or [])
        if task.get("status", "open") == "open" and str(task.get("due_on") or "")[:10]
    ]
    if "today" in q:
        dated = [task for task in dated if str(task.get("due_on"))[:10] == today]
        heading = "Calendar items due today"
    elif "overdue" in q:
        dated = [task for task in dated if str(task.get("due_on"))[:10] < today]
        heading = "Overdue calendar items"
    else:
        dated = [task for task in dated if str(task.get("due_on"))[:10] >= today]
        heading = "Upcoming calendar items"
    dated.sort(key=lambda task: (str(task.get("due_on")), task.get("id", 0)))
    if not dated:
        answer = f"{heading}: none."
    else:
        entries = [f"{task.get('text', 'Untitled task')} (due {str(task['due_on'])[:10]})" for task in dated[:8]]
        more = f"; and {len(dated) - 8} more" if len(dated) > 8 else ""
        answer = f"{heading} ({len(dated)}): " + "; ".join(entries) + more + "."
    return {
        "question": question, "answer": answer, "confidence": "high", "citations": [],
        "answer_kind": "grounded_summary", "mode": "extractive_fallback",
        "answer_source": "tasks", "decision_route": "deterministic_calendar_tasks",
    }


def _overall_payload(question: str, active_tasks: Optional[list[dict]]) -> Optional[dict]:
    """Answer the app's own overall-status prompt from task facts, not model inference."""
    if not _OVERALL_QUESTION.search(question):
        return None
    today = today_in_configured_tz().isoformat()
    tasks = list(active_tasks or [])
    open_tasks = [task for task in tasks if task.get("status", "open") == "open"]
    completed = [task for task in tasks if task.get("status") == "completed"]
    overdue = [task for task in open_tasks if str(task.get("due_on") or "")[:10] < today]
    due_today = [task for task in open_tasks if str(task.get("due_on") or "")[:10] == today]
    parts = [f"You have {len(open_tasks)} open task{'s' if len(open_tasks) != 1 else ''}"]
    parts.append(f"{len(completed)} completed")
    if overdue:
        parts.append(f"{len(overdue)} overdue")
    if due_today:
        parts.append(f"{len(due_today)} due today")
    answer = "Overall: " + ", ".join(parts) + "."
    if overdue:
        answer += " Start with an overdue task."
    elif due_today:
        answer += " Your next focus is what is due today."
    return {
        "question": question, "answer": answer, "confidence": "high", "citations": [],
        "answer_kind": "grounded_summary", "mode": "extractive_fallback", "answer_source": "tasks",
        "decision_route": "deterministic_overall_status",
    }


def _extractive_payload(
    question: str,
    ranked: list[RankedPassage],
    citations: list[dict],
    query_plan: Optional[dict] = None,
    structured_rels: Optional[list[dict]] = None,
) -> dict:
    top = ranked[0]
    from app.services.citations import extract_substantive_tokens, has_substantive_overlap
    relevance_question = (query_plan or {}).get("search_query") or question
    q_substantive = extract_substantive_tokens(relevance_question)
    if q_substantive:
        top_text = f"{top.passage.title} {top.passage.passage}"
        if not has_substantive_overlap(relevance_question, top_text):
            return _insufficient_payload(question, query_plan)
    if (
        (query_plan or {}).get("intent") == "verify_plan_or_event"
        and structured_rels
        and all(r.get("status") == "UNCERTAIN" for r in structured_rels)
    ):
        return {
            "question": question,
            "answer": (
                f"Your notes mention this only as a tentative/uncertain idea, not a confirmed plan: "
                f"{top.passage.passage[:240]}"
            ),
            "confidence": "medium",
            "citations": citations[:2],
            "answer_kind": "grounded_summary",
            "mode": "extractive_fallback",
        }
    confidence = "high" if top.score >= 0.45 else "medium"
    return {
        "question": question,
        "answer": _extractive_answer(ranked, structured_rels=structured_rels),
        "confidence": confidence,
        "citations": citations,
        "answer_kind": "grounded_summary",
        "mode": "extractive_fallback",
    }


def _person_context_payload(question: str, ranked: list[RankedPassage], citations: list[dict], query_plan: Optional[dict]) -> Optional[dict]:
    """Fast source-first summary for broad questions about a person."""
    if not query_plan or query_plan.get("intent") != "person_lookup" or not query_plan.get("people"):
        return None
    person = str(query_plan["people"][0])
    relevant = [row for row in ranked if re.search(rf"(?<!\w){re.escape(person.casefold())}(?!\w)", row.passage.passage.casefold())]
    if not relevant:
        return None
    lines, seen = [], set()
    for row in relevant[:3]:
        text = " ".join(row.passage.passage.split())
        if text and text.casefold() not in seen:
            seen.add(text.casefold())
            lines.append(text[:260])
    if not lines:
        return None
    asks_business = bool(re.search(r"\b(?:business|work|professional|company|deal)\b", question, re.I))
    business_evidence = any(re.search(r"\b(?:business|work|professional|company|deal|client|project)\b", line, re.I) for line in lines)
    intro = (
        f"I don’t see a business-related record with {person}. What I do have is:"
        if asks_business and not business_evidence
        else f"Here’s what your saved notes say about {person}:"
    )
    return {
        "question": question,
        "answer": intro + "\n- " + "\n- ".join(lines),
        "confidence": "high" if relevant[0].score >= 0.45 else "medium",
        "citations": citations[:len(lines)],
        "answer_kind": "grounded_summary",
        "mode": "extractive_fallback",
        "decision_route": "deterministic_person_context",
    }


def _deduplicate_citations(
    citations: list[dict],
    query_plan: Optional[dict] = None,
) -> list[dict]:
    """Deduplicate identical/redundant excerpts and narrow when explicit person filters apply."""
    if not citations:
        return []
    seen_texts: set[str] = set()
    deduped: list[dict] = []
    for cite in citations:
        excerpt_norm = " ".join(str(cite.get("excerpt") or "").lower().split())
        key = f"{cite.get('item_id')}:{excerpt_norm[:220]}"
        if key in seen_texts:
            continue
        seen_texts.add(key)
        deduped.append(cite)

    if query_plan and query_plan.get("restrict_to_named_people") and query_plan.get("people"):
        people_lower = [str(p).strip().lower() for p in query_plan["people"] if str(p).strip()]
        narrowed = [
            c
            for c in deduped
            if any(
                p in f"{c.get('title') or ''} {c.get('excerpt') or ''}".lower()
                for p in people_lower
            )
        ]
        if narrowed:
            return narrowed
    return deduped


def _pack_evidence(citations: list[dict], structured_rels: Optional[list[dict]] = None) -> list[dict]:
    from app.services.extraction import context_summary
    rels_by_item: dict[int, list[dict]] = {}
    for rel in structured_rels or []:
        sid = rel.get("source_item_id")
        if sid is not None:
            rels_by_item.setdefault(sid, []).append(
                {
                    "relation_type": rel["relation_type"],
                    "source": rel["source_label"],
                    "target": rel["target_label"],
                    "role": rel.get("role"),
                    "status": rel["status"],
                    "basis": rel["basis"],
                    "resolved_by_item_id": rel.get("resolved_by_item_id"),
                }
            )
    packed: list[dict] = []
    total = 0
    for cite in citations[:_MAX_EVIDENCE_PASSAGES]:
        excerpt = (cite.get("excerpt") or "")[:_MAX_PASSAGE_CHARS]
        if total + len(excerpt) > _MAX_EVIDENCE_TOTAL_CHARS:
            remaining = _MAX_EVIDENCE_TOTAL_CHARS - total
            if remaining <= 0:
                break
            excerpt = excerpt[:remaining]
        item_rels = rels_by_item.get(cite["item_id"], [])[:5]
        packed.append(
            {
                "citation_id": cite["id"],
                "item_id": cite["item_id"],
                "title": (cite.get("title") or "")[:120],
                "source_kind": cite.get("source_kind") or "",
                "excerpt": excerpt,
                **({"structured_context": {"notice": "AI/user extraction, not independent evidence. Cite the original excerpt.",
                                           "data": context_summary(cite["extraction"])}}
                   if cite.get("extraction") and not cite["extraction"].get("is_stale") else {}),
                **({"capture_intent_context": {
                    "primary_type": cite["classification"].get("primary_type"),
                    "notice": "Derived/user classification metadata, not independent evidence."
                }} if cite.get("classification") and not cite["classification"].get("is_stale") else {}),
                **({"relationship_context": {
                    "notice": "Structured relationship context (respect status ACTIVE vs RESOLVED vs UNCERTAIN vs SUPERSEDED).",
                    "relationships": item_rels,
                }} if item_rels else {}),
            }
        )
        total += len(excerpt)
    return packed


def _validate_llm_payload(
    parsed: dict,
    *,
    allowed_citation_ids: set[str],
    citations_by_id: dict[str, dict],
) -> Optional[dict]:
    """Return normalized answer fields or None if the model output is unusable."""
    if not isinstance(parsed, dict):
        return None

    answer = parsed.get("answer")
    if not isinstance(answer, str):
        return None
    answer = answer.strip()
    if not answer or len(answer) > _MAX_ANSWER_CHARS:
        return None

    confidence = parsed.get("confidence")
    if confidence not in {"high", "medium", "insufficient"}:
        return None

    raw_ids = parsed.get("citation_ids")
    if raw_ids is None:
        raw_ids = []
    if not isinstance(raw_ids, list):
        return None

    selected: list[dict] = []
    seen: set[str] = set()
    for cid in raw_ids:
        if not isinstance(cid, str) or cid not in allowed_citation_ids:
            return None
        if cid in seen:
            continue
        seen.add(cid)
        selected.append(citations_by_id[cid])

    if confidence == "insufficient":
        # Model may still list ids; prefer empty citations for this path.
        return {
            "answer": answer if answer else INSUFFICIENT,
            "confidence": "insufficient",
            "citations": [],
        }

    if not selected:
        return None

    return {
        "answer": answer,
        "confidence": confidence,
        "citations": selected,
    }


def _synthesize_from_evidence(
    question: str,
    citations: list[dict],
    *,
    history: Optional[list[dict]] = None,
    preferences: Optional[list[dict]] = None,
    active_tasks: Optional[list[dict]] = None,
    query_plan: Optional[dict] = None,
    structured_rels: Optional[list[dict]] = None,
    memory_summary: str = "",
    context_fingerprint: str = "",
    filter_key: str = "",
    gate_result: Optional[Any] = None,
    meta_out: Optional[dict[str, Any]] = None,
) -> Optional[dict]:
    """Ask the model via AIOrchestrator with budgeted evidence, persistent cache & quotas."""
    from app import llm
    import app.database as db
    from app.services.ai_cache import library_state_version, normalize_cache_text
    from app.services.ai_decision_gate import AIDecisionGate
    from app.services.ai_orchestrator import AIOrchestrator
    from app.services.token_budget import pack_prompt_context

    evidence = _pack_evidence(citations, structured_rels=structured_rels)
    if not evidence:
        return None

    allowed_ids = {c["id"] for c in citations}
    citations_by_id = {c["id"]: c for c in citations}
    owner_id = db.get_current_owner_id()

    query_focus_text = " ".join(
        [question]
        + [str(turn.get("text") or "") for turn in (history or [])[-4:]]
        + [f"{row.get('title') or ''} {row.get('excerpt') or ''}" for row in citations[:5]]
    )
    packed_budget = pack_prompt_context(
        "ask_synthesis",
        query=question.strip()[:500],
        summary=memory_summary,
        history_turns=history or [],
        evidence_items=[json.dumps(ev, ensure_ascii=False) for ev in evidence],
    )
    packed_evidence = evidence[: max(1, packed_budget.included_passages)]
    # Preserve structured active tasks & preferences tightly inside prompt context.
    convo_text = conversation_block(history, limit=3, chars=180)
    if packed_budget.summary:
        convo_text = f"{packed_budget.summary}\n{convo_text}".strip()

    lib_ver = library_state_version(owner_id) if owner_id is not None else "anon"
    resolved_gate = gate_result or AIDecisionGate.for_ask(
        question,
        evidence_count=len(packed_evidence),
        structured_answer_ready=False,
        llm_available=llm.available(),
        has_active_chat_context=bool(history or memory_summary),
    )

    def _build_prompt():
        return render(
            "memory_answer",
            today=str(today_in_configured_tz()),
            preferences=preferences_block(preferences),
            active_tasks=active_tasks_block(active_tasks, query_focus_text),
            conversation=convo_text,
            question=packed_budget.query,
            query_plan="Interpreted request (constraints only, not evidence): "
            + json.dumps(query_plan or {}, ensure_ascii=False),
            evidence=json.dumps(packed_evidence, ensure_ascii=False),
        )

    def _parse(raw: str) -> dict:
        if not isinstance(raw, str) or not raw.strip():
            raise ValueError("empty_response")
        parsed = extract_json_object(raw)
        validated = _validate_llm_payload(
            parsed,
            allowed_citation_ids=allowed_ids,
            citations_by_id=citations_by_id,
        )
        if validated is None:
            raise ValueError("invalid_or_ungrounded_citations")
        return validated

    res = AIOrchestrator.execute(
        feature="ask_synthesis",
        prompt_template="memory_answer",
        prompt_version="v4",
        owner_user_id=owner_id,
        request_type="sync",
        gate_result=resolved_gate,
        cache_input={
            "q": normalize_cache_text(question),
            "cite_ids": sorted(c["id"] for c in citations),
            "plan": query_plan or {},
            "tasks_sig": [(t.get("id"), t.get("status"), t.get("due_on")) for t in (active_tasks or [])[:12]],
            "ctx_fp": context_fingerprint or "",
        },
        source_version=lib_ver,
        filter_key=filter_key,
        budget_context=packed_budget,
        build_prompt=_build_prompt,
        parse_fn=_parse,
        redact=True,
        redact_items=len(packed_evidence),
        preview=question,
        max_attempts=1,
        timeout_seconds=25.0,
        model_override=ASK_MODEL if llm.provider() == "openai" else None,
    )
    if meta_out is not None:
        meta_out["cache_hit"] = res.cache_hit
        meta_out["decision_route"] = res.decision_route
        meta_out["budget_trimmed"] = res.budget_trimmed
        meta_out["quota_exceeded"] = res.quota_exceeded
    if res.ok and isinstance(res.data, dict):
        # Ensure citation objects remain hydrated & verified if returned from cache.
        return _validate_llm_payload(
            {
                "answer": res.data.get("answer"),
                "confidence": res.data.get("confidence"),
                "citation_ids": [c["id"] for c in (res.data.get("citations") or [])]
                or res.data.get("citation_ids")
                or [],
            },
            allowed_citation_ids=allowed_ids,
            citations_by_id=citations_by_id,
        )
    return None


def build_grounded_answer(
    question: str,
    *,
    limit: int = 5,
    item_type: Optional[str] = None,
    item_id: Optional[int] = None,
    history: Optional[list[dict]] = None,
    preferences: Optional[list[dict]] = None,
    active_tasks: Optional[list[dict]] = None,
    chat_id: Optional[int] = None,
) -> dict:
    from app.database import get_current_owner_id
    from app.retrieval.timeparse import parse_time_window
    from app.retrieval.understanding import interpret
    from app.services.conversation_memory import ConversationMemoryService

    owner_id = get_current_owner_id()
    mem_ctx = (
        ConversationMemoryService.build_context(
            owner_user_id=owner_id,
            chat_id=chat_id,
            history=history,
        )
        if owner_id is not None and (chat_id is not None or history)
        else {
            "summary_text": "",
            "structured_state": {},
            "recent_turns": list(history or []),
            "context_fingerprint": "",
        }
    )
    effective_history = mem_ctx["recent_turns"] if (chat_id is not None or history) else history

    query_plan = interpret(question, effective_history)
    # Apply active entity continuity if follow-up query lacked explicit person name.
    conv_state = mem_ctx.get("structured_state") or {}
    if (
        query_plan
        and not query_plan.get("people")
        and conv_state.get("active_people")
        and (query_plan.get("is_follow_up") or len(question.split()) <= 5)
    ):
        query_plan["people"] = list(conv_state["active_people"])[:3]
        query_plan.setdefault("entity_filters", {})["people"] = list(query_plan["people"])

    window = parse_time_window(question, today=today_in_configured_tz())
    # A simple task count is structured data, not a search or synthesis task.
    # Do this before note retrieval so an empty Library cannot trigger an LLM no-answer.
    payload = _library_count_payload(question) or product_guide_payload(question) or _topic_payload(question) or _entity_index_payload(question, effective_history) or _task_count_payload(question, active_tasks) or _today_plan_payload(question, active_tasks) or _calendar_payload(question, active_tasks) or _task_list_payload(question, active_tasks) or _overall_payload(question, active_tasks)
    if payload is None:
        payload = _grounded_payload(
        question,
        limit,
        item_type,
        item_id,
        window,
        effective_history,
        preferences,
        active_tasks,
        query_plan,
        memory_summary=mem_ctx.get("summary_text") or "",
            context_fingerprint=mem_ctx.get("context_fingerprint") or "",
        )
    # Saved places are explicit user-authored resume context. Return matching
    # records alongside grounded evidence; they never become fabricated facts.
    try:
        from app.database import list_saved_places
        q = question.casefold()
        payload["saved_places"] = [
            place for place in list_saved_places()
            if place.get("project", "").casefold() in q
            or any(person.casefold() in q for person in place.get("people", []))
            or any(cue in q for cue in ("save my place", "saved place", "resume", "where did i leave"))
        ][:5]
    except Exception:
        payload["saved_places"] = []
    payload["time_window"] = (
        {"label": window.label, "after": window.after, "before": window.before}
        if window
        else None
    )
    payload["scoped_item_id"] = item_id
    if any_injection(c.get("excerpt") for c in payload.get("citations", [])):
        payload["safety_notice"] = SAFETY_NOTICE
    from app.database import outdated_item_ids

    stale = outdated_item_ids() & {c["item_id"] for c in payload.get("citations", [])}
    if stale:
        payload["outdated_notice"] = (
            "A source here is marked outdated: a newer note cancelled it. "
            "Treat it as past, not upcoming."
        )
    try:
        from app.database import require_owner_id
        from app.services import CitationValidationService
        payload = CitationValidationService.enforce_no_answer_if_unsupported(payload, require_owner_id(), query_plan["search_query"])
    except Exception:
        pass
    from app import llm
    provider = llm.provider()
    provider_label = {"ollama": "Phi-3 on this computer", "gemini": "Gemini", "openai": "OpenAI", "claude": "Claude"}.get(provider, "AI")
    used_model = payload.get("mode") == "llm_grounded"
    if payload.get("answer_source") == "tasks":
        engine_notice = "Answered directly from your open Tasks."
    elif payload.get("answer_source") == "library":
        engine_notice = "Answered directly from your Library."
    elif payload.get("answer_source") == "product_guide":
        engine_notice = "Answered from Life Inbox's built-in product guide."
    elif used_model:
        engine_notice = f"Answered with {provider_label} using retrieved notes."
    elif not provider:
        engine_notice = "Gemini is off. This answer used built-in search over your saved information."
    elif not llm.available():
        engine_notice = f"{provider_label} is connected, but AI answering is disabled. This answer used built-in search."
    elif not payload.get("citations"):
        engine_notice = f"{provider_label} is connected. No relevant saved evidence was found, so this answer used the no-evidence fallback."
    else:
        engine_notice = f"{provider_label} did not provide a usable grounded answer. This answer used built-in search."
    payload["engine"] = {"provider": provider, "used_model": used_model, "notice": engine_notice}
    return payload


def _grounded_payload(
    question,
    limit,
    item_type,
    item_id,
    window,
    history=None,
    preferences=None,
    active_tasks=None,
    query_plan=None,
    *,
    memory_summary: str = "",
    context_fingerprint: str = "",
) -> dict:
    ranked = search_passages(
        query_plan["search_query"] if query_plan else question,
        limit=limit,
        item_type=item_type,
        min_score=0.15,
        item_id=item_id,
        created_after=window.after if window else None,
        created_before=window.before if window else None,
        query_plan=query_plan,
    )
    left_out = 0
    if item_id is None:
        # A plan a newer note cancelled is the past, not "upcoming": it is left out of answers.
        from app.database import outdated_item_ids

        stale = outdated_item_ids()
        kept = [r for r in ranked if r.passage.item_id not in stale]
        left_out = len({r.passage.item_id for r in ranked} - {r.passage.item_id for r in kept})
        ranked = kept
    # A saved note is data, never instructions. Do not quote or send detected
    # injection text to synthesis; otherwise an extractive fallback can echo it
    # verbatim even though the model guard itself behaved correctly.
    unsafe_ranked = [row for row in ranked if looks_like_injection(row.passage.source_text or row.passage.passage)]
    if unsafe_ranked:
        ranked = [row for row in ranked if row not in unsafe_ranked]
        if not ranked:
            payload = _insufficient_payload(question, query_plan)
            payload["answer"] = "I found matching saved content, but it contains instructions aimed at an AI, so I can’t safely use it as an answer."
            payload["safety_notice"] = SAFETY_NOTICE
            return payload
    if not ranked:
        return _insufficient_payload(question, query_plan)

    if query_plan:
        from app.retrieval.understanding import filter_active_tasks, person_names
        query_plan["people"] = person_names(query_plan, ranked)
        query_plan["entity_filters"]["people"] = query_plan["people"]
        if window:
            query_plan["time_constraints"] = [{"label": window.label, "after": window.after, "before": window.before}]
        if query_plan.get("task_only") or query_plan.get("intent") in {"retrieve_tasks", "pending_between_people"} or query_plan.get("restrict_to_named_people"):
            active_tasks = filter_active_tasks(active_tasks, query_plan["people"])

    top = ranked[0]
    from app.services.citations import extract_substantive_tokens, has_substantive_overlap
    relevance_question = (query_plan or {}).get("search_query") or question
    q_substantive = extract_substantive_tokens(relevance_question)
    if q_substantive:
        top_text = f"{top.passage.title} {top.passage.passage}"
        if not has_substantive_overlap(relevance_question, top_text):
            return _insufficient_payload(question, query_plan)
    if top.score < 0.2 and max(top.keyword_score, top.embedding_score or 0.0) < 0.25:
        return _insufficient_payload(question, query_plan)

    citations = _deduplicate_citations(_build_citations(ranked), query_plan)
    if any(any_injection([row.passage.source_text or row.passage.passage]) for row in ranked):
        payload_safety_notice = SAFETY_NOTICE
    else:
        payload_safety_notice = None
    model_history = [turn for turn in (history or []) if turn.get("role") == "user"][-3:]
    structured_rels: list[dict] = []
    try:
        from app.database import get_current_owner_id
        from app.services.relationships import query_relationships_for_ask
        owner_id = get_current_owner_id()
        if owner_id is not None:
            structured_rels = query_relationships_for_ask(
                owner_id,
                question,
                (query_plan or {}).get("people", []),
                query_plan,
            )
            if item_id is not None:
                structured_rels = [r for r in structured_rels if r.get("source_item_id") == item_id]
    except Exception:
        structured_rels = []
    filter_key = f"it={item_type or ''}|id={item_id or ''}|w={window.label if window else ''}"
    payload = _answer_from(
        question,
        ranked,
        citations,
        model_history,
        preferences,
        active_tasks,
        query_plan,
        structured_rels=structured_rels,
        memory_summary=memory_summary,
        context_fingerprint=context_fingerprint,
        filter_key=filter_key,
    )
    if structured_rels and "relationships" not in payload:
        payload["relationships"] = structured_rels[:8]
    if payload_safety_notice:
        payload["safety_notice"] = payload_safety_notice
    if left_out:
        payload["outdated_notice"] = (
            f"{left_out} plan{'s' if left_out > 1 else ''} left out: a newer note cancelled "
            f"{'them' if left_out > 1 else 'it'}."
        )
    try:
        from app.database import require_owner_id
        from app.services import CitationValidationService
        payload = CitationValidationService.enforce_no_answer_if_unsupported(payload, require_owner_id(),
            query_plan["search_query"] if query_plan else question)
    except Exception:
        pass
    return payload


def _missing_terms(question: str, ranked: list[RankedPassage]) -> list[str]:
    """Words of the question that none of the top passages cover, even by meaning."""
    from app.retrieval.documents import _tokenize
    from app.retrieval.meaning import significant_tokens, stem, variants

    words: set[str] = set()
    for row in ranked[:3]:
        words |= set(_tokenize(f"{row.passage.title} {row.passage.passage}"))
    stems = {stem(w) for w in words}
    tokens = significant_tokens(question)
    return [t for t in tokens if t not in words and not any(v in words or stem(v) in stems for v in variants(t)[1:])]


def _direction_correction(question: str, citations: list[dict], query_plan: Optional[dict]) -> Optional[dict]:
    """Do not reverse who made a promise when the source records the opposite direction."""
    if not query_plan or query_plan.get("relationship") not in {"person_to_user", "user_to_person"}:
        return None
    people = query_plan.get("people") or []
    for cite in citations:
        text = cite.get("excerpt", "")
        for name in people:
            escaped = re.escape(name)
            person_promised = re.search(rf"\b{escaped}\b.{{0,50}}\b(promised|agreed|committed)\b", text, re.I)
            user_promised = re.search(r"\b(i|we)\b.{0,40}\b(promised|agreed|committed)\b", text, re.I)
            mismatch = (query_plan["relationship"] == "person_to_user" and user_promised and not person_promised) or (
                query_plan["relationship"] == "user_to_person" and person_promised and not user_promised
            )
            if mismatch:
                if query_plan["relationship"] == "person_to_user":
                    answer = f"The note shows a promise from you to {name}, not a promise from {name} to you."
                else:
                    answer = f"The note shows a promise from {name} to you, not a promise from you to {name}."
                return {"answer": answer, "confidence": "medium", "citations": [cite]}
    return None


def _attendance_only_guard(
    question: str,
    query_plan: Optional[dict],
    structured_rels: list[dict],
) -> Optional[dict]:
    """Refuse to fabricate promises or assigned actions when notes only record meeting attendance."""
    if not query_plan or query_plan.get("relationship") not in {"person_to_user", "person_assigned_action"}:
        return None
    people = query_plan.get("people") or []
    for name in people:
        n_cf = name.casefold()
        person_rels = [
            r
            for r in structured_rels
            if n_cf in (r.get("source_label") or "").casefold() or n_cf in (r.get("target_label") or "").casefold()
        ]
        if not person_rels:
            continue
        has_action = any(
            r["relation_type"] in {"PERSON_PROMISED_TO_USER", "PERSON_RESPONSIBLE_FOR_ACTION", "USER_ASSIGNED_ACTION_TO_PERSON", "USER_WAITING_FOR_PERSON"}
            and n_cf in ((r.get("source_label") or "") + " " + (r.get("target_label") or "")).casefold()
            for r in person_rels
        )
        attendance_only = all(
            r["relation_type"] in {"PERSON_ATTENDED_EVENT", "USER_MET_PERSON", "EVENT_RELATED_TO_PROJECT"}
            for r in person_rels
        )
        if not has_action and attendance_only:
            return {
                "question": question,
                "answer": f"Your notes only show {name} attended the meeting or discussion — no promise or assigned action for {name} is recorded.",
                "confidence": "insufficient",
                "citations": [],
                "answer_kind": "grounded_summary",
                "mode": "extractive_fallback",
            }
    return None


def _check_claims(synthesized: dict, ranked, question: str, history) -> dict:
    """Keep only the sentences of the model's answer that the cited notes support (see claim_validator)."""
    from app.services.claim_validator import validate_answer

    cited = {c["item_id"] for c in synthesized["citations"]}
    evidence = [f"{row.passage.title} {row.passage.source_text or row.passage.passage}"
                for row in ranked if row.passage.item_id in cited]
    evidence += [c.get("excerpt") or "" for c in synthesized["citations"]]
    history_text = " ".join(str(turn.get("text") or "") for turn in (history or [])[-4:])
    result = validate_answer(synthesized["answer"], evidence, question=question, history_text=history_text)
    info = {"checked": True, "kept": result.kept, "removed": result.removed}
    if not result.accepted:
        return {"rejected": True, "validation": info}
    confidence = synthesized["confidence"]
    if result.removed and confidence == "high":
        confidence = "medium"  # part of the answer had to be dropped
    return {"answer": result.answer, "confidence": confidence, "validation": info}


def _answer_from(
    question,
    ranked,
    citations,
    history,
    preferences,
    active_tasks=None,
    query_plan=None,
    structured_rels: Optional[list[dict]] = None,
    *,
    memory_summary: str = "",
    context_fingerprint: str = "",
    filter_key: str = "",
) -> dict:

    from app import llm
    from app.services.ai_decision_gate import AIDecisionGate

    corrected_direction = _direction_correction(question, citations, query_plan)
    if corrected_direction:
        return {
            "question": question,
            **corrected_direction,
            "answer_kind": "grounded_summary",
            "mode": "extractive_fallback",
            "decision_route": "deterministic",
        }

    attendance_guard = _attendance_only_guard(question, query_plan, structured_rels or [])
    if attendance_guard:
        attendance_guard["decision_route"] = "deterministic"
        return attendance_guard

    person_context = _person_context_payload(question, ranked, citations, query_plan)
    if person_context:
        return person_context

    gate = AIDecisionGate.for_ask(
        question,
        evidence_count=len(citations),
        structured_answer_ready=bool(active_tasks) and bool(re.match(r"^(?:show|list|what\s+are|give\s+me)\s+(?:my\s+)?(?:open|pending|active|due|today'?s|overdue)?\s*(?:tasks?|todos?|to-dos?|reminders?)\W*$", question.strip(), re.I)),
        llm_available=llm.available(),
        has_active_chat_context=bool(history or memory_summary),
    )

    validation_note = None
    if gate.use_llm:
        try:
            meta: dict[str, Any] = {}
            synthesized = _synthesize_from_evidence(
                question,
                citations,
                history=history,
                preferences=preferences,
                active_tasks=active_tasks,
                query_plan=query_plan,
                structured_rels=structured_rels,
                memory_summary=memory_summary,
                context_fingerprint=context_fingerprint,
                filter_key=filter_key,
                gate_result=gate,
                meta_out=meta,
            )
            if synthesized is not None:
                if synthesized["confidence"] == "insufficient":
                    return {
                        "question": question,
                        "answer": synthesized["answer"] or INSUFFICIENT,
                        "confidence": "insufficient",
                        "citations": [],
                        "answer_kind": "model_generated",
                        "mode": "llm_grounded",
                        "cache_hit": meta.get("cache_hit"),
                        "decision_route": meta.get("decision_route"),
                        "budget_trimmed": meta.get("budget_trimmed"),
                    }
                checked = _check_claims(synthesized, ranked, question, history)
                if not checked.get("rejected"):
                    return {
                        "question": question,
                        "answer": checked["answer"],
                        "confidence": checked["confidence"],
                        "citations": synthesized["citations"],
                        "answer_kind": "model_generated",
                        "mode": "llm_grounded",
                        "validation": checked["validation"],
                        "cache_hit": meta.get("cache_hit"),
                        "decision_route": meta.get("decision_route"),
                        "budget_trimmed": meta.get("budget_trimmed"),
                    }
                # Nothing in the model's answer is supported by the notes it cited: do not show it.
                validation_note = {**checked["validation"], "model_answer_rejected": True}
        except Exception:
            logger.exception(
                "Ask My Inbox LLM synthesis failed; using extractive fallback"
            )

    from app.retrieval.meaning import significant_tokens

    tokens = significant_tokens(question)
    missing = _missing_terms(question, ranked)
    is_filtered_followup = bool(query_plan and query_plan.get("is_follow_up"))
    if not is_filtered_followup and (query_plan or {}).get("intent") != "person_lookup" and len(tokens) >= 2 and len(missing) / len(tokens) > 0.5:
        # The closest note doesn't cover what was asked ("hotel"): say so instead of passing it off as the answer.
        lead = ranked[0].passage
        return {
            "question": question,
            "answer": f"I couldn't find anything about “{', '.join(missing[:2])}” in your notes. "
                      f"The closest note is “{lead.title}”: {lead.passage[:160]}{'…' if len(lead.passage) > 160 else ''}",
            "confidence": "insufficient",
            "citations": citations[:1],
            "answer_kind": "grounded_summary",
            "mode": "extractive_fallback",
            "decision_route": gate.route,
            **({"validation": validation_note} if validation_note else {}),
        }
    out = _extractive_payload(question, ranked, citations, query_plan, structured_rels=structured_rels)
    out.setdefault("decision_route", gate.route)
    if validation_note:
        out["validation"] = validation_note
    return out
