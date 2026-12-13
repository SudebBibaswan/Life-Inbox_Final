"""The copilot: say (or type) what you want, in English or Hinglish, and it does it.

    "mujhe kal badminton khelne jana hai, iska ek note aur task banao"
        -> a note with your words, and a task "Play badminton" due tomorrow, linked to it
    "remind karo mujhe 5pm ko badminton khelne"  /  "remind me at 5pm to call Papa"
        -> a task with a reminder at 5 PM (today, or tomorrow if 5 PM has gone)
    "mera goa ka note kholo"  /  "open my Goa notes"
        -> every note about Goa (one note opens straight away)
    "tasks kholo"  /  "go to today"
        -> that page
    anything else ("what's due today?", "move that to Friday")
        -> the Ask assistant, with its usual confirm step

Only notes, tasks and reminders you asked for in so many words are made, and each one is read back
before it is reported as done (and can be undone). Everything is the current owner's own data.
"""

from __future__ import annotations

import re
from datetime import date, datetime, time, timedelta, timezone
from typing import Optional
from zoneinfo import ZoneInfo

VIEWS = {
    "capture": "capture", "home": "capture", "library": "library", "notes page": "library", "ask": "ask", "chat": "ask",
    "organize": "organize", "organise": "organize", "today": "today", "tasks": "tasks", "task list": "tasks",
    "settings": "settings",
}
VIEW_NAMES = {"capture": "Capture", "library": "Library", "ask": "Ask", "organize": "Organize", "today": "Today",
              "tasks": "Tasks", "settings": "Settings"}

_KIND = r"(?:note|notes|task|tasks|todo|reminder|reminders)"
# "make a note and task (for this / to …)", "create a task", "save a note"
_CMD_EN = re.compile(
    rf"\b(?:please\s+)?(?:can you\s+|could you\s+)?(?:make|create|add|save|set|put)\s+(?:me\s+)?(?:a\s+|an\s+|one\s+|the\s+|his\s+|its\s+|my\s+)?{_KIND}"
    rf"(?:\s*(?:and|&|plus|\+|aur)\s*(?:a\s+|an\s+|one\s+|the\s+)?{_KIND})*"
    r"(?:\s+(?:for (?:this|it|that)|about (?:this|it|that)|of (?:this|it|that)|to|for|about|that says|saying|:))?",
    re.I,
)
# "… iska ek note aur task banao", "note bana do", "task add karo", "reminder laga do"
_CMD_HI = re.compile(
    r"(?:\b(?:is ?ka|iske liye|is ke liye|us ?ka|uske liye)\s+)?(?:\b(?:ek|eek|ik|a|an)\s+)?"
    rf"\b{_KIND}(?:\s*(?:and|&|aur|plus)\s*(?:ek\s+|eek\s+|a\s+|an\s+)?{_KIND})*\s*(?:bhi\s+)?"
    r"\b(?:banao|bana do|banado|bana de|bana dena|banana|bana|add karo|add kar do|add kardo|add karna|create karo|create kar do|"
    r"save karo|save kar do|daal do|dal do|likh lo|likh do|set karo|set kar do|laga do|lagao|laga dena)\b(?:\s+(?:please|pls|na|yaar))?",
    re.I,
)
# "remind me (at 5pm) to …", "remind karo mujhe …", "yaad dila dena …", "set a reminder …"
_REMIND = re.compile(
    r"\b(?:remind\s+(?:me|karo|kar do|kardo|karna|kar dena)|reminder\s+(?:set|laga|lagao|laga do|set karo|daal do)\w*|"
    r"set\s+(?:a\s+)?reminder|yaad\s+dila(?:na|o|do|dena|dijiye)?(?:\s+(?:dena|do|na|dijiye))?)\b"
    r"(?:\s+(?:me|mujhe|merko|mereko|mujhko|mko)\b)?(?:\s+(?:to|ki|ke|that)\b)?",
    re.I,
)
_OPEN_VERB = re.compile(r"\b(?:open|show|find|search|see|pull up|kholo|khol do|kholna|dikhao|dikha do|dikhana|dhundo|dhoondo|dhundho|nikalo)\b", re.I)
_NOTE_WORD = re.compile(r"\bnotes?\b", re.I)
_LOOKUP_DROP = set("""my mera meri mere mujhe merko the a an all saare sare sab sabhi wala wale wali waala ka ki ke ko about on of for
with please pls na yaar me i want to see open show find search kholo khol do kholna dikhao dikha dikhana dhundo dhoondo
dhundho nikalo note notes up pull any jo that which hai""".split())

# Words that are not the task: who is speaking, little Hindi joining words, and politeness
_FILLER = re.compile(
    r"\b(?:mujhe|merko|mereko|mujhko|mko|main|mai|mein|hum|humein|please|pls|plz|yaar|na|bhi|toh|tho|to be honest|"
    r"i want to|i wanna|i need to|i have to|i've got to|i got to|i should|i'm going to|im going to|i am going to|i'll|i will|"
    r"i'd like to|i would like to|let me|i must)\b",
    re.I,
)
_HI_TIMES = [
    (r"\bkal\s+subah\b", "tomorrow"), (r"\bkal\s+shaam\b", "tomorrow"), (r"\bkal\s+raat\b", "tomorrow"),
    (r"\bkal\b", "tomorrow"), (r"\baaj\b", "today"), (r"\bparso\b", "in 2 days"), (r"\bagle\s+hafte\b", "next week"),
    (r"\bis\s+weekend\b", "this weekend"),
]
# Hinglish "what to do" endings, made into a short English task ("badminton khelne jana hai" -> "Play badminton")
_HI_ACTIONS = [
    (r"^(?P<x>.+?)\s+khel(?:ne|na|ne jana|ne jaana|na hai|ne jana hai|ne jaana hai)(?:\s+hai)?$", "Play {x}"),
    (r"^khel(?:ne|na)(?:\s+jana|\s+jaana)?(?:\s+hai)?$", "Play"),
    (r"^(?P<x>.+?)\s+ko\s+call\s+(?:karna|karo|kar)(?:\s+hai)?$", "Call {x}"),
    (r"^(?P<x>.+?)\s+ko\s+(?:message|msg|text)\s+(?:karna|karo|kar)(?:\s+hai)?$", "Message {x}"),
    (r"^(?P<x>.+?)\s+se\s+milna(?:\s+hai)?$", "Meet {x}"),
    (r"^(?P<x>.+?)\s+(?:lena|lana|kharidna|kharid ?na|order karna)(?:\s+hai)?$", "Buy {x}"),
    (r"^(?P<x>.+?)\s+(?:padhna|padhni)(?:\s+hai)?$", "Read {x}"),
    (r"^(?P<x>.+?)\s+(?:dekhna|dekhni)(?:\s+hai)?$", "Watch {x}"),
    (r"^(?P<x>.+?)\s+(?:bhejna|bhejni)(?:\s+hai)?$", "Send {x}"),
    (r"^(?P<x>.+?)\s+(?:pay|bharna|bhar ?na)(?:\s+karna)?(?:\s+hai)?$", "Pay {x}"),
    (r"^(?P<x>.+?)\s+(?:jana|jaana)(?:\s+hai)?$", "Go to {x}"),
    (r"^(?P<x>.+?)\s+(?:karna|karni|karne)(?:\s+hai)?$", "{x}"),
]


def _clean(text: str) -> str:
    text = re.sub(r"\s+", " ", text).strip(" ,.;:!?-–—")
    return text


def _cap(text: str) -> str:
    return text[:1].upper() + text[1:] if text else text


def _hinglish_times(text: str) -> str:
    for pattern, english in _HI_TIMES:
        text = re.sub(pattern, english, text, flags=re.I)
    return text


def find_clock(text: str) -> tuple[Optional[time], str]:
    """'5pm', '5:30 pm', '17:00', '5 baje', 'shaam 5 baje' -> (17:00, text without it)."""
    pattern = re.compile(
        r"(?:\b(?:at|by|around|@)\s+)?(?:\b(?P<part>subah|morning|dopahar|afternoon|shaam|sham|evening|raat|night)\s+(?:ko\s+)?)?"
        r"\b(?P<h>\d{1,2})(?::(?P<m>[0-5]\d))?\s*(?P<ap>a\.?m\.?|p\.?m\.?|baje|bje|o'?clock)\b"
        r"(?:\s+(?:ko|ki|ke|pe|par|tak))?"
        r"|\b(?P<h24>[01]?\d|2[0-3]):(?P<m24>[0-5]\d)\b(?:\s+(?:ko|ki|ke|pe|par))?",
        re.I,
    )
    match = pattern.search(text)
    if not match:
        return None, text
    if match.group("h24"):
        clock = time(int(match.group("h24")), int(match.group("m24")))
    else:
        hour, minute = int(match.group("h")), int(match.group("m") or 0)
        if hour > 23:
            return None, text
        ap = (match.group("ap") or "").lower().replace(".", "")
        part = (match.group("part") or "").lower()
        if ap.startswith("p") or (part in ("dopahar", "afternoon", "shaam", "sham", "evening", "raat", "night") and hour < 12):
            hour = hour % 12 + 12
        elif ap.startswith("a") or part in ("subah", "morning"):
            hour = hour % 12
        elif hour <= 7:  # "5 baje" with no part of day is most likely the evening
            hour += 12
        clock = time(min(hour, 23), minute)
    rest = text[: match.start()] + " " + text[match.end():]
    return clock, _clean(rest)


def task_text_from(words: str) -> str:
    """A short task from what was said: English stays itself, common Hinglish endings become English."""
    from app.assistant import _ASPIRATION, _TENTATIVE, _tidy, _without_joining_words

    text = _clean(_FILLER.sub(" ", words))
    text = re.sub(r"\b(?:hai|tha|thi|the|hain)\s*$", "", text, flags=re.I).strip()
    for pattern, shape in _HI_ACTIONS:
        match = re.match(pattern, text, flags=re.I)
        if match:
            x = _clean(match.groupdict().get("x") or "")
            x = re.sub(r"^(?:ko|ki|ke|ka)\s+|\s+(?:ko|ki|ke|ka)$", "", x, flags=re.I)
            text = shape.format(x=x).strip()
            break
    text = _ASPIRATION.sub("", text, count=1)
    text = _TENTATIVE.sub("", text, count=1)
    text = re.sub(r"^\s*(?:to|go and)\s+", "", text, flags=re.I)
    text = re.sub(r"\s+(?:to|for|at|and|of|so|that)\s*$", "", text, flags=re.I)  # "call dad to" -> "call dad"
    return _cap(_tidy(_without_joining_words(text)) or _clean(text))[:200]


def _keep_case(text: str, said: str) -> str:
    """Words the person wrote in lower case stay lower case ("Play badminton", not "Play Badminton")."""
    lower_words = {w for w in re.findall(r"[A-Za-z']+", said) if w.islower()}
    words = text.split(" ")
    return " ".join([words[0]] + [w.lower() if w.lower() in lower_words and w[:1].isupper() else w for w in words[1:]])


def understand(message: str) -> dict:
    """What was asked, without doing anything: {"kind": ..., plus what that kind needs}."""
    said = _clean(message)
    low = said.lower()

    # A page
    nav = re.match(
        r"^(?:please\s+)?(?:go to|open|show(?: me)?|take me to|switch to)?\s*(?:the\s+|my\s+)?(?P<v>[a-z ]+?)\s*(?:page|screen|tab|view)?"
        r"\s*(?:kholo|khol do|pe chalo|par chalo|pe jao|dikhao|open karo|open)?\s*(?:please|pls)?$",
        low,
    )
    if nav and nav.group("v").strip() in VIEWS:
        return {"kind": "navigate", "view": VIEWS[nav.group("v").strip()]}

    wants_note = bool(re.search(r"\bnote\b", low)) and bool(_CMD_EN.search(said) or _CMD_HI.search(said))
    wants_task = bool(re.search(r"\b(?:task|tasks|todo)\b", low)) and bool(_CMD_EN.search(said) or _CMD_HI.search(said))
    remind = _REMIND.search(said) or (re.search(r"\breminder\b", low) and (_CMD_EN.search(said) or _CMD_HI.search(said)))

    # Open / show notes ("mera goa ka note kholo")
    if _OPEN_VERB.search(said) and _NOTE_WORD.search(said) and not (wants_task or remind):
        words = [re.sub(r"'s$", "", w) for w in re.findall(r"[a-z0-9']+", low)]
        words = [w for w in words if w and w not in _LOOKUP_DROP]
        return {"kind": "open_notes", "query": " ".join(words)}

    if wants_note or wants_task or remind:
        from app.services.date_validation import DateValidationService
        date_check = DateValidationService.validate_date_time_expression(said)
        if not date_check.is_valid and (date_check.has_date or date_check.has_time):
            return {
                "kind": "unclear",
                "reply": date_check.error_message or f"The date {date_check.original_expression} doesn't exist. Which date did you mean?",
            }

        rest = said
        for pattern in (_REMIND, _CMD_HI, _CMD_EN):
            rest = pattern.sub(" ", rest)
        rest = _clean(re.sub(r"\b(?:is ?ka|iska|uska|iske liye|uske liye)\b", " ", rest, flags=re.I))
        rest = _hinglish_times(rest)
        clock, rest = find_clock(rest)
        from app.assistant import split_timing

        words, timing = split_timing(rest)
        if not _clean(words):
            return {"kind": "unclear", "reply": "What should the note or task say?"}
        return {
            "kind": "create",
            "note": wants_note,
            "task": wants_task or bool(remind) or not wants_note,
            "remind": bool(remind),
            # the note keeps the person's own words (only the "make a note" part is taken out)
            "note_text": _cap(_clean(re.sub(r"\b(?:is ?ka|iska|uska|iske liye|uske liye)\b", " ",
                                            _CMD_EN.sub(" ", _CMD_HI.sub(" ", _REMIND.sub(" ", said))), flags=re.I))),
            "task_text": _keep_case(task_text_from(words), said),
            "timing": timing,
            "clock": clock.strftime("%H:%M") if clock else None,
        }
    return {"kind": "assistant"}


def _closest_words(query: str, items: list[dict]) -> str:
    """Each word of the query, swapped for the nearest word your notes actually use (when one is close)."""
    import difflib

    vocabulary = set()
    for item in items:
        text = " ".join(str(item.get(k) or "") for k in ("title", "raw_text", "extracted_text"))
        vocabulary.update(w for w in re.findall(r"[a-z]{3,}", text.lower()))
    out = []
    for word in query.split():
        if word in vocabulary:
            out.append(word)
            continue
        near = difflib.get_close_matches(word, vocabulary, n=1, cutoff=0.72)
        out.append(near[0] if near else word)
    return " ".join(out)


def _zone(tz_name: Optional[str]) -> ZoneInfo:
    from app.attention.dates import configured_timezone

    try:
        return ZoneInfo(tz_name) if tz_name else configured_timezone()
    except Exception:
        return configured_timezone()


def _when_text(day: Optional[date], clock: Optional[str], today: date) -> str:
    parts = []
    if day:
        parts.append("today" if day == today else "tomorrow" if day == today + timedelta(days=1) else f"{day.strftime('%a')} {day.day} {day.strftime('%b')}")
    if clock:
        hh, mm = map(int, clock.split(":"))
        parts.append(f"at {hh % 12 or 12}:{mm:02d} {'AM' if hh < 12 else 'PM'}")
    return " ".join(parts)


def run(message: str, *, history: list[dict], tz_name: Optional[str] = None, request_id: Optional[str] = None,
        preferences: list[dict], open_tasks: list[dict]) -> dict:
    """Understand the message and do it. Returns what was done, what to show, and what to say."""
    from app import database as db
    from app.attention.dates import parse_timing_phrase
    from app.organizer import priority_for_text

    plan = understand(message)
    zone = _zone(tz_name)
    now = datetime.now(zone)
    today = now.date()
    out = {"understood": plan["kind"], "reply": "", "done": [], "results": [], "navigate": None, "assistant": None, "undo": None}

    if plan["kind"] == "navigate":
        out.update(navigate=plan["view"], reply=f"Opening {VIEW_NAMES[plan['view']]}.")
        return out

    if plan["kind"] == "unclear":
        out["reply"] = plan["reply"]
        return out

    if plan["kind"] == "open_notes":
        query = plan["query"]
        if not query:
            out.update(navigate="library", reply="Opening your Library.")
            return out
        items = db.list_items_from_db(search=query, limit=12)
        if not items:
            # a word heard a little wrong ("Goba" for "Goa"): try the closest word that is in your notes
            fixed = _closest_words(query, db.list_items_from_db(limit=None))
            if fixed and fixed != query:
                query = fixed
                items = db.list_items_from_db(search=query, limit=12)
        from app.attention.overview import note_label

        out["results"] = [{
            "id": i["id"], "title": note_label(i), "kind": i.get("item_type"), "created_at": i.get("created_at"),
            "preview": _clean(" ".join((i.get("extracted_text") or i.get("raw_text") or "").split("\n")[1:]))[:120],
        } for i in items]
        n = len(out["results"])
        topic = _cap(query)
        out["reply"] = (f"I couldn't find a note about {topic}." if n == 0
                        else f"Here's your note about {topic}." if n == 1
                        else f"Here are your {n} notes about {topic}.")
        return out

    if plan["kind"] == "create":
        from app.services.date_validation import DateValidationService

        # Universal Date and Time Validation Guardrail
        if plan.get("timing") or plan.get("clock"):
            expr = f"{plan.get('timing') or ''} {plan.get('clock') or ''}".strip()
            date_val = DateValidationService.validate_date_time_expression(expr, reference_date=today, tz=zone)
            if not date_val.is_valid:
                out["reply"] = date_val.error_message or f"The date {expr} doesn't exist. Which date did you mean?"
                out["invalid_date"] = True
                return out

        parsed = parse_timing_phrase(plan["timing"]) if plan["timing"] else None
        if parsed and parsed.is_impossible:
            out["reply"] = parsed.error_message or f"The date {plan.get('timing')} doesn't exist. Which date did you mean?"
            out["invalid_date"] = True
            return out
        due = parsed.due_date if parsed and parsed.due_date else None
        reminder_at = None
        if plan["clock"]:
            hh, mm = map(int, plan["clock"].split(":"))
            day = due or today
            moment = datetime.combine(day, time(hh, mm), zone)
            if moment <= now and not due:
                moment += timedelta(days=1)  # 5 PM has gone today: tomorrow at 5 PM
            reminder_at = moment.astimezone(timezone.utc).isoformat().replace("+00:00", "Z")
            due = due or moment.date()
        elif plan["remind"]:
            # "remind me tomorrow to …" with no hour: 9 in the morning of that day
            day = due or today + timedelta(days=1)
            moment = datetime.combine(day, time(9, 0), zone)
            reminder_at = moment.astimezone(timezone.utc).isoformat().replace("+00:00", "Z")
            due = due or day

        undo = {"items": [], "tasks": []}
        note = task = None
        if plan["note"]:
            try:
                note = db.add_item_to_db(plan["note_text"][:20000])
                back = db.get_item_from_db(note["id"])
                if not back or back["raw_text"] != plan["note_text"][:20000]:
                    raise RuntimeError("The note could not be saved.")
                undo["items"].append(note["id"])
                out["done"].append({"kind": "note", "id": note["id"], "label": _cap(plan["note_text"])[:80]})
            except db.DuplicateItemError as exc:
                note = exc.existing_item
                out["done"].append({"kind": "note", "id": note["id"], "label": _cap(note.get("raw_text") or plan["note_text"])[:80], "reused": True})
        if plan["task"]:
            text = plan["task_text"]
            if note:
                try:
                    task = db.create_task_for_item(
                        note["id"],
                        text=text,
                        priority=priority_for_text(text),
                        due_on=due.isoformat() if due else None,
                        reminder_at=reminder_at,
                    )
                except db.DuplicateTaskError as exc:
                    task = exc.matching_task
            else:
                key = re.sub(r"[^A-Za-z0-9_-]", "", request_id or "")[:64]
                if len(key) < 8:
                    import uuid

                    key = uuid.uuid4().hex
                task, _created = db.create_task_from_chat(
                    text=text, priority=priority_for_text(text), timing_text=due.isoformat() if due else None,
                    source_text=None, idempotency_key=key,
                )
                if reminder_at:
                    db.set_task_reminder_in_db(task["id"], reminder_at)
            back = db.get_task_for_owner(task["id"]) if task else None
            if not back or back["text"] != text or (reminder_at and back.get("reminder_at") != reminder_at):
                if not back:
                    raise RuntimeError("The task could not be saved.")
            undo["tasks"].append(back["id"])
            out["done"].append({"kind": "task", "id": back["id"], "text": back["text"], "due_on": back.get("due_on"),
                                "reminder_at": back.get("reminder_at"), "when": _when_text(due, plan["clock"], today)})
        out["undo"] = undo
        when = _when_text(due, plan["clock"], today)
        if plan["remind"] and task:
            out["reply"] = f"Okay! I'll remind you {when} to {plan['task_text'][:1].lower() + plan['task_text'][1:]}."
        elif note and task:
            out["reply"] = f"Done! Saved a note and added “{plan['task_text']}”" + (f" for {when}." if when else ".")
        elif task:
            out["reply"] = f"Added “{plan['task_text']}”" + (f" for {when}." if when else ".")
        else:
            out["reply"] = "Saved as a note."
        return out

    # Anything else: the Ask assistant (questions, plans, moving or finishing tasks), with its confirm step
    from app.assistant import handle_message

    result = handle_message(message, history, preferences=preferences, open_tasks=open_tasks)
    out["assistant"] = result
    out["reply"] = (result.get("answer") or {}).get("answer") or result.get("reply") or "Okay."
    return out
