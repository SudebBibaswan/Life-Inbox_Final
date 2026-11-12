"""Unified AI Orchestrator: Decision Gate -> Cache -> Quota -> Redaction -> Budget -> Model -> Telemetry."""

from __future__ import annotations

import contextvars
import json
import random
import re
import time
from dataclasses import dataclass, field
from datetime import datetime, timezone
from typing import Any, Callable, Optional

from sqlalchemy.exc import OperationalError

from app.engineering import telemetry
from app.services.ai_cache import AICacheService, compute_cache_key
from app.services.ai_decision_gate import (
    AIDecisionGate,
    DecisionGateResult,
    ROUTE_CACHE_HIT,
    ROUTE_DETERMINISTIC,
    ROUTE_LLM_REQUIRED,
)
from app.services.ai_quotas import AIQuotaService
from app.services.ai_service import AIService
from app.services.token_budget import PackedPromptContext, estimate_tokens, get_budget


@dataclass
class OrchestratorResult:
    ok: bool
    data: Any
    raw_text: str = ""
    feature: str = ""
    decision_route: str = ROUTE_DETERMINISTIC
    request_type: str = "sync"
    provider: str = "local"
    model_name: str = "local"
    cache_hit: bool = False
    llm_called: bool = False
    fallback_used: bool = False
    quota_exceeded: bool = False
    quota_reason: Optional[str] = None
    input_tokens: int = 0
    output_tokens: int = 0
    cached_tokens: int = 0
    total_tokens: int = 0
    token_source: str = "none"
    budget_allocated: int = 0
    budget_trimmed: int = 0
    estimated_cost_usd: float = 0.0
    latency_ms: float = 0.0
    retries: int = 0
    error_code: Optional[str] = None
    error: Optional[Exception] = None
    redactions: dict[str, int] = field(default_factory=dict)


def _strip_code_fence(text: str) -> str:
    cleaned = (text or "").strip()
    if cleaned.startswith("```"):
        cleaned = re.sub(r"^```[a-zA-Z0-9_-]*\s*", "", cleaned)
        cleaned = re.sub(r"\s*```$", "", cleaned).strip()
    return cleaned


def parse_json_response(raw_text: str) -> Any:
    """Parse JSON cleanly even when wrapped in markdown code fences."""
    cleaned = _strip_code_fence(raw_text)
    try:
        return json.loads(cleaned)
    except json.JSONDecodeError:
        first_obj = cleaned.find("{")
        first_arr = cleaned.find("[")
        starts = [idx for idx in (first_obj, first_arr) if idx >= 0]
        if not starts:
            raise
        start = min(starts)
        end = max(cleaned.rfind("}"), cleaned.rfind("]"))
        if end > start:
            return json.loads(cleaned[start : end + 1])
        raise


def _record_orchestration_telemetry(
    *,
    owner_user_id: Optional[int],
    request_id: Optional[str],
    feature: str,
    decision_route: str,
    request_type: str,
    provider: str,
    model_name: str,
    prompt_version: str,
    input_tokens: int,
    output_tokens: int,
    cached_tokens: int,
    total_tokens: int,
    budget_allocated: Optional[int],
    budget_trimmed: int,
    token_source: str,
    cache_hit: bool,
    queue_wait_ms: Optional[float],
    retry_count: int,
    latency_ms: float,
    estimated_cost_usd: float,
    status: str,
    error_code: Optional[str],
    error_message: Optional[str],
    fallback_used: bool,
    outcome_event: str = "ok",
) -> None:
    import app.database as db

    now_iso = datetime.now(timezone.utc).isoformat()
    try:
        with db.SessionLocal() as session:
            session.add(
                db.AiUsageTelemetryRecord(
                    owner_user_id=owner_user_id,
                    request_id=request_id,
                    operation=feature,
                    feature=feature,
                    decision_route=decision_route,
                    request_type=request_type,
                    provider=provider or "local",
                    model_name=model_name or "local",
                    prompt_version=prompt_version,
                    input_tokens=int(input_tokens or 0),
                    output_tokens=int(output_tokens or 0),
                    cached_tokens=int(cached_tokens or 0),
                    total_tokens=int(total_tokens or (int(input_tokens or 0) + int(output_tokens or 0))),
                    budget_allocated=budget_allocated,
                    budget_trimmed=int(budget_trimmed or 0),
                    token_source=token_source,
                    cache_hit=1 if cache_hit else 0,
                    queue_wait_ms=round(float(queue_wait_ms), 2) if queue_wait_ms is not None else None,
                    retry_count=int(retry_count or 0),
                    latency_ms=round(float(latency_ms), 2),
                    estimated_cost_usd=round(float(estimated_cost_usd or 0.0), 8),
                    status=status,
                    error_code=error_code,
                    error_message=(error_message or "")[:240] or None,
                    fallback_used=1 if fallback_used else 0,
                    created_at=now_iso,
                )
            )
            session.commit()
    except OperationalError:
        pass
    except Exception:
        pass

    details: dict[str, Any] = {
        "ai_feature": feature,
        "decision_route": decision_route,
        "request_type": request_type,
        "provider": provider or "local",
        "model": model_name or "local",
        "token_source": token_source,
        "cache_hit": 1 if cache_hit else 0,
        "retry_attempt": int(retry_count or 0),
        "fallback_used": "yes" if fallback_used else "no",
        "outcome": outcome_event,
    }
    if budget_allocated is not None:
        details["budget_allocated"] = int(budget_allocated)
    if budget_trimmed:
        details["budget_trimmed"] = int(budget_trimmed)
    if queue_wait_ms is not None:
        details["queue_wait_ms"] = round(float(queue_wait_ms), 2)
    if error_code:
        details["error_code"] = str(error_code)
    if input_tokens or output_tokens or cached_tokens:
        details["input_tokens"] = int(input_tokens)
        details["output_tokens"] = int(output_tokens)
        details["cached_tokens"] = int(cached_tokens)
        details["total_tokens"] = int(total_tokens)
        details["estimated_cost_usd"] = round(float(estimated_cost_usd), 8)

    telemetry.emit(
        "ai",
        f"ai.{feature}",
        duration_ms=latency_ms,
        status="ok" if status == "success" else outcome_event,
        **details,
    )


_FALLBACK_MODEL_RATES_PER_1M: dict[str, tuple[float, float]] = {
    "gemini-3.8-flash": (0.10, 0.40),
    "gemini-2.5-flash": (0.15, 0.60),
    "gemini-2.5-pro": (1.25, 10.00),
    "gpt-4.1-mini": (0.40, 1.60),
    "gpt-4o-mini": (0.15, 0.60),
    "gpt-4.1": (2.00, 8.00),
}


def _estimate_cost(
    provider_name: str,
    model_name: str,
    in_tokens: int,
    out_tokens: int,
    cached_tokens: int = 0,
) -> float:
    priced, _ = telemetry.pricing(
        model_name,
        in_tokens,
        out_tokens,
        cached_tokens=cached_tokens,
    )
    if priced is not None and priced >= 0:
        return round(float(priced), 8)
    base = AIService.estimate_cost(provider_name, model_name, in_tokens, out_tokens)
    if base and base > 0:
        return float(base)
    model_key = (model_name or "").lower()
    rates = None
    for key, pair in _FALLBACK_MODEL_RATES_PER_1M.items():
        if key in model_key:
            rates = pair
            break
    if rates is None and "gemini" in model_key:
        rates = (0.10, 0.40) if "flash" in model_key else (1.25, 10.00)
    if rates is None:
        return 0.0
    return round((in_tokens * rates[0] + out_tokens * rates[1]) / 1_000_000.0, 8)


class AIOrchestrator:
    """Single lifecycle executor for all LLM-capable features across Life Inbox."""

    @staticmethod
    def execute(
        *,
        feature: str,
        prompt_template: str,
        prompt_version: str = "v1",
        owner_user_id: Optional[int] = None,
        request_type: str = "sync",
        gate_result: Optional[DecisionGateResult] = None,
        cache_input: Any = None,
        source_version: str = "",
        filter_key: str = "",
        cache_ttl_seconds: Optional[int] = None,
        budget_context: Optional[PackedPromptContext] = None,
        prompt: Optional[str] = None,
        build_prompt: Optional[Callable[[], Any]] = None,
        template_meta: Optional[dict[str, Any]] = None,
        parse_fn: Optional[Callable[[str], Any]] = None,
        fallback_fn: Optional[Callable[[str], Any]] = None,
        call_fn: Optional[Callable[[str], str]] = None,
        redact: bool = True,
        redact_items: int = 1,
        preview: Optional[str] = None,
        max_attempts: int = 2,
        timeout_seconds: float = 35.0,
        model_override: Optional[str] = None,
        queue_wait_ms: Optional[float] = None,
        request_id: Optional[str] = None,
        record_non_llm_telemetry: bool = True,
    ) -> OrchestratorResult:
        import app.database as db
        from app import llm, privacy

        start = time.perf_counter()

        resolved_owner = owner_user_id if owner_user_id is not None else db.get_current_owner_id()
        llm_is_available = bool(llm.available())
        provider_name = llm.provider() if llm_is_available else "local"
        model_name = (model_override or llm.model_name() or "local") if llm_is_available else "local"
        if call_fn is not None and not llm_is_available:
            llm_is_available = True
            provider_name = "custom"
            model_name = model_override or "custom"

        feature_budget = budget_context.budget if budget_context is not None else get_budget(feature)
        budget_alloc = (
            budget_context.budget_allocated
            if budget_context is not None
            else feature_budget.max_input_tokens
        )
        budget_trimmed = budget_context.budget_trimmed if budget_context is not None else 0

        def _elapsed_ms() -> float:
            return round((time.perf_counter() - start) * 1000.0, 2)

        def _fallback(reason: str) -> Any:
            return fallback_fn(reason) if fallback_fn is not None else None

        # 1. Decision Gate shortcut: deterministic / DB / structured / clarification / lightweight.
        if gate_result is not None and not gate_result.use_llm:
            data = _fallback(gate_result.route)
            dur = _elapsed_ms()
            if record_non_llm_telemetry:
                _record_orchestration_telemetry(
                    owner_user_id=resolved_owner,
                    request_id=request_id,
                    feature=feature,
                    decision_route=gate_result.route,
                    request_type=request_type,
                    provider="local",
                    model_name="local",
                    prompt_version=prompt_version,
                    input_tokens=0,
                    output_tokens=0,
                    cached_tokens=0,
                    total_tokens=0,
                    budget_allocated=budget_alloc,
                    budget_trimmed=budget_trimmed,
                    token_source="none",
                    cache_hit=False,
                    queue_wait_ms=queue_wait_ms,
                    retry_count=0,
                    latency_ms=dur,
                    estimated_cost_usd=0.0,
                    status="success",
                    error_code=None,
                    error_message=None,
                    fallback_used=False,
                    outcome_event=gate_result.route,
                )
            return OrchestratorResult(
                ok=True,
                data=data,
                feature=feature,
                decision_route=gate_result.route,
                request_type=request_type,
                provider="local",
                model_name="local",
                budget_allocated=budget_alloc,
                budget_trimmed=budget_trimmed,
                latency_ms=dur,
            )

        # 2. Persistent owner-scoped cache check BEFORE building prompts or hitting LLM.
        cache_key: Optional[str] = None
        if resolved_owner is not None and cache_input is not None:
            cache_key = compute_cache_key(
                owner_user_id=resolved_owner,
                feature=feature,
                input_payload=cache_input,
                model_name=model_name,
                prompt_version=prompt_version,
                source_version=source_version,
                filter_key=filter_key,
            )
            cached = AICacheService.get(
                owner_user_id=resolved_owner,
                feature=feature,
                cache_key=cache_key,
                source_version=source_version,
                model_name=model_name,
                prompt_version=prompt_version,
            )
            if cached is not None:
                dur = _elapsed_ms()
                _record_orchestration_telemetry(
                    owner_user_id=resolved_owner,
                    request_id=request_id,
                    feature=feature,
                    decision_route=ROUTE_CACHE_HIT,
                    request_type=request_type,
                    provider="cache",
                    model_name=cached.get("model_name") or model_name,
                    prompt_version=prompt_version,
                    input_tokens=0,
                    output_tokens=0,
                    cached_tokens=0,
                    total_tokens=0,
                    budget_allocated=budget_alloc,
                    budget_trimmed=budget_trimmed,
                    token_source="none",
                    cache_hit=True,
                    queue_wait_ms=queue_wait_ms,
                    retry_count=0,
                    latency_ms=dur,
                    estimated_cost_usd=0.0,
                    status="success",
                    error_code=None,
                    error_message=None,
                    fallback_used=False,
                    outcome_event="cache_hit",
                )
                return OrchestratorResult(
                    ok=True,
                    data=cached["payload"],
                    feature=feature,
                    decision_route=ROUTE_CACHE_HIT,
                    request_type=request_type,
                    provider="cache",
                    model_name=cached.get("model_name") or model_name,
                    cache_hit=True,
                    budget_allocated=budget_alloc,
                    budget_trimmed=budget_trimmed,
                    latency_ms=dur,
                )

        # 3. Provider availability check.
        if not llm_is_available:
            data = _fallback("llm_unavailable")
            dur = _elapsed_ms()
            if record_non_llm_telemetry:
                _record_orchestration_telemetry(
                    owner_user_id=resolved_owner,
                    request_id=request_id,
                    feature=feature,
                    decision_route="skipped_no_key",
                    request_type=request_type,
                    provider="local",
                    model_name="local",
                    prompt_version=prompt_version,
                    input_tokens=0,
                    output_tokens=0,
                    cached_tokens=0,
                    total_tokens=0,
                    budget_allocated=budget_alloc,
                    budget_trimmed=budget_trimmed,
                    token_source="none",
                    cache_hit=False,
                    queue_wait_ms=queue_wait_ms,
                    retry_count=0,
                    latency_ms=dur,
                    estimated_cost_usd=0.0,
                    status="success",
                    error_code=None,
                    error_message=None,
                    fallback_used=True,
                    outcome_event="skipped_no_key",
                )
            return OrchestratorResult(
                ok=True,
                data=data,
                feature=feature,
                decision_route="skipped_no_key",
                request_type=request_type,
                provider="local",
                model_name="local",
                fallback_used=True,
                budget_allocated=budget_alloc,
                budget_trimmed=budget_trimmed,
                latency_ms=dur,
            )

        # 4. Pre-send token estimation & per-user quota check.
        est_in = (
            budget_context.estimated_input_tokens
            if budget_context is not None
            else (estimate_tokens(prompt) if prompt is not None else feature_budget.system + feature_budget.query)
        )
        if resolved_owner is not None:
            quota = AIQuotaService.check_quota(
                resolved_owner,
                feature,
                estimated_input_tokens=est_in,
                estimated_output_tokens=feature_budget.output_reserve,
            )
            if not quota.allowed:
                data = _fallback("quota_exceeded")
                dur = _elapsed_ms()
                _record_orchestration_telemetry(
                    owner_user_id=resolved_owner,
                    request_id=request_id,
                    feature=feature,
                    decision_route="quota_fallback",
                    request_type=request_type,
                    provider=provider_name,
                    model_name=model_name,
                    prompt_version=prompt_version,
                    input_tokens=0,
                    output_tokens=0,
                    cached_tokens=0,
                    total_tokens=0,
                    budget_allocated=budget_alloc,
                    budget_trimmed=budget_trimmed,
                    token_source="none",
                    cache_hit=False,
                    queue_wait_ms=queue_wait_ms,
                    retry_count=0,
                    latency_ms=dur,
                    estimated_cost_usd=0.0,
                    status="quota_exceeded",
                    error_code=quota.exceeded_metric,
                    error_message=quota.reason,
                    fallback_used=True,
                    outcome_event="quota_exceeded",
                )
                return OrchestratorResult(
                    ok=False,
                    data=data,
                    feature=feature,
                    decision_route="quota_fallback",
                    request_type=request_type,
                    provider=provider_name,
                    model_name=model_name,
                    fallback_used=True,
                    quota_exceeded=True,
                    quota_reason=quota.reason,
                    error_code=quota.exceeded_metric,
                    budget_allocated=budget_alloc,
                    budget_trimmed=budget_trimmed,
                    latency_ms=dur,
                )

        # 5. Lazily build prompt and redact PII/secrets before provider transport.
        built = build_prompt() if build_prompt is not None else (prompt or "")
        effective_template = template_meta
        if isinstance(built, tuple) and len(built) == 2:
            raw_prompt, maybe_meta = built
            if effective_template is None and isinstance(maybe_meta, dict):
                effective_template = maybe_meta
        else:
            raw_prompt = str(built or "")
        redactions: dict[str, int] = {}
        prepared_prompt = raw_prompt
        if redact and raw_prompt:
            _, redactions = privacy.redact(raw_prompt)
            prepared_prompt = privacy.prepare(
                feature,
                raw_prompt,
                template=effective_template,
                items=redact_items,
                preview=preview or feature,
            )

        pre_send_est_tokens = estimate_tokens(prepared_prompt)

        # 6. Execute with bounded retries and provider usage capture.
        capture_buf: list[dict[str, Any]] = []
        retries = 0
        raw_response = ""
        parsed_data: Any = None
        last_exc: Optional[Exception] = None

        for attempt in range(max(1, int(max_attempts))):
            token = telemetry._ACTIVE_PROVIDER_CAPTURE.set(capture_buf)
            try:
                if call_fn is not None:
                    raw_response = str(call_fn(prepared_prompt) or "")
                else:
                    if model_override:
                        try:
                            raw_response = str(
                                llm.complete(prepared_prompt, model=model_override, timeout=timeout_seconds) or ""
                            )
                        except TypeError:
                            raw_response = str(llm.complete(prepared_prompt) or "")
                    else:
                        try:
                            raw_response = str(llm.complete(prepared_prompt, timeout=timeout_seconds) or "")
                        except TypeError:
                            raw_response = str(llm.complete(prepared_prompt) or "")
                if parse_fn is not None:
                    parsed_data = parse_fn(raw_response)
                else:
                    parsed_data = raw_response
                last_exc = None
                break
            except Exception as exc:
                last_exc = exc
                retries += 1
                if attempt + 1 < max(1, int(max_attempts)):
                    time.sleep(min(0.35, 0.08 * (2**attempt) + random.uniform(0.0, 0.04)))
            finally:
                telemetry._ACTIVE_PROVIDER_CAPTURE.reset(token)

        dur = _elapsed_ms()

        # Reconcile provider-reported usage vs deterministic estimate.
        reported_in = sum(int((e.get("usage") or {}).get("input_tokens") or 0) for e in capture_buf)
        reported_out = sum(int((e.get("usage") or {}).get("output_tokens") or 0) for e in capture_buf)
        reported_cached = sum(int((e.get("usage") or {}).get("cached_tokens") or 0) for e in capture_buf)
        reported_retries = max(
            [int(e.get("retry_attempt") or 0) for e in capture_buf] + [max(0, retries - (1 if last_exc else 0))]
        )
        reported_model = next((e.get("model") for e in reversed(capture_buf) if e.get("model")), model_name)
        reported_provider = next((e.get("provider") for e in reversed(capture_buf) if e.get("provider")), provider_name)

        if reported_in > 0 or reported_out > 0:
            final_in = reported_in
            final_out = reported_out
            final_cached = reported_cached
            token_source = "provider_reported"
        else:
            final_in = pre_send_est_tokens
            final_out = estimate_tokens(raw_response)
            final_cached = 0
            token_source = "estimated" if (final_in or final_out) else "none"

        total_tok = final_in + final_out
        est_cost = _estimate_cost(reported_provider, reported_model, final_in, final_out, final_cached)

        if last_exc is not None:
            err_code = type(last_exc).__name__
            fallback_data = _fallback("error_fallback")
            _record_orchestration_telemetry(
                owner_user_id=resolved_owner,
                request_id=request_id,
                feature=feature,
                decision_route=gate_result.route if gate_result else ROUTE_LLM_REQUIRED,
                request_type=request_type,
                provider=reported_provider,
                model_name=reported_model,
                prompt_version=prompt_version,
                input_tokens=final_in,
                output_tokens=final_out,
                cached_tokens=final_cached,
                total_tokens=total_tok,
                budget_allocated=budget_alloc,
                budget_trimmed=budget_trimmed,
                token_source=token_source,
                cache_hit=False,
                queue_wait_ms=queue_wait_ms,
                retry_count=reported_retries,
                latency_ms=dur,
                estimated_cost_usd=est_cost,
                status="error",
                error_code=err_code,
                error_message=str(last_exc),
                fallback_used=fallback_fn is not None,
                outcome_event="error",
            )
            return OrchestratorResult(
                ok=False,
                data=fallback_data,
                raw_text=raw_response,
                feature=feature,
                decision_route=gate_result.route if gate_result else ROUTE_LLM_REQUIRED,
                request_type=request_type,
                provider=reported_provider,
                model_name=reported_model,
                llm_called=True,
                fallback_used=fallback_fn is not None,
                input_tokens=final_in,
                output_tokens=final_out,
                cached_tokens=final_cached,
                total_tokens=total_tok,
                token_source=token_source,
                budget_allocated=budget_alloc,
                budget_trimmed=budget_trimmed,
                estimated_cost_usd=est_cost,
                latency_ms=dur,
                retries=reported_retries,
                error_code=err_code,
                error=last_exc,
                redactions=redactions,
            )

        # Success! Store persistent cache entry (only for valid parsed output).
        if resolved_owner is not None and cache_key is not None and parsed_data is not None:
            AICacheService.put(
                owner_user_id=resolved_owner,
                feature=feature,
                cache_key=cache_key,
                response_payload=parsed_data,
                model_name=reported_model,
                prompt_version=prompt_version,
                source_version=source_version,
                request_type=request_type,
                ttl_seconds=cache_ttl_seconds,
            )

        _record_orchestration_telemetry(
            owner_user_id=resolved_owner,
            request_id=request_id,
            feature=feature,
            decision_route=gate_result.route if gate_result else ROUTE_LLM_REQUIRED,
            request_type=request_type,
            provider=reported_provider,
            model_name=reported_model,
            prompt_version=prompt_version,
            input_tokens=final_in,
            output_tokens=final_out,
            cached_tokens=final_cached,
            total_tokens=total_tok,
            budget_allocated=budget_alloc,
            budget_trimmed=budget_trimmed,
            token_source=token_source,
            cache_hit=False,
            queue_wait_ms=queue_wait_ms,
            retry_count=reported_retries,
            latency_ms=dur,
            estimated_cost_usd=est_cost,
            status="success",
            error_code=None,
            error_message=None,
            fallback_used=False,
            outcome_event="ok",
        )
        return OrchestratorResult(
            ok=True,
            data=parsed_data,
            raw_text=raw_response,
            feature=feature,
            decision_route=gate_result.route if gate_result else ROUTE_LLM_REQUIRED,
            request_type=request_type,
            provider=reported_provider,
            model_name=reported_model,
            llm_called=True,
            input_tokens=final_in,
            output_tokens=final_out,
            cached_tokens=final_cached,
            total_tokens=total_tok,
            token_source=token_source,
            budget_allocated=budget_alloc,
            budget_trimmed=budget_trimmed,
            estimated_cost_usd=est_cost,
            latency_ms=dur,
            retries=reported_retries,
            redactions=redactions,
        )
