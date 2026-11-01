"""What leaves the machine for an AI service, and the person's control over it (S4).

* Anything sent to a model is first stripped of phone numbers, emails, long ID or card
  numbers and API-key-like strings. The stored notes are never changed; only the copy that
  is sent.
* The last things sent are recorded (feature, size, what was hidden, and a short preview),
  so "what did you send?" has an answer.
* "Use AI" can be switched off per person. Everything keeps working with the built-in rules.
"""

from __future__ import annotations

import json
import re
import math
import os
from contextvars import ContextVar
from datetime import datetime, timezone
from typing import Optional

# Characters sent to a model while answering the current request (reset after it is recorded).
_sent_chars: ContextVar[int] = ContextVar("sent_chars", default=0)

_RULES = [
    ("key", re.compile(r"\b(?:sk|pk|rk|xox[abp]|ghp|AKIA)[-_A-Za-z0-9]{10,}\b")),
    ("email", re.compile(r"\b[\w.+-]+@[\w-]+(?:\.[\w-]+)+\b")),
    ("number", re.compile(r"\b\d(?:[ -]?\d){12,18}\b")),
    ("phone", re.compile(r"(?<![\w+])(?:\+\d{1,3}[ -]?)?\d{3,5}[ -]?\d{3,5}(?:[ -]?\d{2,4})?(?![\w])")),
]
_PLACEHOLDER = {
    "key": "[key hidden]", "email": "[email hidden]", "number": "[number hidden]", "phone": "[phone hidden]",
}
MAX_LOG = 20
NEVER_SENT = ["Notes that aren't needed for the question", "Passwords", "Your AI key (it stays on the server)"]


def sent_when_used(*, key_set: bool, vision_on: bool) -> list[str]:
    """Whole files that do leave the machine, and only when that feature is used."""
    out = []
    if key_set:
        out.append("Voice recordings, to turn them into text")
    if key_set and vision_on:
        out.append("Images, to describe what they show")
    return out


def redact(text: str) -> tuple[str, dict]:
    """The text with private details replaced, and how many of each kind were hidden."""
    counts: dict[str, int] = {}
    for name, pattern in _RULES:
        def swap(match, name=name):
            digits = re.sub(r"\D", "", match.group(0))
            if name == "phone" and not (10 <= len(digits) <= 13):
                return match.group(0)  # a year, a price or a short number is not a phone number
            counts[name] = counts.get(name, 0) + 1
            return _PLACEHOLDER[name]

        text = pattern.sub(swap, text)
    return text, counts


def ai_enabled() -> bool:
    """On unless this person switched it off. No signed-in person (tests, scripts) means on."""
    from app import database as db

    try:
        return db.get_preference_value("ai_enabled", "1") != "0"
    except db.OwnerRequiredError:
        return True


def prepare(feature: str, prompt: str, *, template: Optional[dict] = None, items: int = 0, preview: Optional[str] = None) -> str:
    """Redact a prompt about to be sent, record what is being sent, and return the safe copy."""
    from app import database as db

    safe, counts = redact(prompt)
    _sent_chars.set(_sent_chars.get() + len(safe))
    shown, _ = redact(preview or "")
    try:
        db.log_ai_payload(
            feature=feature,
            template=f"{template['name']} v{template['version']}" if template else None,
            chars=len(safe),
            items=items,
            redactions=counts,
            preview=shown[:240] or None,
        )
    except db.OwnerRequiredError:
        pass
    return safe


def hidden_total(counts: dict) -> int:
    return sum(counts.values())


def estimate_cost(chars_sent: int) -> tuple[int, float]:
    """(tokens, dollars) for what was sent plus a typical short reply. An estimate, labelled as one:
    about 4 characters a token, at the per-million-token prices in LIFE_INBOX_PRICE_IN / _OUT."""
    if chars_sent <= 0:
        return 0, 0.0
    tokens_in = math.ceil(chars_sent / 4)
    tokens_out = 150
    price_in = float(os.getenv("LIFE_INBOX_PRICE_IN", "0.25"))
    price_out = float(os.getenv("LIFE_INBOX_PRICE_OUT", "2.00"))
    return tokens_in + tokens_out, (tokens_in * price_in + tokens_out * price_out) / 1_000_000


def take_sent_chars() -> int:
    chars = _sent_chars.get()
    _sent_chars.set(0)
    return chars
