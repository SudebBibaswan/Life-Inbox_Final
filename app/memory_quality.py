"""Read-only, conservative memory suggestions and a sourced daily review."""
import re
from datetime import date, datetime

from app.attention.dates import today_in_configured_tz, configured_timezone
from app.harness import outcome
from app.similarity import similarity_score, normalize_text


def _assertion(text):
    # A narrow, transparent contradiction heuristic. Different dates or negation
    # can also mean facts changed over time; never resolve or merge automatically.
    text = normalize_text(text).replace("unpaid", "not paid")
    match = re.fullmatch(r"(.{3,160}?) (?:is|was|are) (not )?(.{2,80})", text)
    return (match[1], match[3], bool(match[2])) if match else None


def suggestions():
    from app import database as db
    items = [i for i in db.list_items_from_db(limit=None)
             if i["processing_status"] == "ready" and (i["raw_text"] or i["extracted_text"])]
    # Bound pairwise work, disclose the window; use existing full search to find older records.
    window = items[-200:]
    found = []
    for index, left in enumerate(window):
        text = left["extracted_text"] or left["raw_text"]
        a = _assertion(text)
        for right in window[index + 1:]:
            other = right["extracted_text"] or right["raw_text"]
            b = _assertion(other)
            score = similarity_score(text, other)
            conflict = a and b and a[0] == b[0] and ((a[1] == b[1] and a[2] != b[2]) or
                (not a[2] and not b[2] and a[1] != b[1] and score >= .65))
            if conflict:
                kind, reason = "possible_conflict", "Similar statements differ. This may be a correction or a change over time; review both dated sources."
            elif score >= .92:
                kind, reason = "potential_duplicate", "The saved wording is very similar. Both sources remain separate."
            elif score >= .60:
                kind, reason = "related", "These records share similar wording; this does not prove they describe the same event."
            else:
                continue
            found.append({"kind": kind, "reason": reason,
                "verification": outcome("needs_review", "Text comparison only; no memory changes were made."),
                "sources": [{"item_id": i["id"], "title": i["title"] or (i["raw_text"] or "Saved capture")[:80],
                             "excerpt": (i["extracted_text"] or i["raw_text"])[:300],
                             "created_at": i["created_at"], "updated_at": i["updated_at"]} for i in (left, right)]})
    found.sort(key=lambda s: {"possible_conflict": 0, "potential_duplicate": 1, "related": 2}[s["kind"]])
    return {"suggestions": found[:12], "checked": len(window), "total": len(items), "mode": "local",
            "notice": "Local text comparisons across up to 200 recent ready captures. Suggestions only; nothing was merged, edited or deleted."}


def _local_day(value):
    """Date-only reminders stay dates; timestamps use the configured local day."""
    if not value:
        return None
    try:
        if len(value) == 10:
            return date.fromisoformat(value).isoformat()
        stamp = datetime.fromisoformat(value.replace('Z', '+00:00'))
        if stamp.tzinfo is None:
            return None  # No guessed timezone for ambiguous legacy data.
        return stamp.astimezone(configured_timezone()).date().isoformat()
    except (TypeError, ValueError):
        return None


def daily_review(items=None):
    from app import database as db
    from app.assistant_intelligence import briefing
    today = today_in_configured_tz().isoformat()
    commitments = items if items is not None else db.list_commitments()
    entries = []
    for item in commitments:
        if item["status"] != "open":
            continue
        if item["due_on"] and item["due_on"] <= today:
            reason = "Your confirmed date is " + item["due_on"] + (" (overdue)." if item["due_on"] < today else " (today).")
        elif item["kind"] in {"waiting", "follow_up"}:
            reason = "You saved this as " + ("waiting for someone." if item["kind"] == "waiting" else "a follow-up, with no overdue date inferred.")
        else:
            continue
        entries.append({"title": item["title"], "reason": reason, "kind": "confirmed commitment",
                        "commitment_id": item["id"], "source_item_id": item["source_item_id"]})
    for task in db.list_tasks_from_db("open"):
        due, reminder = task["due_on"], task["reminder_at"]
        snoozed_day = _local_day(task['snoozed_until'])
        if snoozed_day and snoozed_day > today:
            continue
        reminder_day = _local_day(reminder)
        if reminder_day and reminder_day <= today:
            reason = "Stored in-app reminder: " + reminder + ". This is not proof an email was delivered."
        elif task["timing_confirmed"] and due and due <= today:
            reason = "Your confirmed task date is " + due + "."
        else:
            continue
        entries.append({"title": task["text"], "reason": reason, "kind": "stored task",
                        "task_id": task["id"], "source_item_id": next(iter(task["source_item_ids"]), None)})
    return {"reference_date": today, "entries": entries[:12], "total": len(entries),
            "suggestions_to_review": sum(i["status"] == "proposed" for i in commitments),
            "briefing": briefing(commitments), "mode": "local",
            "verification": outcome("verified", "Computed from current owned records and confirmed dates; no model priorities or deadlines.")}
