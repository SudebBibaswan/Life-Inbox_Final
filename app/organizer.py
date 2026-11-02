import json
import logging
import os
import re

from app import llm
from app.privacy import prepare
from app.prompts import render
from app.schemas import AnalysisResult


MODEL = os.getenv("OPENAI_MODEL", "gpt-5-mini")
logger = logging.getLogger(__name__)


def extract_json_object(raw: str) -> dict:
    raw = raw.strip()
    if raw.startswith("```"):
        raw = raw.replace("```json", "").replace("```", "").strip()
    start = raw.find("{")
    end = raw.rfind("}")
    if start == -1 or end == -1 or end <= start:
        raise ValueError("No JSON object found in model output")
    return json.loads(raw[start:end + 1])


def priority_for_text(text: str) -> str:
    lowered = text.lower()

    high_markers = [
        "today", "tomorrow", "urgent", "asap", "due", "before friday",
        "before thursday", "expires", "deadline"
    ]
    medium_markers = [
        "this week", "weekend", "next week", "follow up", "remember",
        "need to", "appointment", "renew"
    ]

    if any(x in lowered for x in high_markers):
        return "High"
    if any(x in lowered for x in medium_markers):
        return "Medium"
    return "Low"


def custom_topic_for_text(text: str, custom_topics=()) -> str | None:
    """A topic the person created wins when its name appears in the note as a whole word or phrase."""
    lowered = text.lower()
    for name in custom_topics:
        words = [w for w in re.split(r"[^\w]+", name.lower()) if w]
        if not words:
            continue
        phrase = r"\b" + r"\W+".join(re.escape(w) for w in words) + r"s?\b"
        if re.search(phrase, lowered):
            return name
    return None


# Topic words. A strong word on its own settles the topic ("recipe", "pill"); a weak one only
# leans ("call", "buy"). Words match whole, with or without a plural "s", so "ask" never fires
# inside "task" and "read" never fires inside "already".
_TOPIC_WORDS = {
    "Food & Cooking": (
        "recipe, cook, cooking, bake, baking, ingredient, marinate, masala, curry, butter chicken, biryani, paneer, "
        "dal, pasta, soup, dessert, cake, tiffin, meal prep, restaurant, cafe, reservation, brunch, kitchen",
        "dinner, lunch, breakfast, food, eat, snack, chai, coffee, chicken",
    ),
    "Health": (
        "pill, medicine, medication, tablet, capsule, dose, prescription, doctor, dentist, clinic, hospital, "
        "checkup, check-up, blood test, blood pressure, sugar level, vitamin, vaccine, fever, cough, therapy, "
        "therapist, physio, workout, gym, yoga, exercise, diet, calorie, meditation, health",
        "water, walk, weight, sleep, run, running, steps, protein",
    ),
    "Money & Admin": (
        "bill, tax, insurance, rent, emi, loan, bank, salary, invoice, reimbursement, refund, premium, claim, "
        "property tax, passport, aadhaar, pan card, visa, license, subscription, budget, expense",
        "pay, payment, renew, renewal, policy, domain, document, form",
    ),
    "Work": (
        "meeting, client, project report, presentation, deck, office, manager, sprint, standup, interview, "
        "recruiter, appraisal, colleague, boss, quarterly, okr",
        "team, report, deadline, email, slack, work, review",
    ),
    "Learning": (
        "course, lecture, tutorial, article, chapter, learn, study, exam, syllabus, podcast, documentary, "
        "vector database, prompt injection",
        "read, book, watch",
    ),
    "Shopping & Errands": (
        "groceries, grocery, shopping, amazon, flipkart, dry cleaning, laundry, pick up, parcel, courier",
        "buy, order, shop, return",
    ),
    "Travel": (
        "trip, travel, flight, hotel, train ticket, airport, itinerary, vacation, holiday, beach, packing, hostel",
        "train, ticket, tickets",
    ),
    "Ideas": (
        "idea, startup, side project, brainstorm",
        "build, app, product",
    ),
    "People": (
        "birthday, anniversary, papa, mama, mom, mummy, dad, father, mother, sister, brother, friend, wedding",
        "call, ask, meet, catch up, gift",
    ),
}
_STRONG, _WEAK = 3, 1
_TOPIC_PATTERNS = {
    name: [
        (re.compile(r"\b" + re.escape(word.strip()) + r"(?:s|es)?\b"), weight)
        for words, weight in ((strong, _STRONG), (weak, _WEAK))
        for word in words.split(",") if word.strip()
    ]
    for name, (strong, weak) in _TOPIC_WORDS.items()
}


def topic_scores(text: str) -> dict[str, int]:
    """How strongly a note points at each topic (0 is left out)."""
    lowered = text.lower()
    scores = {name: sum(weight for pattern, weight in patterns if pattern.search(lowered))
              for name, patterns in _TOPIC_PATTERNS.items()}
    return {name: score for name, score in scores.items() if score}


def bucket_for_text(text: str, custom_topics=()) -> str:
    chosen = custom_topic_for_text(text, custom_topics)
    if chosen:
        return chosen
    scores = topic_scores(text)
    if not scores:
        return "Personal / Reference"
    order = list(_TOPIC_WORDS)
    return max(scores, key=lambda name: (scores[name], -order.index(name)))


def _tags_for_text(text: str) -> list[str]:
    lowered = text.lower()
    tags = []
    tag_rules = [
        ("urgent", ["today", "tomorrow", "urgent", "asap", "deadline"]),
        ("errand", ["buy", "pick up", "order", "groceries"]),
        ("follow-up", ["call", "ask", "follow up", "email"]),
        ("learning", ["read", "watch", "learn", "article"]),
        ("money", ["bill", "tax", "pay", "insurance"]),
    ]
    for tag, markers in tag_rules:
        if any(re.search(r"\b" + re.escape(marker) + r"s?\b", lowered) for marker in markers):
            tags.append(tag)
    return tags


def _extract_timing(text: str) -> str | None:
    lowered = text.lower()
    for phrase in (
        "today",
        "tomorrow",
        "this weekend",
        "this week",
        "next week",
        "before friday",
        "before thursday",
    ):
        if phrase in lowered:
            return phrase
    return None


def _split_action_tasks(text: str, note_id: int, priority: str) -> list[dict]:
    """One source may yield multiple durable tasks when sentences look actionable."""
    action_markers = [
        "call", "buy", "send", "ask", "finish", "submit", "pay", "book",
        "pick up", "prepare", "renew", "follow up", "need to", "remember to",
        "research", "look into", "order",
    ]
    chunks = [
        part.strip()
        for part in re.split(r"[.!?\n]+", text)
        if part and part.strip()
    ]
    todos = []
    for chunk in chunks:
        if any(marker in chunk.lower() for marker in action_markers):
            todos.append(
                {
                    "task": chunk,
                    "priority": priority_for_text(chunk),
                    "source_note_ids": [note_id],
                    "when": _extract_timing(chunk) or _extract_timing(text),
                }
            )
    if not todos and any(marker in text.lower() for marker in action_markers):
        todos.append(
            {
                "task": text,
                "priority": priority,
                "source_note_ids": [note_id],
                "when": _extract_timing(text),
            }
        )
    return todos


def fallback_analyze(notes: list[dict], custom_topics=()) -> dict:
    """Deterministic fallback so the demo still works if the API is unavailable."""
    buckets = {}
    todos = []
    priority_view = {"High": [], "Medium": [], "Low": []}

    for note in notes:
        text = note["text"]
        bucket = bucket_for_text(text, custom_topics)
        priority = priority_for_text(text)
        title = text[:72] + ("..." if len(text) > 72 else "")
        tags = _tags_for_text(text)

        item = {
            "id": note["id"],
            "title": title,
            "priority": priority,
            "tags": tags,
            "rationale": (
                f"Mentions your topic “{bucket}”."
                if bucket in custom_topics
                else f"Matched topic “{bucket}” from keywords in the note."
            ),
        }

        buckets.setdefault(bucket, []).append(item)
        priority_view[priority].append({"id": note["id"], "title": title})
        todos.extend(_split_action_tasks(text, note["id"], priority))

    return {
        "buckets": [
            {"name": name, "notes": items}
            for name, items in buckets.items()
        ],
        "todos": todos,
        "priority_view": priority_view,
        "mode": "fallback_no_api_call",
    }


def validate_analysis_result(result: dict, notes: list[dict]) -> dict:
    validated = AnalysisResult.model_validate(result)
    validated.validate_for_item_ids({note["id"] for note in notes})
    return validated.model_dump()


def analyze_inbox_with_openai(notes: list[dict], custom_topics=()) -> dict:
    if not notes:
        return validate_analysis_result(
            {
                "buckets": [],
                "todos": [],
                "priority_view": {"High": [], "Medium": [], "Low": []},
                "mode": "empty_inbox",
            },
            notes,
        )

    if not llm.available():
        return validate_analysis_result(fallback_analyze(notes, custom_topics), notes)

    try:
        compact_notes = [{"id": n["id"], "text": n["text"]} for n in notes]
        user_topics_rule = (
            "\n   The person created these topics themselves; use them, exactly as written, for every note that clearly belongs: "
            + ", ".join(json.dumps(t) for t in custom_topics)
            + "."
            if custom_topics
            else ""
        )

        prompt, template = render(
            "organize",
            user_topics_rule=user_topics_rule,
            notes=json.dumps(compact_notes, ensure_ascii=False),
        )
        prompt = prepare("organize", prompt, template=template, items=len(notes), preview=f"{len(notes)} notes to organize")

        result = extract_json_object(llm.complete(prompt, model=MODEL))
        result["mode"] = "openai"  # a model organized it (whichever one is set up)
        return validate_analysis_result(result, notes)

    except Exception:
        logger.exception("AI analysis failed; using deterministic fallback")
        fallback = fallback_analyze(notes, custom_topics)
        fallback["mode"] = "fallback_after_api_error"
        return validate_analysis_result(fallback, notes)


def notes_to_send(notes: list[dict], previous: dict | None) -> list[dict]:
    """Only notes the last organize run hasn't seen, or that were edited after it.
    Sending just these keeps each automatic organize to a few hundred tokens."""
    if not previous:
        return notes
    seen = {entry["id"] for bucket in previous.get("buckets", []) for entry in bucket.get("notes", [])}
    since = previous.get("generated_at") or ""
    return [n for n in notes if n["id"] not in seen or (n.get("updated_at") or "") > since]


def merge_with_previous(previous: dict, fresh: dict, notes: list[dict]) -> dict:
    """The last run's placements for unchanged notes, plus the new ones. Deleted notes drop out."""
    alive = {n["id"] for n in notes}
    redone = {entry["id"] for bucket in fresh["buckets"] for entry in bucket["notes"]}
    buckets: dict[str, list[dict]] = {}
    for bucket in previous.get("buckets", []):
        for entry in bucket["notes"]:
            if entry["id"] in alive and entry["id"] not in redone:
                buckets.setdefault(bucket["name"], []).append(entry)
    for bucket in fresh["buckets"]:
        buckets.setdefault(bucket["name"], []).extend(bucket["notes"])
    priority_view = {"High": [], "Medium": [], "Low": []}
    for entries in buckets.values():
        for entry in entries:
            priority_view.setdefault(entry["priority"], []).append({"id": entry["id"], "title": entry["title"]})
    return {
        "buckets": [{"name": name, "notes": entries} for name, entries in buckets.items()],
        "todos": fresh["todos"],
        "priority_view": priority_view,
        "mode": fresh["mode"] if redone else previous.get("mode", fresh["mode"]),
    }


_SUGGESTION_CACHE: dict = {}


def suggest_topics_with_openai(notes: list[dict], existing_names, limit: int = 4):
    """Ask the model which themes run through the inbox that are not topics yet.

    Returns [{"name", "item_ids"}], or None when there is no key, too little to go on, or the call
    fails (the caller then uses the local word-count suggestions). The answer is cached until the
    notes change, so opening Organize never costs a call twice."""
    if len(notes) < 4 or not llm.available():
        return None
    existing = sorted({str(n).strip() for n in existing_names if str(n).strip()}, key=str.lower)
    fingerprint = (tuple((n["id"], len(n.get("text") or "")) for n in notes), tuple(existing))
    if fingerprint in _SUGGESTION_CACHE:
        return _SUGGESTION_CACHE[fingerprint]
    try:
        compact = [{"id": n["id"], "text": (n.get("text") or "")[:400]} for n in notes]
        prompt, template = render(
            "topic_suggest",
            limit=str(limit),
            existing=json.dumps(existing, ensure_ascii=False),
            notes=json.dumps(compact, ensure_ascii=False),
        )
        prompt = prepare("topics", prompt, template=template, items=len(compact), preview=f"{len(compact)} short note excerpts")
        data = extract_json_object(llm.complete(prompt, model=MODEL))
        valid_ids = {n["id"] for n in notes}
        taken = {e.lower() for e in existing}
        out = []
        for entry in data.get("suggestions", []):
            name = str(entry.get("name", "")).strip()[:40]
            ids = sorted({i for i in entry.get("note_ids", []) if i in valid_ids})
            if name and name.lower() not in taken and len(ids) >= 3:
                out.append({"name": name, "item_ids": ids})
                taken.add(name.lower())
        out = out[:limit]
    except Exception:
        logger.exception("AI topic suggestions failed; using local suggestions")
        return None
    if len(_SUGGESTION_CACHE) > 64:
        _SUGGESTION_CACHE.clear()
    _SUGGESTION_CACHE[fingerprint] = out
    return out


MIN_SUMMARY_CHARS = 400
_SUMMARY_STOP = set(
    "about above after again also because been before being between both could does doing down during each from have "
    "having here into just more most much only other over same should some such than that their them then there these "
    "they this those through under until very were what when where which while will with would your you the and for "
    "are but not can has had its was who how".split()
)


def summarize_locally(text: str, max_points: int = 3) -> str:
    """No key needed: pick the few sentences that carry the most of the text's own recurring words."""
    sentences = [
        s.strip(" -*\t")
        for s in re.split(r"(?<=[.!?])\s+|\n+", text)
        if len(s.strip()) >= 30
    ]
    if not sentences:
        return ""
    words = lambda s: [w for w in re.findall(r"[a-z][a-z'-]{3,}", s.lower()) if w not in _SUMMARY_STOP]
    freq: dict[str, int] = {}
    for sentence in sentences:
        for w in set(words(sentence)):
            freq[w] = freq.get(w, 0) + 1
    scored = []
    for i, sentence in enumerate(sentences):
        ws = set(words(sentence))
        score = sum(freq[w] for w in ws) / (len(ws) + 4) + (0.25 if i == 0 else 0)
        if re.search(r"\b(before|due|deadline|must|should|need|risk|send|submit|pay|renew|by \w+day)\b|\b\d{1,2} [A-Z][a-z]+", sentence):
            score += 0.35  # dates, deadlines and actions are what a summary should not lose
        scored.append((score, i, sentence))
    top = sorted(sorted(scored, reverse=True)[:max_points], key=lambda t: t[1])
    points = []
    for _, _, sentence in top:
        if len(sentence) > 190:
            sentence = sentence[:190].rsplit(" ", 1)[0].rstrip(",;:") + "\u2026"
        points.append("- " + sentence)
    return "\n".join(points)


def summarize_with_openai(text: str, title: str | None = None) -> str | None:
    """Three short bullets from the model, or None if there is no key or the call fails."""
    if not llm.available():
        return None
    try:
        prompt, template = render("summary", title=title or "(none)", text=text[:12000])
        prompt = prepare("summary", prompt, template=template, items=1, preview=f"1 note: {(title or text)[:80]}")
        lines = [ln.strip() for ln in llm.complete(prompt, model=MODEL).splitlines() if ln.strip().startswith("-")]
        cleaned = [ln[:200] for ln in lines][:4]
        return "\n".join(cleaned) or None
    except Exception:
        logger.exception("AI summary failed; using the local summary")
        return None


def summarize_text(text: str, title: str | None = None) -> str:
    return summarize_with_openai(text, title) or summarize_locally(text)
