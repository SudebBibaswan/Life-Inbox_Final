"""Unified multi-level duplicate detection, semantic matching, and contextual assessment."""

from __future__ import annotations

import hashlib
import json
import logging
import re
import unicodedata
from dataclasses import dataclass
from datetime import date
from difflib import SequenceMatcher
from typing import Any, Optional
from urllib.parse import parse_qsl, urlencode, urlsplit, urlunsplit

from sqlalchemy import or_, select

from app.attention.contradiction import cancels
from app.attention.dates import parse_timing_phrase, today_in_configured_tz
from app.retrieval.meaning import STOPWORDS, _INDEX, stem
from app.services.date_validation import DateValidationService
from app.services.extraction import normalize_name

logger = logging.getLogger(__name__)

# ---- Canonical 10-category assessment taxonomy ------------------------------
ASSESSMENT_EXACT_DUPLICATE = "EXACT_DUPLICATE"
ASSESSMENT_NEAR_DUPLICATE = "NEAR_DUPLICATE"
ASSESSMENT_SEMANTIC_DUPLICATE = "SEMANTIC_DUPLICATE"
ASSESSMENT_EXISTING_UPDATE = "EXISTING_INFORMATION_UPDATE"
ASSESSMENT_EXISTING_CORRECTION = "EXISTING_INFORMATION_CORRECTION"
ASSESSMENT_CONFLICTING_INFO = "CONFLICTING_INFORMATION"
ASSESSMENT_POSSIBLE_TASK_DUP = "POSSIBLE_TASK_DUPLICATE"
ASSESSMENT_RELATED_DISTINCT = "RELATED_BUT_DISTINCT"
ASSESSMENT_AMBIGUOUS_INTENT = "AMBIGUOUS_INTENT"
ASSESSMENT_NEW_INFORMATION = "NEW_INFORMATION"

_PAST_WORDS = frozenset({
    "yesterday", "ago", "earlier", "already", "done", "finished", "completed", "watched", "called",
    "sent", "shared", "received", "got", "paid", "bought", "ordered", "booked", "met", "visited",
    "attended", "submitted", "signed", "delivered", "interviewed", "resolved", "responded", "replied",
})
_FUTURE_WORDS = frozenset({
    "tomorrow", "will", "need", "want", "plan", "planning", "going", "must", "should", "remind",
    "reminder", "remember", "due", "deadline", "scheduled", "upcoming", "waiting", "awaiting", "pending",
})
_WAITING_RE = re.compile(
    r"\b(?:waiting\s+(?:for|on)|awaiting|pending\s+from|blocked\s+(?:by|on)|haven'?t\s+received)\b",
    re.I,
)
_COMPLETION_RE = re.compile(
    r"\b(?:completed|finished|done|shared|received|delivered|signed|approved|resolved|confirmed|"
    r"interviewed|submitted|got\s+the|came\s+through|launched|finalized)\b",
    re.I,
)
_TENTATIVE_RE = re.compile(
    r"\?|\b(?:maybe|might|may\s+(?:be|meet|go|do|have|call|send)|perhaps|considering|"
    r"thinking\s+of|possibly|could\s+(?:we|i)|not\s+sure|tentatively|unsure|if\s+we)\b",
    re.I,
)
_CONFIRMED_RE = re.compile(
    r"\b(?:confirmed|finalized|locked|booked|definitely|approved|decided|agreed|set\s+in\s+stone|"
    r"scheduled\s+(?:and|definitely))\b",
    re.I,
)
_CORRECTION_RE = re.compile(
    r"^\s*(?:actually|correction|corrected|fix)\b|"
    r"\b(?:actually|correction|corrected\s+to|changed\s+to|updated\s+to|revised\s+to|"
    r"instead\s+of|no\s+longer|not\s+\w+\s+anymore|used\s+to\s+be|wrong|incorrect|"
    r"new\s+(?:budget|date|deadline|time|price|cost|venue|target))\b",
    re.I,
)
_RESCHEDULE_RE = re.compile(
    r"\b(?:postponed|rescheduled|moved\s+to|pushed\s+(?:to|back)|shifted\s+to|preponed|"
    r"bumped\s+to|delayed\s+to|changed\s+from\s+\w+\s+to)\b",
    re.I,
)
_RECURRENCE_RE = re.compile(
    r"\b(?:daily|weekly|biweekly|monthly|quarterly|yearly|annually|recurring|"
    r"every\s+(?:day|week|month|year|morning|evening|monday|tuesday|wednesday|thursday|friday|saturday|sunday)|"
    r"january|february|march|april|june|july|august|september|october|november|december)\b",
    re.I,
)
_WEEKDAYS = ("monday", "tuesday", "wednesday", "thursday", "friday", "saturday", "sunday")
_METRIC_WORDS = frozenset({
    "budget", "price", "cost", "fee", "fees", "salary", "revenue", "target", "quota", "amount",
    "limit", "deadline", "launch", "date", "time", "venue", "location", "headcount", "members",
})
_GENERIC_SINGLETONS = frozenset({
    "plan", "project", "note", "notes", "work", "stage", "next", "update", "report", "meeting",
    "review", "item", "task", "thing", "stuff", "week", "month", "year", "today", "tomorrow",
    "yesterday", "good", "great", "new", "initial", "some", "more", "about", "regarding",
})
_FILLER_TOKENS = frozenset({
    "scheduled", "schedule", "work", "regarding", "please", "just", "really", "actually",
    "need", "want", "have", "must", "should", "remind", "remember", "note", "self", "update",
    "correction", "maybe", "might", "confirmed", "postponed", "moved", "rescheduled",
})
_PREFIX_STRIP_RE = re.compile(
    r"^(?:note\s+to\s+self|update|correction|fix|fyi)\s*[:\-]\s*|"
    r"^(?:(?:i\s+)?(?:need\s+to|have\s+to|want\s+to|should|must|will|'ll|am\s+going\s+to|plan\s+to)\s+|"
    r"(?:remember\s+to|don'?t\s+forget\s+to|remind\s+me\s+to|please\s+)\s*)",
    re.I,
)
_CONCEPT_SYNONYM_MAP = {
    "presentation": "present",
    "presenting": "present",
    "present": "present",
    "send": "send",
    "sent": "send",
    "email": "send",
    "emailed": "send",
    "mail": "send",
    "mailed": "send",
    "deliver": "send",
    "delivered": "send",
    "share": "send",
    "shared": "send",
    "forward": "send",
    "forwarded": "send",
    "dispatch": "send",
    "purchase": "buy",
    "purchased": "buy",
    "order": "buy",
    "ordered": "buy",
    "call": "call",
    "called": "call",
    "phone": "call",
    "sync": "meeting",
    "standup": "meeting",
    "appointment": "meeting",
    "meetup": "meeting",
    "meet": "meeting",
    "met": "meeting",
    "movie": "film",
    "cinema": "film",
    "father": "dad",
    "papa": "dad",
    "mother": "mom",
    "mama": "mom",
    "accommodation": "hotel",
    "lodging": "hotel",
}
_IDENTIFIER_RE = re.compile(
    r"\b(?:number|no|num|item|part|phase|step|plan|option|version|v|batch|round|stage)\s*#?\s*([a-z0-9]+)\b",
    re.I,
)
_CURRENCY_NUM_RE = re.compile(
    r"(?:₹|\$|€|£|\brs\.?\s*|\binr\s*|\busd\s*)(\d[\d,]*(?:\.\d+)?)\s*(k|m|lakh|lakhs|cr|crore)?\b|"
    r"\b(\d[\d,]*(?:\.\d+)?)\s*(%|percent|rupees|inr|dollars|usd|k)\b",
    re.I,
)
_PLAIN_NUM_RE = re.compile(r"\b\d+(?:\.\d+)?\b")
_STOP_CAP_WORDS = frozenset({
    "I", "The", "A", "An", "My", "We", "You", "He", "She", "It", "They", "This", "That", "These",
    "Remember", "Remind", "Please", "Call", "Send", "Email", "Buy", "Purchase", "Watch", "Watched",
    "Learn", "Study", "Complete", "Completed", "Waiting", "Project", "Note", "Update", "Correction",
    "Actually", "Meeting", "Tomorrow", "Today", "Yesterday", "Monday", "Tuesday", "Wednesday",
    "Thursday", "Friday", "Saturday", "Sunday", "January", "February", "March", "April", "May",
    "June", "July", "August", "September", "October", "November", "December", "Plan", "Stage",
    "Phase", "Step", "Item", "Task", "Confirmed", "Maybe", "Initial", "Five", "Three",
})


def normalize_text_exact(text: Optional[str]) -> str:
    """NFKC + casefold + line/whitespace collapse, preserving punctuation."""
    if not text:
        return ""
    norm = unicodedata.normalize("NFKC", text).replace("\r\n", "\n").replace("\r", "\n").lower()
    norm = re.sub(r"[^\S\n]+", " ", norm)
    norm = re.sub(r"\s*\n\s*", "\n", norm)
    norm = re.sub(r"\n+", "\n", norm)
    return norm.strip()


def normalize_text_for_hash(text: Optional[str]) -> str:
    """Canonical normalization: NFKC, whitespace, case, smart quotes/dashes, repeated/trailing punctuation."""
    norm = normalize_text_exact(text)
    if not norm:
        return ""
    norm = norm.translate(str.maketrans({"’": "'", "‘": "'", "“": '"', "”": '"', "—": "-", "–": "-"}))
    norm = re.sub(r"([.!?])\1+", r"\1", norm)
    lines = [
        re.sub(r"""[\s.!?,;:"']+$""", "", re.sub(r"""^[\s.!?,;:"']+""", "", ln))
        for ln in norm.split("\n")
    ]
    return "\n".join(ln for ln in lines if ln).strip()


def compute_normalized_hash(text: Optional[str], *, exact_only: bool = False) -> str:
    """Deterministic SHA-256 hash over normalized text."""
    normalized = normalize_text_exact(text) if exact_only else normalize_text_for_hash(text)
    if not normalized:
        return ""
    return hashlib.sha256(normalized.encode("utf-8")).hexdigest()


def normalize_url_for_dedup(url: Optional[str]) -> Optional[str]:
    raw = (url or "").strip()
    if not raw:
        return None
    try:
        parts = urlsplit(raw)
        scheme = parts.scheme.lower()
        netloc = parts.netloc.lower()
        path = parts.path.rstrip("/") or "/"
        kept = [
            (k, v)
            for k, v in parse_qsl(parts.query, keep_blank_values=False)
            if not k.lower().startswith("utm_") and k.lower() not in {"fbclid", "gclid", "mc_cid", "mc_eid"}
        ]
        return urlunsplit((scheme, netloc, path, urlencode(sorted(kept)), ""))
    except Exception:
        return raw.lower().rstrip("/")


def compute_file_sha256(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


def tokenize_text(text: str) -> set[str]:
    """Meaningful tokens retaining digits (e.g. '0', '1', '2') while excluding stopwords."""
    norm = normalize_text_for_hash(text)
    raw = re.findall(r"[a-z0-9]+", norm)
    return {t for t in raw if t not in STOPWORDS and (t.isdigit() or len(t) >= 2)}


def calculate_jaccard_similarity(tokens_a: set[str], tokens_b: set[str]) -> float:
    if not tokens_a or not tokens_b:
        return 0.0
    union = tokens_a | tokens_b
    return len(tokens_a & tokens_b) / len(union) if union else 0.0


def _strip_conversational_prefixes(text: str) -> str:
    cleaned = unicodedata.normalize("NFKC", text or "").strip()
    for _ in range(3):
        updated = _PREFIX_STRIP_RE.sub("", cleaned).strip()
        if updated == cleaned:
            break
        cleaned = updated
    return cleaned


def _concept_token(token: str) -> str:
    t = token.lower()
    if t in _CONCEPT_SYNONYM_MAP:
        return _CONCEPT_SYNONYM_MAP[t]
    s = stem(t)
    if s in _CONCEPT_SYNONYM_MAP:
        return _CONCEPT_SYNONYM_MAP[s]
    group = _INDEX.get(t) or _INDEX.get(s)
    if group:
        return sorted(group)[0]
    return s


def _extract_quantities(text: str) -> list[tuple[float, str, str]]:
    out: list[tuple[float, str, str]] = []
    mult = {"k": 1000.0, "m": 1_000_000.0, "lakh": 100_000.0, "lakhs": 100_000.0, "cr": 10_000_000.0, "crore": 10_000_000.0}
    for m in _CURRENCY_NUM_RE.finditer(text or ""):
        num_str = m.group(1) or m.group(3)
        unit = (m.group(2) or m.group(4) or "currency").lower()
        try:
            val = float(num_str.replace(",", ""))
            if unit in mult:
                val *= mult[unit]
                unit = "currency"
            elif unit in {"%", "percent"}:
                unit = "percent"
            else:
                unit = "currency"
            out.append((val, unit, m.group(0).strip()))
        except ValueError:
            continue
    return out


def _extract_dates_and_weekdays(text: str, reference_date: date) -> tuple[set[str], set[str]]:
    iso_dates: set[str] = set()
    weekdays: set[str] = set()
    low = (text or "").lower()
    for wd in _WEEKDAYS:
        if re.search(rf"\b{wd}\b", low):
            weekdays.add(wd)
    if re.search(r"\btoday\b", low):
        iso_dates.add(reference_date.isoformat())
    if re.search(r"\btomorrow\b", low):
        iso_dates.add(date.fromordinal(reference_date.toordinal() + 1).isoformat())
    if re.search(r"\byesterday\b", low):
        iso_dates.add(date.fromordinal(reference_date.toordinal() - 1).isoformat())
    for m in re.finditer(r"\b\d{4}-\d{2}-\d{2}\b", low):
        iso_dates.add(m.group(0))
    parsed = parse_timing_phrase(text or "", reference=reference_date)
    if parsed.due_date and not parsed.is_impossible:
        iso_dates.add(parsed.due_date.isoformat())
    return iso_dates, weekdays


def _extract_identifiers(text: str) -> set[str]:
    low = (text or "").lower()
    ids: set[str] = set()
    for m in _IDENTIFIER_RE.finditer(low):
        tok = m.group(1).lower()
        if (
            tok.isdigit()
            or len(tok) == 1
            or tok in {"ii", "iii", "iv", "vi", "vii", "viii"}
            or re.match(r"^(?:[a-z]\d+|\d+[a-z])$", tok)
        ) and tok not in STOPWORDS:
            ids.add(f"label:{tok}")
    cleaned = _CURRENCY_NUM_RE.sub(" ", low)
    cleaned = re.sub(r"\b\d{4}-\d{2}-\d{2}\b", " ", cleaned)
    for num in _PLAIN_NUM_RE.findall(cleaned):
        ids.add(f"num:{num}")
    return ids


def _extract_directions(text: str, known_people: set[str]) -> list[tuple[str, str, str]]:
    """Extract (actor, target, verb_family) triples respecting sentence roles."""
    low = unicodedata.normalize("NFKC", text or "").lower()
    dirs: list[tuple[str, str, str]] = []

    def _is_person(tok: str) -> bool:
        return tok in known_people or bool(
            re.search(rf"\b{re.escape(tok.capitalize())}\b", text or "")
        )

    # Person -> User ("Rahul called me", "Ankit shared the research", "got ... from Rahul")
    for m in re.finditer(
        r"\b([a-z]{2,})\s+(called|texted|messaged|emailed|sent|shared|delivered|gave|paid|confirmed|approved|replied|responded)\b",
        low,
    ):
        who, verb = m.group(1), m.group(2)
        if who not in STOPWORDS and who not in {"i", "we", "you", "user", "team", "actually", "today", "tomorrow", "yesterday"}:
            if _is_person(who) or " me " in f" {low} " or verb in {"called", "shared", "sent", "delivered", "replied"}:
                dirs.append((who, "user", _concept_token(verb)))
    for m in re.finditer(r"\b(?:received|got)\b.{0,40}\bfrom\s+([a-z]{2,})\b", low):
        who = m.group(1)
        if who not in STOPWORDS:
            dirs.append((who, "user", "send"))

    # Waiting for person ("Waiting for Ankit's research", "Waiting on Rahul")
    for m in re.finditer(r"\b(?:waiting\s+(?:for|on)|awaiting|blocked\s+on|pending\s+from)\s+([a-z]{2,})(?:'s)?\b", low):
        who = m.group(1)
        if who not in STOPWORDS:
            dirs.append(("user", who, "waiting"))

    # User -> Person ("Call Rahul", "Send Rahul the proposal", "Send proposal to Rahul", "Meeting with Rahul")
    for m in re.finditer(
        r"\b(call|email|text|message|meet|meeting|follow\s+up\s+with|send|give|pay|ask|invite)\s+(?:with\s+|to\s+)?([a-z]{2,})\b",
        low,
    ):
        verb, target = m.group(1), m.group(2)
        if target in STOPWORDS or target in {"me", "the", "a", "an", "my", "this", "that", "today", "tomorrow", "yesterday", "friday", "monday"}:
            continue
        if _is_person(target) or verb in {"call", "email", "text", "meet", "invite"}:
            dirs.append(("user", target, _concept_token(verb.split()[0])))
    for m in re.finditer(r"\b(?:send|email|deliver|share|give)\b.{1,40}\bto\s+([a-z]{2,})\b", low):
        who = m.group(1)
        if who not in STOPWORDS and who not in {"me", "myself", "self", "monday", "friday", "today", "tomorrow"}:
            if _is_person(who) or bool(re.search(rf"\bto\s+{re.escape(who.capitalize())}\b", text or "")):
                dirs.append(("user", who, "send"))

    return list(dict.fromkeys(dirs))


@dataclass
class TextSignals:
    raw_text: str
    exact_norm: str
    canonical_norm: str
    exact_hash: str
    canonical_hash: str
    tokens: set[str]
    stems: set[str]
    concepts: set[str]
    core_concepts: set[str]
    entities: set[str]
    distinct_subjects: set[str]
    identifiers: set[str]
    quantities: list[tuple[float, str, str]]
    iso_dates: set[str]
    weekdays: set[str]
    tense: str
    is_waiting: bool
    is_completion: bool
    certainty: str
    has_correction_cue: bool
    has_reschedule_cue: bool
    has_cancel_cue: bool
    has_recurrence_cue: bool
    directions: list[tuple[str, str, str]]
    metric_words: set[str]


def extract_semantic_signals(
    text: str,
    *,
    known_entities: Optional[set[str]] = None,
    known_people: Optional[set[str]] = None,
    extracted_entities: Optional[set[str]] = None,
    reference_date: Optional[date] = None,
) -> TextSignals:
    ref = reference_date or today_in_configured_tz()
    raw = text or ""
    exact_norm = normalize_text_exact(raw)
    canonical_norm = normalize_text_for_hash(raw)
    exact_hash = compute_normalized_hash(raw, exact_only=True)
    canonical_hash = compute_normalized_hash(raw, exact_only=False)

    stripped = _strip_conversational_prefixes(raw)
    tokens = tokenize_text(raw)
    stripped_tokens = tokenize_text(stripped)
    stems = {stem(t) for t in (stripped_tokens or tokens)}
    concepts = {_concept_token(t) for t in (stripped_tokens or tokens)}
    core_concepts = {
        _concept_token(t)
        for t in (stripped_tokens or tokens)
        if t not in _FILLER_TOKENS and stem(t) not in _FILLER_TOKENS
    } or set(concepts)

    known_e = {e.lower() for e in (known_entities or set()) if e}
    known_p = {p.lower() for p in (known_people or set()) if p}
    entities = {e.lower() for e in (extracted_entities or set()) if e}
    for tok in tokens:
        if tok in known_e or tok in known_p:
            entities.add(tok)
    for m in re.finditer(r"\b[A-Z][a-zA-Z0-9]{1,}(?:\s+[A-Z][a-zA-Z0-9]{1,})*\b", raw):
        phrase = m.group(0).strip()
        if phrase not in _STOP_CAP_WORDS and phrase.lower() not in _WEEKDAYS:
            entities.add(phrase.lower())
            for part in phrase.split():
                if part not in _STOP_CAP_WORDS and len(part) >= 3:
                    entities.add(part.lower())

    directions = _extract_directions(raw, known_p | {e for e in entities if " " not in e})
    # Include people discovered in directions into known entities
    for actor, target, _ in directions:
        if actor != "user":
            entities.add(actor)
        if target != "user":
            entities.add(target)

    # Distinct subjects (objects of learn/study/watch/read/buy or proper non-person entities)
    distinct_subjects: set[str] = set()
    for m in re.finditer(r"\b(?:learn|learning|study|studying|watch|watched|read|build|building|buy|purchase)\s+([a-z0-9]{2,})\b", canonical_norm):
        obj = m.group(1)
        if obj not in STOPWORDS and obj not in _FILLER_TOKENS:
            distinct_subjects.add(_concept_token(obj))
    for ent in entities:
        if " " not in ent and ent not in known_p:
            distinct_subjects.add(_concept_token(ent))

    identifiers = _extract_identifiers(raw)
    quantities = _extract_quantities(raw)
    iso_dates, weekdays = _extract_dates_and_weekdays(raw, ref)

    word_list = set(re.findall(r"[a-z]+", exact_norm))
    has_past = bool(word_list & _PAST_WORDS)
    has_future = bool(word_list & _FUTURE_WORDS) or bool(re.search(r"^(?:call|send|buy|watch|learn|meet|email|submit|pay)\b", exact_norm))
    if has_past and not has_future:
        tense = "past"
    elif has_past and ("yesterday" in word_list or "ago" in word_list):
        tense = "past"
    elif has_future:
        tense = "future_intent"
    else:
        tense = "neutral"

    is_waiting = bool(_WAITING_RE.search(raw))
    is_completion = bool(_COMPLETION_RE.search(raw))
    if _TENTATIVE_RE.search(raw):
        certainty = "tentative"
    elif _CONFIRMED_RE.search(raw):
        certainty = "confirmed"
    else:
        certainty = "neutral"

    has_correction = bool(_CORRECTION_RE.search(raw))
    has_reschedule = bool(_RESCHEDULE_RE.search(raw))
    has_cancel = cancels(raw)
    has_recurrence = bool(_RECURRENCE_RE.search(raw))
    metric_words = tokens & _METRIC_WORDS

    return TextSignals(
        raw_text=raw,
        exact_norm=exact_norm,
        canonical_norm=canonical_norm,
        exact_hash=exact_hash,
        canonical_hash=canonical_hash,
        tokens=tokens,
        stems=stems,
        concepts=concepts,
        core_concepts=core_concepts,
        entities=entities,
        distinct_subjects=distinct_subjects,
        identifiers=identifiers,
        quantities=quantities,
        iso_dates=iso_dates,
        weekdays=weekdays,
        tense=tense,
        is_waiting=is_waiting,
        is_completion=is_completion,
        certainty=certainty,
        has_correction_cue=has_correction,
        has_reschedule_cue=has_reschedule,
        has_cancel_cue=has_cancel,
        has_recurrence_cue=has_recurrence,
        directions=directions,
        metric_words=metric_words,
    )


def _directions_conflict(d1: list[tuple[str, str, str]], d2: list[tuple[str, str, str]]) -> bool:
    for a1, t1, v1 in d1:
        for a2, t2, v2 in d2:
            # Opposite roles involving same counterparty (not user->waiting resolved by person->user send)
            if a1 == "user" and t1 != "user" and a2 == t1 and t2 == "user":
                if v1 != "waiting":
                    return True
            if a2 == "user" and t2 != "user" and a1 == t2 and t1 == "user":
                if v2 != "waiting":
                    return True
    return False


def _dates_differ(s1: TextSignals, s2: TextSignals) -> bool:
    if s1.iso_dates and s2.iso_dates and s1.iso_dates.isdisjoint(s2.iso_dates):
        return True
    if s1.weekdays and s2.weekdays and s1.weekdays.isdisjoint(s2.weekdays):
        return True
    return False


def _quantities_differ(s1: TextSignals, s2: TextSignals) -> Optional[tuple[str, str]]:
    if not s1.quantities or not s2.quantities:
        return None
    for v1, u1, raw1 in s1.quantities:
        for v2, u2, raw2 in s2.quantities:
            if u1 == u2 and abs(v1 - v2) > 1e-6:
                return (raw2, raw1)  # (old, new)
    return None


def _item_snippet(item: Any) -> str:
    title = (getattr(item, "title", None) or "").strip()
    body = (getattr(item, "extracted_text", None) or getattr(item, "raw_text", None) or "").strip()
    if title and title not in body:
        text = f"{title}: {body}" if body else title
    else:
        text = body or title or (getattr(item, "source_url", None) or "")
    return (text[:180] + "…") if len(text) > 180 else text


def _confidence_label(score: float) -> str:
    if score >= 0.85:
        return "high"
    if score >= 0.60:
        return "medium"
    return "low"


def _maybe_llm_tiebreak(
    raw_text: str,
    candidates: list[dict],
    *,
    owner_user_id: Optional[int] = None,
) -> Optional[dict]:
    """Optional structured Gemini/LLM tie-breaker routed through Decision Gate, Cache, Budget & Quota."""
    from app import llm
    from app.organizer import extract_json_object
    from app.prompts import render
    from app.schemas import CaptureSimilarityLLMOutput
    from app.services.ai_cache import library_state_version, normalize_cache_text
    from app.services.ai_decision_gate import AIDecisionGate
    from app.services.ai_orchestrator import AIOrchestrator
    from app.services.token_budget import pack_prompt_context
    import app.database as db

    if not candidates:
        return None
    allowed_ids = {c["id"] for c in candidates}
    top_score = max(float(c.get("similarity") or c.get("score") or 0.55) for c in candidates)
    gate = AIDecisionGate.for_capture_analysis(
        raw_text,
        allow_llm=True,
        llm_available=llm.available(),
        top_similarity=max(0.45, min(0.84, top_score)),
    )
    if not gate.use_llm:
        return None

    compact_candidates = [
        {"id": c["id"], "title": c.get("title") or "", "snippet": (c.get("snippet") or "")[:320]}
        for c in candidates[:3]
    ]
    packed = pack_prompt_context(
        "capture_similarity",
        query=raw_text[:800],
        evidence_items=[json.dumps(c, ensure_ascii=False) for c in compact_candidates],
    )
    owner_id = owner_user_id if owner_user_id is not None else db.get_current_owner_id()
    lib_ver = library_state_version(owner_id) if owner_id is not None else "anon"

    def _build():
        return render(
            "capture_similarity",
            incoming=json.dumps(packed.query, ensure_ascii=False),
            candidates=json.dumps(compact_candidates, ensure_ascii=False),
        )

    def _parse(raw_reply: str) -> dict:
        parsed = CaptureSimilarityLLMOutput.model_validate(extract_json_object(raw_reply))
        if parsed.target_item_id is not None and parsed.target_item_id not in allowed_ids:
            raise ValueError("target_item_id not in candidate list")
        return parsed.model_dump()

    try:
        res = AIOrchestrator.execute(
            feature="capture_similarity",
            prompt_template="capture_similarity",
            prompt_version="v1",
            owner_user_id=owner_id,
            request_type="sync",
            gate_result=gate,
            cache_input={
                "text": normalize_cache_text(raw_text),
                "candidates": [
                    {"id": c["id"], "snippet": normalize_cache_text(c["snippet"])[:200]}
                    for c in compact_candidates
                ],
            },
            source_version=lib_ver,
            budget_context=packed,
            build_prompt=_build,
            parse_fn=_parse,
            redact=True,
            redact_items=len(compact_candidates),
            preview="capture_similarity",
            max_attempts=1,
            timeout_seconds=25.0,
        )
        if res.ok and isinstance(res.data, dict):
            return res.data
        return None
    except Exception:
        logger.debug("LLM capture similarity tie-breaker skipped", exc_info=True)
        return None


class DuplicateDetectionService:
    """Consolidated owner-scoped duplicate, semantic match, and contextual update engine."""

    @classmethod
    def _load_owner_context(
        cls,
        session,
        owner_user_id: int,
        *,
        exclude_item_id: Optional[int] = None,
        source_url: Optional[str] = None,
        file_sha256: Optional[str] = None,
    ) -> tuple[list[Any], dict[int, list[str]], set[str], set[str], dict[int, set[str]], Optional[Any]]:
        from app.database import (
            CaptureFingerprintRecord,
            EntityNodeRecord,
            ExtractedMentionRecord,
            InboxItemRecord,
            ItemUpdateRecord,
            TopicRecord,
        )

        # Known entities & people for this owner only
        entity_rows = session.execute(
            select(EntityNodeRecord.entity_type, EntityNodeRecord.display_name, EntityNodeRecord.normalized_name)
            .where(EntityNodeRecord.owner_user_id == owner_user_id)
        ).all()
        known_entities: set[str] = set()
        known_people: set[str] = set()
        for etype, dname, nname in entity_rows:
            if dname:
                known_entities.add(dname.lower())
                if etype == "person":
                    known_people.add(dname.lower())
            if nname:
                known_entities.add(nname.lower())

        topic_names = session.scalars(
            select(TopicRecord.name).where(TopicRecord.owner_user_id == owner_user_id, TopicRecord.archived == 0)
        ).all()
        for tname in topic_names:
            if tname and tname.lower() not in {"inbox", "work", "personal"}:
                known_entities.add(tname.lower())

        # Fast exact URL / file fingerprint lookup
        norm_url = normalize_url_for_dedup(source_url)
        fp_exact_match = None
        if norm_url or file_sha256:
            fp_stmt = select(CaptureFingerprintRecord).where(CaptureFingerprintRecord.owner_user_id == owner_user_id)
            if exclude_item_id is not None:
                fp_stmt = fp_stmt.where(CaptureFingerprintRecord.item_id != exclude_item_id)
            if norm_url and file_sha256:
                fp_stmt = fp_stmt.where(
                    or_(
                        CaptureFingerprintRecord.source_url_norm == norm_url,
                        CaptureFingerprintRecord.file_sha256 == file_sha256,
                    )
                )
            elif norm_url:
                fp_stmt = fp_stmt.where(CaptureFingerprintRecord.source_url_norm == norm_url)
            else:
                fp_stmt = fp_stmt.where(CaptureFingerprintRecord.file_sha256 == file_sha256)
            fp_match = session.scalar(fp_stmt.order_by(CaptureFingerprintRecord.item_id.desc()))
            if fp_match is not None:
                cand = session.get(InboxItemRecord, fp_match.item_id)
                if cand is not None and cand.owner_user_id == owner_user_id:
                    fp_exact_match = cand

        # Candidate items: up to 300 most recent owner items
        stmt = (
            select(InboxItemRecord)
            .where(InboxItemRecord.owner_user_id == owner_user_id)
            .order_by(InboxItemRecord.id.desc())
            .limit(300)
        )
        if exclude_item_id is not None:
            stmt = stmt.where(InboxItemRecord.id != exclude_item_id)
        items = session.scalars(stmt).all()
        item_ids = [it.id for it in items]

        updates_by_item: dict[int, list[str]] = {}
        mentions_by_item: dict[int, set[str]] = {}
        if item_ids:
            upd_rows = session.execute(
                select(ItemUpdateRecord.item_id, ItemUpdateRecord.content)
                .where(ItemUpdateRecord.owner_user_id == owner_user_id, ItemUpdateRecord.item_id.in_(item_ids))
            ).all()
            for iid, content in upd_rows:
                updates_by_item.setdefault(iid, []).append(content)
            mention_rows = session.execute(
                select(ExtractedMentionRecord.item_id, ExtractedMentionRecord.name, ExtractedMentionRecord.kind)
                .where(ExtractedMentionRecord.owner_user_id == owner_user_id, ExtractedMentionRecord.item_id.in_(item_ids))
            ).all()
            for iid, mname, mkind in mention_rows:
                if mname:
                    mentions_by_item.setdefault(iid, set()).add(mname.lower())
                    if mkind == "people":
                        known_people.add(mname.lower())

        return items, updates_by_item, known_entities, known_people, mentions_by_item, fp_exact_match

    @classmethod
    def _evaluate_candidate(
        cls,
        incoming: TextSignals,
        cand_item: Any,
        cand_updates: list[str],
        *,
        known_entities: set[str],
        known_people: set[str],
        cand_mentions: set[str],
        threshold: float,
    ) -> dict:
        cand_raw = (cand_item.extracted_text or cand_item.raw_text or "").strip()
        if cand_item.item_type == "image" and cand_item.raw_text and "[AI description" in cand_item.raw_text:
            cand_raw = (cand_item.extracted_text or cand_item.raw_text.split("[AI description")[0]).strip()
        cand_title = (cand_item.title or "").strip()
        combined_text = f"{cand_title}\n{cand_raw}" if cand_title and cand_title not in cand_raw else cand_raw
        cand_sig = extract_semantic_signals(
            combined_text,
            known_entities=known_entities,
            known_people=known_people,
            extracted_entities=cand_mentions,
        )
        # Include updates separately only for project/waiting resolution context, not exact text dedup
        updates_text = " ".join(cand_updates).lower()

        snippet = _item_snippet(cand_item)
        shared_entities = sorted(incoming.entities & (cand_sig.entities | cand_mentions))
        shared_dates_list: list[dict] = []
        if incoming.iso_dates & cand_sig.iso_dates:
            for d in sorted(incoming.iso_dates & cand_sig.iso_dates):
                shared_dates_list.append({"date": d, "status": "aligned"})
        if incoming.weekdays & cand_sig.weekdays:
            for wd in sorted(incoming.weekdays & cand_sig.weekdays):
                shared_dates_list.append({"weekday": wd, "status": "aligned"})

        shared_core = incoming.core_concepts & cand_sig.core_concepts
        shared_stems = incoming.stems & cand_sig.stems
        shared_raw_tokens = incoming.tokens & cand_sig.tokens
        raw_jacc = calculate_jaccard_similarity(incoming.tokens, cand_sig.tokens)
        core_jacc = calculate_jaccard_similarity(incoming.core_concepts, cand_sig.core_concepts)
        concept_jacc = calculate_jaccard_similarity(incoming.concepts, cand_sig.concepts)
        min_core = min(len(incoming.core_concepts), len(cand_sig.core_concepts))
        core_contain = (len(shared_core) / min_core) if min_core else 0.0
        seq_ratio = SequenceMatcher(None, incoming.canonical_norm, cand_sig.canonical_norm).ratio()
        meaningful_shared = [
            s for s in shared_stems
            if s not in _GENERIC_SINGLETONS and (len(s) >= 4 or s in shared_entities)
        ]

        # Exact hash equality
        if (
            (incoming.exact_hash and incoming.exact_hash == cand_sig.exact_hash)
            or (incoming.canonical_hash and incoming.canonical_hash == cand_sig.canonical_hash)
        ):
            return {
                "category": ASSESSMENT_EXACT_DUPLICATE,
                "legacy_decision": ASSESSMENT_EXACT_DUPLICATE,
                "similarity": 1.0,
                "confidence": 1.0,
                "item": cand_item,
                "title": cand_title or snippet[:60],
                "snippet": snippet,
                "matching_entities": shared_entities,
                "matching_dates": shared_dates_list,
                "matching_activities": sorted(shared_core)[:4],
                "evidence": ["Identical normalized content"],
                "explanation": "Matches an existing note with identical normalized text.",
                "recommended_action": "review_duplicate",
                "rank_score": 1.0,
            }

        has_explicit_status_update_cue = bool(
            re.search(
                r"\b(?:update|progress|status|milestone|feedback|replied|responded|sent\s+(?:an?|the)\s+update)\b",
                incoming.exact_norm,
            )
        )
        is_sequential_progression = bool(
            re.search(
                r"\b(?:now\s+starting|starting|moving\s+(?:on\s+)?to|continuing|started|next\s+(?:stage|phase|step|part))\b",
                incoming.exact_norm,
            )
        ) and (bool(shared_entities) or len(meaningful_shared) >= 1) and (
            cand_sig.is_completion
            or bool(cand_sig.identifiers & incoming.identifiers)
            or (bool(cand_sig.identifiers) and bool(incoming.identifiers))
        )

        # Check distinguishing characteristics FIRST
        identifiers_differ = (
            (
                bool(incoming.identifiers)
                and bool(cand_sig.identifiers)
                and incoming.identifiers != cand_sig.identifiers
            )
            or (bool(incoming.identifiers ^ cand_sig.identifiers) and raw_jacc >= 0.45)
        ) and not incoming.has_correction_cue and not is_sequential_progression
        direction_flip = _directions_conflict(incoming.directions, cand_sig.directions)
        tense_differs = (
            (incoming.tense == "past" and cand_sig.tense in {"future_intent", "neutral"})
            or (cand_sig.tense == "past" and incoming.tense in {"future_intent", "neutral"})
        )
        dates_differ = _dates_differ(incoming, cand_sig)
        qty_diff = _quantities_differ(incoming, cand_sig)
        subjects_disjoint = (
            bool(incoming.distinct_subjects)
            and bool(cand_sig.distinct_subjects)
            and incoming.distinct_subjects.isdisjoint(cand_sig.distinct_subjects)
        )
        certainty_upgrade = (
            cand_sig.certainty == "tentative"
            and incoming.certainty == "confirmed"
            and (bool(shared_entities) or len(meaningful_shared) >= 1)
        )
        waiting_resolved = (
            cand_sig.is_waiting
            and (incoming.is_completion or (bool(shared_entities) and any(a != "user" for a, _, _ in incoming.directions)))
            and (bool(shared_entities) or len(meaningful_shared) >= 1)
            and "shared" not in updates_text
        )

        # Distinguish numbered/lettered distinct series (e.g. "Movie night number 0" vs "1", "Matching item 0" vs "1")
        if identifiers_differ and not (incoming.metric_words & cand_sig.metric_words) and qty_diff is None:
            cat = ASSESSMENT_RELATED_DISTINCT if shared_entities else ASSESSMENT_NEW_INFORMATION
            return {
                "category": cat,
                "legacy_decision": cat,
                "similarity": round(raw_jacc, 4),
                "confidence": 0.90,
                "item": cand_item,
                "title": cand_title or snippet[:60],
                "snippet": snippet,
                "matching_entities": shared_entities,
                "matching_dates": shared_dates_list,
                "matching_activities": sorted(shared_core)[:4],
                "evidence": [f"Distinct identifier(s): {', '.join(sorted(incoming.identifiers ^ cand_sig.identifiers))}"],
                "explanation": "Distinct numbered or labeled entry.",
                "recommended_action": "save_new",
                "rank_score": 0.15,
            }

        # Reschedule / Postponement update
        if incoming.has_reschedule_cue and (bool(shared_entities) or len(meaningful_shared) >= 1):
            old_d = sorted(cand_sig.iso_dates or cand_sig.weekdays)
            new_d = sorted(incoming.iso_dates or incoming.weekdays)
            return {
                "category": ASSESSMENT_EXISTING_UPDATE,
                "legacy_decision": "EXISTING_NOTE_UPDATE",
                "similarity": round(max(core_jacc, 0.72), 4),
                "confidence": 0.90,
                "item": cand_item,
                "title": cand_title or snippet[:60],
                "snippet": snippet,
                "matching_entities": shared_entities,
                "matching_dates": [
                    {"previous": ", ".join(old_d), "updated": ", ".join(new_d), "status": "rescheduled"}
                ],
                "matching_activities": sorted(shared_core)[:4],
                "evidence": ["Schedule updated / postponed"],
                "explanation": "Reschedules an existing planned item.",
                "recommended_action": "append_update",
                "suggested_update_type": "status_update",
                "conflict_details": {"kind": "reschedule", "previous": old_d, "new": new_d},
                "rank_score": 0.92,
            }

        # Tentative -> Confirmed status progression ("I may meet Rahul" -> "Confirmed meeting Rahul")
        if certainty_upgrade:
            return {
                "category": ASSESSMENT_EXISTING_UPDATE,
                "legacy_decision": "EXISTING_NOTE_UPDATE",
                "similarity": round(max(core_jacc, 0.70), 4),
                "confidence": 0.88,
                "item": cand_item,
                "title": cand_title or snippet[:60],
                "snippet": snippet,
                "matching_entities": shared_entities,
                "matching_dates": shared_dates_list,
                "matching_activities": sorted(shared_core)[:4],
                "evidence": ["Tentative plan confirmed"],
                "explanation": "Confirms a previously tentative note.",
                "recommended_action": "append_update",
                "suggested_update_type": "status_update",
                "rank_score": 0.90,
            }

        # Pending/Waiting -> Received/Shared completion ("Waiting for Ankit's research" -> "Ankit shared the research")
        if waiting_resolved:
            return {
                "category": ASSESSMENT_EXISTING_UPDATE,
                "legacy_decision": "EXISTING_NOTE_UPDATE",
                "similarity": round(max(core_jacc, 0.72), 4),
                "confidence": 0.92,
                "item": cand_item,
                "title": cand_title or snippet[:60],
                "snippet": snippet,
                "matching_entities": shared_entities,
                "matching_dates": shared_dates_list,
                "matching_activities": sorted(shared_core)[:4],
                "evidence": ["Resolves pending/waiting item"],
                "explanation": "Reports completion on something you were waiting for.",
                "recommended_action": "append_update",
                "suggested_update_type": "status_update",
                "rank_score": 0.93,
            }

        # Corrections & Conflicts on scalar metrics/values or explicit correction cues
        has_shared_metric_or_subject = (
            bool(shared_entities)
            or len(meaningful_shared) >= 2
            or bool(incoming.metric_words & cand_sig.metric_words)
        )
        if qty_diff is not None and has_shared_metric_or_subject and (
            bool(incoming.metric_words & cand_sig.metric_words) or incoming.has_correction_cue
        ):
            old_val, new_val = qty_diff
            is_corr = incoming.has_correction_cue
            cat = ASSESSMENT_EXISTING_CORRECTION if is_corr else ASSESSMENT_CONFLICTING_INFO
            return {
                "category": cat,
                "legacy_decision": "EXISTING_NOTE_CORRECTION" if is_corr else ASSESSMENT_CONFLICTING_INFO,
                "similarity": round(max(core_jacc, 0.74), 4),
                "confidence": 0.90 if is_corr else 0.86,
                "item": cand_item,
                "title": cand_title or snippet[:60],
                "snippet": snippet,
                "matching_entities": shared_entities,
                "matching_dates": shared_dates_list,
                "matching_activities": sorted(shared_core | (incoming.metric_words & cand_sig.metric_words))[:4],
                "evidence": [f"Recorded value differs: existing '{old_val}' vs incoming '{new_val}'"],
                "explanation": (
                    f"Corrects previously recorded value ({old_val} -> {new_val})."
                    if is_corr
                    else f"Conflicts with previously recorded value ({old_val} vs {new_val})."
                ),
                "recommended_action": "apply_correction" if is_corr else "resolve_conflict",
                "suggested_update_type": "correction" if is_corr else "conflict_resolution",
                "conflict_details": {"kind": "value_change", "old_value": old_val, "new_value": new_val},
                "rank_score": 0.91 if is_corr else 0.89,
            }

        if incoming.has_correction_cue and (bool(shared_entities) or len(meaningful_shared) >= 2):
            return {
                "category": ASSESSMENT_EXISTING_CORRECTION,
                "legacy_decision": "EXISTING_NOTE_CORRECTION",
                "similarity": round(max(core_jacc, 0.65), 4),
                "confidence": 0.85,
                "item": cand_item,
                "title": cand_title or snippet[:60],
                "snippet": snippet,
                "matching_entities": shared_entities,
                "matching_dates": shared_dates_list,
                "matching_activities": sorted(shared_core)[:4],
                "evidence": ["Explicit correction phrasing targeting existing topic"],
                "explanation": "Contains an explicit correction referencing this existing note.",
                "recommended_action": "apply_correction",
                "suggested_update_type": "correction",
                "rank_score": 0.86,
            }

        if incoming.has_cancel_cue and not cand_sig.has_cancel_cue and (bool(shared_entities) or len(meaningful_shared) >= 2):
            return {
                "category": ASSESSMENT_CONFLICTING_INFO,
                "legacy_decision": ASSESSMENT_CONFLICTING_INFO,
                "similarity": round(max(core_jacc, 0.65), 4),
                "confidence": 0.85,
                "item": cand_item,
                "title": cand_title or snippet[:60],
                "snippet": snippet,
                "matching_entities": shared_entities,
                "matching_dates": shared_dates_list,
                "matching_activities": sorted(shared_core)[:4],
                "evidence": ["Cancellation contradicts earlier plan"],
                "explanation": "Reports a cancellation conflicting with an earlier note.",
                "recommended_action": "resolve_conflict",
                "suggested_update_type": "conflict_resolution",
                "rank_score": 0.85,
            }

        # Distinction Guards preventing false duplicates!
        if direction_flip and (bool(shared_entities) or len(shared_core) >= 1):
            return {
                "category": ASSESSMENT_RELATED_DISTINCT,
                "legacy_decision": ASSESSMENT_RELATED_DISTINCT,
                "similarity": round(core_jacc, 4),
                "confidence": 0.88,
                "item": cand_item,
                "title": cand_title or snippet[:60],
                "snippet": snippet,
                "matching_entities": shared_entities,
                "matching_dates": shared_dates_list,
                "matching_activities": sorted(shared_core)[:4],
                "evidence": ["Opposite action direction (who initiated / receives)"],
                "explanation": "Same person or topic, but the direction of the action is reversed.",
                "recommended_action": "save_new",
                "rank_score": 0.55,
            }

        if (
            tense_differs
            and not is_sequential_progression
            and not has_explicit_status_update_cue
            and (len(shared_core) >= 1 or bool(shared_entities))
        ):
            # Completed progress on a multi-step project/topic -> contextual update candidate, NOT a single-event past/future contrast
            is_project_progress = (
                incoming.is_completion
                and not subjects_disjoint
                and not (shared_core & {"watch", "movie", "film"})
                and (
                    any(m in cand_title.lower() or m in cand_sig.canonical_norm for m in ("project", "plan", "strategy", "research", "launch", "connect"))
                    or len(cand_sig.canonical_norm.splitlines()) > 1
                )
            )
            if not is_project_progress:
                return {
                    "category": ASSESSMENT_RELATED_DISTINCT,
                    "legacy_decision": ASSESSMENT_RELATED_DISTINCT,
                    "similarity": round(core_jacc, 4),
                    "confidence": 0.88,
                    "item": cand_item,
                    "title": cand_title or snippet[:60],
                    "snippet": snippet,
                    "matching_entities": shared_entities,
                    "matching_dates": shared_dates_list,
                    "matching_activities": sorted(shared_core)[:4],
                    "evidence": [f"Tense differs: incoming is {incoming.tense} vs existing {cand_sig.tense}"],
                    "explanation": "Distinguishes a past completed event from an upcoming or planned action.",
                    "recommended_action": "save_new",
                    "rank_score": 0.55,
                }

        if subjects_disjoint:
            cat = ASSESSMENT_RELATED_DISTINCT if (len(shared_core) >= 1 or shared_entities) else ASSESSMENT_NEW_INFORMATION
            return {
                "category": cat,
                "legacy_decision": cat,
                "similarity": round(raw_jacc, 4),
                "confidence": 0.86,
                "item": cand_item,
                "title": cand_title or snippet[:60],
                "snippet": snippet,
                "matching_entities": shared_entities,
                "matching_dates": shared_dates_list,
                "matching_activities": sorted(shared_core)[:4],
                "evidence": [f"Distinct subjects: {', '.join(sorted(incoming.distinct_subjects))} vs {', '.join(sorted(cand_sig.distinct_subjects))}"],
                "explanation": "Similar phrasing, but refers to a different subject or item.",
                "recommended_action": "save_new",
                "rank_score": 0.45,
            }

        if dates_differ and not shared_dates_list and (len(shared_core) >= 1 or bool(shared_entities)):
            return {
                "category": ASSESSMENT_RELATED_DISTINCT,
                "legacy_decision": ASSESSMENT_RELATED_DISTINCT,
                "similarity": round(core_jacc, 4),
                "confidence": 0.84,
                "item": cand_item,
                "title": cand_title or snippet[:60],
                "snippet": snippet,
                "matching_entities": shared_entities,
                "matching_dates": shared_dates_list,
                "matching_activities": sorted(shared_core)[:4],
                "evidence": ["Different scheduled dates or days"],
                "explanation": "Related activity scheduled for a different date or time.",
                "recommended_action": "save_new",
                "rank_score": 0.52,
            }

        # Duplicate / Semantically Equivalent Checks (only when no distinction guard fired)
        near_score = max(raw_jacc, 0.7 * raw_jacc + 0.3 * seq_ratio)
        eff_near_threshold = min(threshold, 0.74) if threshold >= 0.74 else threshold
        is_same_core_concepts = bool(incoming.core_concepts) and incoming.core_concepts == cand_sig.core_concepts
        semantic_score = max(core_jacc, concept_jacc, 0.65 * core_jacc + 0.35 * core_contain if core_contain >= 0.99 and len(shared_core) >= 2 else 0.0)

        if (len(incoming.tokens) >= 3 and len(cand_sig.tokens) >= 3) and (raw_jacc >= eff_near_threshold or (near_score >= eff_near_threshold and core_jacc >= 0.60)):
            return {
                "category": ASSESSMENT_NEAR_DUPLICATE,
                "legacy_decision": ASSESSMENT_NEAR_DUPLICATE,
                "similarity": round(max(raw_jacc, near_score), 4),
                "confidence": min(0.95, 0.72 + 0.23 * max(raw_jacc, near_score)),
                "item": cand_item,
                "title": cand_title or snippet[:60],
                "snippet": snippet,
                "matching_entities": shared_entities,
                "matching_dates": shared_dates_list,
                "matching_activities": sorted(shared_core)[:4],
                "evidence": [f"High wording overlap ({round(raw_jacc * 100)}%) with aligned details"],
                "explanation": "Very similar wording and details to an existing note.",
                "recommended_action": "review_duplicate",
                "rank_score": max(raw_jacc, near_score),
            }

        if (
            is_same_core_concepts
            or (core_jacc >= 0.66 and len(shared_core) >= 2)
            or (core_contain >= 0.99 and len(shared_core) >= 2 and abs(len(incoming.core_concepts) - len(cand_sig.core_concepts)) <= 2)
        ):
            eff_sim = round(max(semantic_score, 0.85 if is_same_core_concepts else semantic_score), 4)
            return {
                "category": ASSESSMENT_SEMANTIC_DUPLICATE,
                "legacy_decision": ASSESSMENT_SEMANTIC_DUPLICATE,
                "similarity": eff_sim,
                "confidence": min(0.95, 0.75 + 0.2 * eff_sim),
                "item": cand_item,
                "title": cand_title or snippet[:60],
                "snippet": snippet,
                "matching_entities": shared_entities,
                "matching_dates": shared_dates_list,
                "matching_activities": sorted(shared_core)[:4],
                "evidence": [f"Equivalent meaning across: {', '.join(sorted(shared_core)[:5])}"],
                "explanation": "Conveys the same underlying action or meaning as an existing note.",
                "recommended_action": "review_duplicate",
                "rank_score": eff_sim,
            }

        # Project / Ongoing Topic Contextual Update matching (never on 1 generic word!)
        non_date_entities = [e for e in shared_entities if e not in _WEEKDAYS and e not in {"today", "tomorrow", "yesterday"}]
        has_project_update_cues = incoming.is_completion or bool(
            re.search(r"\b(?:update|progress|milestone|stage|phase|step|feedback|notes|interviewed|drafted|signed|finalized)\b", incoming.exact_norm)
        )
        # Match against multi-word title / entity overlap or meaningful project stems
        update_score = 0.0
        if is_sequential_progression:
            update_score = 0.80
        elif non_date_entities and meaningful_shared:
            update_score = 0.62 + 0.12 * min(3, len(non_date_entities)) + (0.12 if has_project_update_cues else 0.0)
        elif non_date_entities and has_project_update_cues:
            update_score = 0.68 + 0.1 * min(3, len(non_date_entities))
        elif len(meaningful_shared) >= 2 and has_project_update_cues:
            update_score = 0.56 + 0.08 * min(3, len(meaningful_shared))
        elif len(meaningful_shared) >= 1 and len(incoming.stems) >= 3 and has_project_update_cues and len(meaningful_shared[0]) >= 6:
            # e.g., "Jaipur Artisan Connect — Project Plan" <- "Completed interviews with five artisans"
            update_score = 0.62

        if update_score >= 0.58:
            utype = "milestone" if re.search(r"\b(?:milestone|launched|signed|approved|completed)\b", incoming.exact_norm) else (
                "progress" if has_project_update_cues else "update"
            )
            return {
                "category": ASSESSMENT_EXISTING_UPDATE,
                "legacy_decision": "EXISTING_NOTE_UPDATE",
                "similarity": round(min(0.95, update_score), 4),
                "confidence": round(min(0.90, update_score), 2),
                "item": cand_item,
                "title": cand_title or snippet[:60],
                "snippet": snippet,
                "matching_entities": shared_entities,
                "matching_dates": shared_dates_list,
                "matching_activities": meaningful_shared[:4],
                "evidence": [f"Matches ongoing topic/entity: {', '.join(non_date_entities or meaningful_shared)[:80]}"],
                "explanation": "Looks like a new development or progress update for this existing note.",
                "recommended_action": "append_update",
                "suggested_update_type": utype,
                "rank_score": update_score,
            }

        if non_date_entities or len(meaningful_shared) >= 2:
            rel_score = min(0.75, 0.35 + 0.15 * len(non_date_entities) + 0.10 * len(meaningful_shared))
            return {
                "category": ASSESSMENT_RELATED_DISTINCT,
                "legacy_decision": ASSESSMENT_RELATED_DISTINCT,
                "similarity": round(rel_score, 4),
                "confidence": 0.70,
                "item": cand_item,
                "title": cand_title or snippet[:60],
                "snippet": snippet,
                "matching_entities": shared_entities,
                "matching_dates": shared_dates_list,
                "matching_activities": meaningful_shared[:4],
                "evidence": [f"Shares topic/entity: {', '.join((non_date_entities or meaningful_shared)[:3])}"],
                "explanation": "Related to an existing topic, with distinct information.",
                "recommended_action": "save_new",
                "rank_score": rel_score,
            }

        return {
            "category": ASSESSMENT_NEW_INFORMATION,
            "legacy_decision": ASSESSMENT_NEW_INFORMATION,
            "similarity": round(raw_jacc, 4),
            "confidence": 0.90,
            "item": cand_item,
            "title": cand_title or snippet[:60],
            "snippet": snippet,
            "matching_entities": [],
            "matching_dates": [],
            "matching_activities": [],
            "evidence": [],
            "explanation": "No overlapping existing note found.",
            "recommended_action": "save_new",
            "rank_score": raw_jacc * 0.25,
        }

    @classmethod
    def analyze_against_library(
        cls,
        raw_text: str,
        owner_user_id: int,
        *,
        threshold: float = 0.80,
        exclude_item_id: Optional[int] = None,
        source_url: Optional[str] = None,
        file_sha256: Optional[str] = None,
        include_tasks: bool = False,
        use_llm: bool = True,
    ) -> dict:
        from app.database import SessionLocal, InboxItemRecord

        cleaned = (raw_text or "").strip()
        if not cleaned:
            return {
                "is_duplicate": False,
                "duplicate_type": None,
                "decision": ASSESSMENT_NEW_INFORMATION,
                "assessment_category": ASSESSMENT_NEW_INFORMATION,
                "confidence": 1.0,
                "confidence_label": "high",
                "similarity": 0.0,
                "similarity_score": 0.0,
                "is_invalid_date": False,
                "date_error_message": None,
                "extracted_date": None,
                "suggested_parent_id": None,
                "suggested_parent_title": None,
                "suggested_parent_snippet": None,
                "suggested_update_type": None,
                "matching_item_id": None,
                "matching_item_snippet": None,
                "matching_item_created_at": None,
                "matching_item": None,
                "candidate_items": [],
                "candidate_tasks": [],
                "matching_entities": [],
                "matching_dates": [],
                "matching_activities": [],
                "evidence": [],
                "recommended_action": "save_new",
                "conflict_details": None,
                "llm_used": False,
                "llm_provider": None,
                "warning": None,
                "explanation": "Empty text",
            }

        # Step 1: Universal Date Validation
        date_val = DateValidationService.validate_date_time_expression(cleaned)
        if not date_val.is_valid and date_val.error_message:
            return {
                "is_duplicate": False,
                "duplicate_type": None,
                "decision": "INVALID_DATE",
                "assessment_category": "INVALID_DATE",
                "confidence": 1.0,
                "confidence_label": "high",
                "similarity": 0.0,
                "similarity_score": 0.0,
                "is_invalid_date": True,
                "date_error_message": date_val.error_message,
                "extracted_date": None,
                "suggested_parent_id": None,
                "suggested_parent_title": None,
                "suggested_parent_snippet": None,
                "suggested_update_type": None,
                "matching_item_id": None,
                "matching_item_snippet": None,
                "matching_item_created_at": None,
                "matching_item": None,
                "candidate_items": [],
                "candidate_tasks": [],
                "matching_entities": [],
                "matching_dates": [],
                "matching_activities": [],
                "evidence": [date_val.error_message],
                "recommended_action": "fix_date",
                "conflict_details": None,
                "llm_used": False,
                "llm_provider": None,
                "warning": date_val.error_message,
                "explanation": date_val.error_message,
            }

        extracted_date_iso = date_val.resolved_date.isoformat() if date_val.resolved_date else None
        cand_tasks: list[dict] = []

        with SessionLocal() as session:
            # Fast indexed canonical exact lookup on InboxItemRecord
            c_hash = compute_normalized_hash(cleaned, exact_only=False)
            exact_row = None
            if c_hash:
                q_exact = select(InboxItemRecord).where(
                    InboxItemRecord.owner_user_id == owner_user_id,
                    InboxItemRecord.content_hash == c_hash,
                    InboxItemRecord.allow_duplicate == 0,
                )
                if exclude_item_id is not None:
                    q_exact = q_exact.where(InboxItemRecord.id != exclude_item_id)
                exact_row = session.scalar(q_exact.order_by(InboxItemRecord.id.desc()))

            items, updates_by_item, known_entities, known_people, mentions_by_item, fp_exact = cls._load_owner_context(
                session,
                owner_user_id,
                exclude_item_id=exclude_item_id,
                source_url=source_url,
                file_sha256=file_sha256,
            )

            exact_hit = exact_row or fp_exact
            incoming = extract_semantic_signals(
                cleaned,
                known_entities=known_entities,
                known_people=known_people,
            )

            if exact_hit is not None:
                snippet = _item_snippet(exact_hit)
                return {
                    "is_duplicate": True,
                    "duplicate_type": "exact",
                    "decision": ASSESSMENT_EXACT_DUPLICATE,
                    "assessment_category": ASSESSMENT_EXACT_DUPLICATE,
                    "confidence": 1.0,
                    "confidence_label": "high",
                    "similarity": 1.0,
                    "similarity_score": 1.0,
                    "is_invalid_date": False,
                    "date_error_message": None,
                    "extracted_date": extracted_date_iso,
                    "suggested_parent_id": exact_hit.id,
                    "suggested_parent_title": (exact_hit.title or snippet[:60]),
                    "suggested_parent_snippet": snippet,
                    "suggested_update_type": None,
                    "matching_item_id": exact_hit.id,
                    "matching_item_snippet": snippet,
                    "matching_item_created_at": exact_hit.created_at,
                    "matching_item": {
                        "id": exact_hit.id,
                        "raw_text": exact_hit.raw_text,
                        "title": exact_hit.title,
                        "created_at": exact_hit.created_at,
                        "item_type": exact_hit.item_type,
                    },
                    "candidate_items": [
                        {
                            "id": exact_hit.id,
                            "title": exact_hit.title or snippet[:60],
                            "snippet": snippet,
                            "created_at": exact_hit.created_at,
                            "similarity": 1.0,
                            "match_type": ASSESSMENT_EXACT_DUPLICATE,
                            "recommended_action": "review_duplicate",
                        }
                    ],
                    "candidate_tasks": [],
                    "matching_entities": sorted(incoming.entities),
                    "matching_dates": [],
                    "matching_activities": sorted(incoming.core_concepts)[:4],
                    "evidence": ["Identical normalized content (ignoring case, spacing, and trailing punctuation)"],
                    "recommended_action": "review_duplicate",
                    "conflict_details": None,
                    "llm_used": False,
                    "llm_provider": None,
                    "warning": "This note already exists in your Life Inbox.",
                    "explanation": "Identical note detected (normalized for spacing, casing, and trailing punctuation).",
                }

            evaluations: list[dict] = []
            for item in items:
                ev = cls._evaluate_candidate(
                    incoming,
                    item,
                    updates_by_item.get(item.id, []),
                    known_entities=known_entities,
                    known_people=known_people,
                    cand_mentions=mentions_by_item.get(item.id, set()),
                    threshold=threshold,
                )
                evaluations.append(ev)

            if include_tasks:
                t_check = cls.check_task_duplicate_in_session(
                    session,
                    owner_user_id,
                    cleaned,
                    due_on=extracted_date_iso,
                )
                if t_check.get("matching_task"):
                    cand_tasks = [t_check["matching_task"]]
                    if t_check.get("is_duplicate") and not any(
                        e["category"] in {ASSESSMENT_EXACT_DUPLICATE, ASSESSMENT_NEAR_DUPLICATE, ASSESSMENT_SEMANTIC_DUPLICATE}
                        for e in evaluations
                    ):
                        # Only surface as POSSIBLE_TASK_DUPLICATE if no stronger note duplicate exists
                        pass_task = t_check
                    else:
                        pass_task = None
                else:
                    pass_task = None
            else:
                pass_task = None

        # Rank evaluations by severity & score
        priority_weight = {
            ASSESSMENT_EXACT_DUPLICATE: 6,
            ASSESSMENT_SEMANTIC_DUPLICATE: 5,
            ASSESSMENT_NEAR_DUPLICATE: 5,
            ASSESSMENT_EXISTING_CORRECTION: 4,
            ASSESSMENT_CONFLICTING_INFO: 4,
            ASSESSMENT_EXISTING_UPDATE: 3,
            ASSESSMENT_RELATED_DISTINCT: 2,
            ASSESSMENT_NEW_INFORMATION: 1,
        }
        evaluations.sort(
            key=lambda e: (priority_weight.get(e["category"], 0), e["rank_score"], e["similarity"]),
            reverse=True,
        )

        # Build compact candidate list
        interesting = [e for e in evaluations if e["category"] != ASSESSMENT_NEW_INFORMATION and e["rank_score"] >= 0.30]
        candidate_items = [
            {
                "id": e["item"].id,
                "title": e["title"],
                "snippet": e["snippet"],
                "item_type": e["item"].item_type,
                "created_at": e["item"].created_at,
                "similarity": e["similarity"],
                "match_type": e["category"],
                "matching_entities": e["matching_entities"],
                "evidence": e["evidence"],
                "recommended_action": e["recommended_action"],
            }
            for e in interesting[:5]
        ]

        llm_used = False
        llm_provider = None

        if not evaluations or evaluations[0]["category"] == ASSESSMENT_NEW_INFORMATION:
            if pass_task and pass_task.get("is_duplicate"):
                mt = pass_task["matching_task"]
                return {
                    "is_duplicate": False,
                    "duplicate_type": "task_duplicate",
                    "decision": ASSESSMENT_POSSIBLE_TASK_DUP,
                    "assessment_category": ASSESSMENT_POSSIBLE_TASK_DUP,
                    "confidence": pass_task.get("confidence", 0.85),
                    "confidence_label": _confidence_label(pass_task.get("confidence", 0.85)),
                    "similarity": pass_task.get("similarity", 0.85),
                    "similarity_score": pass_task.get("similarity", 0.85),
                    "is_invalid_date": False,
                    "date_error_message": None,
                    "extracted_date": extracted_date_iso,
                    "suggested_parent_id": None,
                    "suggested_parent_title": None,
                    "suggested_parent_snippet": None,
                    "suggested_update_type": None,
                    "matching_item_id": None,
                    "matching_item_snippet": None,
                    "matching_item_created_at": None,
                    "matching_item": None,
                    "candidate_items": candidate_items,
                    "candidate_tasks": cand_tasks,
                    "matching_entities": pass_task.get("matching_entities", []),
                    "matching_dates": [],
                    "matching_activities": [],
                    "evidence": [pass_task.get("explanation") or "Matches an active open task"],
                    "recommended_action": "review_task_duplicate",
                    "conflict_details": None,
                    "llm_used": False,
                    "llm_provider": None,
                    "warning": pass_task.get("explanation"),
                    "explanation": pass_task.get("explanation"),
                }

            return {
                "is_duplicate": False,
                "duplicate_type": None,
                "decision": ASSESSMENT_NEW_INFORMATION,
                "assessment_category": ASSESSMENT_NEW_INFORMATION,
                "confidence": 0.90,
                "confidence_label": "high",
                "similarity": 0.0,
                "similarity_score": 0.0,
                "is_invalid_date": False,
                "date_error_message": None,
                "extracted_date": extracted_date_iso,
                "suggested_parent_id": None,
                "suggested_parent_title": None,
                "suggested_parent_snippet": None,
                "suggested_update_type": None,
                "matching_item_id": None,
                "matching_item_snippet": None,
                "matching_item_created_at": None,
                "matching_item": None,
                "candidate_items": [],
                "candidate_tasks": cand_tasks,
                "matching_entities": [],
                "matching_dates": [],
                "matching_activities": [],
                "evidence": [],
                "recommended_action": "save_new",
                "conflict_details": None,
                "llm_used": False,
                "llm_provider": None,
                "warning": None,
                "explanation": "New note with no matching existing notes.",
            }

        best = evaluations[0]
        # Ambiguity check when multiple updates match the same project closely
        if best["category"] == ASSESSMENT_EXISTING_UPDATE:
            close_updates = [
                e for e in evaluations
                if e["category"] == ASSESSMENT_EXISTING_UPDATE
                and abs(best["rank_score"] - e["rank_score"]) <= 0.08
                and (set(best["matching_entities"]) & set(e["matching_entities"]) or best["matching_activities"] == e["matching_activities"])
            ]
            if len(close_updates) >= 2:
                return {
                    "is_duplicate": False,
                    "duplicate_type": None,
                    "decision": ASSESSMENT_AMBIGUOUS_INTENT,
                    "assessment_category": ASSESSMENT_AMBIGUOUS_INTENT,
                    "confidence": 0.65,
                    "confidence_label": "medium",
                    "similarity": best["similarity"],
                    "similarity_score": best["similarity"],
                    "is_invalid_date": False,
                    "date_error_message": None,
                    "extracted_date": extracted_date_iso,
                    "suggested_parent_id": best["item"].id,
                    "suggested_parent_title": best["title"],
                    "suggested_parent_snippet": best["snippet"],
                    "suggested_update_type": best.get("suggested_update_type") or "update",
                    "matching_item_id": None,
                    "matching_item_snippet": None,
                    "matching_item_created_at": None,
                    "matching_item": None,
                    "candidate_items": [
                        {
                            "id": e["item"].id,
                            "title": e["title"],
                            "snippet": e["snippet"],
                            "item_type": e["item"].item_type,
                            "created_at": e["item"].created_at,
                            "similarity": e["similarity"],
                            "match_type": ASSESSMENT_AMBIGUOUS_INTENT,
                            "matching_entities": e["matching_entities"],
                            "evidence": e["evidence"],
                            "recommended_action": "choose_target_note",
                        }
                        for e in close_updates[:5]
                    ],
                    "candidate_tasks": cand_tasks,
                    "matching_entities": best["matching_entities"],
                    "matching_dates": best["matching_dates"],
                    "matching_activities": best["matching_activities"],
                    "evidence": [f"Matches {len(close_updates)} related notes equally well"],
                    "recommended_action": "choose_target_note",
                    "conflict_details": None,
                    "llm_used": False,
                    "llm_provider": None,
                    "warning": None,
                    "explanation": f"Found {len(close_updates)} matching notes that this update could belong to.",
                }

        # Optional Gemini tie-breaker in grey semantic zone (never overriding deterministic distinction guards!)
        if (
            use_llm
            and interesting
            and best["category"] in {ASSESSMENT_RELATED_DISTINCT, ASSESSMENT_EXISTING_UPDATE}
            and 0.38 <= best["similarity"] < 0.85
            and not best.get("conflict_details")
        ):
            from app import llm
            llm_res = _maybe_llm_tiebreak(cleaned, candidate_items[:3], owner_user_id=owner_user_id)
            if llm_res:
                llm_used = True
                llm_provider = llm.provider()
                target_id = llm_res.get("target_item_id")
                chosen_ev = next((e for e in evaluations if e["item"].id == target_id), best) if target_id else best
                # Only upgrade/refine when deterministic distinction guard didn't forbid duplicate
                if chosen_ev["category"] != ASSESSMENT_RELATED_DISTINCT or llm_res["assessment_category"] in {
                    ASSESSMENT_EXISTING_UPDATE,
                    ASSESSMENT_EXISTING_CORRECTION,
                    ASSESSMENT_CONFLICTING_INFO,
                    ASSESSMENT_RELATED_DISTINCT,
                }:
                    best = dict(chosen_ev)
                    mapped = llm_res["assessment_category"]
                    best["category"] = mapped
                    best["legacy_decision"] = "EXISTING_NOTE_UPDATE" if mapped == ASSESSMENT_EXISTING_UPDATE else mapped
                    best["explanation"] = llm_res["reason"]
                    if llm_res.get("evidence"):
                        best["evidence"] = llm_res["evidence"]

        cat = best["category"]
        matched = best["item"]
        is_dup = cat in {ASSESSMENT_EXACT_DUPLICATE, ASSESSMENT_NEAR_DUPLICATE, ASSESSMENT_SEMANTIC_DUPLICATE}
        dup_type = (
            "exact" if cat == ASSESSMENT_EXACT_DUPLICATE
            else ("near" if cat == ASSESSMENT_NEAR_DUPLICATE else ("semantic" if cat == ASSESSMENT_SEMANTIC_DUPLICATE else None))
        )
        return {
            "is_duplicate": is_dup,
            "duplicate_type": dup_type,
            "decision": best["legacy_decision"],
            "assessment_category": cat,
            "confidence": round(float(best["confidence"]), 3),
            "confidence_label": _confidence_label(float(best["confidence"])),
            "similarity": round(float(best["similarity"]), 3),
            "similarity_score": round(float(best["similarity"]), 3),
            "is_invalid_date": False,
            "date_error_message": None,
            "extracted_date": extracted_date_iso,
            "suggested_parent_id": matched.id if cat not in {ASSESSMENT_NEW_INFORMATION, ASSESSMENT_RELATED_DISTINCT} else None,
            "suggested_parent_title": best["title"] if cat not in {ASSESSMENT_NEW_INFORMATION, ASSESSMENT_RELATED_DISTINCT} else None,
            "suggested_parent_snippet": best["snippet"] if cat not in {ASSESSMENT_NEW_INFORMATION, ASSESSMENT_RELATED_DISTINCT} else None,
            "suggested_update_type": best.get("suggested_update_type"),
            "matching_item_id": matched.id if is_dup or cat in {ASSESSMENT_EXISTING_CORRECTION, ASSESSMENT_CONFLICTING_INFO, ASSESSMENT_EXISTING_UPDATE} else None,
            "matching_item_snippet": best["snippet"] if is_dup or cat in {ASSESSMENT_EXISTING_CORRECTION, ASSESSMENT_CONFLICTING_INFO, ASSESSMENT_EXISTING_UPDATE} else None,
            "matching_item_created_at": matched.created_at if is_dup or cat in {ASSESSMENT_EXISTING_CORRECTION, ASSESSMENT_CONFLICTING_INFO, ASSESSMENT_EXISTING_UPDATE} else None,
            "matching_item": {
                "id": matched.id,
                "raw_text": matched.raw_text,
                "title": matched.title,
                "created_at": matched.created_at,
                "item_type": matched.item_type,
            } if is_dup or cat in {ASSESSMENT_EXISTING_CORRECTION, ASSESSMENT_CONFLICTING_INFO, ASSESSMENT_EXISTING_UPDATE} else None,
            "candidate_items": candidate_items,
            "candidate_tasks": cand_tasks,
            "matching_entities": best["matching_entities"],
            "matching_dates": best["matching_dates"],
            "matching_activities": best["matching_activities"],
            "evidence": best["evidence"],
            "recommended_action": best["recommended_action"],
            "conflict_details": best.get("conflict_details"),
            "llm_used": llm_used,
            "llm_provider": llm_provider,
            "warning": best["explanation"] if is_dup or cat in {ASSESSMENT_EXISTING_CORRECTION, ASSESSMENT_CONFLICTING_INFO} else None,
            "explanation": best["explanation"],
        }

    @classmethod
    def check_note_duplicate(
        cls,
        raw_text: str,
        owner_user_id: int,
        threshold: float = 0.80,
        exclude_item_id: Optional[int] = None,
        source_url: Optional[str] = None,
        file_sha256: Optional[str] = None,
    ) -> dict:
        """Check whether a note duplicates or semantically matches an existing note."""
        return cls.analyze_against_library(
            raw_text,
            owner_user_id,
            threshold=threshold,
            exclude_item_id=exclude_item_id,
            source_url=source_url,
            file_sha256=file_sha256,
            use_llm=False,
        )

    @classmethod
    def check_task_duplicate_in_session(
        cls,
        session,
        owner_user_id: int,
        task_text: str,
        *,
        due_on: Optional[str] = None,
        threshold: float = 0.72,
        exclude_task_id: Optional[int] = None,
        exclude_dedup_key: Optional[str] = None,
    ) -> dict:
        """Check open, proposed, and completed tasks in an active session with full distinction guards."""
        from app.database import EntityNodeRecord, TaskRecord, TASK_OPEN, TASK_PROPOSED, TASK_COMPLETED

        cleaned = (task_text or "").strip()
        if not cleaned:
            return {"is_duplicate": False, "assessment_category": ASSESSMENT_NEW_INFORMATION, "matching_task": None}

        known_people = {
            (n or "").lower()
            for n in session.scalars(
                select(EntityNodeRecord.display_name).where(
                    EntityNodeRecord.owner_user_id == owner_user_id,
                    EntityNodeRecord.entity_type == "person",
                )
            ).all()
            if n
        }
        in_sig = extract_semantic_signals(cleaned, known_people=known_people)
        if due_on:
            in_sig.iso_dates.add(due_on[:10])

        q = (
            select(TaskRecord)
            .where(TaskRecord.owner_user_id == owner_user_id)
            .order_by(TaskRecord.id.desc())
            .limit(200)
        )
        if exclude_task_id is not None:
            q = q.where(TaskRecord.id != exclude_task_id)
        if exclude_dedup_key:
            q = q.where(TaskRecord.dedup_key != exclude_dedup_key)
        tasks = session.scalars(q).all()

        best_open: Optional[tuple[float, Any, str]] = None
        best_completed: Optional[tuple[float, Any]] = None

        for task in tasks:
            cand_sig = extract_semantic_signals(task.text or "", known_people=known_people)
            if task.due_on:
                cand_sig.iso_dates.add(task.due_on[:10])

            # Guard 1: Different identifier ("Task 1" vs "Task 2")
            if (in_sig.identifiers or cand_sig.identifiers) and in_sig.identifiers != cand_sig.identifiers:
                continue
            # Guard 2: Opposite direction ("Call Rahul" vs "Rahul called me")
            if _directions_conflict(in_sig.directions, cand_sig.directions):
                continue
            # Guard 3: Distinct subjects/people
            if (
                in_sig.distinct_subjects
                and cand_sig.distinct_subjects
                and in_sig.distinct_subjects.isdisjoint(cand_sig.distinct_subjects)
            ):
                continue
            in_people = {t for a, t, _ in in_sig.directions if t != "user"} | {a for a, _, _ in in_sig.directions if a != "user"}
            cand_people = {t for a, t, _ in cand_sig.directions if t != "user"} | {a for a, _, _ in cand_sig.directions if a != "user"}
            if in_people and cand_people and in_people.isdisjoint(cand_people):
                continue

            # Guard 4: Recurring / clearly separate due date cycle (>= 5 days apart or differing weekdays/months)
            if in_sig.has_recurrence_cue or cand_sig.has_recurrence_cue:
                continue
            if _dates_differ(in_sig, cand_sig):
                # Allow recurring tasks scheduled for a different date
                continue

            exact_match = in_sig.canonical_hash == cand_sig.canonical_hash
            core_overlap = calculate_jaccard_similarity(in_sig.core_concepts, cand_sig.core_concepts)
            shared_core = in_sig.core_concepts & cand_sig.core_concepts
            min_len = min(len(in_sig.core_concepts), len(cand_sig.core_concepts))
            contain = (len(shared_core) / min_len) if min_len else 0.0
            raw_jacc = calculate_jaccard_similarity(in_sig.tokens, cand_sig.tokens)

            same_meaning = (
                exact_match
                or (in_sig.core_concepts and in_sig.core_concepts == cand_sig.core_concepts)
                or (core_overlap >= threshold)
                or (contain >= 0.99 and len(shared_core) >= 2 and abs(len(in_sig.core_concepts) - len(cand_sig.core_concepts)) <= 1)
                or (raw_jacc >= 0.85 and len(in_sig.tokens) >= 2)
            )
            if not same_meaning:
                continue

            score = 1.0 if exact_match else max(core_overlap, raw_jacc, 0.86 if in_sig.core_concepts == cand_sig.core_concepts else 0.78)
            if task.status in {TASK_OPEN, TASK_PROPOSED}:
                if best_open is None or score > best_open[0]:
                    reason = (
                        f"Active {'proposed ' if task.status == TASK_PROPOSED else ''}task with the same action already exists: “{task.text}”."
                    )
                    best_open = (score, task, reason)
            elif task.status == TASK_COMPLETED:
                if best_completed is None or score > best_completed[0]:
                    best_completed = (score, task)

        if best_open is not None:
            score, t, reason = best_open
            return {
                "is_duplicate": True,
                "assessment_category": ASSESSMENT_POSSIBLE_TASK_DUP,
                "duplicate_type": "exact" if score >= 0.99 else "semantic",
                "similarity": round(score, 3),
                "confidence": round(min(0.95, score), 3),
                "matching_task_id": t.id,
                "matching_task": {
                    "id": t.id,
                    "text": t.text,
                    "status": t.status,
                    "priority": t.priority,
                    "due_on": t.due_on,
                    "created_at": t.created_at,
                },
                "matching_entities": sorted(in_sig.entities),
                "explanation": reason,
                "recommended_action": "review_task_duplicate",
            }

        if best_completed is not None:
            score, t = best_completed
            return {
                "is_duplicate": False,
                "assessment_category": ASSESSMENT_NEW_INFORMATION,
                "duplicate_type": None,
                "similarity": round(score, 3),
                "confidence": 0.90,
                "matching_task_id": None,
                "matching_task": None,
                "previous_completed_task": {
                    "id": t.id,
                    "text": t.text,
                    "status": t.status,
                    "updated_at": t.updated_at,
                },
                "matching_entities": sorted(in_sig.entities),
                "explanation": f"Allowed: similar task “{t.text}” was already completed earlier.",
                "recommended_action": "save_new",
            }

        return {
            "is_duplicate": False,
            "assessment_category": ASSESSMENT_NEW_INFORMATION,
            "duplicate_type": None,
            "similarity": 0.0,
            "confidence": 0.90,
            "matching_task_id": None,
            "matching_task": None,
            "matching_entities": [],
            "explanation": "New task with no active duplicates.",
            "recommended_action": "save_new",
        }

    @classmethod
    def check_task_duplicate(
        cls,
        task_text: str,
        owner_user_id: int,
        due_on: Optional[str] = None,
        threshold: float = 0.72,
        exclude_task_id: Optional[int] = None,
        exclude_dedup_key: Optional[str] = None,
    ) -> dict:
        from app.database import SessionLocal

        with SessionLocal() as session:
            return cls.check_task_duplicate_in_session(
                session,
                owner_user_id,
                task_text,
                due_on=due_on,
                threshold=threshold,
                exclude_task_id=exclude_task_id,
                exclude_dedup_key=exclude_dedup_key,
            )
