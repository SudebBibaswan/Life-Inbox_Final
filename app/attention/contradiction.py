"""Spot when a newer note cancels an older plan (P6).

"The Jaipur trip is cancelled" makes the older "Jaipur trip in December" note outdated.
Only clear cancel words count, and the two notes must share their key words, so ordinary
notes are never marked. The mark is a suggestion the person can undo ("It's back on").
"""

from __future__ import annotations

import re
from typing import Optional

from app.retrieval.meaning import significant_tokens, stem

CANCEL = re.compile(
    r"\b(cancel(?:l?ed)?|called off|no longer (?:happening|going ahead|on)|not happening|isn'?t happening|"
    r"won'?t happen|scrapped|not going (?:ahead|anymore)|postponed indefinitely|drop(?:ped)? the plan)\b",
    re.I,
)
_IGNORE = {
    "cancel", "cancelled", "canceled", "called", "off", "longer", "happening", "scrapped", "plan", "plans",
    "now", "anymore", "going", "ahead", "postponed", "indefinitely", "dropped", "drop", "note", "also",
}


def _keywords(text: str) -> set[str]:
    return {stem(t) for t in significant_tokens(text) if t not in _IGNORE and len(t) >= 3 and not t.isdigit()}


def _names(text: str) -> set[str]:
    return {w.lower() for w in re.findall(r"\b[A-Z][a-z]{2,}\b", text or "")} - {"the", "this", "i"}


def cancels(text: str) -> bool:
    return bool(CANCEL.search(text or ""))


def find_cancelled(new_text: str, older: list[dict]) -> Optional[dict]:
    """The older note the new one cancels, or None. `older` rows need id and text."""
    if not cancels(new_text):
        return None
    new_words, new_names = _keywords(new_text), _names(new_text)
    if not new_words:
        return None
    best, best_score = None, 0.0
    for row in older:  # oldest first: on a tie the most recent plan wins
        words = _keywords(row["text"])
        if not words:
            continue
        shared = new_words & words
        shared_names = new_names & _names(row["text"])
        score = len(shared) / len(new_words) + 0.5 * len(shared_names)
        if new_words <= words:
            # A short cancel ("The trip is cancelled.") names only the topic: if every word of it
            # is in the older note, that note is the plan being cancelled.
            score += 1.0
        if (shared_names and len(shared) >= 1 or len(shared) >= 2 or new_words <= words) and score >= best_score:
            best, best_score = row, score
    return best if best_score >= 0.6 else None
