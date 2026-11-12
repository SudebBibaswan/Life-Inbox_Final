"""Search by meaning, locally and for free (P4, W1).

Two cheap ideas, no model and no network call:
  * words that mean the same thing are grouped (film = movie, dad = father), and
  * a word also matches its other forms (watch, watched, watching).

Library search uses these on top of plain text matching, and Ask uses them to find
evidence. Put words in "quotes" to switch this off and match them exactly.
"""

from __future__ import annotations

import re
from typing import Optional

_WORD = re.compile(r"[a-z0-9']+")

STOPWORDS = frozenset(
    "a an and are as at be but by for from had has have i if in into is it its me my of on or our so that the "
    "their then there these they this to was we were what when where which who why will with you your about "
    "did do does done got how not than too very can could should would".split()
)

# Each row is one idea. Keep rows short and everyday: this is a personal inbox, not a thesaurus.
_GROUPS = [
    "film movie movies cinema flick screening",
    "dad father papa daddy",
    "mom mother mum mama mommy",
    "kid child children son daughter",
    "wife husband spouse partner",
    "friend buddy mate pal",
    "boss manager supervisor",
    "doctor physician dr gp clinic",
    "medicine medication meds pills tablet tablets drug",
    "car vehicle auto",
    "bike bicycle cycle",
    "trip travel journey vacation holiday getaway tour",
    "flight plane airline",
    "train railway rail",
    "hotel stay lodging accommodation hostel",
    "restaurant eatery cafe diner dining bistro",
    "food meal lunch dinner breakfast snack",
    "buy purchase order shop shopping",
    "money cash funds payment",
    "bill invoice dues",
    "pay payment paying",
    "insurance policy cover coverage",
    "tax taxes return filing",
    "salary pay wage income paycheck",
    "loan debt emi mortgage",
    "meeting appointment call sync standup catchup meetup",
    "invite invitation invited ask asked join welcome",
    "promise promised commitment committed pledge vow",
    "plan planned planning arrange arrangement schedule scheduled",
    "play playing played game sport",
    "pending waiting awaiting outstanding",
    "send sent share shared deliver delivered",
    "deadline due duedate",
    "task todo chore errand",
    "idea thought concept brainstorm",
    "plan schedule agenda itinerary",
    "birthday bday anniversary",
    "gift present",
    "exam test quiz assessment",
    "study learn revise course class lecture",
    "book novel read reading",
    "job work career employment",
    "house home flat apartment",
    "rent lease tenant landlord",
    "clean cleaning tidy",
    "gym workout exercise fitness training",
    "walk walking stroll",
    "sleep nap rest",
    "sick ill unwell fever",
    "phone mobile cell smartphone",
    "laptop computer pc",
    "email mail message",
    "photo picture image pic screenshot",
    "song music track playlist",
    "recipe cook cooking dish",
    "renew renewal extend",
    "cancel cancelled canceled drop",
    "urgent asap important critical",
    "remember remind reminder recall",
    "present gift",
    "party celebration function",
    "wedding marriage shaadi",
    "owner owns own owned responsible responsibility responsibilities handles handle handled lead leads charge assigned accountable",
    "blocked blocking blocker blockers blocks stuck stalled",
    "feedback review reviews comment comments opinion suggestion suggestions input",
    "decision decided decide choose chose chosen pick picked select selected",
]

_STEM_SUFFIXES = ("ingly", "edly", "ing", "ed", "es", "s", "ly")


def stem(word: str) -> str:
    """Cut common endings so watched, watching and watches meet at "watch"."""
    w = word.lower().strip("'")
    for suffix in _STEM_SUFFIXES:
        if len(w) - len(suffix) >= 4 and w.endswith(suffix):
            w = w[: -len(suffix)]
            break
    if len(w) > 4 and w[-1] == w[-2] and w[-1] not in "aeiouls":
        w = w[:-1]
    return w


def _build_index() -> dict[str, frozenset[str]]:
    index: dict[str, set[str]] = {}
    for row in _GROUPS:
        words = row.split()
        for word in words:
            index.setdefault(word, set()).update(words)
    return {k: frozenset(v) for k, v in index.items()}


_INDEX = _build_index()


def significant_tokens(query: str) -> list[str]:
    tokens = [t for t in _WORD.findall((query or "").lower()) if t not in STOPWORDS]
    return list(dict.fromkeys(tokens))


def variants(token: str) -> list[str]:
    """The token itself first, then its stem, then words that mean the same."""
    out = [token]
    base = stem(token)
    if base != token and len(base) >= 3:
        out.append(base)
    group = _INDEX.get(token) or _INDEX.get(base) or ()
    for word in sorted(group):
        if word != token:
            out.append(word)
            stemmed = stem(word)
            if stemmed != word and len(stemmed) >= 3:
                out.append(stemmed)
    return list(dict.fromkeys(out))


def exact_phrase(query: str) -> Optional[str]:
    """The text inside "quotes", if the whole query is quoted."""
    q = (query or "").strip()
    if len(q) >= 3 and q[0] == q[-1] and q[0] in "\"“”'":
        return q[1:-1].strip() or None
    if len(q) >= 3 and q[0] in "“\"" and q[-1] in "”\"":
        return q[1:-1].strip() or None
    return None


def explain_match(query: str, text: str) -> list[str]:
    """Why this text matched: only the words that matched by meaning, e.g. "film → movie"."""
    if exact_phrase(query):
        return []
    hay_words = set(_WORD.findall((text or "").lower()))
    hay = " ".join(hay_words)
    reasons: list[str] = []
    for token in significant_tokens(query):
        if token in hay_words or token in hay:
            continue
        for alt in variants(token)[1:]:
            if alt in hay_words or (len(alt) >= 4 and alt in hay):
                if alt != stem(token):
                    reasons.append(f"{token} → {alt}")
                break
    return reasons


def text_matches(query: str, text: str) -> bool:
    """True if the text contains the query as typed, or every word of it by meaning."""
    hay = (text or "").lower()
    q = (query or "").strip().lower()
    if not q:
        return True
    if q in hay:
        return True
    tokens = significant_tokens(q)
    if not tokens:
        return False
    words = set(_WORD.findall(hay))
    stems = {stem(w) for w in words}
    for token in tokens:
        if token in hay:
            continue
        if not any(v in words or stem(v) in stems for v in variants(token)[1:]):
            return False
    return True
