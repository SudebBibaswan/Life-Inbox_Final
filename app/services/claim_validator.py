"""Claim check: is every claim in a written answer supported by the evidence it cites?

The model may phrase an answer, but it may not add facts. This module checks the *answer* (not only that its
citation ids exist) against the original text of the cited notes, with plain rules: no second model, no
network. For each sentence of the answer it checks, in order:

  * people and projects: a name the answer uses must appear in the evidence (or in the question)
  * numbers, dates, weekdays and relative days: each must appear in the evidence
  * wording: most of the sentence's content words must appear in the evidence (synonyms and word forms count)

A sentence that fails is removed. If nothing is left, the answer is rejected and the caller falls back to
the extractive answer or to "not enough information". It is a safety net, not a proof of truth: a sentence
that only recombines words and names from one cited sentence (two people swapped inside one evidence
sentence) can still pass. Everything it removes is reported, so a person can see what was dropped and why.
"""
from __future__ import annotations

import re
from dataclasses import dataclass, field
from typing import Iterable, Optional

from app.retrieval.meaning import STOPWORDS, stem, variants

_SENTENCE_BREAK = re.compile(r"(?<=[.!?])\s+(?=[A-Z0-9“\"(\[])|\n+")
_WORD = re.compile(r"[A-Za-z][A-Za-z0-9'’-]*")
_NUMBER = re.compile(r"\d+(?:[.,:/-]\d+)*")

_MONTHS = ("january february march april may june july august september october november december "
           "jan feb mar apr jun jul aug sep sept oct nov dec").split()
_DAYS = "monday tuesday wednesday thursday friday saturday sunday".split()
_RELATIVE = ("today tomorrow yesterday tonight tomorrow's yesterday's weekend").split()
_NUMBER_WORDS = {"one": "1", "two": "2", "three": "3", "four": "4", "five": "5", "six": "6", "seven": "7",
                 "eight": "8", "nine": "9", "ten": "10", "eleven": "11", "twelve": "12", "twenty": "20"}
_TIME_WORDS = set(_MONTHS) | set(_DAYS) | set(_RELATIVE)

# Words that carry no claim of their own: answer boilerplate and very common verbs.
_GENERIC = frozenset(
    "note notes saved library inbox item items mention mentioned mentions says say said according based also "
    "related appears seems looks about there been being just only still yet already currently found "
    "information anything something nothing everything one ones like make made get gets tell told "
    "user person people thing things way "
    # words that describe the act of answering, not a fact about the notes
    "summary summarised summarized overview details regarding discussion topic report reported reports "
    "provider grounded answer answers question response result results happened happen".split()
)

# Capitalised words that are not names of people or projects.
_COMMON_CAPS = frozenset(
    "I I'm I'll I've I'd You Your The A An This That These Those It Its He She They We Our My Me Us Them His Her "
    "Their Here There Based Also According Yes No However But And So If When What Who Why How Which Where While "
    "Note Notes Library Inbox Life Nothing Everything Something Anything Someone Everyone Nobody Anyone None All "
    "Both Each Most Some Many Few Currently Overall Unfortunately Meanwhile Next Last First Then Now Once Still "
    "Not Only Just Please Sure OK Okay Thanks Task Tasks".split()
)
# A capitalised first word counts as a name only when a verb-like word follows ("Priya will ...", "Dev owns ...").
_VERB_AFTER_NAME = frozenset(
    "will would should could can may might must shall has had have is was are were said says asked asks wants want "
    "needs need plans plan agreed agrees owns own approved approves promised promises decided decides sent sends "
    "wrote writes called calls met meets handles handled leads led is".split()
)


@dataclass
class ClaimCheck:
    answer: str                 # the answer with unsupported sentences removed
    accepted: bool              # False when nothing supported is left
    kept: int = 0
    removed: list = field(default_factory=list)   # [{"sentence": ..., "reasons": [...]}]


def _norm(text: str) -> str:
    return (text or "").replace("’", "'")


def _tokens(text: str) -> list[str]:
    return [w.lower() for w in _WORD.findall(_norm(text))]


def _evidence_index(evidence: Iterable[str], extra: str = "") -> tuple[set, set, str]:
    words: set[str] = set()
    stems: set[str] = set()
    joined = _norm(" ".join(evidence) + " " + extra)
    for w in _tokens(joined):
        words.add(w)
        stems.add(stem(w))
    nums = set(_NUMBER.findall(joined))
    for w, digit in _NUMBER_WORDS.items():
        if w in words:
            nums.add(digit)
    return words | {f"#{n}" for n in nums}, stems, joined.lower()


def _has_word(word: str, words: set[str], stems: set[str]) -> bool:
    w = word.lower()
    if w in words or stem(w) in stems:
        return True
    return any(v in words or stem(v) in stems for v in variants(w))


def _entities(sentence: str) -> list[str]:
    """Names of people or projects the sentence relies on (capitalised words that are not ordinary sentence words)."""
    toks = _WORD.findall(_norm(sentence))
    out: list[str] = []
    for index, tok in enumerate(toks):
        bare = tok[:-2] if tok.endswith("'s") else tok[:-1] if tok.endswith("'") else tok
        if not bare or bare in _COMMON_CAPS or bare.lower() in STOPWORDS or bare.lower() in _TIME_WORDS:
            continue
        looks_name = bare[0].isupper() and len(bare) >= 2
        if not looks_name:
            continue
        if index == 0:
            nxt = toks[1].lower() if len(toks) > 1 else ""
            if nxt not in _VERB_AFTER_NAME:
                continue
        out.append(bare)
    return out


def _time_and_numbers(sentence: str, norm_sentence: str) -> list[str]:
    found = [n for n in _NUMBER.findall(norm_sentence)]
    found += [w for w in _tokens(sentence) if w in _TIME_WORDS]
    return found


def _split_sentences(answer: str) -> list[str]:
    parts = [p.strip(" -•\t") for p in _SENTENCE_BREAK.split(_norm(answer))]
    return [p for p in parts if p]


def check_sentence(sentence: str, words: set, stems: set, joined: str, question_words: set) -> list[str]:
    """The reasons this sentence is not supported by the evidence (empty list = supported)."""
    reasons: list[str] = []
    for name in _entities(sentence):
        if not (_has_word(name, words, stems) or name.lower() in question_words):
            reasons.append(f"“{name}” is not in the cited notes")
    for item in _time_and_numbers(sentence, _norm(sentence).lower()):
        low = item.lower()
        if _NUMBER.fullmatch(low):
            ok = f"#{low}" in words
        else:
            ok = low in words or low.rstrip("'s") in words
        if not ok and low not in question_words:
            reasons.append(f"“{item}” is not in the cited notes")
    names = {n.lower() for n in _entities(sentence)}
    content = [w for w in _tokens(sentence)
               if len(w) >= 3 and w not in STOPWORDS and w not in _GENERIC and w not in _TIME_WORDS
               and not w.isdigit() and w not in names]
    if content:
        covered = sum(1 for w in content if _has_word(w, words, stems))
        need = len(content) if len(content) == 1 else 0.6 * len(content)
        if covered < need:
            missing = [w for w in content if not _has_word(w, words, stems)][:3]
            reasons.append("wording not found in the cited notes: " + ", ".join(missing))
    return reasons


def validate_answer(answer: str, evidence: Iterable[str], *, question: str = "", history_text: str = "",
                    allow: Iterable[str] = ()) -> ClaimCheck:
    """Keep only the sentences of `answer` that the `evidence` texts support."""
    evidence = [e for e in evidence if e]
    sentences = _split_sentences(answer)
    if not sentences:
        return ClaimCheck(answer="", accepted=False)
    words, stems, joined = _evidence_index(evidence)
    # words the person themself used in this chat are not "invented" by the answer
    question_words = set(_tokens(question + " " + history_text)) | {a.lower() for a in allow}
    kept: list[str] = []
    removed: list[dict] = []
    for sentence in sentences:
        reasons = check_sentence(sentence, words, stems, joined, question_words)
        if reasons:
            removed.append({"sentence": sentence, "reasons": reasons})
        else:
            kept.append(sentence)
    return ClaimCheck(answer=" ".join(kept), accepted=bool(kept), kept=len(kept), removed=removed)
