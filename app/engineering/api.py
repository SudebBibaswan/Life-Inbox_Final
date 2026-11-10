"""Protected, read-only engineering queries and runtime API catalogue."""
from __future__ import annotations

import ast
import inspect
import json
import os
import threading
import time
from pathlib import Path
from typing import Any, Literal

from fastapi import APIRouter, Depends, HTTPException, Query, Request
from fastapi.responses import HTMLResponse
from fastapi.routing import APIRoute
from pydantic import BaseModel
from pydantic import TypeAdapter
from sqlalchemy import func, select, text

from app.engineering import telemetry as t

router = APIRouter()
ROOT = Path(__file__).resolve().parents[1]
SECTIONS = ["overview", "traffic", "apis", "performance", "logs", "traces", "database", "jobs",
            "ai", "search", "integrity", "security", "infrastructure", "architecture", "slos", "decisions", "configuration"]


def permitted(user):
    grants = t.operator_grants()
    return bool(t.enabled() and user and str(user["id"]) in grants and user.get("auth_provider") in {"password", "google"})


def developer(request: Request):
    if not t.enabled():
        raise HTTPException(404, "Not found")
    from app.auth import optional_current_user, SESSION_COOKIE
    user = optional_current_user(request, request.cookies.get(SESSION_COOKIE))
    if not user:
        raise HTTPException(401, "Authentication required")
    if not permitted(user):
        raise HTTPException(403, "Engineering permission required")
    # Stable operator pseudonym, keyed so sequential user IDs cannot be guessed.
    import hashlib
    import hmac
    from app.config import load_config
    ctx = t.trace_context.get()
    if ctx is not None:
        ctx["actor"] = hmac.new(load_config(strict=False).session_secret.encode(), str(user["id"]).encode(), hashlib.sha256).hexdigest()[:20]
    return user


class Window(BaseModel):
    start: float
    end: float
    retention_hours: float


class Snapshot(BaseModel):
    section: str
    window: Window
    generated_at: float
    coverage: dict[str, Any]
    data: dict[str, Any]


class EventPage(BaseModel):
    events: list[dict[str, Any]]
    next_offset: int | None
    window: Window


def window(hours=72, start=None, end=None):
    now = time.time()
    end = now if end is None else end
    start = max(now-t.retention_hours()*3600, end-hours*3600) if start is None else start
    if not (now-t.retention_hours()*3600-2 <= start < end <= now+2):
        raise HTTPException(422, "Range must be timezone-aware timestamps within retained history and end after start")
    return {"start": start, "end": end, "retention_hours": t.retention_hours()}


def percentile(values, fraction):
    if not values:
        return None
    ordered = sorted(values)
    import math
    return ordered[max(0, math.ceil(len(ordered)*fraction)-1)]


def stats(rows):
    values = [r["duration_ms"] for r in rows if r["duration_ms"] is not None]
    errors = sum(r["status"] in {"error", "timeout"} for r in rows)
    return {"count": len(rows), "errors": errors,
            "error_rate": errors/len(rows) if rows else None,
            "success_rate": (len(rows)-errors)/len(rows) if rows else None,
            "average_ms": sum(values)/len(values) if values else None,
            "p50_ms": percentile(values, .50), "p95_ms": percentile(values, .95),
            "p99_ms": percentile(values, .99), "max_ms": max(values) if values else None}


def serialize(row):
    result = dict(row)
    result["details"] = json.loads(result["details"])
    return result


def load_rows(engine, w, *, kind=None, route=None, method=None, status_code=None, limit=20000):
    q = select(t.events).where(t.events.c.timestamp >= w["start"], t.events.c.timestamp <= w["end"])
    if kind:
        q = q.where(t.events.c.kind == kind)
    if kind == "http":
        q = q.where(~t.events.c.route.startswith("/api/engineering"), t.events.c.route != "/engineering")
    if route:
        q = q.where(t.events.c.route == route)
    if method:
        q = q.where(t.events.c.method == method)
    if status_code:
        q = q.where(t.events.c.status_code == status_code)
    with engine.connect() as conn:
        return [serialize(r) for r in conn.execute(q.order_by(t.events.c.timestamp.desc()).limit(limit+1)).mappings()]


def group(rows, key):
    groups = {}
    for row in rows:
        label = row.get(key) or row["details"].get(key) or "unavailable"
        groups.setdefault(str(label), []).append(row)
    return [{"name": key, **stats(values)} for key, values in groups.items()]


def series(rows, minutes):
    buckets = {}
    size = minutes*60
    for row in rows:
        stamp = int(row["timestamp"]//size)*size
        buckets.setdefault(stamp, []).append(row)
    return [{"timestamp": stamp, "rps": len(values)/size,
             "client_errors": sum(400 <= (r["status_code"] or 0) < 500 for r in values),
             "server_errors": sum((r["status_code"] or 0) >= 500 for r in values),
             **stats(values)} for stamp, values in sorted(buckets.items())]


def insights(rows):
    target = t.number("LIFE_INBOX_ENGINEERING_LATENCY_TARGET_MS", 500, 1)
    result = []
    by_api = {}
    for row in rows:
        by_api.setdefault(f'{row["method"]} {row["route"]}', []).append(row)
    for name, values in by_api.items():
        s = stats(values)
        if s["errors"] or (s["p95_ms"] or 0) > target:
            first, last = min(r["timestamp"] for r in values), max(r["timestamp"] for r in values)
            result.append({"id": name, "severity": "High" if any((r["status_code"] or 0) >= 500 for r in values) else "Medium",
                "problem": "Observed errors" if s["errors"] else "Latency target exceeded", "component": name,
                "first_observed": first, "last_observed": last, "occurrences": s["errors"] or s["count"],
                "impact": f'{s["errors"]} of {s["count"]} requests returned errors. 95% completed within {s["p95_ms"]:.1f} ms.',
                "evidence": s, "hypothesis": "Root cause is not established. Compare internal spans and database/provider failures.",
                "recommended_action": "Open the affected API, inspect failing or slow traces, then compare database and provider timings.",
                "trace_id": max(values, key=lambda r: r["duration_ms"] or 0)["trace_id"], "status": "observed in selected window"})
    return sorted(result, key=lambda x: (x["severity"] != "High", -x["occurrences"]))[:30]


def database_snapshot(db):
    started = time.perf_counter()
    try:
        with db.engine.connect() as conn:
            conn.execute(text("SELECT 1"))
            migration = conn.execute(text("SELECT version_num FROM alembic_version")).scalar() if not db.AUTO_CREATE_TABLES else "test-created schema"
        pool = db.engine.pool
        return {"probe": "reachable", "probe_ms": (time.perf_counter()-started)*1000,
                "engine": db.engine.dialect.name, "migration": migration,
                "pool": {key: getattr(pool, key)() if hasattr(pool, key) else None for key in ("size", "checkedin", "checkedout", "overflow")},
                "unavailable": ["lock wait duration", "deadlocks", "index usage", "connection acquisition wait", "replica health (no replication configured)", "per-table storage sizes"]}
    except Exception as exc:
        return {"probe": "unavailable", "error_type": type(exc).__name__}


def job_snapshot(db):
    # Privileged global operational counts, intentionally no owner IDs, payloads or error text.
    with db.SessionLocal() as session:
        counts = dict(session.execute(select(db.BackgroundJobRecord.status, func.count()).group_by(db.BackgroundJobRecord.status)).all())
        jobs = session.scalars(select(db.BackgroundJobRecord).order_by(db.BackgroundJobRecord.id.desc()).limit(100)).all()
        oldest = session.scalar(select(func.min(db.BackgroundJobRecord.created_at)).where(db.BackgroundJobRecord.status == "pending"))
        return {"counts": counts, "oldest_pending_created_at": oldest, "scope": "current queue snapshot, independent of historical window",
                "jobs": [{k: getattr(j, k) for k in ("id", "job_type", "status", "attempts", "max_attempts", "run_at", "created_at", "completed_at", "locked_at")} for j in jobs],
                "limitations": ["Only ai_analysis is registered in the durable queue by this app.",
                    "Document capture is generally synchronous; reminders use a separate polling worker.",
                    "Existing claim uses select then update; multi-worker atomic claiming is not guaranteed.",
                    "Console is read-only. Existing owner job controls remain in /api/jobs."]}


def architecture():
    return {"nodes": [
        {"id": "browser", "name": "Browser", "purpose": "HTML + vanilla JavaScript/CSS", "code": "app/templates/index.html", "ownership": "session user"},
        {"id": "api", "name": "FastAPI", "purpose": "Routes, validation and session ownership", "code": "app/main.py", "ownership": "owner-scoped product requests"},
        {"id": "services", "name": "Application services", "purpose": "Capture, organize, Ask, integrity and approvals", "code": "app/services/", "ownership": "current owner"},
        {"id": "database", "name": "Relational database", "purpose": "Canonical captures; separate derived tasks, insights, facts", "code": "app/database.py", "ownership": "owner keys / parent ownership"},
        {"id": "ai", "name": "AI adapters", "purpose": "Gemini / OpenAI / Claude, only when configured", "code": "app/llm.py", "ownership": "redacted feature context"},
        {"id": "jobs", "name": "Durable jobs + worker", "purpose": "ai_analysis; retry and dead-letter", "code": "app/services/jobs.py", "ownership": "job owner"},
        {"id": "search", "name": "Local retrieval", "purpose": "TF-IDF, synonyms, optional embedding rerank", "code": "app/retrieval/", "ownership": "owner passages"},
        {"id": "files", "name": "Upload storage", "purpose": "Original PDF, image, voice; optional OCR/transcription", "code": "app/capture/", "ownership": "item owner"},
        {"id": "reminders", "name": "Reminder worker", "purpose": "In-app + optional SMTP; separate from job queue", "code": "app/reminders.py", "ownership": "task owner"},
        {"id": "memory", "name": "Process-local state", "purpose": "Rate limiter, topic cache, connected Gemini keys", "code": "app/auth.py, app/llm.py", "ownership": "owner-keyed where applicable"},
    ], "edges": [["browser", "api"], ["api", "services"], ["services", "database"], ["services", "ai"],
                 ["services", "jobs"], ["jobs", "database"], ["jobs", "ai"], ["services", "search"],
                 ["search", "database"], ["search", "ai"], ["services", "files"], ["reminders", "database"], ["api", "memory"]],
        "limitations": "Single relational database; no configured replicas, external broker, shared cache or vector database. Component health requires observed events, not presence in this map."}


def catalogue(app):
    spec = app.openapi()
    result = []
    for route in app.routes:
        if not isinstance(route, APIRoute):
            continue
        try:
            source = inspect.getsource(route.endpoint)
            tree = ast.parse(source)
            calls = sorted({ast.unparse(n.func) for n in ast.walk(tree) if isinstance(n, ast.Call)})
        except (OSError, TypeError, IndentationError):
            calls = []
        for method in sorted(route.methods):
            contract = spec.get("paths", {}).get(route.path, {}).get(method.lower(), {})
            result.append({"path": route.path, "method": method, "name": route.name,
                "purpose": route.description or route.summary or route.name.replace("_", " "),
                "source": f'{route.endpoint.__module__}.{route.endpoint.__name__}',
                "module": route.path.split("/")[2] if route.path.startswith("/api/") else "pages",
                "contract": contract, "direct_code_calls": calls,
                "request_example": validated_example(route.body_field, spec),
                "response_example": validated_example(route.response_field, spec),
                "authentication": "engineering operator session" if route.path.startswith(("/engineering", "/api/engineering")) else "public authentication/health route" if route.path.startswith(("/api/auth/", "/healthz", "/api/health")) else "owner-scoped; anonymous Local Owner allowed only locally" if route.path.startswith("/api/") else "public page",
                "authorization": "explicit engineering user ID grant; password or Google identity" if route.path.startswith(("/engineering", "/api/engineering")) else "product ownership checks; inspect route source for details",
                "documentation_gap": "Undeclared response schema" if not route.response_model else None,
                "rate_limits": [str(d.call) for d in route.dependant.dependencies if "check" in getattr(d.call, "__name__", "")],
                "database_interactions": "Direct code calls shown; use observed SQL spans for actual execution. No static table claims inferred."})
    return {"routes": result, "schemas": spec.get("components", {}).get("schemas", {}),
            "openapi_version": spec["openapi"], "info": spec["info"],
            "examples_policy": "Schema defaults/examples are contract documentation, never captured traffic. Untyped responses have no guaranteed schema."}


def schema_value(schema, schemas, depth=0):
    if depth > 12:
        return None
    if "$ref" in schema:
        return schema_value(schemas.get(schema["$ref"].split("/")[-1], {}), schemas, depth+1)
    if "default" in schema:
        return schema["default"]
    if "enum" in schema:
        return schema["enum"][0]
    if "const" in schema:
        return schema["const"]
    if "examples" in schema and schema["examples"]:
        return schema["examples"][0]
    for union in ("anyOf", "oneOf", "allOf"):
        if schema.get(union):
            return schema_value(schema[union][0], schemas, depth+1)
    kind = schema.get("type")
    if kind == "object" or "properties" in schema:
        return {k: schema_value(v, schemas, depth+1) for k, v in schema.get("properties", {}).items() if k in schema.get("required", [])}
    if kind == "array":
        return [schema_value(schema.get("items", {}), schemas, depth+1) for _ in range(min(schema.get("minItems", 0), 5))]
    if kind in {"integer", "number"}:
        return max(schema.get("minimum", 0), schema.get("exclusiveMinimum", -1)+1)
    if kind == "boolean":
        return False
    if kind == "null":
        return None
    if schema.get("format") in {"date", "date-time"}:
        return "2026-11-10" if schema["format"] == "date" else "2026-11-10T12:00:00Z"
    return "Example" + "x"*max(0, min(schema.get("minLength", 0), 500)-7)


def validated_example(field, spec):
    if field is None:
        return None
    try:
        adapter = TypeAdapter(field.field_info.annotation)
        schema = adapter.json_schema()
        value = schema_value(schema, {**spec.get("components", {}).get("schemas", {}), **schema.get("$defs", {})})
        parsed = adapter.validate_python(value)
        return {"label": "Schema-derived, validated with Pydantic; not captured traffic", "value": adapter.dump_python(parsed, mode="json")}
    except Exception:
        return None


@router.get("/engineering", response_class=HTMLResponse, include_in_schema=False, dependencies=[Depends(developer)])
def console():
    return HTMLResponse((ROOT/"templates"/"engineering.html").read_text(encoding="utf-8"), headers={"Cache-Control": "no-store"})


@router.get("/api/engineering/catalogue", tags=["Engineering"], dependencies=[Depends(developer)])
def api_catalogue(request: Request) -> dict[str, Any]:
    """Discover all HTTP route methods and reuse their actual OpenAPI contracts. Read-only."""
    return catalogue(request.app)


@router.get("/api/engineering/events", response_model=EventPage, tags=["Engineering"], dependencies=[Depends(developer)])
def event_page(hours: float = Query(72, gt=0, le=720), start: float | None = None, end: float | None = None,
               kind: Literal["http", "span", "database", "transaction", "ai", "operation", "security", "log"] | None = None,
               route: str | None = Query(None, max_length=240), trace_id: str | None = Query(None, pattern=r"^[a-f0-9]{32}$"),
               status: str | None = Query(None, max_length=32), component: str | None = Query(None, max_length=160),
               offset: int = Query(0, ge=0, le=100000), limit: int = Query(100, ge=1, le=200)):
    """Paginated sanitized events, inclusive UTC Unix-time bounds within retention; no private payloads."""
    from app import database as db
    w = window(hours, start, end)
    q = select(t.events).where(t.events.c.timestamp >= w["start"], t.events.c.timestamp <= w["end"])
    for field, value in (("kind", kind), ("route", route), ("trace_id", trace_id), ("status", status), ("component", component)):
        if value is not None:
            q = q.where(getattr(t.events.c, field) == value)
    try:
        with db.engine.connect() as conn:
            rows = [serialize(r) for r in conn.execute(q.order_by(t.events.c.timestamp.desc(), t.events.c.id).offset(offset).limit(limit+1)).mappings()]
        return {"events": rows[:limit], "next_offset": offset+limit if len(rows)>limit else None, "window": w}
    except Exception:
        raise HTTPException(503, "Monitoring storage unavailable") from None


@router.get("/api/engineering/snapshot/{section}", response_model=Snapshot, tags=["Engineering"], dependencies=[Depends(developer)])
def snapshot(section: Literal["overview", "traffic", "performance", "logs", "traces", "database", "jobs", "ai", "search", "integrity", "security", "infrastructure", "architecture", "slos", "decisions", "configuration"],
             hours: float = Query(72, gt=0, le=720), start: float | None = None, end: float | None = None,
             bucket_minutes: int = Query(15, ge=1, le=60, json_schema_extra={"enum": [1, 5, 15, 60]}),
             route: str | None = Query(None, max_length=240), method: str | None = Query(None, pattern="^(GET|POST|PUT|PATCH|DELETE|HEAD|OPTIONS)$"),
             status_code: int | None = Query(None, ge=100, le=599)):
    """Bounded historical operational snapshot. Metrics use at most 20,000 recent events of the section's kind; truncation is explicit."""
    from app import database as db
    if bucket_minutes not in {1, 5, 15, 60}:
        raise HTTPException(422, "bucket_minutes must be 1, 5, 15 or 60")
    w = window(hours, start, end)
    kind = {"database": "database", "ai": "ai", "search": "operation", "integrity": "operation", "security": "security", "logs": "log"}.get(section, "http")
    try:
        rows = load_rows(db.engine, w, kind=kind, route=route, method=method, status_code=status_code)
    except Exception:
        raise HTTPException(503, "Monitoring storage unavailable") from None
    truncated = len(rows)>20000
    rows = rows[:20000]
    if kind == "http":
        rows = [r for r in rows if not (r["route"] or "").startswith(("/api/engineering", "/engineering"))]
    if section == "search":
        rows = [r for r in rows if r["component"].startswith("search")]
    if section == "integrity":
        rows = [r for r in rows if r["component"].startswith("integrity")]
    data = {"summary": stats(rows), "series": series(rows, bucket_minutes), "groups": group(rows, "route" if kind == "http" else "component"),
            "recent": rows[:100], "bucket_minutes": bucket_minutes}
    if kind == "http":
        data.update(by_method=group(rows, "method"), by_status=group(rows, "status_code"))
    if section in {"overview", "performance", "slos"}:
        data["insights"] = insights(rows)
        data["latency_target_ms"] = t.number("LIFE_INBOX_ENGINEERING_LATENCY_TARGET_MS", 500, 1)
        target = t.number("LIFE_INBOX_ENGINEERING_SUCCESS_TARGET", .995, .001, .99999)
        actual = data["summary"]["success_rate"]
        data["slo"] = {"target": target, "actual": actual, "error_budget_fraction": 1-target,
                       "budget_consumed_ratio": (1-actual)/(1-target) if actual is not None else None,
                       "definition": "Observed requests below HTTP 400 / observed requests; includes client errors. Not uptime.",
                       "breach_history": "Use bucket values in this window; persistent incident lifecycle unavailable"}
    if section in {"overview", "database"}:
        data["database"] = database_snapshot(db)
    if section in {"overview", "jobs"}:
        try:
            data["queue"] = job_snapshot(db)
        except Exception:
            data["queue"] = {"status": "unavailable"}
    if section == "database":
        tx = load_rows(db.engine, w, kind="transaction", limit=1000)
        data["transactions"] = group(tx[:1000], "status")
        data["transaction_scope"] = "Latest 1000 DBAPI commit/rollback requests; not confirmed commits. Rollback on read connection close is normal."
        data["by_operation"] = group(rows, "sql_operation")
    if section == "ai":
        data.update(by_model=group(rows, "model"), by_provider=group(rows, "provider"), by_feature=group(rows, "route"))
        priced = [r for r in rows if "estimated_cost_usd" in r["details"]]
        data["usage"] = {"input_tokens": sum(r["details"].get("input_tokens", 0) for r in rows),
                         "output_tokens": sum(r["details"].get("output_tokens", 0) for r in rows),
                         "cached_tokens": sum(r["details"].get("cached_tokens", 0) for r in rows),
                         "calls_with_usage": sum("input_tokens" in r["details"] for r in rows),
                         "estimated_cost_usd": sum(r["details"]["estimated_cost_usd"] for r in priced) if priced else None,
                         "priced_calls": len(priced), "cost_scope": "Configured rates, provider-reported tokens; partial estimate, not billed usage",
                         "retries": sum(r["details"].get("retry_attempt", 0)>0 for r in rows),
                         "limitations": "SDK-internal retries and provider-side billing adjustments are not visible. Claude token usage unavailable."}
    if section == "search":
        measured = [r for r in rows if "result_count" in r["details"]]
        data["empty_result_rate"] = sum(r["details"]["result_count"] == 0 for r in measured)/len(measured) if measured else None
        data["limitations"] = "No precision/recall benchmark inferred. No persistent embedding index; rerank is opt-in."
    if section == "integrity":
        data["outcomes"] = group(rows, "outcome")
        data["limitations"] = ["Versioned notes and source-linked derived records exist; no universal optimistic locking.",
                                "No continuous global consistency scan or write durability guarantee.", "Stale outputs use product fingerprints; no global freshness probe implemented."]
    if section in {"overview", "infrastructure", "configuration"}:
        collector = t._collector
        data["collection"] = collector.state() if collector else {"status": "not running"}
        data["process"] = {"cpu_seconds": time.process_time(), "threads": threading.active_count(),
                           "uptime_seconds": time.time()-collector.started_at if collector else None,
                           "scope": "current worker; CPU is cumulative time, not utilization percent",
                           "unavailable": ["CPU utilization", "memory utilization", "network utilization", "worker saturation", "backup/restore verification"]}
    if section == "architecture":
        data.update(architecture())
    if section == "decisions":
        data["decisions"] = [
            {"id": "ENG-001", "date": "2026-11-10", "status": "accepted in this implementation", "title": "Bounded in-process telemetry, relational storage",
             "context": "Existing modular monolith; no observability backend.", "decision": "Batch metadata into isolated indexed table using a daemon collector.",
             "alternatives": "External collector / monitoring database; synchronous product writes.", "consequences": "No new service; small DB write contention; process crash can lose buffered events.",
             "risk": "Retention is time-bounded, not a fixed disk budget. Dropped telemetry is explicit.", "code": "app/engineering/telemetry.py"},
            {"id": "ENG-002", "date": "2026-11-10", "status": "accepted in this implementation", "title": "Explicit operator grant, strong existing account",
             "context": "Local owner and Dev Login are passwordless.", "decision": "Require configured user ID plus password/Google signed session.",
             "alternatives": "Email allowlist alone; hidden button alone.", "consequences": "Revocation requires environment change; no self-service role assignment.", "risk": "Operators can see global metadata, never private payloads.", "code": "app/engineering/api.py"},
            {"id": "INFERRED-001", "status": "inferred from existing code, not a formal historical ADR", "title": "Modular monolith with relational truth and local retrieval", "code": "app/main.py, app/database.py, app/retrieval/"}]
    if section == "configuration":
        data["configuration"] = {"enabled": t.enabled(), "retention_hours": t.retention_hours(),
            "trace_sample": t.number("LIFE_INBOX_ENGINEERING_TRACE_SAMPLE", .25, 0, 1),
            "latency_target_ms": t.number("LIFE_INBOX_ENGINEERING_LATENCY_TARGET_MS", 500, 1),
            "environment": os.getenv("LIFE_INBOX_ENV", "local"), "api_mode": "read-only",
            "privacy": "No bodies, query strings, headers, cookies, SQL text/parameters, user IDs, prompts or raw exception messages collected"}
    return {"section": section, "window": w, "generated_at": time.time(),
            "coverage": {"event_count": len(rows), "truncated": truncated, "limit": 20000,
                         "earliest_observed": min((r["timestamp"] for r in rows), default=None),
                         "note": "No events means no observations, not zero traffic. Metrics describe collected events only; gaps/drops/restarts limit coverage. Monitoring requests excluded from product traffic."}, "data": data}
