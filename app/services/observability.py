"""Observability service: structured logging, request correlation tracing, AI cost metrics, and deep health probes."""

from __future__ import annotations

import json
import logging
import os
import time
from contextvars import ContextVar
from datetime import datetime, timezone
from typing import Any, Dict, Optional

from sqlalchemy import func, select, text

from app.database import (
    BackgroundJobRecord,
    SessionLocal,
    engine,
    schema_problem,
)

logger = logging.getLogger("life_inbox.observability")

_current_request_id: ContextVar[str] = ContextVar("life_inbox_request_id", default="system")

SENSITIVE_KEYS = {"password", "token", "raw_text", "secret", "key", "authorization", "api_key"}


def set_request_id(req_id: str) -> None:
    _current_request_id.set(req_id)


def get_request_id() -> str:
    return _current_request_id.get()


def sanitize_data(data: Any) -> Any:
    """Recursively redact sensitive fields from telemetry and structured logs."""
    if isinstance(data, dict):
        sanitized = {}
        for k, v in data.items():
            if any(s in str(k).lower() for s in SENSITIVE_KEYS):
                sanitized[k] = "[REDACTED]"
            else:
                sanitized[k] = sanitize_data(v)
        return sanitized
    if isinstance(data, list):
        return [sanitize_data(x) for x in data]
    return data


def log_structured(level: int, event: str, **kwargs) -> None:
    """Emit a structured log message with correlation ID, avoiding private note data leaks."""
    entry = {
        "timestamp": datetime.now(timezone.utc).isoformat(),
        "request_id": get_request_id(),
        "event": event,
        **sanitize_data(kwargs),
    }
    logger.log(level, json.dumps(entry, default=str))


def check_system_health() -> Dict[str, Any]:
    """Execute deep health checks across database connection, query latency, schema state, and job queues."""
    db_ok = False
    db_latency_ms = 0.0
    db_error = None
    t0 = time.time()

    try:
        with engine.connect() as conn:
            conn.execute(text("SELECT 1"))
        db_ok = True
        db_latency_ms = round((time.time() - t0) * 1000, 2)
    except Exception as exc:
        db_error = str(exc)

    # Job queue health
    job_counts = {"pending": 0, "processing": 0, "failed": 0, "dead_letter": 0}
    try:
        with SessionLocal() as session:
            rows = session.execute(
                select(BackgroundJobRecord.status, func.count(BackgroundJobRecord.id)).group_by(
                    BackgroundJobRecord.status
                )
            ).all()
            for status, count in rows:
                if status in job_counts:
                    job_counts[status] = count
    except Exception:
        pass

    schema_issue = schema_problem()

    overall_status = "healthy"
    if not db_ok or schema_issue:
        overall_status = "degraded" if db_ok else "unhealthy"

    return {
        "status": overall_status,
        "timestamp": datetime.now(timezone.utc).isoformat(),
        "database": {
            "connected": db_ok,
            "latency_ms": db_latency_ms,
            "error": db_error,
        },
        "schema": {
            "status": "up_to_date" if not schema_issue else "out_of_date",
            "message": schema_issue,
        },
        "background_jobs": job_counts,
        "environment": os.getenv("LIFE_INBOX_ENV", "local"),
    }
