"""What kind of thing a question asks for, and which sentences look like an answer to it.

Entity matching alone cannot tell the note that *defines* a project from the note that merely
mentions it. This reads the question's shape (definition, decision, feedback, blocker, owner,
commitment, people) and scores a passage by whether it has the matching shape. It only changes
ranking and which already-found passages are kept; it never writes an answer, and it does
nothing when the question has no recognisable shape.
"""

from __future__ import annotations

import re
from typing import Optional

# Order matters: "What is blocking X?" is a blocker question, not a definition.
_QUESTION_SHAPES: list[tuple[str, re.Pattern]] = [
    ("people", re.compile(r"\b(?:which|what)\s+(?:people|persons|team\s*members?)\b|\bwho(?:\s+all)?\s+(?:is|are|was|were)\s+(?:involved|working|on\s+the|part\s+of)\b|\bwho(?:'s|\s+is)\s+on\b", re.I)),
    ("blocker", re.compile(r"\b(?:block(?:ed|ing|er|ers)?|stopp?(?:ed|ing)|stuck|waiting|held\s+up|depend(?:s|ing|ency|encies)?|in\s+the\s+way)\b", re.I)),
    ("ownership", re.compile(r"\b(?:who\s+owns|who(?:'s|\s+is)\s+(?:responsible|in\s+charge|doing|handling|leading)|responsib\w+|in\s+charge|owners?|owns|assigned)\b", re.I)),
    ("commitment", re.compile(r"\b(?:promis\w+|committed|commitments?|owe|pledge\w*|agreed\s+to)\b", re.I)),
    ("decision", re.compile(r"\b(?:why\s+(?:did|do|are|is|was|we)|decid\w+|decisions?|chose|choose|picked?|went\s+with|reason\s+(?:for|why))\b", re.I)),
    ("feedback", re.compile(r"\b(?:feedback|what\s+did\s+\w+\s+(?:say|think|suggest|want|mention)|suggest\w*|comments?|opinions?|complain\w*)\b", re.I)),
    ("definition", re.compile(r"^\s*(?:what(?:'s|\s+is|\s+are)|who\s+is|define|explain|describe|tell\s+me\s+about)\b", re.I)),
]

# What an answering sentence tends to look like, per shape.
_CUES: dict[str, re.Pattern] = {
    "blocker": re.compile(r"\b(?:blocked|blocking|blocker|waiting\s+(?:for|on)|stuck|held\s+up|depends?\s+on|dependency|pending\s+(?:from|on)|cannot\s+proceed|can't\s+proceed|not\s+(?:yet\s+)?(?:ready|available)|incomplete)\b", re.I),
    "ownership": re.compile(r"\b(?:owns?|owner|responsib\w+|in\s+charge|assigned|handles|leads?|managing|looking\s+after)\b", re.I),
    "commitment": re.compile(r"\b(?:promis\w+|committed|will\s+(?:send|share|deliver|finish|do)|agreed\s+to|deadline|owe)\b", re.I),
    "decision": re.compile(r"\b(?:decision|decided|we\s+will|we(?:'ll|\s+are\s+going\s+to)|chose|chosen|going\s+with|because|agreed|approved|instead\s+of)\b", re.I),
    "feedback": re.compile(r"\b(?:feedback|said|says|suggest\w*|wants?|thinks?|complain\w*|comment\w*|too\s+\w+|liked|disliked|asked\s+for)\b", re.I),
}

_QUESTION_WORDS = frozenset(
    "What Whats Who Whom Whose Which When Where Why How Did Does Do Is Are Was Were Can Could Should Would Will Tell Explain "
    "Define Describe Show List Give The This That These Those My Our Your I I'm Any".split()
)
_NOT_ENTITIES = frozenset(
    "Monday Tuesday Wednesday Thursday Friday Saturday Sunday January February March April May June July August September "
    "October November December Jan Feb Mar Apr Jun Jul Aug Sep Sept Oct Nov Dec Mon Tue Tues Wed Thu Thur Thurs Fri Sat Sun "
    "Library Inbox Life Ask".split()
)
_ENTITY = re.compile(r"\b([A-Z][A-Za-z0-9]{2,})\b")


def question_term(question: str) -> Optional[str]:
    """The project/product/person the question is about: its first capitalised word that is not a question word."""
    candidates = [
        w for w in _ENTITY.findall(question)
        if w not in _QUESTION_WORDS and w not in _NOT_ENTITIES
    ]
    # A word that only looks capitalised because it opens the question is not a name.
    first = re.match(r"\s*([A-Za-z0-9']+)", question)
    if first and candidates and candidates[0] == first.group(1) and (first.group(1) in _QUESTION_WORDS or len(candidates) > 1):
        candidates = candidates[1:]
    return candidates[0] if candidates else None


def classify(question: str) -> tuple[Optional[str], Optional[str]]:
    """(shape, term) for a question; (None, term) when the question has no recognisable shape."""
    term = question_term(question)
    for shape, pattern in _QUESTION_SHAPES:
        if pattern.search(question):
            return shape, term
    return None, term


def cue_score(shape: Optional[str], term: Optional[str], text: str) -> float:
    """1.0 when the passage looks like an answer of this shape (and is about the term), else 0.0."""
    if not shape:
        return 0.0
    about_term = True if not term else bool(re.search(rf"(?<!\w){re.escape(term)}(?!\w)", text, re.I))
    if shape == "definition":
        if not term:
            return 0.0
        return 1.0 if re.search(rf"(?<!\w){re.escape(term)}(?!\w)\s*(?:\([^)]*\)\s*)?(?:is|are|means|refers\s+to|stands\s+for)\b", text, re.I) else 0.0
    if shape == "people":
        return 1.0 if term and about_term else 0.0
    cue = _CUES.get(shape)
    if cue is None:
        return 0.0
    return 1.0 if cue.search(text) and (about_term or not term) else 0.0


_NAME_AFTER = re.compile(r"(?:\b(?:from|with|by|to|for|on|met|promised|told|asked|ask|call|email|meet|and)\s+|[:,]\s+)([A-Z][a-z]{2,})\b")
_NAME_BEFORE_VERB = re.compile(r"\b([A-Z][a-z]{2,})\s+(?:owns?|said|says|suggested|wants?|will|is|has|was|asked|thinks?|leads?|handles|promised)\b")


def names_in(text: str) -> list[str]:
    """Person-style names (Meera, Ankit) in a passage, only where the grammar says "a person": after
    from/with/to/promised..., or before owns/said/wants... Brand-like words (SQLite, ChaiOS), sentence
    openers and UI words ("Pay button") are not names."""
    found: list[tuple[int, str]] = []
    for pattern in (_NAME_AFTER, _NAME_BEFORE_VERB):
        for m in pattern.finditer(text):
            found.append((m.start(1), m.group(1)))
    out: list[str] = []
    for _, word in sorted(found):
        if word in _QUESTION_WORDS or word in _NOT_ENTITIES or word in out:
            continue
        out.append(word)
    return out
