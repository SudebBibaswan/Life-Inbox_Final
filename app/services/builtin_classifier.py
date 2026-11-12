"""Built-in understanding of a note: a small rule-based classifier.

It runs on this computer, with no model and no network, so every note gets a meaning (Task, Idea,
Commitment, Decision...) as soon as it is saved, even when no AI model is connected. When a model is
connected, the model's answer replaces this one. The result has the same shape as the model's, with the
exact words that triggered each label kept as evidence, so the person can see why.
"""
from __future__ import annotations

import re
from typing import Optional

PROVIDER = "built-in"
MODEL = "rules-v1"

# When two labels score the same, the one earlier in this list wins.
PRIORITY = [
    "BLOCKER", "COMMITMENT", "DECISION", "TASK", "MEETING_NOTE", "IDEA", "GOAL", "ASPIRATION",
    "QUESTION", "REFERENCE", "INFORMATION", "OBSERVATION", "THOUGHT",
]

_DAY = r"(?:today|tomorrow|tonight|monday|tuesday|wednesday|thursday|friday|saturday|sunday|weekend|next week|this week)"
_MONTH = r"(?:jan|feb|mar|apr|may|jun|jul|aug|sep|sept|oct|nov|dec)[a-z]*"
DEADLINE = re.compile(
    rf"\b(?:by|before|due(?: on)?|until|on)\s+(?:the\s+)?(?:{_DAY}|\d{{1,2}}(?:st|nd|rd|th)?\s*{_MONTH}|{_MONTH}\s*\d{{1,2}}|\d{{1,2}}[/-]\d{{1,2}})\b"
    rf"|\b(?:due|deadline)\b",
    re.I,
)
_VERBS = (
    "buy|call|book|pay|renew|send|email|finish|prepare|collect|review|submit|schedule|order|pick up|follow up|"
    "clean|find|compare|confirm|fix|cancel|apply|plan|read|watch|try|research|look into|ask|set up|check|"
    "update|write|fill|share|share|reply|print|drop|return|install|download|upload|visit|arrange"
)

# (label, regex, weight): the words that point to the label, and how strongly.
RULES = [
    ("TASK", rf"^\s*(?:to[- ]?do|todo|task|reminder)\b\s*[:\-]?", 4),
    ("TASK", rf"(?:^|[.!?\n]\s*)(?:{_VERBS})\b", 2),
    ("TASK", r"\bremind me\b|\bdon'?t forget\b|\bremember to\b", 3),
    ("TASK", r"\b(?:need to|have to|has to|must|should|got to|gotta|needs?)\b", 2),
    ("TASK", rf"\b(?:{_VERBS})\b", 1),
    ("COMMITMENT", r"\bi(?:'ll| will| would| promised| owe| committed)\b|\bpromised (?:to|me|him|her|them|i)\b|\bcommitted to\b", 3),
    ("COMMITMENT", r"\bpromised\b", 2),
    ("DECISION", r"\b(?:decided|decision|we(?:'ll| will) use|going with|chose|chosen|settled on|final(?:ly)? (?:choice|pick))\b", 3),
    ("BLOCKER", r"\b(?:blocked|blocking|blocker|blocks the|stuck|waiting (?:for|on)|can'?t proceed|hasn'?t (?:confirmed|replied|responded|answered)|haven'?t heard|incomplete|still missing|no response)\b", 3),
    ("IDEA", r"^\s*idea\b|\b(?:new|app|business|product|startup|project) idea\b|\bmaybe (?:we|i) could\b|\bcould build\b|\bpotential app\b|\bbrainstorm\b", 3),
    ("IDEA", r"\bwhat if\b", 5),
    ("GOAL", r"\b(?:goals?|resolution|target|aim to|want to (?:read|run|build|start|get|finish|save))\b", 3),
    ("ASPIRATION", r"\b(?:dream|someday|one day|i wish|aspire|hope to|would love to|i want to (?:learn|be|become|travel|visit|try|explore))\b", 3),
    ("QUESTION", r"\?\s*$", 3),
    ("QUESTION", r"^\s*(?:how|what|why|when|where|who|should|can|could|is|are|do|does|will|would)\b", 2),
    ("MEETING_NOTE", r"\b(?:stand-?up|agenda|meeting minutes|minutes of|discussed|retro|1:1|one-on-one|call with|planning (?:meeting|session)|meeting notes)\b", 3),
    ("MEETING_NOTE", r"\b(?:meeting|sync)\b", 2),
    ("REFERENCE", r"https?://\S+|\bwww\.\S+", 3),
    ("REFERENCE", r"\b(?:article|read (?:it )?later|saved|tip from|recommended|recommends|recipe|podcast|video|lecture|docs?|book:|link)\b", 2),
    ("INFORMATION", r"\b(?:expires?|renewal is on|policy|account number|address|phone|number|password hint|due on|is on the)\b|\+?\d[\d\s-]{8,}\d|\b[\w.]+@[\w.]+\.\w+\b", 2),
    ("INFORMATION", r"\b(?:confirmed|booked|reserved)\b", 2),
    ("INFORMATION", r"^[A-Z][\w+.#-]*(?: [\w+.#-]+){0,3} (?:is|are) (?:a|an) [a-z-]+", 2),
    ("INFORMATION", rf"\b(?:{_MONTH}\s*\d{{1,2}}|\d{{1,2}}(?:st|nd|rd|th)?\s*{_MONTH})\b", 1),
    ("OBSERVATION", r"\bwent (?:well|fine|great|badly|smoothly)\b", 3),
    ("OBSERVATION", r"\b(?:noticed|observed|felt|feeling|watched|went to|was (?:good|great|fine|nice)|loved|enjoyed|had (?:a|an|the)|dinner with|lunch with|visited)\b", 2),
    ("THOUGHT", r"\b(?:i think|i feel|i wonder|thinking|maybe|probably|it seems|i guess|not sure)\b", 2),
]
_COMPILED = [(label, re.compile(rx, re.I | re.M), weight) for label, rx, weight in RULES]


def _sentence_around(text: str, start: int, end: int) -> str:
    left = max(text.rfind(".", 0, start), text.rfind("\n", 0, start), text.rfind("?", 0, start), text.rfind("!", 0, start)) + 1
    right_candidates = [i for i in (text.find(c, end) for c in ".\n?!") if i != -1]
    right = min(right_candidates) + 1 if right_candidates else len(text)
    return text[left:right].strip()


def classify(text: str) -> Optional[dict]:
    """Return {"payload", "status"} for the note's text, or None when there is no text.

    The payload has the same fields as the model's classification output (see CaptureClassificationOutput).
    """
    text = (text or "").strip()
    if not text:
        return None
    text = text[:12000]
    score: dict[str, float] = {}
    evidence: dict[str, str] = {}
    for label, rx, weight in _COMPILED:
        match = rx.search(text)
        if not match:
            continue
        score[label] = score.get(label, 0) + weight
        phrase = match.group(0).strip(" :-\n")
        if label not in evidence and phrase:
            evidence[label] = phrase

    if score:
        ordered = sorted(score, key=lambda k: (-score[k], PRIORITY.index(k) if k in PRIORITY else 99))
        primary = ordered[0]
        top = score[primary]
    else:
        ordered, primary, top = [], "THOUGHT", 0

    # a clear second signal (not a weak one) is kept as a secondary label
    secondary = [k for k in ordered[1:] if score[k] >= 3 and k != primary][:2]
    confidence = 0.5 if top == 0 else min(0.93, 0.55 + 0.13 * top)
    # one clear phrase is enough to be sure; "uncertain" is only for weak or missing signals
    status = "ready" if top >= 2 else "uncertain"

    has_deadline = bool(DEADLINE.search(text))
    wants_reminder = bool(re.search(r"\bremind me\b", text, re.I))
    requires_action = primary in {"TASK", "COMMITMENT"} or "TASK" in secondary or wants_reminder
    requires_follow_up = primary == "BLOCKER" or bool(re.search(r"\bfollow(?:ing)? up\b|\bwaiting (?:for|on)\b", text, re.I))
    reminder_intent = wants_reminder or (requires_action and has_deadline)

    first = re.split(r"(?<=[.!?])\s+|\n", text, maxsplit=1)[0].strip()
    summary = (first[:157] + "...") if len(first) > 160 else first
    triggers = {k: evidence[k] for k in [primary, *secondary] if k in evidence}
    ev = []
    for label, phrase in triggers.items():
        ev.append({"text": _sentence_around(text, text.find(phrase), text.find(phrase) + len(phrase))[:300] or phrase[:300], "supports": label})
    if not ev and top == 0:
        explanation = "No strong signal in the words, so this is filed as a thought."
    else:
        shown = ", ".join(f"“{v[:40]}”" for v in list(triggers.values())[:2])
        explanation = f"Recognised from {shown}." if shown else "Recognised from the wording."

    payload = {
        "primary_type": primary,
        "secondary_types": secondary,
        "intent_summary": summary or "Note",
        "confidence": round(confidence, 2),
        "requires_action": requires_action,
        "requires_follow_up": requires_follow_up,
        "has_deadline": has_deadline,
        "reminder_intent": reminder_intent,
        "explanation": explanation[:240],
        "evidence": ev[:8],
    }
    return {"payload": payload, "status": status}
