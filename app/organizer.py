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
            continue
        # A wait is not somebody else's task. It is a useful, optional
        # follow-up for the note owner, so phrase it that way before proposing
        # it for confirmation.
        waiting = re.search(
            r"\b(?:i(?:'m| am)?\s+)?waiting\s+(?:on|for)\s+([A-Z][\w'-]+)\s+to\s+(?:send|share|provide|deliver)\s+(?:the\s+)?(.+)",
            chunk,
            re.I,
        )
        if waiting:
            person = waiting.group(1)
            deliverable = waiting.group(2).strip(" .")
            todos.append(
                {
                    "task": f"Follow up with {person} for {deliverable}",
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

    import hashlib
    import app.database as db
    from app.services.ai_cache import library_state_version, normalize_cache_text
    from app.services.ai_decision_gate import AIDecisionGate
    from app.services.ai_orchestrator import AIOrchestrator
    from app.services.extraction import context_summary
    from app.services.token_budget import fit_text_to_tokens, get_budget, pack_prompt_context

    budget = get_budget("organize")
    owner_id = db.get_current_owner_id()
    per_note_cap = max(80, min(320, max(120, budget.context // max(1, len(notes)))))

    compact_notes: list[dict] = []
    cache_digest_items: list[dict] = []
    for n in notes:
        fitted_text, _ = fit_text_to_tokens(n.get("text") or "", per_note_cap)
        compact: dict = {"id": n["id"], "text": fitted_text}
        if (
            n.get("classification")
            and not n["classification"].get("is_stale")
            and n["classification"].get("primary_type")
        ):
            compact["capture_intent_context"] = {
                "primary_type": n["classification"].get("primary_type"),
                "secondary_types": n["classification"].get("secondary_types", []),
                "user_corrected": n["classification"].get("user_corrected", False),
                "notice": "Meaning metadata only. Apply existing task approval rules; original text is evidence.",
            }
        extracted = context_summary(n.get("extraction"))
        if extracted:
            compact["extracted_context"] = {
                "notice": "Source-linked suggestions only; apply existing task approval rules.",
                "data": extracted,
            }
        compact_notes.append(compact)
        cache_digest_items.append(
            {
                "id": n["id"],
                "sha": hashlib.sha256(normalize_cache_text(n.get("text")).encode("utf-8")).hexdigest()[:16],
                "upd": n.get("updated_at") or "",
            }
        )

    sorted_topics = sorted({str(t).strip() for t in (custom_topics or ()) if str(t).strip()}, key=str.lower)
    user_topics_rule = (
        "\n   The person created these topics themselves; use them, exactly as written, for every note that clearly belongs: "
        + ", ".join(json.dumps(t) for t in custom_topics)
        + "."
        if custom_topics
        else ""
    )

    packed = pack_prompt_context(
        "organize",
        query=user_topics_rule,
        evidence_items=[json.dumps(c, ensure_ascii=False) for c in compact_notes],
        budget=budget,
    )
    packed_notes = compact_notes[: max(1, packed.included_passages)]

    def _build():
        return render(
            "organize",
            user_topics_rule=user_topics_rule,
            notes=json.dumps(packed_notes, ensure_ascii=False),
        )

    def _parse(raw: str) -> dict:
        result = extract_json_object(raw)
        result["mode"] = llm.provider() or "openai"
        return validate_analysis_result(result, notes)

    def _fallback(reason: str) -> dict:
        fb = fallback_analyze(notes, custom_topics)
        fb["mode"] = f"fallback_{reason}" if reason == "quota_exceeded" else "fallback_after_api_error"
        return validate_analysis_result(fb, notes)

    gate = AIDecisionGate.for_text_operation(
        "organize",
        has_work=bool(compact_notes),
        llm_available=llm.available(),
    )
    res = AIOrchestrator.execute(
        feature="organize",
        prompt_template="organize",
        prompt_version="v2",
        owner_user_id=owner_id,
        request_type="sync",
        gate_result=gate,
        cache_input={"notes": cache_digest_items, "topics": sorted_topics},
        source_version=library_state_version(owner_id) if owner_id is not None else "anon",
        budget_context=packed,
        build_prompt=_build,
        parse_fn=_parse,
        fallback_fn=_fallback,
        redact=True,
        redact_items=len(packed_notes),
        preview=f"{len(packed_notes)} notes to organize",
        max_attempts=1,
        model_override=MODEL,
    )
    if res.ok and isinstance(res.data, dict):
        return res.data
    if isinstance(res.data, dict):
        return res.data
    return validate_analysis_result(fallback_analyze(notes, custom_topics), notes)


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


def suggest_topics_with_openai(notes: list[dict], existing_names, limit: int = 4):
    """Ask the model which themes run through the inbox that are not topics yet.

    Uses owner-scoped persistent SHA-256 content caching so repeated views cost zero AI calls,
    and edits of identical text length never serve stale suggestions."""
    if len(notes) < 4 or not llm.available():
        return None

    import hashlib
    import app.database as db
    from app.services.ai_cache import normalize_cache_text
    from app.services.ai_decision_gate import AIDecisionGate
    from app.services.ai_orchestrator import AIOrchestrator
    from app.services.token_budget import pack_prompt_context

    existing = sorted({str(n).strip() for n in existing_names if str(n).strip()}, key=str.lower)
    compact = [{"id": n["id"], "text": (n.get("text") or "")[:400]} for n in notes]
    digest = [
        (
            n["id"],
            hashlib.sha256(normalize_cache_text(n.get("text")).encode("utf-8")).hexdigest()[:16],
        )
        for n in notes
    ]
    packed = pack_prompt_context(
        "topic_suggest",
        query=", ".join(existing),
        evidence_items=[json.dumps(c, ensure_ascii=False) for c in compact],
    )
    packed_compact = compact[: max(4, packed.included_passages)]
    valid_ids = {n["id"] for n in notes}
    taken = {e.lower() for e in existing}

    def _build():
        return render(
            "topic_suggest",
            limit=str(limit),
            existing=json.dumps(existing, ensure_ascii=False),
            notes=json.dumps(packed_compact, ensure_ascii=False),
        )

    def _parse(raw: str) -> list[dict]:
        data = extract_json_object(raw)
        out = []
        local_taken = set(taken)
        for entry in data.get("suggestions", []):
            name = str(entry.get("name", "")).strip()[:40]
            ids = sorted({i for i in entry.get("note_ids", []) if i in valid_ids})
            if name and name.lower() not in local_taken and len(ids) >= 3:
                out.append({"name": name, "item_ids": ids})
                local_taken.add(name.lower())
        return out[:limit]

    owner_id = db.get_current_owner_id()
    res = AIOrchestrator.execute(
        feature="topic_suggest",
        prompt_template="topic_suggest",
        prompt_version="v1",
        owner_user_id=owner_id,
        request_type="sync",
        gate_result=AIDecisionGate.for_text_operation(
            "topic_suggest",
            has_work=len(notes) >= 4,
            llm_available=llm.available(),
        ),
        cache_input={"notes": digest, "existing": existing, "limit": int(limit)},
        budget_context=packed,
        build_prompt=_build,
        parse_fn=_parse,
        redact=True,
        redact_items=len(packed_compact),
        preview=f"{len(packed_compact)} short note excerpts",
        max_attempts=1,
        model_override=MODEL,
    )
    if res.ok and isinstance(res.data, list):
        return res.data
    return None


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
    """Three short bullets from the model, or None if there is no key, quota exceeded, or failure."""
    if not llm.available():
        return None

    import hashlib
    import app.database as db
    from app.services.ai_cache import normalize_cache_text
    from app.services.ai_decision_gate import AIDecisionGate
    from app.services.ai_orchestrator import AIOrchestrator
    from app.services.token_budget import fit_text_to_tokens, get_budget, pack_prompt_context

    budget = get_budget("summary")
    fitted_text, _ = fit_text_to_tokens((text or "")[:12000], budget.context)
    if not fitted_text:
        return None
    packed = pack_prompt_context("summary", query=title or "(none)", evidence_items=[fitted_text], budget=budget)
    text_hash = hashlib.sha256(normalize_cache_text(text).encode("utf-8")).hexdigest()[:24]
    title_hash = hashlib.sha256(normalize_cache_text(title or "").encode("utf-8")).hexdigest()[:12]

    def _build():
        return render("summary", title=title or "(none)", text=fitted_text)

    def _parse(raw: str) -> str:
        lines = [ln.strip() for ln in str(raw or "").splitlines() if ln.strip().startswith("-")]
        cleaned = [ln[:200] for ln in lines][:4]
        out = "\n".join(cleaned)
        if not out:
            raise ValueError("empty_summary")
        return out

    owner_id = db.get_current_owner_id()
    res = AIOrchestrator.execute(
        feature="summary",
        prompt_template="summary",
        prompt_version="v1",
        owner_user_id=owner_id,
        request_type="sync",
        gate_result=AIDecisionGate.for_text_operation(
            "summary",
            has_work=bool(fitted_text),
            llm_available=llm.available(),
        ),
        cache_input={"title": title_hash, "text": text_hash},
        budget_context=packed,
        build_prompt=_build,
        parse_fn=_parse,
        redact=True,
        redact_items=1,
        preview=f"1 note: {(title or text)[:80]}",
        max_attempts=1,
        model_override=MODEL,
    )
    if res.ok and isinstance(res.data, str) and res.data.strip():
        return res.data
    return None


def summarize_text(text: str, title: str | None = None) -> str:
    return summarize_with_openai(text, title) or summarize_locally(text)
