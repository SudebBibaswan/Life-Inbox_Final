"""Proactive heads-ups for Today, each with the notes behind it (P9, T17, P10).

Three kinds, all from rules over what the person already saved, so nothing is guessed:
  * deadline: an open task due in the coming week (not today or overdue: Today lists those already),
    plus any other open parts from the same note,
  * waiting:  a note that says something is waiting on someone, a few days old,
  * promise:  "I should / I need to / remind me to ..." with no task made from it yet.

Today's plan is capped by the person's own rule ("3 tasks a day") when they set one.
"""

from __future__ import annotations

import re
from datetime import date, datetime
from typing import Optional

WAITING = re.compile(
    r"\b(waiting (?:on|for)|hasn'?t (?:confirmed|replied|sent|got back)|haven'?t heard|not confirmed yet|"
    r"yet to (?:confirm|reply|send)|still pending|unconfirmed|not (?:yet )?confirmed|"
    r"(?:dates?|plans?|time) (?:are |is )?(?:not|still not) (?:confirmed|fixed|final))\b",
    re.I,
)
PROMISE = re.compile(r"\b(i should|i need to|i have to|i must|i'?ll|i will|i promised to|remind me to)\b", re.I)
_NAME = re.compile(r"\b([A-Z][a-z]{2,})\b")
_NOT_NAMES = {"The", "This", "That", "Need", "Waiting", "Still", "Monday", "Tuesday", "Wednesday", "Thursday",
              "Friday", "Saturday", "Sunday", "Today", "Tomorrow", "Remember", "Remind"}
_RANK = {"High": 0, "Medium": 1, "Low": 2}


def _day(value: Optional[str]) -> Optional[date]:
    try:
        return datetime.fromisoformat(str(value)[:10]).date() if value else None
    except ValueError:
        return None


def _text(item: dict) -> str:
    """What the person wrote or what was read from their file. The app's own inferred
    description of an image ("[AI description — inferred] ...") is not theirs and is left out."""
    raw = (item.get("raw_text") or "").split("[AI description")[0].strip()
    parts: list[str] = []
    for part in (item.get("title"), raw, item.get("extracted_text")):
        part = (part or "").strip()
        if part and part not in parts and not any(part in other for other in parts):
            parts = [p for p in parts if p not in part] + [part]  # the same words twice are said once
    return " ".join(parts)


def _nice(day_text: str) -> str:
    d = _day(day_text)
    return f"{d.day} {d.strftime('%b')}" if d else day_text


def _evidence_note(item: dict) -> dict:
    snippet = re.sub(r"\s+", " ", _text(item)).strip()
    return {"kind": "note", "item_id": item["id"], "text": snippet[:140], "date": (item.get("created_at") or "")[:10]}


def _evidence_task(task: dict, note: str) -> dict:
    return {"kind": "task", "task_id": task["id"], "text": task["text"], "note": note}


def build_heads_up(
    items: list[dict],
    tasks: list[dict],
    *,
    today: date,
    daily_max: Optional[int] = None,
    limit: int = 3,
    attention_relationships: Optional[dict] = None,
) -> dict:
    items = [i for i in items if not i.get("outdated")]
    by_item = {i["id"]: i for i in items}
    open_tasks = [t for t in tasks if t["status"] == "open"]
    linked = {sid for t in tasks for sid in t.get("source_item_ids") or []}
    heads: list[dict] = []

    # Coming deadlines (tomorrow to a week out). Overdue and due-today tasks are already listed
    # under "Needs you now" on Today, so they aren't repeated here.
    soon = sorted(
        (t for t in open_tasks if (d := _day(t.get("due_on"))) and 1 <= (d - today).days <= 7),
        key=lambda t: (t["due_on"], _RANK.get(t["priority"], 9)),
    )
    covered: set[int] = set()  # a task already shown as part of another heads-up isn't repeated
    for task in soon:
        if len([h for h in heads if h["kind"] == "deadline"]) >= limit:
            break
        if task["id"] in covered:
            continue
        due = _day(task["due_on"])
        days = (due - today).days
        siblings = [
            t for t in open_tasks
            if t["id"] != task["id"] and set(t.get("source_item_ids") or []) & set(task.get("source_item_ids") or [])
        ]
        if days < 0:
            late = -days
            when = f"overdue by {late} day{'s' if late > 1 else ''}"
            title = f"{task['text']} is {when}"
        else:
            when = "today" if days == 0 else "tomorrow" if days == 1 else f"in {days} days"
            title = f"{task['text']} is due {when}"
        if siblings:
            title += f", and {len(siblings)} related part{'s' if len(siblings) > 1 else ''} still open"
        evidence = [_evidence_note(by_item[i]) for i in task.get("source_item_ids") or [] if i in by_item]
        evidence += [_evidence_task(task, f"due {due.isoformat()}")]
        evidence += [_evidence_task(t, "open") for t in siblings[:3]]
        covered |= {task["id"]} | {t["id"] for t in siblings}
        label = when[:1].upper() + when[1:] if days < 0 else f"Deadline {when}"
        short_when = f"{-days} day{'s' if -days > 1 else ''} late" if days < 0 else ("Due today" if days == 0 else "Due tomorrow" if days == 1 else f"In {days} days")
        source = next((e for e in evidence if e["kind"] == "note"), None)
        why = f"From your note of {_nice(source['date'])}" if source else "From your task list"
        if siblings:
            why += f" · {len(siblings)} more open from the same note"
        heads.append({"kind": "deadline", "label": label, "title": title, "evidence": evidence,
                      "short": task["text"], "when": short_when, "why": why,
                      "suggested_task_id": (siblings or [task])[0]["id"]})

    # Waiting on someone for a while.
    waiting = []
    for item in items:
        text = _text(item)
        if not WAITING.search(text):
            continue
        age = (today - (_day(item.get("created_at")) or today)).days
        if age < 2:
            continue
        who = [n for n in _NAME.findall(text) if n not in _NOT_NAMES]
        waiting.append((age, item, who))
    for age, item, who in sorted(waiting, key=lambda w: -w[0])[:limit]:
        subject = who[0] if who else "someone"
        heads.append({"kind": "waiting", "label": "Waiting on someone",
                      "title": f"Waiting on {subject} for {age} days", "evidence": [_evidence_note(item)],
                      "short": f"Waiting on {subject}", "when": f"{age} days", "why": f"Your note: “{_evidence_note(item)['text'][:70]}”"})

    # Things they said they'd do, with no task yet (last 30 days).
    promises = []
    for item in items:
        if item["id"] in linked:
            continue
        text = _text(item)
        match = PROMISE.search(text)
        age = (today - (_day(item.get("created_at")) or today)).days
        if match and 0 <= age <= 30:
            rest = text[match.end():].strip().split(".")[0].strip()
            if rest:
                promises.append((age, item, rest[:1].upper() + rest[1:80]))
    for age, item, action in sorted(promises, key=lambda p: p[0])[:limit]:
        heads.append({"kind": "promise", "label": "Something you said you'd do", "title": action,
                      "evidence": [_evidence_note(item)], "proposal_text": action,
                      "short": action, "when": "You said", "why": f"From your note of {_nice(_evidence_note(item)['date'])} · no task yet"})

    # Structured relationship signals (confirmed pending blockers, follow-ups, and recently resolved blockers).
    if attention_relationships:
        seen_rel_notes = {
            e.get("item_id") for h in heads for e in h.get("evidence", []) if isinstance(e, dict) and e.get("item_id")
        }
        for rel in (attention_relationships.get("waiting_or_blocked") or [])[:limit]:
            sid = rel.get("source_item_id")
            if sid and sid in by_item and sid not in seen_rel_notes:
                seen_rel_notes.add(sid)
                summary = (
                    f"{rel['source_label']} blocked on {rel['target_label']}"
                    if rel["relation_type"] in {"TASK_DEPENDS_ON", "TASK_BLOCKED_BY_PERSON"}
                    else f"Waiting for {rel['target_label']}"
                )
                heads.append(
                    {
                        "kind": "waiting",
                        "label": "Blocked / Waiting on someone",
                        "title": summary,
                        "short": summary,
                        "when": "Active dependency" if rel["relation_type"].startswith("TASK_") else "Pending",
                        "why": f"Detected from “{rel.get('source_item_title') or 'note'}” ({rel.get('evidence_excerpt', '')[:80]})",
                        "evidence": [_evidence_note(by_item[sid])],
                        "relationship_id": rel["id"],
                    }
                )
        for rel in (attention_relationships.get("resolved_blockers") or [])[:2]:
            sid = rel.get("source_item_id")
            if sid and sid in by_item:
                heads.append(
                    {
                        "kind": "resolved_blocker",
                        "label": "Blocker resolved",
                        "title": f"{rel['target_label']} — resolved",
                        "short": f"Unblocked: {rel['target_label']}",
                        "when": "Resolved",
                        "why": f"Originally tracked in “{rel.get('source_item_title') or 'note'}”, updated by newer note",
                        "evidence": [_evidence_note(by_item[sid])],
                        "relationship_id": rel["id"],
                    }
                )

    # Today's plan: overdue, then due today, then the rest by priority; capped by the person's rule.
    def plan_key(t):
        d = _day(t.get("due_on"))
        return (0 if d and d < today else 1 if d == today else 2, _RANK.get(t["priority"], 9), t.get("due_on") or "9999")

    ordered = sorted((t for t in open_tasks if not t.get("snoozed_until") or (_day(t["snoozed_until"]) or today) <= today), key=plan_key)
    cap = daily_max if daily_max and daily_max > 0 else None
    shown = ordered[:cap] if cap else ordered[:5]
    return {
        "reference_date": today.isoformat(),
        "heads_up": heads,
        "plan": {
            "limit": cap,
            "rule": f"Your rule: {cap} tasks a day" if cap else None,
            "tasks": [{"id": t["id"], "text": t["text"], "priority": t["priority"], "due_on": t.get("due_on")} for t in shown],
            "held_back": max(0, len(ordered) - len(shown)),
        },
    }
