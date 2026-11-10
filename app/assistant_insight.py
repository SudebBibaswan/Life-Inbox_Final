"""Answers that are built from your own notes and tasks, with the evidence shown (P10, T14, T17).

  * "Plan my day"                       -> today's tasks, capped by your own rule ("3 a day")
  * "What's stopping my Jaipur trip?"   -> the notes and open tasks holding it up, linked through people
  * "Why are you suggesting Rahul?"     -> the note that supports it, and a one-line reason

Every answer carries the notes it came from. Nothing here calls a model, and nothing is changed.
"""

from __future__ import annotations

import re
from datetime import date, datetime
from typing import Optional

from app.attention.graph import build_graph
from app.attention.headsup import PROMISE, WAITING, _text, build_heads_up
from app.retrieval.meaning import significant_tokens, stem, variants

_NOT_NAMES = {"Why", "Are", "You", "What", "Who", "Is", "Should", "Would", "Can", "Please", "Contact", "Call", "Ask"}


def _answer(question: str, text: str, kind: str, citations: list[dict], confidence: str = "high") -> dict:
    return {
        "question": question,
        "answer": text,
        "confidence": confidence,
        "citations": citations,
        "answer_kind": kind,
        "mode": "rules",
    }


def _cite(item: dict) -> dict:
    snippet = re.sub(r"\s+", " ", _text(item)).strip()
    return {
        "id": f"item-{item['id']}", "item_id": item["id"], "item_type": item.get("item_type", "text"),
        "title": snippet[:70] + ("…" if len(snippet) > 70 else ""), "excerpt": snippet[:240],
        "source_kind": "original text", "created_at": item.get("created_at"),
    }


def _day(item: dict) -> str:
    try:
        d = datetime.fromisoformat(str(item.get("created_at"))[:10]).date()
        return f"{d.day} {d.strftime('%b')}"
    except ValueError:
        return "earlier"


def _mentions(item: dict, tokens: list[str]) -> bool:
    words = set(re.findall(r"[a-z0-9']+", _text(item).lower()))
    stems = {stem(w) for w in words}
    return any(
        t in words or any(v in words or stem(v) in stems for v in variants(t)) for t in tokens
    )


# ---- Plan my day / schedule ------------------------------------------------------------------------

def plan_my_day(question: str, items: list[dict], tasks: list[dict], preferences: list[dict], today: date) -> dict:
    cap: Optional[int] = None
    for p in preferences:
        if p["key"] == "daily_plan_max":
            try:
                cap = int(p["value"]) or None
            except ValueError:
                cap = None
    plan = build_heads_up(items, tasks, today=today, daily_max=cap)["plan"]
    rows = plan["tasks"]
    if not rows:
        return _answer(question, "Nothing is open right now. You're all caught up!", "plan", [])
    lines = []
    for n, t in enumerate(rows, start=1):
        due = ""
        if t.get("due_on"):
            try:
                d = datetime.fromisoformat(str(t["due_on"])[:10]).date()
                due = " (overdue)" if d < today else " (today)" if d == today else f" (due {d.day} {d.strftime('%b')})"
            except ValueError:
                due = f" ({t['due_on']})"
        lines.append(f"{n}. {t['text']}{due}")
    q_lower = question.lower()
    if "week" in q_lower:
        head = f"Here is what's due this week ({len(rows)} task{'s' if len(rows) > 1 else ''})"
    elif "tomorrow" in q_lower:
        head = f"Your schedule and upcoming tasks ({len(rows)} task{'s' if len(rows) > 1 else ''})"
    elif "pending" in q_lower or "task" in q_lower:
        head = f"Here are your pending tasks ({len(rows)} open)"
    else:
        head = f"Your plan for today, {len(rows)} task{'s' if len(rows) > 1 else ''}"
    if cap:
        head += f" (your rule: {cap} a day{f', {plan['held_back']} kept for later' if plan['held_back'] else ''})"
    return _answer(question, head + ":\n" + "\n".join(lines), "plan", [])


# ---- Overall status --------------------------------------------------------------------------------

def overall_summary(question: str, items: list[dict], tasks: list[dict], today: date) -> dict:
    open_tasks = [t for t in tasks if t.get("status") == "open"]
    completed_tasks = [t for t in tasks if t.get("status") == "completed"]
    overdue = []
    due_today = []
    for t in open_tasks:
        if t.get("due_on"):
            try:
                d = datetime.fromisoformat(str(t["due_on"])[:10]).date()
                if d < today:
                    overdue.append(t)
                elif d == today:
                    due_today.append(t)
            except ValueError:
                pass
    lines = [
        f"• {len(open_tasks)} open task{'s' if len(open_tasks) != 1 else ''} ({len(due_today)} due today, {len(overdue)} overdue)",
        f"• {len(completed_tasks)} completed task{'s' if len(completed_tasks) != 1 else ''}",
        f"• {len(items)} item{'s' if len(items) != 1 else ''} saved in your library",
    ]
    summary = "Here is your overall status:\n" + "\n".join(lines)
    if overdue:
        summary += f"\n\nPriority: You have {len(overdue)} overdue task{'s' if len(overdue) != 1 else ''} that may need attention."
    elif due_today:
        summary += f"\n\nYou're on track! Focus on the {len(due_today)} task{'s' if len(due_today) != 1 else ''} due today."
    else:
        summary += "\n\nYou're completely caught up! No urgent deadlines right now."
    return _answer(question, summary, "overview", [])


# ---- What's stopping X? ----------------------------------------------------------------------------

def whats_stopping(question: str, topic: str, items: list[dict], tasks: list[dict]) -> dict:
    topic = re.sub(r"^(?:my|the|our|a)\s+", "", topic.strip(" ?.!"), flags=re.I) or topic
    tokens = significant_tokens(topic) or [topic.lower()]
    live = [i for i in items if not i.get("outdated")]
    base = [i for i in live if _mentions(i, tokens)]

    related = {i["id"]: i for i in base}
    if base:
        # Link through people and places the notes share: "the Jaipur trip" -> Rahul -> the note about Rahul.
        graph = build_graph(live, tasks)
        base_nodes = {f"note:{i['id']}" for i in base}
        shared = {e["to"] for e in graph["edges"] if e["type"] == "mentions" and e["from"] in base_nodes}
        for e in graph["edges"]:
            if e["type"] == "mentions" and e["to"] in shared:
                nid = int(e["from"].split(":")[1])
                item = next((i for i in live if i["id"] == nid), None)
                if item:
                    related[nid] = item

    blockers = [i for i in related.values() if WAITING.search(_text(i))]
    open_tasks = [t for t in tasks if t["status"] == "open" and set(t.get("source_item_ids") or []) & set(related)]
    if not blockers and not open_tasks:
        text = f"I can't see anything holding up “{topic}” in your notes." if base else f"I couldn't find “{topic}” in your notes."
        return _answer(question, text, "blockers", [_cite(i) for i in base[:2]], "insufficient")

    lines = []
    for item in sorted(blockers, key=lambda i: str(i.get("created_at")))[:3]:
        snippet = re.sub(r"\s+", " ", _text(item)).strip().rstrip(".")
        lines.append(f"• {snippet[:110]} (your note of {_day(item)})")
    for task in open_tasks[:3]:
        lines.append(f"• “{task['text'][:80]}” is still open")
    head = {1: "One thing is", 2: "Two things are"}.get(len(lines), "These are") + f" holding up your {topic}:"
    cites = [_cite(i) for i in (blockers or list(related.values()))[:3]]
    return _answer(question, head + "\n" + "\n".join(lines), "blockers", cites)


# ---- Why are you suggesting that? ------------------------------------------------------------------

def why_suggesting(question: str, history: list[dict], items: list[dict], tasks: list[dict]) -> dict:
    names = [n for n in re.findall(r"\b[A-Z][a-z]{2,}\b", question) if n not in _NOT_NAMES]
    if not names:  # "Why that?": look at the last thing the assistant said
        last = next((t["text"] for t in reversed(history or []) if t.get("role") == "assistant"), "")
        names = [n for n in re.findall(r"\b[A-Z][a-z]{2,}\b", last) if n not in _NOT_NAMES]
    live = [i for i in items if not i.get("outdated")]
    tokens = [n.lower() for n in names] or significant_tokens(question)
    hits = [i for i in live if _mentions(i, tokens)]
    hits.sort(key=lambda i: (0 if WAITING.search(_text(i)) else 1 if PROMISE.search(_text(i)) else 2, str(i.get("created_at"))))
    if not hits:
        return _answer(question, "I don't have a saved note behind that, so I can't explain it. It may have come from your wording.",
                       "explanation", [], "insufficient")
    top = hits[0]
    who = names[0] if names else "this"
    snippet = re.sub(r"\s+", " ", _text(top)).strip().rstrip(".")
    if WAITING.search(_text(top)):
        reason = f"That is still unresolved, so reaching out to {who} would move it forward."
    elif PROMISE.search(_text(top)):
        reason = "You wrote that you would do it, and there is no task for it yet."
    else:
        reason = f"It is the closest thing you saved about {who}."
    linked = [t for t in tasks if t["status"] == "open" and top["id"] in (t.get("source_item_ids") or [])]
    if linked:
        reason += f" The task “{linked[0]['text'][:60]}” depends on it."
    text = f"Because of your note of {_day(top)}: “{snippet[:140]}”. {reason}"
    return _answer(question, text, "explanation", [_cite(i) for i in hits[:2]], "medium")


def task_list_answer(question: str, tasks: list[dict], today: date) -> dict:
    """"What tasks do I have?", "how many tasks are open?", "what is overdue?": answered from the open tasks alone."""
    q = question.lower()
    open_tasks = [t for t in tasks if t.get("status", "open") == "open"]

    def due_day(task: dict) -> Optional[date]:
        try:
            return datetime.fromisoformat(str(task.get("due_on"))[:10]).date() if task.get("due_on") else None
        except ValueError:
            return None

    overdue_only = bool(re.search(r"\b(?:overdue|late|past due|missed)\b", q))
    rows = [t for t in open_tasks if (due_day(t) or date.max) < today] if overdue_only else open_tasks
    rows = sorted(rows, key=lambda t: (due_day(t) or date.max, t.get("text", "")))
    if not rows:
        return _answer(question, "Nothing is overdue. You're on track!" if overdue_only else "Nothing is open right now. You're all caught up!", "task_list", [])
    noun = "overdue task" if overdue_only else "open task"
    head = f"You have {len(rows)} {noun}{'s' if len(rows) != 1 else ''}"
    if re.search(r"\bhow many\b", q):
        return _answer(question, head + ".", "task_list", [])
    lines = []
    for n, t in enumerate(rows[:6], start=1):
        d = due_day(t)
        due = "" if not d else " (overdue)" if d < today else " (today)" if d == today else f" (due {d.day} {d.strftime('%b')})"
        lines.append(f"{n}. {t['text']}{due}")
    more = f"\n…and {len(rows) - 6} more in Tasks." if len(rows) > 6 else ""
    return _answer(question, head + ":\n" + "\n".join(lines) + more, "task_list", [])

