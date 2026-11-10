"""Unified AI Adapter Service with versioning, bounded exponential retries, usage telemetry, and deterministic fallbacks."""

from __future__ import annotations

import hashlib
import json
import logging
import random
import time
from datetime import datetime, timezone
from typing import Any, Dict, List, Optional, Tuple

from sqlalchemy import select

from app.database import AiUsageTelemetryRecord
from app import llm

logger = logging.getLogger(__name__)


def _session():
    from app import database as db
    return db.SessionLocal()

# Prompt version tags for traceability
PROMPT_VERSION_ORGANIZE = "organize-v2.1"
PROMPT_VERSION_ASK = "ask-v2.0"
PROMPT_VERSION_TASK = "task-v1.2"
PROMPT_VERSION_IMAGE = "image-v1.0"
PROMPT_VERSION_SUMMARY = "summary-v1.0"

# Approximate cost per 1M tokens in USD
_COST_PER_MILLION = {
    "gemini": {"input": 0.075, "output": 0.30},
    "gemini-3.8-flash": {"input": 0.075, "output": 0.30},
    "gemini-2.0-flash": {"input": 0.10, "output": 0.40},
    "gemini-1.5-flash": {"input": 0.075, "output": 0.30},
    "openai": {"input": 0.15, "output": 0.60},
    "gpt-5-mini": {"input": 0.15, "output": 0.60},
    "claude": {"input": 0.25, "output": 1.25},
    "haiku": {"input": 0.25, "output": 1.25},
}


class AIService:
    @staticmethod
    def compute_content_hash(text: Optional[str]) -> str:
        """Compute a canonical SHA-256 fingerprint for a note or text fragment."""
        clean = (text or "").strip()
        return hashlib.sha256(clean.encode("utf-8")).hexdigest()

    @staticmethod
    def estimate_tokens(text: str) -> int:
        """Lightweight token estimator: approx 4 characters per token."""
        if not text:
            return 0
        return max(1, len(text.strip()) // 4)

    @classmethod
    def estimate_cost(cls, provider_name: str, model: str, in_tokens: int, out_tokens: int) -> float:
        rates = _COST_PER_MILLION.get(model) or _COST_PER_MILLION.get(provider_name) or {"input": 0.10, "output": 0.40}
        in_cost = (in_tokens / 1_000_000.0) * rates["input"]
        out_cost = (out_tokens / 1_000_000.0) * rates["output"]
        return round(in_cost + out_cost, 6)

    @classmethod
    def record_telemetry(
        cls,
        operation: str,
        provider_name: str,
        model_name: str,
        prompt_version: str,
        input_tokens: int,
        output_tokens: int,
        latency_ms: float,
        status: str = "success",
        error_message: Optional[str] = None,
        owner_user_id: Optional[int] = None,
        request_id: Optional[str] = None,
    ) -> None:
        """Persist structured AI usage telemetry without logging private note contents."""
        cost = cls.estimate_cost(provider_name, model_name, input_tokens, output_tokens)
        now_iso = datetime.now(timezone.utc).isoformat()
        try:
            with _session() as session:
                session.add(
                    AiUsageTelemetryRecord(
                        owner_user_id=owner_user_id,
                        request_id=request_id,
                        operation=operation,
                        provider=provider_name,
                        model_name=model_name,
                        prompt_version=prompt_version,
                        input_tokens=input_tokens,
                        output_tokens=output_tokens,
                        latency_ms=round(latency_ms, 2),
                        estimated_cost_usd=cost,
                        status=status,
                        error_message=str(error_message)[:500] if error_message else None,
                        created_at=now_iso,
                    )
                )
                session.commit()
        except Exception:
            logger.debug("Failed to record AI usage telemetry (safe to continue).", exc_info=True)

    @classmethod
    def generate_with_retry(
        cls,
        prompt: str,
        *,
        operation: str = "completion",
        prompt_version: str = "v1",
        max_retries: int = 2,
        base_backoff: float = 0.5,
        max_backoff: float = 4.0,
        owner_user_id: Optional[int] = None,
        request_id: Optional[str] = None,
        timeout: float = 60.0,
    ) -> Tuple[str, Dict[str, Any]]:
        """Call the active LLM with bounded exponential backoff, jitter, and telemetry.
        
        Returns:
            (reply_text, metadata_dict)
        """
        provider_name = llm.provider() or "none"
        model_name = llm.model_name() if provider_name != "none" else "rule-fallback"
        in_tokens = cls.estimate_tokens(prompt)
        start_time = time.time()

        if not llm.available():
            raise RuntimeError("No AI provider is available or AI is disabled.")

        last_exc: Optional[Exception] = None
        for attempt in range(max_retries + 1):
            try:
                reply = llm.complete(prompt, timeout=timeout)
                latency_ms = (time.time() - start_time) * 1000
                out_tokens = cls.estimate_tokens(reply)

                cls.record_telemetry(
                    operation=operation,
                    provider_name=provider_name,
                    model_name=model_name,
                    prompt_version=prompt_version,
                    input_tokens=in_tokens,
                    output_tokens=out_tokens,
                    latency_ms=latency_ms,
                    status="success",
                    owner_user_id=owner_user_id,
                    request_id=request_id,
                )

                meta = {
                    "provider": provider_name,
                    "model_name": model_name,
                    "prompt_version": prompt_version,
                    "input_tokens": in_tokens,
                    "output_tokens": out_tokens,
                    "latency_ms": latency_ms,
                    "attempts": attempt + 1,
                }
                return reply, meta

            except Exception as exc:
                last_exc = exc
                err_str = str(exc).lower()
                # Fast fail permanent client errors
                if any(x in err_str for x in ("invalid api key", "401", "403", "404", "permission denied")):
                    break

                if attempt < max_retries:
                    backoff = min(max_backoff, base_backoff * (2 ** attempt)) + random.uniform(0.1, 0.4)
                    time.sleep(backoff)

        latency_ms = (time.time() - start_time) * 1000
        cls.record_telemetry(
            operation=operation,
            provider_name=provider_name,
            model_name=model_name,
            prompt_version=prompt_version,
            input_tokens=in_tokens,
            output_tokens=0,
            latency_ms=latency_ms,
            status="error",
            error_message=str(last_exc),
            owner_user_id=owner_user_id,
            request_id=request_id,
        )
        raise last_exc or RuntimeError("AI completion failed")

    @classmethod
    def get_usage_summary(cls, owner_user_id: Optional[int] = None) -> Dict[str, Any]:
        """Aggregate AI usage metrics for dashboard and cost observability."""
        with _session() as session:
            query = select(AiUsageTelemetryRecord)
            if owner_user_id is not None:
                query = query.where(AiUsageTelemetryRecord.owner_user_id == owner_user_id)
            records = session.scalars(query.order_by(AiUsageTelemetryRecord.id.desc()).limit(200)).all()

            total_calls = len(records)
            successful_calls = sum(1 for r in records if r.status == "success")
            total_in_tokens = sum(r.input_tokens for r in records)
            total_out_tokens = sum(r.output_tokens for r in records)
            total_cost = sum(r.estimated_cost_usd for r in records)
            avg_latency = (
                sum(r.latency_ms for r in records) / total_calls if total_calls > 0 else 0.0
            )

            return {
                "total_calls": total_calls,
                "successful_calls": successful_calls,
                "failed_calls": total_calls - successful_calls,
                "total_input_tokens": total_in_tokens,
                "total_output_tokens": total_out_tokens,
                "total_cost_usd": round(total_cost, 4),
                "avg_latency_ms": round(avg_latency, 1),
            }
