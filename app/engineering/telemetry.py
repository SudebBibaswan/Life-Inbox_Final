"""Bounded, best-effort operational collection; no request bodies or SQL values."""
from __future__ import annotations

import functools
import json
import logging
import math
import os
import queue
import random
import re
import threading
import time
import uuid
from pathlib import Path
from contextlib import contextmanager
from contextvars import ContextVar
from datetime import datetime, timezone

from sqlalchemy import Column, Float, Index, Integer, MetaData, String, Table, Text, delete, event, insert

metadata = MetaData()
events = Table(
    "engineering_events", metadata,
    Column("id", String(32), primary_key=True),
    Column("timestamp", Float, nullable=False),
    Column("kind", String(32), nullable=False),
    Column("component", String(160), nullable=False),
    Column("request_id", String(32)), Column("trace_id", String(32)),
    Column("span_id", String(16)), Column("parent_span_id", String(16)),
    Column("duration_ms", Float), Column("status", String(32)),
    Column("route", String(240)), Column("method", String(12)),
    Column("status_code", Integer), Column("details", Text, nullable=False),
    Index("ix_engineering_time", "timestamp"),
    Index("ix_engineering_kind_time", "kind", "timestamp"),
    Index("ix_engineering_trace", "trace_id", "timestamp"),
    Index("ix_engineering_route_time", "route", "timestamp"),
)
trace_context = ContextVar("engineering_trace", default=None)
span_context = ContextVar("engineering_span", default=None)
_muted = ContextVar("engineering_muted", default=False)
_collector = None
_collector_lock = threading.Lock()


def local_settings():
    """Explicit local setup survives restarting Uvicorn from a different terminal."""
    if os.getenv("LIFE_INBOX_ENV", "local") != "local":
        return {}
    try:
        path = Path(__file__).resolve().parents[2] / "data" / "engineering-local.json"
        value = json.loads(path.read_text(encoding="utf-8"))
        return value if isinstance(value, dict) else {}
    except (OSError, ValueError):
        return {}


def enabled():
    configured = os.getenv("LIFE_INBOX_ENGINEERING_CONSOLE_ENABLED")
    if configured is not None:
        return configured.strip().lower() in {"1", "true", "yes"}
    return local_settings().get("enabled") is True


def operator_grants():
    configured = os.getenv("LIFE_INBOX_ENGINEERING_USER_IDS")
    if configured is not None:
        return {x.strip() for x in configured.split(",") if x.strip()}
    return {str(x) for x in local_settings().get("user_ids", []) if isinstance(x, int)}


def number(name, default, minimum=0, maximum=1e9):
    try:
        value = float(os.getenv(name, str(default)))
        return min(maximum, max(minimum, value)) if math.isfinite(value) else default
    except ValueError:
        return default


def retention_hours():
    return number("LIFE_INBOX_ENGINEERING_RETENTION_HOURS", 72, 72, 720)


# Only allow metadata with known operational meaning. Untrusted arbitrary strings,
# exceptions, header values, prompts, queries and document text never enter storage.
_NUMERIC = {"input_tokens", "output_tokens", "cached_tokens", "total_tokens", "retry_attempt",
            "request_bytes", "response_bytes", "result_count", "candidate_count", "job_id",
            "attempts", "max_attempts", "estimated_cost_usd", "filter_count", "rate_limit",
            "budget_allocated", "budget_trimmed", "queue_wait_ms", "cache_hit",
            "cpu_seconds", "threads", "uptime_seconds", "rss_bytes", "disk_free_bytes"}
_LABELS = {"provider", "model", "operation", "outcome", "error_type", "sql_operation", "actor",
           "token_source", "pricing_version", "environment", "level", "code_location", "job_type",
           "ai_feature", "decision_route", "request_type", "error_code", "fallback_used"}


def safe_details(values):
    result = {}
    for key, value in values.items():
        if key in _NUMERIC and isinstance(value, (int, float)) and math.isfinite(value):
            result[key] = value
        elif key in _LABELS and isinstance(value, str) and re.fullmatch(r"[\w .:/{}()-]{1,160}", value):
            result[key] = value
    return result


def emit(kind, component, *, duration_ms=None, status=None, **details):
    """Never raise into product code. Collection is off unless explicitly enabled."""
    try:
        collector = _collector
        if not collector or not enabled() or _muted.get():
            return
        ctx = trace_context.get() or {}
        collector.enqueue(dict(
            id=uuid.uuid4().hex, timestamp=time.time(), kind=kind, component=component[:160],
            request_id=ctx.get("request_id"), trace_id=ctx.get("trace_id"),
            span_id=details.pop("span_id", None), parent_span_id=details.pop("parent_span_id", span_context.get()),
            duration_ms=duration_ms, status=status,
            route=ctx.get("route") or getattr((ctx.get("scope") or {}).get("route"), "path", None), method=ctx.get("method"),
            status_code=details.pop("status_code", None),
            details=json.dumps(safe_details({**details, **({"actor": ctx["actor"]} if kind == "security" and ctx.get("actor") else {})}), separators=(",", ":")),
        ))
    except Exception:
        # Collection must never become a product dependency.
        pass


@contextmanager
def span(component, **details):
    ctx = trace_context.get() or {}
    if not ctx.get("sampled"):
        yield
        return
    parent = span_context.get()
    sid = uuid.uuid4().hex[:16]
    token = span_context.set(sid)
    start = time.perf_counter()
    status = "success"
    try:
        yield
    except Exception as exc:
        status = "error"
        details["error_type"] = type(exc).__name__
        raise
    finally:
        span_context.reset(token)
        emit("span", component, duration_ms=(time.perf_counter()-start)*1000,
             status=status, span_id=sid, parent_span_id=parent, **details)


def observed(component):
    """Measure existing synchronous service methods without recording their inputs."""
    def decorate(fn):
        @functools.wraps(fn)
        def wrapped(*args, **kwargs):
            start = time.perf_counter()
            try:
                with span(component):
                    result = fn(*args, **kwargs)
                info = {}
                if component.startswith("search"):
                    info["result_count"] = len(result) if isinstance(result, list) else result.get("total", 0)
                    info["filter_count"] = sum(kwargs.get(k) is not None for k in ("item_type", "created_after", "created_before", "item_id"))
                elif component.startswith("integrity.duplicate"):
                    info["outcome"] = "duplicate" if result.get("is_duplicate") else "clear"
                elif component.startswith("integrity.idempotency"):
                    info["outcome"] = "replay" if result else "miss"
                elif component.startswith("jobs") and isinstance(result, dict):
                    info.update({k: result[k] for k in ("id", "attempts", "job_type") if k in result})
                    if "id" in info:
                        info["job_id"] = info.pop("id")
                emit("operation", component, duration_ms=(time.perf_counter()-start)*1000, status="success", **info)
                return result
            except Exception as exc:
                emit("operation", component, duration_ms=(time.perf_counter()-start)*1000,
                     status="error", error_type=type(exc).__name__)
                raise
        return wrapped
    return decorate


class Collector:
    def __init__(self, engine, capacity=4096):
        self.engine = engine
        self.buffer = queue.Queue(maxsize=capacity)
        self.stop_event = threading.Event()
        self.thread = threading.Thread(target=self._loop, name="engineering-writer", daemon=True)
        self.flush_lock = threading.Lock()
        self.started_at = time.time()
        self.dropped = self.failures = self.written = self.cleanup_deleted = 0
        self.last_success = self.last_cleanup = None
        self.last_flush_ms = None

    def enqueue(self, row):
        try:
            self.buffer.put_nowait(row)
        except queue.Full:
            self.dropped += 1

    def start(self):
        self.thread.start()
        return self

    def stop(self):
        self.stop_event.set()
        self.thread.join(timeout=3)

    def cleanup(self, connection, now):
        # Delete in bounded indexed batches; never touch product tables.
        from sqlalchemy import and_, or_
        audit_hours = number("LIFE_INBOX_ENGINEERING_AUDIT_HOURS", 720, retention_hours(), 8760)
        old = events.select().with_only_columns(events.c.id).where(or_(
            and_(events.c.kind != "security", events.c.timestamp < now-retention_hours()*3600),
            and_(events.c.kind == "security", events.c.timestamp < now-audit_hours*3600))).limit(2000)
        result = connection.execute(delete(events).where(events.c.id.in_(old)))
        self.cleanup_deleted += result.rowcount or 0
        self.last_cleanup = now

    def flush(self):
        if not self.flush_lock.acquire(blocking=False):
            return
        token = _muted.set(True)
        batch = []
        started = time.perf_counter()
        try:
            for _ in range(256):
                try:
                    batch.append(self.buffer.get_nowait())
                except queue.Empty:
                    break
            now = time.time()
            if batch or not self.last_cleanup or now-self.last_cleanup > 60:
                with self.engine.begin() as connection:
                    if batch:
                        connection.execute(insert(events), batch)
                    if not self.last_cleanup or now-self.last_cleanup > 60:
                        self.cleanup(connection, now)
                self.written += len(batch)
                self.last_success = now
                self.last_flush_ms = (time.perf_counter()-started)*1000
        except Exception:
            self.failures += 1
            self.dropped += len(batch)
        finally:
            _muted.reset(token)
            self.flush_lock.release()

    def _loop(self):
        while not self.stop_event.wait(0.5):
            self.flush()
        self.flush()

    def state(self):
        return {"buffer_depth": self.buffer.qsize(), "capacity": self.buffer.maxsize,
                "dropped_events": self.dropped, "ingestion_failures": self.failures,
                "written_events": self.written, "last_success": self.last_success,
                "last_flush_ms": self.last_flush_ms, "last_cleanup": self.last_cleanup,
                "cleanup_deleted": self.cleanup_deleted, "started_at": self.started_at,
                "scope": "current process; other workers have independent buffers"}


def start(engine):
    global _collector
    if not enabled():
        return _collector
    with _collector_lock:
        if _collector is None:
            collector = Collector(engine).start()
            collector.log_handler = SafeLogHandler(level=logging.WARNING)
            logging.getLogger().addHandler(collector.log_handler)
            _collector = collector
    return _collector


def stop(collector):
    global _collector
    if collector:
        collector.stop()
        handler = getattr(collector, "log_handler", None)
        if handler:
            logging.getLogger().removeHandler(handler)
    if _collector is collector:
        _collector = None


class SafeLogHandler(logging.Handler):
    """Persist severity, logger and exception class only, never formatted messages."""
    def emit(self, record):
        if not record.name.startswith("app.") and not record.name.startswith("life_inbox."):
            return
        details = {"level": record.levelname}
        if record.exc_info and record.exc_info[0]:
            details["error_type"] = record.exc_info[0].__name__
        details["code_location"] = f"{os.path.basename(record.pathname)}:{record.lineno}"
        emit("log", record.name, status="error" if record.levelno >= logging.ERROR else "info", **details)


class RequestTelemetry:
    """Outermost ASGI middleware measures full response, including error responses."""
    def __init__(self, app):
        self.app = app

    async def __call__(self, scope, receive, send):
        if scope["type"] != "http" or not enabled():
            return await self.app(scope, receive, send)
        # Local setup can enable the console after the server's lifespan started.
        # Start collection on the next real request, without requiring a restart.
        if _collector is None:
            try:
                from app import database as db
                start(db.engine)
            except Exception:
                pass  # Monitoring startup must never block product traffic.
        rid, tid, sid = uuid.uuid4().hex, uuid.uuid4().hex, uuid.uuid4().hex[:16]
        sampled = random.random() < number("LIFE_INBOX_ENGINEERING_TRACE_SAMPLE", 0.25, 0, 1)
        ctx = {"request_id": rid, "trace_id": tid, "sampled": sampled, "method": scope["method"], "scope": scope}
        token = trace_context.set(ctx)
        span_token = span_context.set(sid)
        mute_token = _muted.set(scope["path"].startswith(("/api/engineering", "/engineering")))
        start_time = time.perf_counter()
        status_code, received, sent, error = 500, 0, 0, None
        async def wrapped_receive():
            nonlocal received
            message = await receive()
            received += len(message.get("body", b""))
            return message
        async def wrapped_send(message):
            nonlocal status_code, sent
            if message["type"] == "http.response.start":
                status_code = message["status"]
                headers = [(k, v) for k, v in message.get("headers", []) if k.lower() not in {b"x-request-id", b"x-trace-id"}]
                message["headers"] = headers + [(b"x-request-id", rid.encode()), (b"x-trace-id", tid.encode())]
            sent += len(message.get("body", b""))
            await send(message)
        try:
            await self.app(scope, wrapped_receive, wrapped_send)
        except Exception as exc:
            error = type(exc).__name__
            raise
        finally:
            _muted.reset(mute_token)
            route = getattr(scope.get("route"), "path", None)
            # No raw URL paths, query strings, IDs, client IPs or user content.
            ctx["route"] = route or "unmatched"
            # Exclude static assets; retain monitoring requests but separate in queries.
            if not scope["path"].startswith("/static/"):
                emit("http", "http.server", duration_ms=(time.perf_counter()-start_time)*1000,
                     status="error" if error or status_code >= 400 else "success", status_code=status_code,
                     span_id=sid, request_bytes=received, response_bytes=sent,
                     error_type=error or ("HTTPServerError" if status_code >= 500 else "HTTPClientError" if status_code >= 400 else "none"))
                if error or status_code >= 400:
                    emit("log", "http.server", status="error", status_code=status_code,
                         error_type=error or ("HTTPServerError" if status_code >= 500 else "HTTPClientError"),
                         level="ERROR" if status_code >= 500 else "WARNING")
                if status_code in {401, 403, 422, 429} or scope["path"].startswith(("/engineering", "/api/engineering")):
                    emit("security", "security.access", status=str(status_code), status_code=status_code)
            span_context.reset(span_token)
            trace_context.reset(token)


def instrument_database(engine):
    """Observe statements and DBAPI transactions. Never record SQL or bind values."""
    @event.listens_for(engine, "before_cursor_execute")
    def before(conn, cursor, statement, parameters, context, executemany):
        context._engineering_start = time.perf_counter()
        word = statement.lstrip().split(None, 1)[0].upper() if statement.strip() else "OTHER"
        context._engineering_operation = word if word in {"SELECT", "INSERT", "UPDATE", "DELETE", "PRAGMA"} else "OTHER"

    @event.listens_for(engine, "after_cursor_execute")
    def after(conn, cursor, statement, parameters, context, executemany):
        emit("database", "database.query", duration_ms=(time.perf_counter()-context._engineering_start)*1000,
             status="success", sql_operation=context._engineering_operation)

    @event.listens_for(engine, "handle_error")
    def failed(ctx):
        emit("database", "database.query", status="error", error_type=type(ctx.original_exception).__name__)

    @event.listens_for(engine, "begin")
    def begin(conn):
        conn.info["engineering_tx_start"] = time.perf_counter()

    def end(conn, outcome):
        beginning = conn.info.pop("engineering_tx_start", None)
        emit("transaction", "database.transaction", status=outcome,
             duration_ms=(time.perf_counter()-beginning)*1000 if beginning is not None else None)
    event.listen(engine, "commit", lambda conn: end(conn, "commit_requested"))
    event.listen(engine, "rollback", lambda conn: end(conn, "rollback_requested"))
    # Engine commit events precede DBAPI commit: label honestly, not confirmed durability.


def pricing(model, input_tokens, output_tokens, cached_tokens=0):
    """No guessed provider rates. Unknown/missing pricing or tokens means unavailable."""
    try:
        table = json.loads(os.getenv("LIFE_INBOX_ENGINEERING_PRICING_JSON", "{}"))
        version = table["version"]
        rates = table["models"][model]
        if input_tokens is None or output_tokens is None or not isinstance(version, str):
            return None, None
        cost = (max(0, input_tokens-cached_tokens)*float(rates["input_per_million"])
                + output_tokens*float(rates["output_per_million"])
                + cached_tokens*float(rates.get("cached_input_per_million", rates["input_per_million"])))/1e6
        return (cost, version) if math.isfinite(cost) and cost >= 0 else (None, None)
    except (ValueError, KeyError, TypeError):
        return None, None


import contextvars

_ACTIVE_PROVIDER_CAPTURE: contextvars.ContextVar[list[dict] | None] = contextvars.ContextVar(
    "engineering_provider_capture",
    default=None,
)


@contextmanager
def provider_call(provider, model, operation="completion", retry_attempt=0):
    """One record per real provider attempt, with actual response usage when supplied."""
    usage = {}
    start_time = time.perf_counter()
    state, error = "success", None
    try:
        with span("ai.provider"):
            yield usage
    except Exception as exc:
        state = "timeout" if "timeout" in type(exc).__name__.lower() else "error"
        error = type(exc).__name__
        usage["rate_limit"] = int(getattr(exc, "status_code", None) == 429)
        raise
    finally:
        if usage.get("outcome") == "provider_http_error":
            state = "error"
        cost, version = pricing(model, usage.get("input_tokens"), usage.get("output_tokens"), usage.get("cached_tokens", 0))
        capture_buf = _ACTIVE_PROVIDER_CAPTURE.get()
        if capture_buf is not None:
            capture_buf.append(
                {
                    "provider": provider,
                    "model": model,
                    "operation": operation,
                    "retry_attempt": retry_attempt,
                    "outcome": state,
                    "cost": cost,
                    "usage": dict(usage),
                }
            )
        emit("ai", "ai.provider", duration_ms=(time.perf_counter()-start_time)*1000,
             status=state, provider=provider, model=model, operation=operation,
             retry_attempt=retry_attempt, error_type=error, token_source="provider" if "input_tokens" in usage else "unavailable",
             pricing_version=version, estimated_cost_usd=cost, **usage)
