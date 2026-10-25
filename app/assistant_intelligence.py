"""Evidence-backed proposals and briefings; no autonomous writes."""
import re
from datetime import date, datetime, timedelta

from app.attention.dates import configured_timezone, parse_timing_phrase, today_in_configured_tz
from app.harness import check_proposal, recovery


def proposed_date(phrase):
    try:
        return parse_timing_phrase(phrase).normalized_iso
    except (ValueError, OverflowError):
        return None


def _words(text):
    stop = {"the", "to", "a", "on", "by", "for", "is", "has", "been", "moved", "move",
            "now", "new", "date", "today", "tomorrow", "next", "this", "deadline", "send",
            "monday", "tuesday", "wednesday", "thursday", "friday", "saturday", "sunday"}
    return set(re.findall(r"[a-z]+", text.lower())) - stop


def interpret(text, existing, value=None, selected_id=None, intent="capture"):
    from app import assistant_ai as ai
    from app.assistant import propose_commitments
    all_items = existing
    existing = [i for i in existing if i["status"] == "open"]
    by_id = {i["id"]: i for i in existing}
    meta = {"provider": "local"}
    if selected_id and selected_id not in by_id:
        raise ValueError("Choose an open commitment you own.")
    if value:
        try:
            result = ai.generate(value, ai.CaptureResult,
                "Extract at most 8 actionable commitments. Separate my promises, waiting-for items, and follow-ups. "
                "Identify who is acting, recipient, and dependencies. A promise conditional on missing input has no delivery date "
                "unless one was explicitly stated. Never invent a deadline. Use the supplied reference date and timezone. "
                "evidence must be a verbatim substring of the latest message. clarification is a short question if something "
                "is unclear. For a changed deadline or an existing task, propose an update using its ID, preserving "
                "unmentioned confirmed fields. Do not create duplicates. Don't claim anything was changed, sent or scheduled. "
                "When intent is command, only propose changes to an existing commitment; if uncertain, ask which one. "
                "Only use IDs from existing_commitments. Prefer selected_id if supplied. reply must be short.",
                {"message": text, "intent": intent, "selected_id": selected_id,
                 "reference_date": today_in_configured_tz().isoformat(),
                 "timezone": str(configured_timezone()),
                 "existing_commitments": [{**{k: i[k] for k in ("id", "title", "context", "kind", "due_on")},
                     "dependency": i["details"].get("dependency", "")[:300]} for i in
                     sorted(existing, key=lambda i: i["id"] != selected_id)[:40]]})
            proposals = []
            for p in result.proposals[:8]:
                if not p.title.strip() or len(p.title) > 500 or len(p.context) > 120:
                    raise ValueError("Invalid proposal")
                if not p.evidence.strip() or p.evidence not in text:
                    raise ValueError("Evidence must be present")
                target = by_id.get(p.target_commitment_id) if p.target_commitment_id else None
                if p.target_commitment_id and target is None:
                    raise ValueError("Foreign or unavailable target")
                if selected_id and p.target_commitment_id != selected_id:
                    raise ValueError("Wrong selected target")
                if intent == "command" and not target:
                    raise ValueError("Commands must target a current commitment")
                due = date.fromisoformat(p.due_on).isoformat() if p.due_on else None
                if not target and any(i["status"] in {"open", "proposed"} and _words(p.title) == _words(i["title"]) and due == i["due_on"] for i in all_items):
                    continue
                details = {k: getattr(p, k)[:700] for k in ("actor", "recipient", "dependency", "evidence", "clarification")}
                details["provider"] = "live"
                if target:
                    details["target_updated_at"] = target["updated_at"]
                    details["previous_due_on"] = target["due_on"]
                    details["previous_title"] = target["title"]
                checked = check_proposal({"title": p.title, "context": p.context, "kind": p.kind,
                    "timing_text": p.timing_text, "due_on": due,
                    "target_commitment_id": p.target_commitment_id, "details": details}, text, target)
                if not target and any(i["status"] in {"open", "proposed"} and _words(checked["title"]) == _words(i["title"])
                                      and checked["due_on"] == i["due_on"] for i in all_items):
                    continue
                if any(q["title"].casefold() == checked["title"].casefold() and q.get("target_commitment_id") == checked.get("target_commitment_id")
                       and q["due_on"] == checked["due_on"] for q in proposals):
                    continue
                proposals.append(checked)
            meta["provider"] = "live"
            # Product copy is deterministic: model output can't falsely announce execution.
            return proposals, "Saved. Review the suggested plans below." if proposals else (
                "Which commitment should I change? Choose one in Today and use ‘Ask to change’." if intent == "command" else
                "Saved to your memory. No new commitments were suggested."), meta
        except Exception as error:
            meta["fallback"] = "Live AI unavailable or its evidence could not be checked. Used local rules."
            meta["recovery"] = recovery(error, "Local action patterns; complex requests may be missed.")
    proposals = propose_commitments(text) if intent == "capture" else []
    if intent == "command":
        target = by_id.get(selected_id)
        match = re.search(r"\b(?:20\d{2}-\d{2}-\d{2}|tomorrow|today|(?:next )?(?:monday|tuesday|wednesday|thursday|friday|saturday|sunday))\b", text, re.I)
        if target and match and re.search(r"\b(move|reschedule|change|push)\b", text, re.I):
            proposals = [{"title": target["title"], "context": target["context"], "kind": target["kind"],
                "timing_text": match.group(), "due_on": proposed_date(match.group()), "target_commitment_id": target["id"],
                "details": {"evidence": text, "target_updated_at": target["updated_at"],
                            "previous_due_on": target["due_on"], "previous_title": target["title"], "provider": "local"}}]
        else:
            return [], "Choose a commitment in Today → Ask to change, then try ‘Move this to Monday’. No plan has changed.", meta
    elif re.search(r"\b(moved|changed|rescheduled|instead|now due)\b", text, re.I):
        candidates = [i for i in existing if len(_words(text) & _words(i["title"])) >= 2]
        if len(candidates) == 1:
            target = candidates[0]
            match = re.search(r"\b(?:20\d{2}-\d{2}-\d{2}|tomorrow|today|(?:next )?(?:monday|tuesday|wednesday|thursday|friday|saturday|sunday))\b", text, re.I)
            if match:
                proposals = [{"title": target["title"], "context": target["context"], "kind": target["kind"],
                    "timing_text": match.group(), "due_on": proposed_date(match.group()), "target_commitment_id": target["id"],
                    "details": {"evidence": text, "target_updated_at": target["updated_at"],
                                "previous_due_on": target["due_on"], "previous_title": target["title"], "provider": "local"}}]
    unique = []
    for p in proposals:
        if not p.get("target_commitment_id") and any(i["status"] in {"open", "proposed"} and _words(p["title"]) == _words(i["title"]) and p["due_on"] == i["due_on"] for i in all_items):
            continue
        p.setdefault("details", {"evidence": p["title"], "provider": "local"})
        dependency = re.search(r"\b(?:after|once|until|waiting for|waiting on)\s+(.+)", p["title"], re.I)
        if dependency:
            p["details"]["dependency"] = dependency.group(1)[:500]
            if p["kind"] == "commitment":
                p["due_on"] = None
                p["details"]["clarification"] = "When should this be due once the dependency is ready?"
        checked = check_proposal(p, text, by_id.get(p.get("target_commitment_id")))
        if not checked.get("target_commitment_id") and any(i["status"] in {"open", "proposed"} and
                _words(checked["title"]) == _words(i["title"]) and checked["due_on"] == i["due_on"] for i in all_items):
            continue
        if any(q["title"].casefold() == checked["title"].casefold() and q["due_on"] == checked["due_on"]
               and q.get("target_commitment_id") == checked.get("target_commitment_id") for q in unique):
            continue
        unique.append(checked)
    reply = (f"Saved. Review {len(unique)} suggested plan(s) before adding them to your day." if unique else
             "Saved to your memory. No new commitments were suggested; matching confirmed plans stay unchanged.")
    return unique, reply, meta


def briefing(items):
    today = today_in_configured_tz()
    active = [i for i in items if i["status"] == "open"]
    insights = []
    for item in active:
        dependency = item["details"].get("dependency")
        due = date.fromisoformat(item["due_on"]) if item["due_on"] else None
        if dependency:
            reason = "Waiting on: " + dependency
            category = "blocked"
        elif due and due < today:
            category, reason = "overdue", f"The confirmed date was {due.isoformat()}."
        elif due and due <= today + timedelta(days=2):
            category, reason = "due_soon", f"Your confirmed date is {due.isoformat()}."
        elif item["kind"] == "waiting":
            category, reason = "waiting", "You marked this as waiting for someone."
        else:
            continue
        insights.append({"id": item["id"], "title": item["title"], "reason": reason,
                         "category": category, "source_item_id": item["source_item_id"]})
    completed = [i for i in items if i["status"] == "completed" and not i["target_commitment_id"]]
    return {"insights": insights[:6], "open": len(active),
            "completed_today": sum(datetime.fromisoformat(i["details"].get("completed_at") or i["updated_at"]).astimezone(configured_timezone()).date() == today for i in completed),
            "completed_total": len(completed),
            "updates_to_review": sum(i["status"] == "proposed" and bool(i["target_commitment_id"]) for i in items)}
