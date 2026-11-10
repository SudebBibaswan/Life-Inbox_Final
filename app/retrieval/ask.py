"""Grounded answers with source citations."""

from __future__ import annotations

import json
import logging
import os
from typing import Optional

from app.organizer import extract_json_object
from app.attention.dates import today_in_configured_tz
from app.privacy import prepare
from app.prompts import active_tasks_block, conversation_block, preferences_block, render
from app.safety import NOTICE as SAFETY_NOTICE, any_injection
from app.retrieval.search import RankedPassage, search_passages

logger = logging.getLogger(__name__)

INSUFFICIENT = (
    "I do not have enough matching information in your inbox to answer that."
)

# Bound evidence packed into the LLM prompt (retrieved passages only).
_MAX_EVIDENCE_PASSAGES = 5
_MAX_PASSAGE_CHARS = 400
_MAX_EVIDENCE_TOTAL_CHARS = 6000
_MAX_ANSWER_CHARS = 2000

ASK_MODEL = os.getenv("OPENAI_MODEL", "gpt-5-mini")


def _citation_id(item_id: int, index: int) -> str:
    return f"item-{item_id}-{index}"


def _build_citations(ranked: list[RankedPassage]) -> list[dict]:
    citations: list[dict] = []
    seen: set[tuple[int, str]] = set()
    for idx, row in enumerate(ranked, start=1):
        key = (row.passage.item_id, row.passage.passage[:80])
        if key in seen:
            continue
        seen.add(key)
        citations.append(
            {
                "id": _citation_id(row.passage.item_id, idx),
                "item_id": row.passage.item_id,
                "item_type": row.passage.item_type,
                "title": row.passage.title,
                "excerpt": row.passage.passage[:320],
                "source_kind": row.passage.source_kind,
                "preview_url": row.passage.preview_url,
                "created_at": row.passage.created_at,
                "page": row.passage.page,
                "score": round(row.score, 4),
            }
        )
    return citations


def _extractive_answer(ranked: list[RankedPassage]) -> str:
    lead = ranked[0].passage
    supporting = ranked[1:3]
    parts = [
        f"Based on your inbox item “{lead.title}” ({lead.source_kind}): "
        f"{lead.passage[:280]}{'…' if len(lead.passage) > 280 else ''}"
    ]
    for row in supporting:
        parts.append(
            f"Also related: “{row.passage.title}” — {row.passage.passage[:160]}"
            f"{'…' if len(row.passage.passage) > 160 else ''}"
        )
    return " ".join(parts)


def _insufficient_payload(question: str) -> dict:
    return {
        "question": question,
        "answer": INSUFFICIENT,
        "confidence": "insufficient",
        "citations": [],
        "answer_kind": "model_generated",
        "mode": "extractive_fallback",
    }


def _extractive_payload(
    question: str,
    ranked: list[RankedPassage],
    citations: list[dict],
) -> dict:
    top = ranked[0]
    from app.services.citations import extract_substantive_tokens
    q_substantive = extract_substantive_tokens(question)
    if q_substantive:
        top_text = f"{top.passage.title} {top.passage.passage}"
        top_substantive = extract_substantive_tokens(top_text)
        if not (q_substantive & top_substantive):
            return _insufficient_payload(question)
    confidence = "high" if top.score >= 0.45 else "medium"
    return {
        "question": question,
        "answer": _extractive_answer(ranked),
        "confidence": confidence,
        "citations": citations,
        "answer_kind": "grounded_summary",
        "mode": "extractive_fallback",
    }


def _pack_evidence(citations: list[dict]) -> list[dict]:
    packed: list[dict] = []
    total = 0
    for cite in citations[:_MAX_EVIDENCE_PASSAGES]:
        excerpt = (cite.get("excerpt") or "")[:_MAX_PASSAGE_CHARS]
        if total + len(excerpt) > _MAX_EVIDENCE_TOTAL_CHARS:
            remaining = _MAX_EVIDENCE_TOTAL_CHARS - total
            if remaining <= 0:
                break
            excerpt = excerpt[:remaining]
        packed.append(
            {
                "citation_id": cite["id"],
                "item_id": cite["item_id"],
                "title": (cite.get("title") or "")[:120],
                "source_kind": cite.get("source_kind") or "",
                "excerpt": excerpt,
            }
        )
        total += len(excerpt)
    return packed


def _validate_llm_payload(
    parsed: dict,
    *,
    allowed_citation_ids: set[str],
    citations_by_id: dict[str, dict],
) -> Optional[dict]:
    """Return normalized answer fields or None if the model output is unusable."""
    if not isinstance(parsed, dict):
        return None

    answer = parsed.get("answer")
    if not isinstance(answer, str):
        return None
    answer = answer.strip()
    if not answer or len(answer) > _MAX_ANSWER_CHARS:
        return None

    confidence = parsed.get("confidence")
    if confidence not in {"high", "medium", "insufficient"}:
        return None

    raw_ids = parsed.get("citation_ids")
    if raw_ids is None:
        raw_ids = []
    if not isinstance(raw_ids, list):
        return None

    selected: list[dict] = []
    seen: set[str] = set()
    for cid in raw_ids:
        if not isinstance(cid, str) or cid not in allowed_citation_ids:
            return None
        if cid in seen:
            continue
        seen.add(cid)
        selected.append(citations_by_id[cid])

    if confidence == "insufficient":
        # Model may still list ids; prefer empty citations for this path.
        return {
            "answer": answer if answer else INSUFFICIENT,
            "confidence": "insufficient",
            "citations": [],
        }

    if not selected:
        return None

    return {
        "answer": answer,
        "confidence": confidence,
        "citations": selected,
    }


def _synthesize_from_evidence(
    question: str,
    citations: list[dict],
    *,
    history: Optional[list[dict]] = None,
    preferences: Optional[list[dict]] = None,
    active_tasks: Optional[list[dict]] = None,
) -> Optional[dict]:
    """Ask the model with retrieved evidence only. Returns validated fields or None."""
    evidence = _pack_evidence(citations)
    if not evidence:
        return None

    allowed_ids = {c["id"] for c in citations}
    citations_by_id = {c["id"]: c for c in citations}

    prompt, template = render(
        "memory_answer",
        today=str(today_in_configured_tz()),
        preferences=preferences_block(preferences),
        active_tasks=active_tasks_block(
            active_tasks,
            " ".join(
                [question]
                + [str(turn.get("text") or "") for turn in (history or [])[-6:]]
                + [f"{row.get('title') or ''} {row.get('excerpt') or ''}" for row in citations[:5]]
            ),
        ),
        conversation=conversation_block(history),
        question=question.strip()[:500],
        evidence=json.dumps(evidence, ensure_ascii=False),
    )
    prompt = prepare("ask", prompt, template=template, items=len(evidence), preview=question)

    from app import llm

    raw = llm.complete(prompt, model=ASK_MODEL)
    if not isinstance(raw, str) or not raw.strip():
        return None
    parsed = extract_json_object(raw)
    return _validate_llm_payload(
        parsed,
        allowed_citation_ids=allowed_ids,
        citations_by_id=citations_by_id,
    )


def build_grounded_answer(
    question: str,
    *,
    limit: int = 5,
    item_type: Optional[str] = None,
    item_id: Optional[int] = None,
    history: Optional[list[dict]] = None,
    preferences: Optional[list[dict]] = None,
    active_tasks: Optional[list[dict]] = None,
) -> dict:
    from app.retrieval.timeparse import parse_time_window

    window = parse_time_window(question, today=today_in_configured_tz())
    payload = _grounded_payload(
        question, limit, item_type, item_id, window, history, preferences, active_tasks
    )
    payload["time_window"] = (
        {"label": window.label, "after": window.after, "before": window.before}
        if window
        else None
    )
    payload["scoped_item_id"] = item_id
    if any_injection(c.get("excerpt") for c in payload.get("citations", [])):
        payload["safety_notice"] = SAFETY_NOTICE
    from app.database import outdated_item_ids

    stale = outdated_item_ids() & {c["item_id"] for c in payload.get("citations", [])}
    if stale:
        payload["outdated_notice"] = (
            "A source here is marked outdated: a newer note cancelled it. "
            "Treat it as past, not upcoming."
        )
    try:
        from app.database import require_owner_id
        from app.services import CitationValidationService
        payload = CitationValidationService.enforce_no_answer_if_unsupported(payload, require_owner_id(), question)
    except Exception:
        pass
    return payload


def _grounded_payload(
    question, limit, item_type, item_id, window, history=None, preferences=None, active_tasks=None
) -> dict:
    ranked = search_passages(
        question,
        limit=limit,
        item_type=item_type,
        min_score=0.15,
        item_id=item_id,
        created_after=window.after if window else None,
        created_before=window.before if window else None,
    )
    left_out = 0
    if item_id is None:
        # A plan a newer note cancelled is the past, not "upcoming": it is left out of answers.
        from app.database import outdated_item_ids

        stale = outdated_item_ids()
        kept = [r for r in ranked if r.passage.item_id not in stale]
        left_out = len({r.passage.item_id for r in ranked} - {r.passage.item_id for r in kept})
        ranked = kept
    if not ranked:
        return _insufficient_payload(question)

    top = ranked[0]
    from app.services.citations import extract_substantive_tokens
    q_substantive = extract_substantive_tokens(question)
    if q_substantive:
        top_text = f"{top.passage.title} {top.passage.passage}"
        top_substantive = extract_substantive_tokens(top_text)
        if not (q_substantive & top_substantive):
            return _insufficient_payload(question)
    if top.score < 0.2 and max(top.keyword_score, top.embedding_score or 0.0) < 0.25:
        return _insufficient_payload(question)

    citations = _build_citations(ranked)
    payload = _answer_from(question, ranked, citations, history, preferences, active_tasks)
    if left_out:
        payload["outdated_notice"] = (
            f"{left_out} plan{'s' if left_out > 1 else ''} left out: a newer note cancelled "
            f"{'them' if left_out > 1 else 'it'}."
        )
    try:
        from app.database import require_owner_id
        from app.services import CitationValidationService
        payload = CitationValidationService.enforce_no_answer_if_unsupported(payload, require_owner_id(), question)
    except Exception:
        pass
    return payload


def _missing_terms(question: str, ranked: list[RankedPassage]) -> list[str]:
    """Words of the question that none of the top passages cover, even by meaning."""
    from app.retrieval.documents import _tokenize
    from app.retrieval.meaning import significant_tokens, stem, variants

    words: set[str] = set()
    for row in ranked[:3]:
        words |= set(_tokenize(f"{row.passage.title} {row.passage.passage}"))
    stems = {stem(w) for w in words}
    tokens = significant_tokens(question)
    return [t for t in tokens if t not in words and not any(v in words or stem(v) in stems for v in variants(t)[1:])]


def _answer_from(question, ranked, citations, history, preferences, active_tasks=None) -> dict:

    from app import llm

    if llm.available():
        try:
            synthesized = _synthesize_from_evidence(
                question,
                citations,
                history=history,
                preferences=preferences,
                active_tasks=active_tasks,
            )
            if synthesized is not None:
                if synthesized["confidence"] == "insufficient":
                    return {
                        "question": question,
                        "answer": synthesized["answer"] or INSUFFICIENT,
                        "confidence": "insufficient",
                        "citations": [],
                        "answer_kind": "model_generated",
                        "mode": "llm_grounded",
                    }
                return {
                    "question": question,
                    "answer": synthesized["answer"],
                    "confidence": synthesized["confidence"],
                    "citations": synthesized["citations"],
                    "answer_kind": "model_generated",
                    "mode": "llm_grounded",
                }
        except Exception:
            logger.exception(
                "Ask My Inbox LLM synthesis failed; using extractive fallback"
            )

    from app.retrieval.meaning import significant_tokens

    tokens = significant_tokens(question)
    missing = _missing_terms(question, ranked)
    if len(tokens) >= 2 and len(missing) / len(tokens) > 0.5:
        # The closest note doesn't cover what was asked ("hotel"): say so instead of passing it off as the answer.
        lead = ranked[0].passage
        return {
            "question": question,
            "answer": f"I couldn't find anything about “{', '.join(missing[:2])}” in your notes. "
                      f"The closest note is “{lead.title}”: {lead.passage[:160]}{'…' if len(lead.passage) > 160 else ''}",
            "confidence": "insufficient",
            "citations": citations[:1],
            "answer_kind": "grounded_summary",
            "mode": "extractive_fallback",
        }
    return _extractive_payload(question, ranked, citations)
