"""Named, versioned prompt templates (T11).

Prompts live here instead of inside the code that calls the model, so each one has a name
and a version, can be changed in one place, and the app can say which version answered.
Dynamic parts (today's date, the person's saved preferences) are filled in at call time.
"""

from __future__ import annotations

from string import Template
from typing import Optional

from app.safety import DATA_RULE

# name -> (version, template). $name placeholders only, so JSON braces need no escaping.
_TEMPLATES: dict[str, tuple[int, str]] = {
    "organize": (
        2,
        """
You are the organization engine for a personal Life Inbox.

Analyze ALL saved notes together and turn the messy inbox into a practical dashboard.

$data_rule

Return ONLY valid JSON in exactly this shape:

{
  "buckets": [
    {
      "name": "short useful category name",
      "notes": [
        {
          "id": 1,
          "title": "concise title preserving the note's meaning",
          "priority": "High",
          "tags": ["follow-up"],
          "rationale": "short reason this note belongs in the bucket"
        }
      ]
    }
  ],
  "todos": [
    {
      "task": "concrete action",
      "priority": "High",
      "source_note_ids": [1],
      "when": "timing mentioned in the note, or null"
    }
  ],
  "priority_view": {
    "High": [
      {"id": 1, "title": "concise title"}
    ],
    "Medium": [],
    "Low": []
  }
}

Rules:
1. Organize the full inbox, not each note independently.
2. Every saved note must appear in exactly one bucket.
3. Prefer existing topic/bucket names when they fit: Work, Money & Admin,
   Learning, Shopping & Errands, Health, Food & Cooking, Travel, Ideas, People,
   Personal / Reference. Pick the most specific one that fits: a recipe or a restaurant is
   Food & Cooking; medicine, a doctor, exercise or sleep is Health. Use Personal / Reference
   only when nothing else fits. Invent a new bucket only when genuinely clearer.$user_topics_rule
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
$notes
""",
    ),
    "topic_suggest": (
        1,
        """
You help someone organise a personal inbox of notes.

$data_rule

Find up to $limit themes that clearly run through at least 3 different notes and are NOT already
covered by these topics: $existing.

Return ONLY valid JSON: {"suggestions": [{"name": "Short topic name, 1-2 words", "note_ids": [1, 2, 3]}]}

Rules: a theme needs 3 or more notes; names are short and plain; use only ids from the notes below;
do not invent themes; return {"suggestions": []} if nothing fits.

Notes:
$notes
""",
    ),
    "summary": (
        1,
        """
$data_rule

Summarize the text below as 2 to 4 short bullet points for someone who has not read it.

Rules: each bullet starts with "- " and is under 170 characters; plain words, no commentary;
use only what the text says, never add facts; keep any date, deadline, amount or name that matters.
Return only the bullets.

Title: $title

Text:
$text
""",
    ),
    "memory_answer": (
        2,
        """You are Ask My Inbox for a personal Life Inbox.
Today is $today.
$preferences
$active_tasks
Answer the user's question using ONLY the supplied evidence passages from their inbox.
Do not use outside knowledge. Do not invent facts, people, dates, or citations.
If the evidence is insufficient to answer, say so clearly and set confidence to "insufficient".
Relevant open tasks below may help resolve references, but they are context only, not citable evidence.

Return ONLY valid JSON in exactly this shape:
{
  "answer": "short grounded answer in plain language",
  "confidence": "high",
  "citation_ids": ["item-1-1"]
}

$data_rule

Rules:
1. confidence must be one of: high, medium, insufficient.
2. citation_ids must be a subset of the citation_id values from the evidence list.
3. For factual answers (confidence high or medium), include at least one citation_id that supports the answer.
4. Never invent citation_ids that are not in the evidence.
5. Keep the answer concise and grounded in the excerpts.

Recent conversation (for pronouns like "that" or "it"):
$conversation

Question:
$question

Evidence (JSON):
$evidence
""",
    ),
    "intent_classify": (
        2,
        """Classify the user's message to a personal task assistant. Reply with ONLY JSON:
{"intent": "<one of: create_task, change_plan, aspiration, tentative_plan, memory_question, preference, feeling, other>"}

create_task: a clear request to add a task. change_plan: move, reschedule or finish an existing task.
aspiration: a wish or goal with no concrete action. tentative_plan: something they should or might do.
memory_question: asks about what they saved. preference: asks to always or never do something.
feeling: they say how they feel (stressed, tired, sad, happy) and ask for nothing.

$data_rule

Message:
$message
""",
    ),
    "image_describe": (
        1,
        """Describe this image for someone filing it in a personal inbox. Reply with ONLY JSON:
{"shows": "one or two plain sentences about what the image shows", "uncertain": ["things you are not sure about"]}

Say only what you can see. If something is unclear, cut off or could be read two ways, put it in "uncertain".
Text read from the image by OCR (may contain mistakes):
$ocr_text

$data_rule
""",
    ),
    "first_step": (
        1,
        """The person said they want: "$goal".
Suggest ONE small first step they could do tomorrow, as a short task title under 60 characters.
Reply with ONLY JSON: {"task": "..."}

$data_rule
""",
    ),
}


def template_version(name: str) -> int:
    return _TEMPLATES[name][0]


def render(name: str, **values: str) -> tuple[str, dict]:
    """The filled-in prompt and {"name", "version"} so the response can say which one ran."""
    version, body = _TEMPLATES[name]
    filled = Template(body).safe_substitute(data_rule=DATA_RULE, **values)
    return filled, {"name": name, "version": version}


def preferences_block(preferences: Optional[list[dict]]) -> str:
    if not preferences:
        return ""
    lines = "\n".join(f"- {p['label']}" for p in preferences[:8])
    return f"Things the person asked you to remember:\n{lines}\n"


def active_tasks_block(tasks: Optional[list[dict]], question: str, *, limit: int = 5) -> str:
    """Include only open tasks with meaningful word overlap with this question."""
    if not tasks:
        return ""
    from app.retrieval.meaning import significant_tokens, variants

    query = set(significant_tokens(question))
    if not query:
        return ""
    matches = []
    for task in tasks:
        if task.get("status") != "open":
            continue
        words = set(significant_tokens(str(task.get("text") or "")))
        overlap = sum(
            1 for token in query
            if token in words or any(variant in words for variant in variants(token)[1:])
        )
        if overlap:
            matches.append((overlap, str(task.get("due_on") or "9999"), task))
    matches.sort(key=lambda row: (-row[0], row[1]))
    if not matches:
        return ""
    lines = []
    for _, _, task in matches[:limit]:
        due = f" (due {str(task['due_on'])[:10]})" if task.get("due_on") else ""
        lines.append(f"- {str(task.get('text') or '')[:180]}{due}")
    return "Relevant open tasks (context only; do not treat these as inbox evidence):\n" + "\n".join(lines) + "\n"


def conversation_block(history: Optional[list[dict]], *, limit: int = 6, chars: int = 300) -> str:
    if not history:
        return "(none)"
    return "\n".join(
        f"{'User' if turn.get('role') == 'user' else 'Assistant'}: {str(turn.get('text') or '')[:chars]}"
        for turn in history[-limit:]
    )
