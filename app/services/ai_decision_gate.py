"""Centralized AI Decision Gate: classify operations before invoking external LLMs."""

from __future__ import annotations

import re
from dataclasses import dataclass, field
from typing import Any, Optional


ROUTE_DETERMINISTIC = "deterministic"
ROUTE_DATABASE_RETRIEVAL = "database_retrieval"
ROUTE_STRUCTURED_LOOKUP = "structured_lookup"
ROUTE_CACHE_HIT = "cache_hit"
ROUTE_LIGHTWEIGHT_SEMANTIC = "lightweight_semantic"
ROUTE_LLM_REQUIRED = "llm_required"
ROUTE_CLARIFICATION = "clarification"

NON_LLM_ROUTES = frozenset(
    {
        ROUTE_DETERMINISTIC,
        ROUTE_DATABASE_RETRIEVAL,
        ROUTE_STRUCTURED_LOOKUP,
        ROUTE_CACHE_HIT,
        ROUTE_LIGHTWEIGHT_SEMANTIC,
        ROUTE_CLARIFICATION,
    }
)

_PRONOUN_ONLY_RE = re.compile(
    r"^(?:what\s+about\s+)?(?:it|this|that|they|them|those|he|she|one|more|details?|explain)\W*$",
    re.IGNORECASE,
)
_PURE_TASK_LIST_RE = re.compile(
    r"^(?:show|list|what\s+are|give\s+me)\s+(?:my\s+)?(?:open|pending|active|due|today'?s|overdue)?\s*(?:tasks?|todos?|to-dos?|reminders?)\W*$",
    re.IGNORECASE,
)


@dataclass(frozen=True)
class DecisionGateResult:
    route: str
    use_llm: bool
    reason: str
    feature: str
    confidence: float = 1.0
    metadata: dict[str, Any] = field(default_factory=dict)

    def to_dict(self) -> dict[str, Any]:
        return {
            "route": self.route,
            "use_llm": self.use_llm,
            "reason": self.reason,
            "feature": self.feature,
            "confidence": round(float(self.confidence), 3),
            "metadata": dict(self.metadata),
        }


class AIDecisionGate:
    """Gate every potential AI workflow before any model API call or token build."""

    @staticmethod
    def for_capture_analysis(
        text: str,
        *,
        allow_llm: bool,
        llm_available: bool,
        deterministic_category: Optional[str] = None,
        top_similarity: float = 0.0,
        cache_hit: bool = False,
    ) -> DecisionGateResult:
        cleaned = (text or "").strip()
        if not cleaned or len(cleaned) < 4:
            return DecisionGateResult(
                route=ROUTE_CLARIFICATION,
                use_llm=False,
                reason="capture_too_short_for_semantic_ai",
                feature="capture_similarity",
            )
        if not allow_llm:
            return DecisionGateResult(
                route=ROUTE_DETERMINISTIC,
                use_llm=False,
                reason="interactive_preview_or_llm_disabled",
                feature="capture_similarity",
            )
        if cache_hit:
            return DecisionGateResult(
                route=ROUTE_CACHE_HIT,
                use_llm=False,
                reason="cached_similarity_decision",
                feature="capture_similarity",
            )
        if deterministic_category in {"exact_duplicate", "near_duplicate"} or top_similarity >= 0.85:
            return DecisionGateResult(
                route=ROUTE_LIGHTWEIGHT_SEMANTIC,
                use_llm=False,
                reason="high_confidence_deterministic_similarity",
                feature="capture_similarity",
                confidence=max(0.85, float(top_similarity)),
            )
        if top_similarity < 0.42:
            return DecisionGateResult(
                route=ROUTE_LIGHTWEIGHT_SEMANTIC,
                use_llm=False,
                reason="low_overlap_no_tiebreak_needed",
                feature="capture_similarity",
                confidence=0.9,
            )
        if not llm_available:
            return DecisionGateResult(
                route=ROUTE_LIGHTWEIGHT_SEMANTIC,
                use_llm=False,
                reason="llm_unavailable_local_semantic_used",
                feature="capture_similarity",
            )
        return DecisionGateResult(
            route=ROUTE_LLM_REQUIRED,
            use_llm=True,
            reason="borderline_similarity_tiebreak",
            feature="capture_similarity",
            confidence=0.65,
            metadata={"top_similarity": top_similarity},
        )

    @staticmethod
    def for_capture_classification(
        text: str,
        *,
        llm_available: bool,
        allow_llm: bool = True,
        is_partial_draft: bool = False,
        cache_hit: bool = False,
    ) -> DecisionGateResult:
        cleaned = (text or "").strip()
        if is_partial_draft or len(cleaned) < 3:
            return DecisionGateResult(
                route=ROUTE_DETERMINISTIC,
                use_llm=False,
                reason="skip_incomplete_or_tiny_draft",
                feature="capture_classification",
            )
        if cache_hit:
            return DecisionGateResult(
                route=ROUTE_CACHE_HIT,
                use_llm=False,
                reason="cached_classification_and_extraction",
                feature="capture_classification",
            )
        if not allow_llm or not llm_available:
            return DecisionGateResult(
                route=ROUTE_DETERMINISTIC,
                use_llm=False,
                reason="deterministic_classification_fallback",
                feature="capture_classification",
            )
        return DecisionGateResult(
            route=ROUTE_LLM_REQUIRED,
            use_llm=True,
            reason="single_pass_classification_and_extraction",
            feature="capture_classification",
        )

    @staticmethod
    def for_ask(
        question: str,
        *,
        evidence_count: int,
        structured_answer_ready: bool = False,
        cache_hit: bool = False,
        llm_available: bool = False,
        allow_llm: bool = True,
        has_active_chat_context: bool = False,
        deterministic_guard_triggered: bool = False,
    ) -> DecisionGateResult:
        cleaned = (question or "").strip()
        if not cleaned or (_PRONOUN_ONLY_RE.match(cleaned) and not has_active_chat_context):
            return DecisionGateResult(
                route=ROUTE_CLARIFICATION,
                use_llm=False,
                reason="underspecified_query_needs_clarification",
                feature="ask_synthesis",
            )
        if _PURE_TASK_LIST_RE.match(cleaned) and structured_answer_ready:
            return DecisionGateResult(
                route=ROUTE_DATABASE_RETRIEVAL,
                use_llm=False,
                reason="direct_task_list_query",
                feature="ask_synthesis",
            )
        if deterministic_guard_triggered:
            return DecisionGateResult(
                route=ROUTE_DETERMINISTIC,
                use_llm=False,
                reason="deterministic_guard_or_direction_check",
                feature="ask_synthesis",
            )
        if evidence_count == 0 and not structured_answer_ready:
            return DecisionGateResult(
                route=ROUTE_CLARIFICATION,
                use_llm=False,
                reason="insufficient_grounded_evidence",
                feature="ask_synthesis",
            )
        if cache_hit:
            return DecisionGateResult(
                route=ROUTE_CACHE_HIT,
                use_llm=False,
                reason="cached_grounded_answer",
                feature="ask_synthesis",
            )
        if structured_answer_ready:
            return DecisionGateResult(
                route=ROUTE_STRUCTURED_LOOKUP,
                use_llm=False,
                reason="direct_structured_lookup_sufficient",
                feature="ask_synthesis",
            )
        if not allow_llm or not llm_available:
            return DecisionGateResult(
                route=ROUTE_DETERMINISTIC,
                use_llm=False,
                reason="extractive_local_answer",
                feature="ask_synthesis",
            )
        return DecisionGateResult(
            route=ROUTE_LLM_REQUIRED,
            use_llm=True,
            reason="multi_source_synthesis_needed",
            feature="ask_synthesis",
            metadata={"evidence_count": evidence_count},
        )

    @staticmethod
    def for_assistant_intent(
        message: str,
        *,
        rule_matched: bool,
        cache_hit: bool = False,
        llm_available: bool = False,
        allow_llm: bool = True,
    ) -> DecisionGateResult:
        cleaned = (message or "").strip()
        if not cleaned:
            return DecisionGateResult(
                route=ROUTE_CLARIFICATION,
                use_llm=False,
                reason="empty_assistant_message",
                feature="intent_classify",
            )
        if rule_matched:
            return DecisionGateResult(
                route=ROUTE_DETERMINISTIC,
                use_llm=False,
                reason="deterministic_intent_rule_match",
                feature="intent_classify",
            )
        if cache_hit:
            return DecisionGateResult(
                route=ROUTE_CACHE_HIT,
                use_llm=False,
                reason="cached_intent_classification",
                feature="intent_classify",
            )
        if not allow_llm or not llm_available:
            return DecisionGateResult(
                route=ROUTE_DETERMINISTIC,
                use_llm=False,
                reason="intent_local_fallback",
                feature="intent_classify",
            )
        return DecisionGateResult(
            route=ROUTE_LLM_REQUIRED,
            use_llm=True,
            reason="ambiguous_intent_small_model",
            feature="intent_classify",
        )

    @staticmethod
    def for_text_operation(
        feature: str,
        *,
        has_work: bool,
        cache_hit: bool = False,
        llm_available: bool = False,
        allow_llm: bool = True,
    ) -> DecisionGateResult:
        if not has_work:
            return DecisionGateResult(
                route=ROUTE_DETERMINISTIC,
                use_llm=False,
                reason="empty_input_skipped",
                feature=feature,
            )
        if cache_hit:
            return DecisionGateResult(
                route=ROUTE_CACHE_HIT,
                use_llm=False,
                reason="cached_result_reused",
                feature=feature,
            )
        if not allow_llm or not llm_available:
            return DecisionGateResult(
                route=ROUTE_DETERMINISTIC,
                use_llm=False,
                reason="local_fallback_no_llm",
                feature=feature,
            )
        return DecisionGateResult(
            route=ROUTE_LLM_REQUIRED,
            use_llm=True,
            reason="llm_synthesis_required",
            feature=feature,
        )
