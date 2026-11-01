import json
import logging
import os
import re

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


def bucket_for_text(text: str, custom_topics=()) -> str:
    chosen = custom_topic_for_text(text, custom_topics)
    if chosen:
        return chosen
    lowered = text.lower()

    rules = [
        ("Work", ["team", "meeting", "architecture", "recruiter", "finance", "interview", "document"]),
        ("Money & Admin", ["bill", "tax", "insurance", "domain", "property tax", "reimbursement", "ca "]),
        ("Learning", ["read", "watch", "lecture", "article", "learn", "vector database", "prompt injection"]),
        ("Shopping & Errands", ["buy", "groceries", "pick up", "order", "dry cleaning"]),
        ("Health", ["dentist", "workout", "health"]),
        ("Travel", ["trip", "travel", "hotel", "jaipur"]),
        ("Ideas", ["idea", "build", "app", "startup", "product"]),
        ("People", ["call", "ask", "rohan", "papa", "mom"]),
    ]

    for name, markers in rules:
        if any(marker in lowered for marker in markers):
            return name
    return "Personal / Reference"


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
        if any(marker in lowered for marker in markers):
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

    if not os.getenv("OPENAI_API_KEY"):
        return validate_analysis_result(fallback_analyze(notes, custom_topics), notes)

    try:
        from openai import OpenAI
        client = OpenAI()

        compact_notes = [{"id": n["id"], "text": n["text"]} for n in notes]
        user_topics_rule = (
            "\n   The person created these topics themselves; use them, exactly as written, for every note that clearly belongs: "
            + ", ".join(json.dumps(t) for t in custom_topics)
            + "."
            if custom_topics
            else ""
        )

        prompt = f"""
You are the organization engine for a personal Life Inbox.

Analyze ALL saved notes together and turn the messy inbox into a practical dashboard.

Return ONLY valid JSON in exactly this shape:

{{
  "buckets": [
    {{
      "name": "short useful category name",
      "notes": [
        {{
          "id": 1,
          "title": "concise title preserving the note's meaning",
          "priority": "High",
          "tags": ["follow-up"],
          "rationale": "short reason this note belongs in the bucket"
        }}
      ]
    }}
  ],
  "todos": [
    {{
      "task": "concrete action",
      "priority": "High",
      "source_note_ids": [1],
      "when": "timing mentioned in the note, or null"
    }}
  ],
  "priority_view": {{
    "High": [
      {{"id": 1, "title": "concise title"}}
    ],
    "Medium": [],
    "Low": []
  }}
}}

Rules:
1. Organize the full inbox, not each note independently.
2. Every saved note must appear in exactly one bucket.
3. Prefer existing topic/bucket names when they fit: Work, Money & Admin,
   Learning, Shopping & Errands, Health, Travel, Ideas, People,
   Personal / Reference. Invent a new bucket only when genuinely clearer.{user_topics_rule}
4. Priority must be one of High, Medium, Low.
5. High priority means explicit urgency, a near deadline, or a clearly time-sensitive obligation.
6. Medium means actionable but not immediately urgent.
7. Low means reference material, someday ideas, or non-urgent items.
8. Extract ToDos only when the note contains an explicit or strongly implied action.
9. A note can produce multiple ToDos if it genuinely contains multiple actions.
10. Do not invent dates, deadlines, people, facts, or actions.
11. Preserve relative timing exactly when present, for example "tomorrow" or "this weekend".
12. Keep titles and ToDos short and concrete. No motivational language, commentary, or prose outside the JSON.
13. priority_view should include every note once, grouped by priority.
14. Include a short rationale and a few useful tags for each note.

Saved notes:
{json.dumps(compact_notes, ensure_ascii=False)}
"""

        response = client.responses.create(model=MODEL, input=prompt)
        result = extract_json_object(response.output_text)
        result["mode"] = "openai"
        return validate_analysis_result(result, notes)

    except Exception:
        logger.exception("OpenAI analysis failed; using deterministic fallback")
        fallback = fallback_analyze(notes, custom_topics)
        fallback["mode"] = "fallback_after_api_error"
        return validate_analysis_result(fallback, notes)


_SUGGESTION_CACHE: dict = {}


def suggest_topics_with_openai(notes: list[dict], existing_names, limit: int = 4):
    """Ask the model which themes run through the inbox that are not topics yet.

    Returns [{"name", "item_ids"}], or None when there is no key, too little to go on, or the call
    fails (the caller then uses the local word-count suggestions). The answer is cached until the
    notes change, so opening Organize never costs a call twice."""
    if not os.getenv("OPENAI_API_KEY") or len(notes) < 4:
        return None
    existing = sorted({str(n).strip() for n in existing_names if str(n).strip()}, key=str.lower)
    fingerprint = (tuple((n["id"], len(n.get("text") or "")) for n in notes), tuple(existing))
    if fingerprint in _SUGGESTION_CACHE:
        return _SUGGESTION_CACHE[fingerprint]
    try:
        from openai import OpenAI
        client = OpenAI()
        compact = [{"id": n["id"], "text": (n.get("text") or "")[:400]} for n in notes]
        prompt = f"""
You help someone organise a personal inbox of notes.

Find up to {limit} themes that clearly run through at least 3 different notes and are NOT already
covered by these topics: {json.dumps(existing, ensure_ascii=False)}.

Return ONLY valid JSON: {{"suggestions": [{{"name": "Short topic name, 1-2 words", "note_ids": [1, 2, 3]}}]}}

Rules: a theme needs 3 or more notes; names are short and plain; use only ids from the notes below;
do not invent themes; return {{"suggestions": []}} if nothing fits.

Notes:
{json.dumps(compact, ensure_ascii=False)}
"""
        response = client.responses.create(model=MODEL, input=prompt)
        data = extract_json_object(response.output_text)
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
    if not os.getenv("OPENAI_API_KEY"):
        return None
    try:
        from openai import OpenAI
        client = OpenAI()
        prompt = f"""
Summarize the text below as 2 to 4 short bullet points for someone who has not read it.

Rules: each bullet starts with "- " and is under 170 characters; plain words, no commentary;
use only what the text says, never add facts; keep any date, deadline, amount or name that matters.
Return only the bullets.

Title: {title or "(none)"}

Text:
{text[:12000]}
"""
        response = client.responses.create(model=MODEL, input=prompt)
        lines = [ln.strip() for ln in response.output_text.splitlines() if ln.strip().startswith("-")]
        cleaned = [ln[:200] for ln in lines][:4]
        return "\n".join(cleaned) or None
    except Exception:
        logger.exception("AI summary failed; using the local summary")
        return None


def summarize_text(text: str, title: str | None = None) -> str:
    return summarize_with_openai(text, title) or summarize_locally(text)
