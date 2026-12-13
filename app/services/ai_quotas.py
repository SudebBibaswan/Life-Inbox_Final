"""Per-user daily and monthly AI usage quota configuration, tracking, and enforcement."""

from __future__ import annotations

import json
import os
from dataclasses import dataclass
from datetime import datetime, timezone
from typing import Any, Optional

from sqlalchemy import func, select
from sqlalchemy.exc import OperationalError


_NON_BILLABLE_ROUTES = frozenset(
    {
        "deterministic",
        "database_retrieval",
        "structured_lookup",
        "cache_hit",
        "lightweight_semantic",
        "clarification",
        "quota_fallback",
        "skipped_no_key",
    }
)


def _env_opt_int(name: str, default: Optional[int]) -> Optional[int]:
    raw = (os.getenv(name) or "").strip()
    if not raw:
        return default
    try:
        val = int(raw)
        return None if val <= 0 else val
    except ValueError:
        return default


def _env_opt_float(name: str, default: Optional[float]) -> Optional[float]:
    raw = (os.getenv(name) or "").strip()
    if not raw:
        return default
    try:
        val = float(raw)
        return None if val <= 0 else val
    except ValueError:
        return default


def _env_default_policy() -> dict[str, Any]:
    enabled_raw = (os.getenv("LIFE_INBOX_AI_QUOTAS_ENABLED", "1") or "1").strip().lower()
    enabled = enabled_raw not in {"0", "false", "no", "off"}
    return {
        "enabled": enabled,
        "daily_call_limit": _env_opt_int("LIFE_INBOX_AI_DAILY_CALL_LIMIT", 250),
        "daily_input_token_limit": _env_opt_int("LIFE_INBOX_AI_DAILY_INPUT_TOKEN_LIMIT", 500_000),
        "daily_output_token_limit": _env_opt_int("LIFE_INBOX_AI_DAILY_OUTPUT_TOKEN_LIMIT", 150_000),
        "monthly_token_limit": _env_opt_int("LIFE_INBOX_AI_MONTHLY_TOKEN_LIMIT", 6_000_000),
        "monthly_cost_limit_usd": _env_opt_float("LIFE_INBOX_AI_MONTHLY_COST_LIMIT_USD", 15.0),
        "per_feature_limits": {},
        "source": "environment_defaults",
    }


@dataclass(frozen=True)
class QuotaDecision:
    allowed: bool
    reason: Optional[str]
    exceeded_metric: Optional[str]
    usage: dict[str, Any]
    policy: dict[str, Any]
    remaining: dict[str, Any]


class AIQuotaService:
    """Owner-scoped daily/monthly AI limits with graceful degradation metadata."""

    @staticmethod
    def get_policy(owner_user_id: Optional[int] = None) -> dict[str, Any]:
        import app.database as db

        defaults = _env_default_policy()
        try:
            with db.SessionLocal() as session:
                row = None
                if owner_user_id is not None:
                    row = session.scalar(
                        select(db.AiQuotaPolicyRecord).where(
                            db.AiQuotaPolicyRecord.owner_user_id == owner_user_id
                        )
                    )
                if row is None:
                    row = session.scalar(
                        select(db.AiQuotaPolicyRecord).where(
                            db.AiQuotaPolicyRecord.owner_user_id.is_(None)
                        )
                    )
                if row is None:
                    return defaults

                per_feature: dict[str, Any] = {}
                if row.per_feature_limits_json:
                    try:
                        parsed = json.loads(row.per_feature_limits_json)
                        if isinstance(parsed, dict):
                            per_feature = parsed
                    except json.JSONDecodeError:
                        per_feature = {}

                return {
                    "enabled": bool(row.enabled),
                    "daily_call_limit": row.daily_call_limit
                    if row.daily_call_limit is not None
                    else defaults["daily_call_limit"],
                    "daily_input_token_limit": row.daily_input_token_limit
                    if row.daily_input_token_limit is not None
                    else defaults["daily_input_token_limit"],
                    "daily_output_token_limit": row.daily_output_token_limit
                    if row.daily_output_token_limit is not None
                    else defaults["daily_output_token_limit"],
                    "monthly_token_limit": row.monthly_token_limit
                    if row.monthly_token_limit is not None
                    else defaults["monthly_token_limit"],
                    "monthly_cost_limit_usd": row.monthly_cost_limit_usd
                    if row.monthly_cost_limit_usd is not None
                    else defaults["monthly_cost_limit_usd"],
                    "per_feature_limits": per_feature,
                    "source": "user_policy" if row.owner_user_id is not None else "global_policy",
                    "updated_at": row.updated_at,
                }
        except OperationalError:
            return defaults

    @staticmethod
    def set_policy(
        owner_user_id: Optional[int],
        *,
        daily_call_limit: Optional[int] = None,
        daily_input_token_limit: Optional[int] = None,
        daily_output_token_limit: Optional[int] = None,
        monthly_token_limit: Optional[int] = None,
        monthly_cost_limit_usd: Optional[float] = None,
        per_feature_limits: Optional[dict[str, Any]] = None,
        enabled: bool = True,
    ) -> dict[str, Any]:
        import app.database as db

        now_iso = datetime.now(timezone.utc).isoformat()
        with db.SessionLocal() as session:
            query = select(db.AiQuotaPolicyRecord)
            if owner_user_id is None:
                query = query.where(db.AiQuotaPolicyRecord.owner_user_id.is_(None))
            else:
                query = query.where(db.AiQuotaPolicyRecord.owner_user_id == owner_user_id)
            row = session.scalar(query)
            pf_json = (
                json.dumps(per_feature_limits, ensure_ascii=False)
                if per_feature_limits is not None
                else (row.per_feature_limits_json if row is not None else None)
            )
            if row is None:
                row = db.AiQuotaPolicyRecord(
                    owner_user_id=owner_user_id,
                    daily_call_limit=daily_call_limit,
                    daily_input_token_limit=daily_input_token_limit,
                    daily_output_token_limit=daily_output_token_limit,
                    monthly_token_limit=monthly_token_limit,
                    monthly_cost_limit_usd=monthly_cost_limit_usd,
                    per_feature_limits_json=pf_json,
                    enabled=1 if enabled else 0,
                    created_at=now_iso,
                    updated_at=now_iso,
                )
                session.add(row)
            else:
                if daily_call_limit is not None:
                    row.daily_call_limit = daily_call_limit
                if daily_input_token_limit is not None:
                    row.daily_input_token_limit = daily_input_token_limit
                if daily_output_token_limit is not None:
                    row.daily_output_token_limit = daily_output_token_limit
                if monthly_token_limit is not None:
                    row.monthly_token_limit = monthly_token_limit
                if monthly_cost_limit_usd is not None:
                    row.monthly_cost_limit_usd = monthly_cost_limit_usd
                row.per_feature_limits_json = pf_json
                row.enabled = 1 if enabled else 0
                row.updated_at = now_iso
            session.commit()
        return AIQuotaService.get_policy(owner_user_id)

    @staticmethod
    def get_usage(owner_user_id: int) -> dict[str, Any]:
        import app.database as db

        now = datetime.now(timezone.utc)
        day_start = now.replace(hour=0, minute=0, second=0, microsecond=0).isoformat()
        month_start = now.replace(day=1, hour=0, minute=0, second=0, microsecond=0).isoformat()

        empty = {
            "daily_calls": 0,
            "daily_input_tokens": 0,
            "daily_output_tokens": 0,
            "daily_cost_usd": 0.0,
            "monthly_calls": 0,
            "monthly_tokens": 0,
            "monthly_cost_usd": 0.0,
            "daily_by_feature": {},
        }
        try:
            with db.SessionLocal() as session:
                billable_filter = (
                    db.AiUsageTelemetryRecord.owner_user_id == owner_user_id,
                    db.AiUsageTelemetryRecord.cache_hit == 0,
                    db.AiUsageTelemetryRecord.provider.notin_(["local", "none", "cache"]),
                    db.AiUsageTelemetryRecord.status != "quota_exceeded",
                )
                day_row = session.execute(
                    select(
                        func.count(db.AiUsageTelemetryRecord.id),
                        func.coalesce(func.sum(db.AiUsageTelemetryRecord.input_tokens), 0),
                        func.coalesce(func.sum(db.AiUsageTelemetryRecord.output_tokens), 0),
                        func.coalesce(func.sum(db.AiUsageTelemetryRecord.estimated_cost_usd), 0.0),
                    ).where(
                        *billable_filter,
                        db.AiUsageTelemetryRecord.created_at >= day_start,
                    )
                ).one()

                month_row = session.execute(
                    select(
                        func.count(db.AiUsageTelemetryRecord.id),
                        func.coalesce(func.sum(db.AiUsageTelemetryRecord.input_tokens), 0),
                        func.coalesce(func.sum(db.AiUsageTelemetryRecord.output_tokens), 0),
                        func.coalesce(func.sum(db.AiUsageTelemetryRecord.estimated_cost_usd), 0.0),
                    ).where(
                        *billable_filter,
                        db.AiUsageTelemetryRecord.created_at >= month_start,
                    )
                ).one()

                feature_rows = session.execute(
                    select(
                        func.coalesce(
                            db.AiUsageTelemetryRecord.feature,
                            db.AiUsageTelemetryRecord.operation,
                        ),
                        func.count(db.AiUsageTelemetryRecord.id),
                        func.coalesce(func.sum(db.AiUsageTelemetryRecord.input_tokens), 0),
                        func.coalesce(func.sum(db.AiUsageTelemetryRecord.output_tokens), 0),
                    )
                    .where(
                        *billable_filter,
                        db.AiUsageTelemetryRecord.created_at >= day_start,
                    )
                    .group_by(
                        func.coalesce(
                            db.AiUsageTelemetryRecord.feature,
                            db.AiUsageTelemetryRecord.operation,
                        )
                    )
                ).all()

                daily_by_feature = {
                    str(feat or "unknown"): {
                        "calls": int(cnt or 0),
                        "input_tokens": int(in_tok or 0),
                        "output_tokens": int(out_tok or 0),
                    }
                    for feat, cnt, in_tok, out_tok in feature_rows
                }

                return {
                    "daily_calls": int(day_row[0] or 0),
                    "daily_input_tokens": int(day_row[1] or 0),
                    "daily_output_tokens": int(day_row[2] or 0),
                    "daily_cost_usd": round(float(day_row[3] or 0.0), 6),
                    "monthly_calls": int(month_row[0] or 0),
                    "monthly_tokens": int(month_row[1] or 0) + int(month_row[2] or 0),
                    "monthly_cost_usd": round(float(month_row[3] or 0.0), 6),
                    "daily_by_feature": daily_by_feature,
                }
        except OperationalError:
            return empty

    @staticmethod
    def check_quota(
        owner_user_id: int,
        feature: str,
        *,
        estimated_input_tokens: int = 0,
        estimated_output_tokens: int = 0,
    ) -> QuotaDecision:
        policy = AIQuotaService.get_policy(owner_user_id)
        usage = AIQuotaService.get_usage(owner_user_id)

        def _remaining() -> dict[str, Any]:
            def rem(limit: Optional[int], used: int) -> Optional[int]:
                return None if limit is None else max(0, int(limit) - int(used))

            def rem_float(limit: Optional[float], used: float) -> Optional[float]:
                return None if limit is None else round(max(0.0, float(limit) - float(used)), 6)

            return {
                "daily_calls": rem(policy["daily_call_limit"], usage["daily_calls"]),
                "daily_input_tokens": rem(policy["daily_input_token_limit"], usage["daily_input_tokens"]),
                "daily_output_tokens": rem(policy["daily_output_token_limit"], usage["daily_output_tokens"]),
                "monthly_tokens": rem(policy["monthly_token_limit"], usage["monthly_tokens"]),
                "monthly_cost_usd": rem_float(policy["monthly_cost_limit_usd"], usage["monthly_cost_usd"]),
            }

        if not policy.get("enabled", True):
            return QuotaDecision(
                allowed=True,
                reason=None,
                exceeded_metric=None,
                usage=usage,
                policy=policy,
                remaining=_remaining(),
            )

        checks: list[tuple[str, bool, str]] = []
        d_call = policy.get("daily_call_limit")
        if d_call is not None and d_call > 0:
            checks.append(
                (
                    "daily_call_limit",
                    usage["daily_calls"] + 1 <= int(d_call),
                    f"Daily AI call limit reached ({usage['daily_calls']}/{d_call}). Using local deterministic fallback.",
                )
            )
        d_in = policy.get("daily_input_token_limit")
        if d_in is not None and d_in > 0:
            checks.append(
                (
                    "daily_input_token_limit",
                    usage["daily_input_tokens"] + max(0, int(estimated_input_tokens)) <= int(d_in),
                    f"Daily AI input token limit reached ({usage['daily_input_tokens']}/{d_in}). Using local fallback.",
                )
            )
        d_out = policy.get("daily_output_token_limit")
        if d_out is not None and d_out > 0:
            checks.append(
                (
                    "daily_output_token_limit",
                    usage["daily_output_tokens"] < int(d_out),
                    f"Daily AI output token limit reached ({usage['daily_output_tokens']}/{d_out}). Using local fallback.",
                )
            )
        m_tok = policy.get("monthly_token_limit")
        if m_tok is not None and m_tok > 0:
            checks.append(
                (
                    "monthly_token_limit",
                    usage["monthly_tokens"] + max(0, int(estimated_input_tokens)) <= int(m_tok),
                    f"Monthly AI token budget reached ({usage['monthly_tokens']}/{m_tok}). Using local fallback.",
                )
            )
        m_cost = policy.get("monthly_cost_limit_usd")
        if m_cost is not None and m_cost > 0:
            checks.append(
                (
                    "monthly_cost_limit_usd",
                    usage["monthly_cost_usd"] < float(m_cost),
                    f"Monthly AI cost cap reached (${usage['monthly_cost_usd']:.4f}/${float(m_cost):.2f}). Using local fallback.",
                )
            )

        feat_cap = (policy.get("per_feature_limits") or {}).get(feature)
        if isinstance(feat_cap, (int, float)) and feat_cap > 0:
            used_feat = int((usage["daily_by_feature"].get(feature) or {}).get("calls", 0))
            checks.append(
                (
                    f"feature_daily_limit:{feature}",
                    used_feat + 1 <= int(feat_cap),
                    f"Daily AI limit for {feature} reached ({used_feat}/{int(feat_cap)}). Using local fallback.",
                )
            )

        for metric, ok, msg in checks:
            if not ok:
                return QuotaDecision(
                    allowed=False,
                    reason=msg,
                    exceeded_metric=metric,
                    usage=usage,
                    policy=policy,
                    remaining=_remaining(),
                )

        return QuotaDecision(
            allowed=True,
            reason=None,
            exceeded_metric=None,
            usage=usage,
            policy=policy,
            remaining=_remaining(),
        )

    @staticmethod
    def get_status(owner_user_id: int) -> dict[str, Any]:
        decision = AIQuotaService.check_quota(owner_user_id, "ask_synthesis")
        return {
            "owner_user_id": owner_user_id,
            "allowed": decision.allowed,
            "exceeded_metric": decision.exceeded_metric,
            "reason": decision.reason,
            "usage": decision.usage,
            "policy": decision.policy,
            "remaining": decision.remaining,
        }
