"""The navbar's notifications: what needs you, from what you already saved (nothing is guessed).

In order of urgency:
  * reminder: a reminder that has gone off for a task that is still open (last 3 days),
  * overdue:  an open task past its due day,
  * today:    an open task due today,
  * proposal: tasks Organize found in a note, waiting for you to add them,
  * heads-up: a coming deadline, someone you are waiting on, or something you said you'd do.

Every alert has a stable key, so "read" sticks: the same reminder or overdue task stays read, and a
new due day or a new reminder time makes a new alert.
"""

from __future__ import annotations

from datetime import date, datetime, timedelta, timezone
from typing import Optional

REMINDER_DAYS = 3
MAX_PER_KIND = 5
MAX_ALERTS = 20


def _day(value: Optional[str]) -> Optional[date]:
    try:
        return date.fromisoformat(str(value)[:10]) if value else None
    except ValueError:
        return None


def _short_day(d: date) -> str:
    return f"{d.strftime('%a')} {d.day} {d.strftime('%b')}"


def build_alerts(
    *,
    tasks: list[dict],
    reminders: list[dict],
    proposals: list[dict],
    heads_up: list[dict],
    now: datetime,
    today: date,
) -> list[dict]:
    open_tasks = {t["id"]: t for t in tasks if t["status"] == "open"}
    alerts: list[dict] = []

    # Reminders that have gone off (newest first), for tasks that are still open
    fired = []
    for r in reminders:
        task = open_tasks.get(r["task_id"])
        due_at = r.get("due_at")
        if not task or not due_at:
            continue
        when = datetime.fromisoformat(due_at)
        if when.tzinfo is None:
            when = when.replace(tzinfo=timezone.utc)
        if when <= now and now - when <= timedelta(days=REMINDER_DAYS):
            fired.append((when, task, r))
    for when, task, r in sorted(fired, key=lambda f: f[0], reverse=True)[:MAX_PER_KIND]:
        alerts.append({
            "key": f"reminder:{task['id']}:{r['reminder_at']}", "kind": "reminder", "title": task["text"],
            "detail": "Reminder", "when": when.isoformat(), "task_id": task["id"], "go": "tasks",
        })

    reminded = {a["task_id"] for a in alerts}
    dated = sorted(
        ((d, t) for t in open_tasks.values() if (d := _day(t.get("due_on"))) and d <= today and t["id"] not in reminded),
        key=lambda pair: pair[0],
    )
    overdue = [(d, t) for d, t in dated if d < today]
    for d, task in overdue[:MAX_PER_KIND]:
        late = (today - d).days
        alerts.append({
            "key": f"overdue:{task['id']}:{d.isoformat()}", "kind": "overdue", "title": task["text"],
            "detail": f"Overdue by {late} days" if late > 1 else "Overdue since yesterday",
            "when": d.isoformat(), "task_id": task["id"], "go": "tasks",
        })
    if len(overdue) > MAX_PER_KIND:
        more = len(overdue) - MAX_PER_KIND
        alerts.append({
            "key": f"overdue-more:{today.isoformat()}:{len(overdue)}", "kind": "overdue",
            "title": f"{more} more overdue task{'s' if more > 1 else ''}", "detail": "See them in Tasks",
            "when": today.isoformat(), "task_id": None, "go": "tasks",
        })
    for d, task in [(d, t) for d, t in dated if d == today][:MAX_PER_KIND]:
        alerts.append({
            "key": f"today:{task['id']}:{d.isoformat()}", "kind": "today", "title": task["text"],
            "detail": "Due today", "when": d.isoformat(), "task_id": task["id"], "go": "tasks",
        })

    for group in proposals[:MAX_PER_KIND]:
        ids = sorted(t["id"] for t in group["tasks"])
        source = (group.get("sources") or [{}])[0].get("label")
        n = len(ids)
        alerts.append({
            "key": "proposal:" + ",".join(str(i) for i in ids), "kind": "proposal",
            "title": f"{n} task{'s' if n > 1 else ''} found" + (f" in “{source}”" if source else ""),
            "detail": "Waiting for you to add " + ("it" if n == 1 else "them"),
            "when": max(t["created_at"] for t in group["tasks"]), "task_id": None, "go": "organize",
        })

    # One short, plain line for each kind of heads-up ("In 3 days", "Waiting 4 days", "You said you'd do this")
    plain = {
        "deadline": lambda h: h.get("when") or "Coming up",
        "waiting": lambda h: f"Waiting {h['when']}" if h.get("when") else "Still waiting",
        "promise": lambda h: "You said you'd do this",
    }
    for h in heads_up[:MAX_PER_KIND]:
        anchor = next((e.get("item_id") or e.get("task_id") for e in h.get("evidence", []) if e.get("item_id") or e.get("task_id")), None)
        alerts.append({
            "key": f"heads:{h['kind']}:{anchor}:{h.get('when', '')}", "kind": "heads-up",
            "title": h.get("short") or h["title"], "detail": plain.get(h["kind"], lambda _h: _h.get("label", ""))(h),
            "when": today.isoformat(), "task_id": None, "go": "today",
        })

    return alerts[:MAX_ALERTS]


def with_read_state(alerts: list[dict], read_keys: set[str]) -> dict:
    items = [{**a, "read": a["key"] in read_keys} for a in alerts]
    return {"items": items, "unread": sum(1 for a in items if not a["read"])}
