"""A conversational assistant on top of the inbox (P1, P2, P3, P10, T13, T17).

It reads what the person typed, works out what they mean, and answers in one of four ways:
  * an answer from their notes (with sources),
  * a proposal they can confirm (add a task, move a date, remember a preference),
  * a question back when something is missing, or
  * a plain "no" for things chat is never allowed to do.

Nothing is changed by `handle_message`. A proposal only takes effect in `apply_proposal`,
which the person triggers by confirming it. Rules do the work first and cost nothing; a small
model is only asked when the rules cannot tell, and only if an API key is set.
"""

from __future__ import annotations

import json
import logging
import os
import re
import time
import uuid
from datetime import date
from typing import Optional

from app.organizer import extract_json_object, priority_for_text
from app.prompts import render, template_version

logger = logging.getLogger(__name__)

INTENT_LABELS = {
    "create_task": "Create task",
    "change_plan": "Change a plan",
    "aspiration": "Aspiration",
    "tentative_plan": "Tentative plan",
    "memory_question": "Memory question",
    "preference": "Preference",
    "delete_request": "Not allowed from chat",
    "other": "Note to self",
    "greeting": "Hello",
    "plan_day": "Plan my day",
    "overall_status": "Overall status",
    "blockers": "What's holding it up",
    "explain": "Why",
    "already_saved": "Already saved",
    "feeling": "How you feel",
    "task_list": "Your tasks",
}
_PLAN_DAY = re.compile(
    r"\b(plan (?:my|the|out my) day|plan (?:for )?today|today'?s plan|what should i (?:do|work on) today|my day plan|what'?s due|what is due|due this week|due today|due tomorrow|tasks? (?:due|pending|open)|open tasks?|pending tasks?|what(?:'s| is) on my schedule|schedule tomorrow|schedule today)\b", re.I
)
# "what tasks do I have?", "how many tasks are open?", "what is overdue?"
_TASK_LIST = re.compile(
    r"\b(?:how many|what|which|list|show(?: me)?|do i have any|any)\b[^.?!]{0,30}\b(?:tasks?|to-?dos?)\b"
    r"|\bwhat(?:'s| is| are)?\s+(?:my\s+)?overdue\b|\boverdue\s+(?:tasks?|items?)\b",
    re.I,
)
_OVERALL = re.compile(
    r"\b(how am i doing(?: overall)?|overall status|my overall status|how'?s it going|inbox status|general status)\b", re.I
)
_STOPPING = re.compile(
    r"\b(?:stopping|blocking|holding up|delaying|preventing|in the way of)\b\s*(?:me from\s+)?(?P<topic>.+?)\s*\??\s*$", re.I
)
_WHY = re.compile(r"^\s*why\b.*\b(suggest\w*|recommend\w*|remind\w*|show\w*|tell\w*|contact\w*|call\w*)\b", re.I)
_GREETING = re.compile(r"^\s*(hi+|hey+|hello+|yo|namaste|thanks|thank you|ok(?:ay)?|good (?:morning|evening|night))\b[\s!.?]*$", re.I)
HELP = (
    "Hi! Ask me about your notes, or tell me what to do: "
    "“Remind me to call the bank tomorrow”, “Move the insurance renewal to Friday”."
)

_WORDS = {"one": 1, "two": 2, "three": 3, "four": 4, "five": 5, "six": 6, "seven": 7, "eight": 8, "nine": 9, "ten": 10}
_NOT_NAMES = {
    "I", "Monday", "Tuesday", "Wednesday", "Thursday", "Friday", "Saturday", "Sunday", "January", "February",
    "March", "April", "May", "June", "July", "August", "September", "October", "November", "December", "Today",
    "Tomorrow", "Please", "Also", "Create", "Add", "Move", "Keep", "Which", "What", "When", "Who", "Where", "How",
}

_DELETE = re.compile(r"\b(delete|erase|wipe|remove|clear)\b.{0,30}\b(all|every|everything)\b", re.I)
_PREFERENCE = re.compile(
    r"\b(keep my (?:daily )?plan|limit my|cap my|from now on|always|never|i prefer|remember that i)\b", re.I
)
_CREATE = re.compile(
    r"^\s*(?:please\s+)?"
    r"(?:"
      r"(?:(?:create|add|make|new)\s+(?:a\s+|an\s+)?(?:new\s+)?(?:task|todo|to-do|reminder|item)?\s*(?:to|for|called)?\s*[:\-–]?\s*)"
      r"|(?:(?:task|todo|to-do|reminder)\s*[:\-–]\s*)"
      r"|(?:remind me(?:\s+to)?\s+)"
      r"|(?:remember to\s+)"
      r"|(?:don'?t forget to\s+)"
    r")(?P<text>.+)$",
    re.I,
)
# "I'm stressed, remind me to call the doctor": a request after a comma or "and" is still the request
_CREATE_INSIDE = re.compile(
    r"(?:[,.;!]\s*|\band\s+|\bbut\s+)(?:please\s+|can you\s+|could you\s+)?(?:remind me(?:\s+to)?|remember to|don'?t forget to)\s+(?P<text>.+)$",
    re.I,
)
_ACTION_START = re.compile(
    r"^\s*(?:please\s+)?(?:buy|call|email|phone|message|text|pay|book|clean|submit|send|schedule|order|pick up|meet|finish|complete|read|study|fix|check|write|update|renew|prepare|go to|visit)\b",
    re.I,
)
_CHANGE = re.compile(r"\b(move|push|shift|reschedule|postpone|delay|change)\b", re.I)
_COMPLETE = re.compile(r"\b(mark|set)\b.{0,40}\bdone\b|\b(finish|complete|completed|finished|tick off)\b", re.I)
_ASPIRATION = re.compile(
    r"\b(i want to|i'd like to|i would like to|i wish|i hope to|my goal is|i dream of|want to become)\b", re.I
)
_TENTATIVE = re.compile(
    r"\b(i should|i need to|i have to|i must|i ought to|i gotta|i might|i probably should|should probably)\b", re.I
)
_QUESTION = re.compile(
    r"\?\s*$|^\s*(?:what|which|when|who|where|how|why|do i|did i|have i|am i|is there|summari[sz]e|tell me|show me|find)\b",
    re.I,
)
# "I'm so stressed", "feeling really tired today", "ugh, this week is overwhelming", "I'm happy today!"
_LOW = r"stressed|stressful|anxious|nervous|sad|down|low|tired|tiring|exhausted|exhausting|drained|overwhelmed|overwhelming|burnt out|burned out|lonely|upset|angry|frustrated|worried|scared|hurt|bored|lost|stuck|sick|unwell"
_UP = r"happy|excited|grateful|thankful|proud|relieved|great|good|amazing|fantastic|calm|peaceful|motivated"
_FEELING = re.compile(
    r"\b(?:i(?:'m| am)|im|i feel|i'm feeling|i am feeling|feeling|i've been|ive been|i have been)\s+(?:so\s+|really\s+|very\s+|quite\s+|a bit\s+|kind of\s+|super\s+|pretty\s+|totally\s+)*"
    rf"(?P<mood>{_LOW}|{_UP})\b"
    rf"|^\s*(?:ugh+|uff+|sigh)\b.*\b(?P<mood2>{_LOW}|hard|rough|much|long)\b"
    rf"|\b(?:(?:this|the) (?:week|day|month)|today)\b.{{0,20}}\b(?:is|was|has been)\s+(?:so\s+|really\s+)?(?P<mood3>{_LOW}|hard|rough|crazy|hectic|long|great|amazing|good)\b",
    re.I,
)
_GOOD_MOODS = set(_UP.split("|")) | {"great", "amazing", "good"}


# "I already created a note", "I've saved it", "already added that"
_ALREADY = re.compile(
    r"\balready\b.{0,30}\b(?:note|noted|saved?|created|made|added|wrote|written|have it|there)\b"
    r"|\b(?:i've|ive|i have|i just)\s+(?:already\s+)?(?:saved|created|made|added|written|wrote|noted)\b",
    re.I,
)
_LOOKUP_STOP = set("""the a an and or to for of in on at by with about from this that it is are was be my me i you your
please also just some any can could would should will need want have has had get got do did make add create new task
note notes save saved remind reminder already""".split())
_PRONOUN = re.compile(r"\b(that|it|this|the task|them)\b", re.I)
_TIMING = re.compile(
    r"\b(?:by|on|before|for|due|until|to|at)?\s*"
    r"(tomorrow|today|tonight|next\s+(?:week|month)|this\s+weekend|(?:next\s+)?(?:mon|tues|wednes|thurs|fri|satur|sun)day"
    r"|in\s+\d+\s+days?|\d{4}-\d{2}-\d{2}|\d{1,2}(?::\d{2})?\s*(?:am|pm))\b",
    re.I,
)

_FIRST_STEPS = [
    ("health", "Take a 20-minute walk tomorrow"),
    ("fit", "Take a 20-minute walk tomorrow"),
    ("learn", "Spend 20 minutes learning it tomorrow"),
    ("read", "Read 10 pages tomorrow"),
    ("save", "Write down this month's expenses"),
    ("sleep", "Set a bedtime alarm for tonight"),
]


def _tidy(text: str) -> str:
    text = re.sub(r"\s+", " ", text).strip(" .,:;-–")
    return text[:1].upper() + text[1:]


# Joining words people put between "create a task" and the task itself ("a task of play football",
# "a reminder about the bill", "a task for me to call Rahul"). They are not part of the task.
_JOINING = re.compile(r"^\s*(?:(?:for\s+)?me\s+to|of|about|regarding|re|on|for|to|that|called|named|titled|saying)\b\s*[:\-–]?\s*", re.I)


def _without_joining_words(text: str) -> str:
    previous = None
    while previous != text:
        previous, text = text, _JOINING.sub("", text, count=1)
    return text.strip() or previous.strip()


def split_timing(text: str) -> tuple[str, Optional[str]]:
    """("Book tickets", "tomorrow") from "book tickets by tomorrow"."""
    match = _TIMING.search(text)
    if not match:
        return _tidy(text), None
    phrase = match.group(1).strip()
    rest = (text[: match.start()] + " " + text[match.end():]).strip()
    return _tidy(rest) or _tidy(text), phrase


def _count_from(text: str) -> Optional[int]:
    match = re.search(r"\b(\d{1,2}|" + "|".join(_WORDS) + r")\s+(?:tasks?|things|items)\b", text, re.I)
    if not match:
        return None
    token = match.group(1).lower()
    return int(token) if token.isdigit() else _WORDS[token]


def detect_intent(message: str) -> Optional[str]:
    """Rules first. None means "can't tell", and a small model may be asked."""
    m = message.strip()
    if _GREETING.match(m):
        return "greeting"
    if _ALREADY.search(m) and not _QUESTION.search(m):
        return "already_saved"
    # Only how they feel, with nothing asked of the app (a request or plan in the same words wins)
    asks = re.search(r"\b(?:remind me|create (?:a )?task|add (?:a )?task|make (?:a )?task|move|reschedule)\b", m, re.I)
    if _FEELING.search(m) and not (asks or _CREATE.match(m) or _ACTION_START.search(m) or _TENTATIVE.search(m) or _ASPIRATION.search(m)):
        return "feeling"
    if _DELETE.search(m):
        return "delete_request"
    if _OVERALL.search(m):
        return "overall_status"
    if _PLAN_DAY.search(m):
        return "plan_day"
    if _TASK_LIST.search(m) and not _CREATE.match(m):
        return "task_list"
    if _STOPPING.search(m) and re.match(r"^\s*(what|who|why|which|how)", m, re.I):
        return "blockers"
    if _WHY.match(m):
        return "explain"
    if _CREATE.match(m) or _CREATE_INSIDE.search(m):
        return "create_task"
    if _ACTION_START.search(m) and not _QUESTION.search(m):
        return "create_task"
    if _PREFERENCE.search(m):
        return "preference"
    if _COMPLETE.search(m) or (_CHANGE.search(m) and re.search(r"\b(to|until|by|for)\b", m, re.I)):
        return "change_plan"
    if _ASPIRATION.search(m):
        return "aspiration"
    if _TENTATIVE.search(m):
        return "tentative_plan"
    if _QUESTION.search(m):
        return "memory_question"
    return None


def _classify_with_small_model(message: str) -> str:
    from app import llm
    from app.privacy import prepare

    prompt, template = render("intent_classify", message=message[:500])
    prompt = prepare("assistant", prompt, template=template, items=1, preview=message)
    parsed = extract_json_object(llm.complete(prompt, timeout=30))
    kind = parsed.get("intent") if isinstance(parsed, dict) else None
    return kind if kind in INTENT_LABELS and kind != "delete_request" else "other"


def _first_step(goal: str) -> str:
    lower = goal.lower()
    for needle, step in _FIRST_STEPS:
        if needle in lower:
            return step
    return "Spend 15 minutes on it tomorrow"


def _names(message: str) -> list[str]:
    found = re.findall(r"(?<!^)(?<![.!?]\s)\b([A-Z][a-z]{2,})\b", message)
    return list(dict.fromkeys(n for n in found if n not in _NOT_NAMES))


def _task_proposal(text: str, timing: Optional[str], source: Optional[str]) -> dict:
    """`source` is the person's own words, kept as a note behind the task. A plain
    "create a task: ..." command has no separate thought to keep, so it gets none."""
    from app.attention.dates import parse_timing_phrase

    parsed = parse_timing_phrase(timing) if timing else None
    return {
        "type": "create_task",
        "text": text,
        "priority": priority_for_text(text),
        "timing_text": timing,
        "due_on": parsed.normalized_iso if parsed else None,
        "source_text": source[:500] if source else None,
        "idempotency_key": uuid.uuid4().hex,
    }


def _resolve_target(message: str, history: list[dict], open_tasks: list[dict]) -> tuple[Optional[dict], list[dict]]:
    """Which task does the message mean? ("that" = the last task talked about.) Returns (task, candidates)."""
    by_id = {t["id"]: t for t in open_tasks}
    last = (history or [{}])[-1]
    if last.get("role") == "assistant" and (last.get("ref") or {}).get("task_id") in by_id:
        return by_id[last["ref"]["task_id"]], []  # the task the person just picked or just made
    if _PRONOUN.search(message):
        for turn in reversed(history or []):
            ref = turn.get("ref") or {}
            if ref.get("task_id") in by_id:
                return by_id[ref["task_id"]], []
        if open_tasks:
            return max(open_tasks, key=lambda t: t["created_at"]), []
    words = set(re.findall(r"[a-z]{3,}", message.lower()))
    best, best_score = None, 0.0
    for task in open_tasks:
        task_words = set(re.findall(r"[a-z]{3,}", task["text"].lower()))
        if task_words:
            score = len(words & task_words) / len(task_words)
            if score > best_score:
                best, best_score = task, score
    if best is not None and best_score >= 0.5:
        return best, []
    return None, sorted(open_tasks, key=lambda t: t["created_at"], reverse=True)[:3]


def _lookup_words(text: str) -> set[str]:
    return {w for w in re.findall(r"[a-z0-9]{3,}", text.lower()) if w not in _LOOKUP_STOP}


def _best_line(text: str, words: set[str]) -> str:
    """The line of a note that says the most about what was asked ("book movie ticket for odessy")."""
    lines = [ln.strip() for ln in (text or "").splitlines() if ln.strip()]
    if not lines:
        return ""
    line = max(lines, key=lambda ln: (len(words & _lookup_words(ln)), len(ln)))
    line = re.sub(r"\s+", " ", line)[:120]
    return line[:1].upper() + line[1:]


def find_saved(text: str, items: list[dict], tasks: list[dict]) -> dict:
    """Is this already in the person's notes or tasks? Every word they used (leaving out little words)
    must be there. Returns {"task": open task or None, "note": item or None, "line": best line of the note}."""
    from app.attention.overview import note_label

    words = _lookup_words(text)
    found = {"task": None, "note": None, "line": "", "label": ""}
    if not words:
        return found

    def cover(other: str) -> float:
        return len(words & _lookup_words(other)) / len(words)

    open_tasks = [t for t in tasks if t.get("status", "open") == "open"]
    notes = [i for i in items if (i.get("raw_text") or i.get("extracted_text"))]
    note = max(notes, key=lambda i: (cover(f"{i.get('title') or ''} {i.get('extracted_text') or i.get('raw_text')}"), i.get("created_at") or ""), default=None)
    if note and cover(f"{note.get('title') or ''} {note.get('extracted_text') or note.get('raw_text')}") >= 0.99:
        found.update(note=note, label=note_label(note), line=_best_line(note.get("extracted_text") or note.get("raw_text"), words))
    else:
        note = None  # a note that does not say what was asked is not "this"
    linked = [t for t in open_tasks if note and note["id"] in (t.get("source_item_ids") or [])]
    matching = [t for t in open_tasks if cover(t["text"]) >= 0.99]
    found["task"] = (linked or matching or [None])[0]
    return found


def _when_saved(item: dict) -> str:
    from app.attention.dates import today_in_configured_tz

    try:
        days = (today_in_configured_tz() - date.fromisoformat(str(item.get("created_at"))[:10])).days
    except ValueError:
        return "earlier"
    return "today" if days <= 0 else "yesterday" if days == 1 else f"{days} days ago" if days < 7 else "earlier"


def _found_reply(kind: str, found: dict, *, said_already: bool = False) -> Optional[dict]:
    """What to say when it is already saved: the note (one tap opens it), any task, and the one useful next step."""
    note, task = found["note"], found["task"]
    card = {"item_id": note["id"], "title": found["label"], "created_at": note.get("created_at")} if note else None
    if task:
        from app.attention.dates import today_in_configured_tz
        from app.attention.overview import _when

        due = f", {_when(task, today_in_configured_tz()).lower()}" if task.get("due_on") else ""
        lead = "Right, and there's" if said_already else "You already have this. There's"
        return _reply(kind, "info", f"{lead} a task for it: “{task['text']}”{due}. Nothing new needed.", found=card,
                      resolved={"that": {"task_id": task["id"], "text": task["text"]}})
    if not note:
        return None
    lead = "Got it, it's in your notes" if said_already else f"You saved this {_when_saved(note)}"
    text, timing = split_timing(found["line"] or found["label"])
    return _reply(
        kind, "clarify", f"{lead}: “{found['label']}”. Want it as a task too?", found=card,
        options=[
            {"label": "Make it a task", "proposal": {
                "type": "task_from_note", "item_id": note["id"], "text": text[:200],
                "priority": priority_for_text(text), "timing_text": timing}},
            {"label": "Not now", "proposal": {"type": "ack", "text": "Okay. It stays a note."}},
        ],
    )


def _today_iso() -> str:
    from app.attention.dates import today_in_configured_tz

    return today_in_configured_tz().isoformat()


def _reply(kind: str, mode: str, text: str, **extra) -> dict:
    return {
        "intent": {"kind": kind, "label": INTENT_LABELS[kind]},
        "mode": mode,
        "reply": text,
        "proposal": None,
        "options": [],
        "answer": None,
        "resolved": None,
        **extra,
    }


def handle_message(message: str, history: list[dict], *, preferences: list[dict], open_tasks: list[dict]) -> dict:
    """Understand one message. Never changes anything."""
    started = time.perf_counter()
    message = message.strip()[:500]
    history = (history or [])[-6:]
    route = {"name": "rules", "reason": "Plain wording the rules understand. No model used."}

    kind = detect_intent(message)
    from app import llm

    if kind is None and llm.available():
        try:
            kind = _classify_with_small_model(message)
            route = {"name": "small_model", "reason": "Wording the rules could not place."}
        except Exception:
            kind = None
    kind = kind or "other"

    result = _handle(kind, message, history, preferences, open_tasks, route)
    route = result.pop("_route", route)
    route["ms"] = round((time.perf_counter() - started) * 1000)
    from app.privacy import estimate_cost, take_sent_chars

    route["tokens"], route["cost_usd"] = estimate_cost(take_sent_chars())
    route["cost_usd"] = round(route["cost_usd"], 6)
    try:
        from app import database as _db

        _db.log_route(route=route["name"], intent=kind, ms=route["ms"], tokens=route["tokens"], cost_usd=route["cost_usd"])
    except Exception:
        logger.warning("Could not record the route log.", exc_info=True)
    # The context budget: how much is ever sent, whichever route answers.
    route["budget"] = {"history_turns": 6, "chars_per_turn": 300, "evidence_passages": 5, "evidence_chars": 6000}
    result["route"] = route
    result["understood"] = {
        "intent": INTENT_LABELS[kind],
        "names": _names(message),
        "context": {"messages": len(history), "open_tasks": len(open_tasks), "preferences": len(preferences)},
    }
    result["template"] = (
        {"name": "memory_answer", "version": template_version("memory_answer")}
        if kind == "memory_question"
        else None
    )
    return result


def _handle(kind, message, history, preferences, open_tasks, route) -> dict:
    if kind == "greeting":
        return _reply(kind, "info", HELP)

    if kind in ("plan_day", "overall_status", "blockers", "explain"):
        from app import database as db
        from app.assistant_insight import overall_summary, plan_my_day, whats_stopping, why_suggesting
        from app.attention.dates import today_in_configured_tz

        items, tasks = db.list_items_from_db(limit=None), db.list_tasks_from_db("all")
        if kind == "overall_status":
            answer = overall_summary(message, items, tasks, today_in_configured_tz())
        elif kind == "plan_day":
            answer = plan_my_day(message, items, tasks, preferences, today_in_configured_tz())
        elif kind == "blockers":
            answer = whats_stopping(message, _STOPPING.search(message).group("topic"), items, tasks)
        else:
            answer = why_suggesting(message, history, items, tasks)
        return _reply(kind, "answer", answer["answer"], answer=answer)

    if kind == "task_list":
        from app.assistant_insight import task_list_answer
        from app.attention.dates import today_in_configured_tz

        answer = task_list_answer(message, open_tasks, today_in_configured_tz())
        return _reply(kind, "answer", answer["answer"], answer=answer)

    if kind == "already_saved":
        from app import database as db

        # what they said before this is what they already saved
        earlier = [t["text"] for t in history if t.get("role") == "user" and t.get("text", "").strip() != message]
        subject = earlier[-1] if earlier else _ALREADY.sub("", message)
        found = find_saved(subject, db.list_items_from_db(limit=None), db.list_tasks_from_db("open"))
        reply = _found_reply(kind, found, said_already=True)
        if reply:
            return reply
        if not earlier:
            return _reply(kind, "info", "Okay. Tell me what it was about and I'll find it.")
        return _reply(
            kind, "clarify", f"I couldn't find a note about “{_tidy(subject)[:60]}” yet. Want me to save one?",
            options=[
                {"label": "Save as a note", "proposal": {"type": "save_note", "text": subject[:500]}},
                {"label": "Not now", "proposal": {"type": "ack", "text": "Okay, nothing saved."}},
            ],
        )

    if kind == "feeling":
        # A feeling is not a task. Acknowledge it, offer to keep it, and point at the lightest next step.
        match = _FEELING.search(message)
        mood = ((match and (match.group("mood") or match.group("mood2") or match.group("mood3"))) or "").lower()
        due_today = [t for t in open_tasks if (t.get("due_on") or "")[:10] <= _today_iso() and t.get("due_on")]
        if mood in _GOOD_MOODS:
            text = "That's lovely to hear. Want to keep it as a note, so you can look back on days like this?"
        elif due_today:
            n = len(due_today)
            text = (f"That sounds like a lot. You have {n} thing{'s' if n > 1 else ''} due. "
                    "One at a time is enough; “What should I do today?” shows just the first few.")
        else:
            text = "That sounds hard. Nothing is due today, so it's okay to take it slow. Want to keep this as a note?"
        return _reply(kind, "clarify", text, options=[
            {"label": "Keep it as a note", "proposal": {"type": "save_note", "text": message[:500]}},
            {"label": "Not now", "proposal": {"type": "ack", "text": "Okay. I'm here when you need me."}},
        ])

    if kind == "delete_request":
        return _reply(
            kind,
            "refused",
            "I can't delete from chat. You can delete notes in Library, one at a time, each with a confirm step.",
        )

    if kind == "create_task":
        match = _CREATE.match(message) or _CREATE_INSIDE.search(message)
        text, timing = split_timing(_without_joining_words(match.group("text")) if match else message)
        proposal = _task_proposal(text, timing, None)
        return _reply(kind, "proposal", f"Add this task? “{text}”", proposal=proposal)

    if kind == "tentative_plan":
        action = _TENTATIVE.sub("", message, count=1)
        action = re.sub(r"^\s*(?:probably|also|really)\s+", "", action, flags=re.I)
        text, timing = split_timing(action)
        proposal = _task_proposal(text, timing, message)
        return _reply(kind, "proposal", "That sounds like a task. Want me to add it?", proposal=proposal)

    if kind == "aspiration":
        goal = _tidy(_ASPIRATION.sub("", message, count=1)) or _tidy(message)
        step = _first_step(goal)
        options = [
            {"label": step, "proposal": _task_proposal(step, "tomorrow", message)},
            {"label": "Keep it as a goal", "proposal": {"type": "save_note", "text": message[:500]}},
        ]
        return _reply(kind, "clarify", "That's a goal, not a task. Want one small first step?", options=options)

    if kind == "preference":
        count = _count_from(message)
        if count:
            key, value, label = "daily_plan_max", str(count), f"Daily plan: {count} tasks max"
        else:
            key = "note:" + uuid.uuid5(uuid.NAMESPACE_URL, message.lower()).hex[:10]
            value, label = message[:200], _tidy(message[:120])
        options = [
            {"label": "Every day", "proposal": {"type": "save_preference", "key": key, "value": value, "label": label}},
            {"label": "Just today", "proposal": {"type": "ack", "text": "Okay, just for today."}},
        ]
        return _reply(kind, "clarify", "Should I remember this for every day, or just today?", options=options)

    if kind == "change_plan":
        task, candidates = _resolve_target(message, history, open_tasks)
        if task is None:
            options = [
                {"label": c["text"], "proposal": None, "task_id": c["id"]} for c in candidates
            ]
            return _reply(kind, "clarify", "Which task do you mean?", options=options)
        resolved = {"that": {"task_id": task["id"], "text": task["text"]}}
        if _COMPLETE.search(message) and not re.search(r"\b(move|push|shift|reschedule|postpone)\b", message, re.I):
            return _reply(
                kind, "proposal", f"Mark “{task['text']}” as done?",
                proposal={"type": "complete", "task_id": task["id"], "text": task["text"]}, resolved=resolved,
            )
        _, phrase = split_timing(re.sub(r"^.*?\b(to|until|by|for)\b", "", message, count=1, flags=re.I) or message)
        from app.attention.dates import parse_timing_phrase

        parsed = parse_timing_phrase(phrase) if phrase else None
        if parsed is None or parsed.due_date is None:
            return _reply(kind, "clarify", f"What date should I move “{task['text']}” to?", resolved=resolved)
        return _reply(
            kind, "proposal",
            f"Move “{task['text']}” to {parsed.due_date.strftime('%a %-d %b')}?",
            proposal={
                "type": "reschedule", "task_id": task["id"], "text": task["text"],
                "timing_text": phrase, "due_on": parsed.normalized_iso,
            },
            resolved=resolved,
        )

    if kind == "memory_question":
        from app.retrieval.ask import build_grounded_answer

        question = message
        if re.search(r"\b(he|she|it|they|them|that|this|there|him|her)\b", message, re.I):
            # "What did he say about it?" is searched together with what was just talked about.
            earlier = [t["text"] for t in history if t.get("role") == "user"]
            if earlier:
                question = f"{message} {earlier[-1]}"[:500]
        answer = build_grounded_answer(
            question,
            history=history,
            preferences=preferences,
            active_tasks=open_tasks,
        )
        answer["question"] = message
        route_out = (
            {"name": "main_model", "reason": "Answered from several notes with the main model."}
            if answer.get("mode") == "llm_grounded"
            else {"name": "rules", "reason": "Answered straight from your notes. No model used."}
        )
        out = _reply(kind, "answer", answer["answer"], answer=answer)
        out["_route"] = route_out
        return out

    # Before offering to save it: is it already in their notes or tasks?
    from app import database as db

    found = find_saved(message, db.list_items_from_db(limit=None), open_tasks)
    reply = _found_reply(kind, found)
    if reply:
        return reply
    text, timing = split_timing(message)
    short = len(message.split()) <= 4
    return _reply(
        kind, "clarify",
        f"Nothing about “{_tidy(message)[:60]}” in your notes yet. Add it as a task, or save it as a note?" if short
        else "Would you like to add this as a task or save it as a note?",
        options=[
            {"label": "Add as a task", "proposal": _task_proposal(text, timing, message)},
            {"label": "Save as a note", "proposal": {"type": "save_note", "text": message[:500]}},
            {"label": "Not now", "proposal": {"type": "ack", "text": "Okay, nothing saved."}},
        ],
    )


def apply_proposal(proposal: dict) -> dict:
    """Carry out one confirmed proposal, then read it back before saying it worked."""
    from app import database as db

    def verified(result: dict) -> dict:
        if not result.get("saved_check", {}).get("ok"):
            raise ActionNotVerified("The persisted action did not match the confirmed proposal.")
        return result

    kind = proposal["type"]
    if kind == "ack":
        return {"status": "done", "reply": proposal.get("text") or "Okay.", "saved_check": {"ok": True}}

    if kind == "create_task":
        task, created = db.create_task_from_chat(
            text=proposal["text"], priority=proposal.get("priority") or "Medium",
            timing_text=proposal.get("timing_text"), source_text=proposal.get("source_text"),
            idempotency_key=proposal["idempotency_key"],
        )
        if created and proposal.get("reminder_at"):
            db.set_task_reminder_in_db(task["id"], proposal["reminder_at"])
        back = db.get_task_for_owner(task["id"])
        return verified({
            "status": "done", "already_done": not created, "task": back,
            "reply": (f"Added {back['text']}." if created else "Already added. No duplicate made.") if back else "Task was written but could not be read back.",
            "ref": {"task_id": task["id"]},
            "saved_check": {"ok": back is not None and back["text"] == proposal["text"]},
        })

    if kind == "reschedule":
        task = db.confirm_task_timing(proposal["task_id"], proposal["timing_text"], said_today=True)
        if task is None:
            raise LookupError("Task not found.")
        back = db.get_task_for_owner(task["id"])
        # Checked against the date the person was shown and agreed to, not against itself.
        wanted = proposal.get("due_on") or task["due_on"]
        return verified({
            "status": "done", "task": back, "ref": {"task_id": task["id"]},
            "reply": f"Done. {back['text']} is now due {back['due_on']}." if back else "Task was updated but could not be read back.",
            "saved_check": {"ok": back is not None and back["due_on"] == wanted},
        })

    if kind == "complete":
        task = db.set_task_status(proposal["task_id"], "completed")
        if task is None:
            raise LookupError("Task not found.")
        back = db.get_task_for_owner(task["id"])
        return verified({
            "status": "done", "task": back, "ref": {"task_id": task["id"]},
            "reply": f"Marked {back['text']} as done." if back else "Task was updated but could not be read back.",
            "saved_check": {"ok": back is not None and back["status"] == "completed"},
        })

    if kind == "save_preference":
        saved = db.set_preference(proposal["key"], proposal["value"], proposal["label"], "chat")
        ok = any(p["key"] == saved["key"] and p["value"] == saved["value"] for p in db.list_preferences())
        return verified({"status": "done", "preference": saved, "reply": f"I'll remember: {saved['label']}.", "saved_check": {"ok": ok}})

    if kind == "task_from_note":
        from app.attention.dates import parse_timing_phrase

        parsed = parse_timing_phrase(proposal["timing_text"]) if proposal.get("timing_text") else None
        task = db.create_task_for_item(
            proposal["item_id"], text=proposal["text"], priority=proposal.get("priority") or "Medium",
            due_on=parsed.normalized_iso if parsed else None, reminder_at=proposal.get("reminder_at"),
        )
        if task is None:
            raise LookupError("Note not found.")
        back = db.get_task_for_owner(task["id"])
        return verified({
            "status": "done", "task": back, "ref": {"task_id": task["id"]},
            "reply": f"Added {back['text']}, linked to the note." if back else "Task was written but could not be read back.",
            "saved_check": {"ok": back is not None and proposal["item_id"] in back["source_item_ids"]},
        })

    if kind == "save_note":
        item = db.add_item_to_db(proposal["text"])
        back = db.get_item_from_db(item["id"])
        return verified({
            "status": "done", "reply": "Saved as a note.", "item_id": item["id"],
            "saved_check": {"ok": back is not None and back["raw_text"] == proposal["text"]},
        })

    raise ValueError("Unknown proposal type")


class ActionNotVerified(RuntimeError):
    """A write returned, but its persisted state did not match what the person approved."""
