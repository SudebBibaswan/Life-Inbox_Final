"""Centralized per-feature token budgeting, estimation, and priority compaction."""

from __future__ import annotations

import os
from dataclasses import dataclass, field
from typing import Any, Iterable, Optional


@dataclass(frozen=True)
class FeatureTokenBudget:
    feature: str
    system: int = 250
    query: int = 250
    summary: int = 250
    history: int = 450
    context: int = 1600
    output_reserve: int = 350

    @property
    def max_input_tokens(self) -> int:
        return self.system + self.query + self.summary + self.history + self.context

    @property
    def total_budget_tokens(self) -> int:
        return self.max_input_tokens + self.output_reserve


DEFAULT_BUDGETS: dict[str, FeatureTokenBudget] = {
    "capture_classification": FeatureTokenBudget(
        feature="capture_classification",
        system=340,
        query=950,
        summary=0,
        history=0,
        context=180,
        output_reserve=420,
    ),
    "capture_extraction": FeatureTokenBudget(
        feature="capture_extraction",
        system=340,
        query=950,
        summary=0,
        history=0,
        context=180,
        output_reserve=420,
    ),
    "capture_similarity": FeatureTokenBudget(
        feature="capture_similarity",
        system=240,
        query=450,
        summary=0,
        history=0,
        context=700,
        output_reserve=220,
    ),
    "ask_synthesis": FeatureTokenBudget(
        feature="ask_synthesis",
        system=300,
        query=180,
        summary=260,
        history=420,
        context=1650,
        output_reserve=450,
    ),
    "memory_answer": FeatureTokenBudget(
        feature="memory_answer",
        system=300,
        query=180,
        summary=260,
        history=420,
        context=1650,
        output_reserve=450,
    ),
    "intent_classify": FeatureTokenBudget(
        feature="intent_classify",
        system=180,
        query=180,
        summary=0,
        history=0,
        context=90,
        output_reserve=120,
    ),
    "organize": FeatureTokenBudget(
        feature="organize",
        system=240,
        query=0,
        summary=0,
        history=0,
        context=2200,
        output_reserve=650,
    ),
    "topic_suggest": FeatureTokenBudget(
        feature="topic_suggest",
        system=160,
        query=220,
        summary=0,
        history=0,
        context=420,
        output_reserve=140,
    ),
    "summary": FeatureTokenBudget(
        feature="summary",
        system=140,
        query=120,
        summary=0,
        history=0,
        context=1200,
        output_reserve=180,
    ),
    "conversation_summary": FeatureTokenBudget(
        feature="conversation_summary",
        system=160,
        query=0,
        summary=240,
        history=700,
        context=160,
        output_reserve=240,
    ),
    "image_describe": FeatureTokenBudget(
        feature="image_describe",
        system=160,
        query=120,
        summary=0,
        history=0,
        context=160,
        output_reserve=240,
    ),
    "first_step": FeatureTokenBudget(
        feature="first_step",
        system=120,
        query=180,
        summary=0,
        history=0,
        context=120,
        output_reserve=80,
    ),
    "default": FeatureTokenBudget(feature="default"),
}


def estimate_tokens(text: Optional[str]) -> int:
    """Fast deterministic token estimate before a model call."""
    cleaned = (text or "").strip()
    if not cleaned:
        return 0
    char_est = (len(cleaned) + 3) // 4
    word_est = int(round(len(cleaned.split()) * 1.32))
    return max(1, char_est, word_est)


def _env_int(name: str, default: int) -> int:
    raw = (os.getenv(name) or "").strip()
    if not raw:
        return default
    try:
        val = int(raw)
        return max(0, val)
    except ValueError:
        return default


def get_budget(feature: str) -> FeatureTokenBudget:
    """Resolve per-feature token budget with optional environment overrides."""
    base = DEFAULT_BUDGETS.get(feature) or DEFAULT_BUDGETS["default"]
    key = feature.upper().replace("-", "_")
    return FeatureTokenBudget(
        feature=feature,
        system=_env_int(f"LIFE_INBOX_AI_BUDGET_{key}_SYSTEM", base.system),
        query=_env_int(f"LIFE_INBOX_AI_BUDGET_{key}_QUERY", base.query),
        summary=_env_int(f"LIFE_INBOX_AI_BUDGET_{key}_SUMMARY", base.summary),
        history=_env_int(f"LIFE_INBOX_AI_BUDGET_{key}_HISTORY", base.history),
        context=_env_int(f"LIFE_INBOX_AI_BUDGET_{key}_CONTEXT", base.context),
        output_reserve=_env_int(f"LIFE_INBOX_AI_BUDGET_{key}_OUTPUT", base.output_reserve),
    )


def fit_text_to_tokens(text: Optional[str], max_tokens: int) -> tuple[str, int]:
    """Trim text cleanly to stay within max_tokens, returning (text, trimmed_tokens)."""
    cleaned = (text or "").strip()
    if not cleaned or max_tokens <= 0:
        orig = estimate_tokens(cleaned)
        return ("", orig) if max_tokens <= 0 else ("", 0)
    orig_tokens = estimate_tokens(cleaned)
    if orig_tokens <= max_tokens:
        return cleaned, 0

    max_chars = max(24, int(max_tokens * 3.4))
    snippet = cleaned[:max_chars].rstrip()
    # Prefer ending on a clean sentence or word boundary.
    sentence_cut = max(snippet.rfind(". "), snippet.rfind("? "), snippet.rfind("! "), snippet.rfind("\n"))
    if sentence_cut > int(max_chars * 0.55):
        snippet = snippet[: sentence_cut + 1].rstrip()
    else:
        word_cut = snippet.rfind(" ")
        if word_cut > int(max_chars * 0.65):
            snippet = snippet[:word_cut].rstrip()
    trimmed = f"{snippet}..." if len(snippet) < len(cleaned) else snippet
    while estimate_tokens(trimmed) > max_tokens and len(snippet) > 16:
        snippet = snippet[: max(16, int(len(snippet) * 0.85))].rsplit(" ", 1)[0].rstrip()
        trimmed = f"{snippet}..."
    saved = max(1, orig_tokens - estimate_tokens(trimmed))
    return trimmed, saved


@dataclass
class PackedPromptContext:
    feature: str
    budget: FeatureTokenBudget
    system: str
    query: str
    summary: str
    history_lines: list[str]
    evidence_lines: list[str]
    estimated_input_tokens: int
    budget_allocated: int
    budget_trimmed: int
    output_reserve: int
    included_passages: int = 0
    dropped_passages: int = 0
    included_history_turns: int = 0
    dropped_history_turns: int = 0
    section_tokens: dict[str, int] = field(default_factory=dict)


def _format_evidence_entry(entry: Any) -> str:
    if isinstance(entry, str):
        return entry.strip()
    if isinstance(entry, dict):
        text = str(entry.get("text") or entry.get("content") or entry.get("excerpt") or "").strip()
        label = str(entry.get("label") or "").strip()
        if label and text:
            return f"{label}: {text}"
        return text or label
    return str(entry or "").strip()


def pack_prompt_context(
    feature: str,
    *,
    system: str = "",
    query: str = "",
    summary: str = "",
    history_turns: Iterable[Any] = (),
    evidence_items: Iterable[Any] = (),
    budget: Optional[FeatureTokenBudget] = None,
) -> PackedPromptContext:
    """Pack prompt sections strictly within token budgets while keeping priority order."""
    resolved = budget or get_budget(feature)
    trimmed_tokens = 0

    packed_system, t_sys = fit_text_to_tokens(system, resolved.system) if system else ("", 0)
    packed_query, t_qry = fit_text_to_tokens(query, resolved.query) if query else ("", 0)
    packed_summary, t_sum = fit_text_to_tokens(summary, resolved.summary) if summary else ("", 0)
    trimmed_tokens += t_sys + t_qry + t_sum

    # History: keep most recent turns first, then reverse back into chronological order.
    turns_raw = list(history_turns or ())
    formatted_turns: list[str] = []
    for turn in turns_raw:
        if isinstance(turn, dict):
            role = str(turn.get("role") or "user").capitalize()
            txt = str(turn.get("text") or turn.get("content") or "").strip()
            if txt:
                formatted_turns.append(f"{role}: {txt}")
        else:
            txt = str(turn or "").strip()
            if txt:
                formatted_turns.append(txt)

    kept_history_rev: list[str] = []
    used_hist_tokens = 0
    dropped_hist = 0
    for line in reversed(formatted_turns):
        t_line = estimate_tokens(line)
        if used_hist_tokens + t_line <= resolved.history:
            kept_history_rev.append(line)
            used_hist_tokens += t_line
        elif not kept_history_rev and resolved.history > 0:
            fitted, t_drop = fit_text_to_tokens(line, resolved.history)
            if fitted:
                kept_history_rev.append(fitted)
                used_hist_tokens += estimate_tokens(fitted)
            trimmed_tokens += t_drop
        else:
            dropped_hist += 1
            trimmed_tokens += t_line
    history_lines = list(reversed(kept_history_rev))

    # Evidence: ordered highest-relevance first; trim or drop tail chunks cleanly.
    raw_evidence = [_format_evidence_entry(item) for item in (evidence_items or ())]
    raw_evidence = [e for e in raw_evidence if e]
    evidence_lines: list[str] = []
    used_ev_tokens = 0
    dropped_ev = 0
    for idx, line in enumerate(raw_evidence):
        remaining = resolved.context - used_ev_tokens
        if remaining <= 20:
            dropped_ev += len(raw_evidence) - idx
            trimmed_tokens += sum(estimate_tokens(item) for item in raw_evidence[idx:])
            break
        line_tokens = estimate_tokens(line)
        if line_tokens <= remaining:
            evidence_lines.append(line)
            used_ev_tokens += line_tokens
        else:
            fitted, t_drop = fit_text_to_tokens(line, remaining)
            if fitted:
                evidence_lines.append(fitted)
                used_ev_tokens += estimate_tokens(fitted)
            trimmed_tokens += t_drop
            dropped_ev += len(raw_evidence) - idx - 1
            trimmed_tokens += sum(estimate_tokens(item) for item in raw_evidence[idx + 1 :])
            break

    section_tokens = {
        "system": estimate_tokens(packed_system),
        "query": estimate_tokens(packed_query),
        "summary": estimate_tokens(packed_summary),
        "history": sum(estimate_tokens(h) for h in history_lines),
        "context": sum(estimate_tokens(e) for e in evidence_lines),
    }
    total_input = sum(section_tokens.values())

    return PackedPromptContext(
        feature=feature,
        budget=resolved,
        system=packed_system,
        query=packed_query,
        summary=packed_summary,
        history_lines=history_lines,
        evidence_lines=evidence_lines,
        estimated_input_tokens=total_input,
        budget_allocated=resolved.max_input_tokens,
        budget_trimmed=trimmed_tokens,
        output_reserve=resolved.output_reserve,
        included_passages=len(evidence_lines),
        dropped_passages=dropped_ev,
        included_history_turns=len(history_lines),
        dropped_history_turns=dropped_hist,
        section_tokens=section_tokens,
    )
