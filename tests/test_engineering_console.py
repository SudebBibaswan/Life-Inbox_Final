"""Console boundaries and real collection, isolated from personal inboxes/providers."""
import importlib
import json
import logging
import sys
import time
import uuid

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import create_engine, insert, select, text


@pytest.fixture
def system(tmp_path, monkeypatch):
    monkeypatch.setenv("DATABASE_URL", f"sqlite:///{tmp_path / 'engineering.db'}")
    monkeypatch.setenv("LIFE_INBOX_AUTO_CREATE_TABLES", "1")
    monkeypatch.setenv("LIFE_INBOX_UPLOAD_DIR", str(tmp_path / "uploads"))
    monkeypatch.setenv("LIFE_INBOX_ENV", "local")
    monkeypatch.setenv("LIFE_INBOX_REMINDER_WORKER", "0")
    monkeypatch.setenv("LIFE_INBOX_JOB_WORKER", "0")
    monkeypatch.setenv("LIFE_INBOX_ALLOW_DEV_LOGIN", "1")
    monkeypatch.setenv("LIFE_INBOX_ENGINEERING_CONSOLE_ENABLED", "1")
    monkeypatch.setenv("LIFE_INBOX_ENGINEERING_TRACE_SAMPLE", "1")
    monkeypatch.setenv("LIFE_INBOX_LLM", "")
    monkeypatch.delenv("OPENAI_API_KEY", raising=False)
    monkeypatch.delenv("GEMINI_API_KEY", raising=False)
    for name in list(sys.modules):
        if name == "app" or name.startswith("app."):
            sys.modules.pop(name, None)
    main = importlib.import_module("app.main")
    db = importlib.import_module("app.database")
    auth = importlib.import_module("app.auth")
    t = importlib.import_module("app.engineering.telemetry")
    operator = db.create_password_user(email="operator@example.test", display_name="Operator", password_hash=auth.hash_password("a-long-example-password"))
    ordinary = db.create_password_user(email="ordinary@example.test", display_name="Ordinary", password_hash=auth.hash_password("a-long-example-password"))
    monkeypatch.setenv("LIFE_INBOX_ENGINEERING_USER_IDS", str(operator["id"]))
    with TestClient(main.app, raise_server_exceptions=False) as client:
        yield client, db, auth, t, operator, ordinary
    db.engine.dispose()


def sign_in(system, who=None):
    client, db, auth, t, operator, ordinary = system
    client.cookies.set(auth.SESSION_COOKIE, auth.create_session_token((who or operator)["id"]))
    return client


def flush(system):
    system[3]._collector.flush()


def test_access_requires_actual_session_and_operator_permission(system, monkeypatch):
    client, db, auth, t, operator, ordinary = system
    for path in ("/engineering", "/api/engineering/catalogue", "/api/engineering/events", "/api/engineering/snapshot/overview"):
        assert client.get(path).status_code == 401
        sign_in(system, ordinary)
        assert client.get(path).status_code == 403
        client.cookies.clear()
    sign_in(system)
    assert client.get("/engineering").status_code == 200
    assert client.get("/api/auth/me").json()["engineering_console"] is True
    monkeypatch.setenv("LIFE_INBOX_ENGINEERING_CONSOLE_ENABLED", "0")
    assert client.get("/engineering").status_code == 404
    assert client.get("/api/engineering/events").status_code == 404


def test_dev_local_and_spoofed_identity_cannot_escalate(system, monkeypatch):
    client, db, auth, t, operator, ordinary = system
    dev = db.ensure_user(email="dev@example.test", display_name="Dev", auth_provider="dev")
    monkeypatch.setenv("LIFE_INBOX_ENGINEERING_USER_IDS", str(dev["id"]))
    sign_in(system, dev)
    assert client.get("/engineering").status_code == 403
    client.cookies.clear()
    assert client.get("/api/engineering/events", headers={"X-User-Id": str(operator["id"])}).status_code == 401


def test_http_success_failure_latency_and_correlation(system):
    client = sign_in(system)
    good = client.get("/api/items")
    bad = client.get("/api/items/987654321")
    assert good.status_code == 200
    assert bad.status_code == 404
    flush(system)
    data = client.get("/api/engineering/events?kind=http&route=/api/items/{item_id}").json()
    row = data["events"][0]
    assert row["status_code"] == 404 and row["status"] == "error"
    assert row["request_id"] == bad.headers["x-request-id"]
    assert row["trace_id"] == bad.headers["x-trace-id"]
    assert row["duration_ms"] >= 0
    assert len(row["span_id"]) == 16
    assert "987654321" not in json.dumps(row)
    correlated = client.get(f'/api/engineering/events?trace_id={row["trace_id"]}').json()["events"]
    assert any(r["kind"] == "database" for r in correlated)


def test_enabling_after_startup_starts_one_collector_and_records_traffic(system, monkeypatch):
    client, db, auth, t, operator, ordinary = system
    sign_in(system)
    t.stop(t._collector)
    monkeypatch.setenv("LIFE_INBOX_ENGINEERING_CONSOLE_ENABLED", "0")
    assert client.get("/api/health").status_code == 200
    assert t._collector is None
    monkeypatch.setenv("LIFE_INBOX_ENGINEERING_CONSOLE_ENABLED", "1")
    assert client.get("/api/health").status_code == 200
    collector = t._collector
    assert collector is not None and collector.thread.is_alive()
    assert client.get("/api/health").status_code == 200
    assert t._collector is collector
    collector.flush()
    result = client.get("/api/engineering/snapshot/overview").json()["data"]
    assert result["summary"]["count"] >= 2
    assert result["collection"]["written_events"] > 0
    assert result["collection"]["dropped_events"] == 0


def test_headers_query_and_payload_never_stored(system):
    client = sign_in(system)
    sentinel = "PRIVATE_SENTINEL_8930"
    client.get("/api/items?q="+sentinel, headers={"Authorization": "Bearer "+sentinel, "X-Request-ID": sentinel, "X-API-Key": sentinel})
    client.post("/api/items", json={"raw_text": sentinel+" test capture"})
    flush(system)
    with system[1].engine.connect() as conn:
        rows = conn.execute(select(system[3].events)).mappings().all()
    assert sentinel not in json.dumps([dict(r) for r in rows])


def event_row(timestamp=None, **changes):
    row = dict(id=uuid.uuid4().hex, timestamp=timestamp or time.time(), kind="http", component="http.server",
               request_id=uuid.uuid4().hex, trace_id=uuid.uuid4().hex, span_id=None, parent_span_id=None,
               duration_ms=100, status="success", route="/test", method="GET", status_code=200, details="{}")
    row.update(changes)
    return row


def test_exact_aggregation_filters_and_buckets(system):
    client, db, auth, t, operator, ordinary = system
    sign_in(system)
    now = time.time()
    rows = [event_row(now-10, duration_ms=10), event_row(now-9, duration_ms=20),
            event_row(now-8, duration_ms=100, status="error", status_code=500),
            event_row(now-4000, duration_ms=999)]
    with db.engine.begin() as conn:
        conn.execute(insert(t.events), rows)
    response = client.get("/api/engineering/snapshot/traffic?hours=1&route=/test&bucket_minutes=60")
    assert response.status_code == 200, response.text
    data = response.json()["data"]
    assert data["summary"]["count"] == 3
    assert data["summary"]["p50_ms"] == 20
    assert data["summary"]["p95_ms"] == 100
    assert data["summary"]["error_rate"] == pytest.approx(1/3)
    assert sum(b["server_errors"] for b in data["series"]) == 1
    assert sum(b["count"] for b in data["series"]) == 3
    only_errors = client.get("/api/engineering/snapshot/traffic?route=/test&status_code=500").json()["data"]
    assert only_errors["summary"]["count"] == 1
    assert client.get(f"/api/engineering/events?start={now-80*3600}&end={now}").status_code == 422
    assert client.get("/api/engineering/snapshot/does-not-exist").status_code == 422


def test_retention_preserves_72_hours_and_product_data(system):
    client, db, auth, t, operator, ordinary = system
    now = time.time()
    with db.engine.begin() as conn:
        conn.execute(insert(t.events), [event_row(now-71.9*3600), event_row(now-72.1*3600),
                                      event_row(now-96*3600, kind="security", route="/engineering")])
        t._collector.cleanup(conn, now)
    with db.engine.connect() as conn:
        rows = conn.execute(select(t.events).where(t.events.c.route=="/test")).mappings().all()
        assert len(rows) == 1
        assert conn.execute(select(t.events.c.id).where(t.events.c.kind=="security")).first() is not None
        assert conn.execute(text("SELECT COUNT(*) FROM users")).scalar() >= 3


def test_bounded_queue_and_storage_failure_are_nonfatal(system):
    client, db, auth, t, operator, ordinary = system
    failed_engine = create_engine("sqlite://")
    collector = t.Collector(failed_engine, capacity=1)
    collector.enqueue(event_row())
    collector.enqueue(event_row())
    assert collector.dropped == 1
    collector.flush()  # missing table
    assert collector.failures == 1 and collector.dropped == 2
    failed_engine.dispose()


def test_capture_survives_monitoring_storage_loss(system):
    client, db, auth, t, operator, ordinary = system
    sign_in(system)
    with db.engine.begin() as conn:
        conn.execute(text("DROP TABLE engineering_events"))
    result = client.post("/api/items", json={"raw_text": "This is an isolated engineering failure test note"})
    assert result.status_code == 200, result.text
    flush(system)
    assert t._collector.failures > 0
    assert client.get("/api/engineering/events").status_code == 503
    assert client.get("/api/items/"+str(result.json()["id"])).status_code == 200


def test_api_catalogue_discovery_contracts_and_validated_samples(system):
    from fastapi.routing import APIRoute
    client = sign_in(system)
    data = client.get("/api/engineering/catalogue").json()
    expected = {(r.path, method) for r in client.app.routes if isinstance(r, APIRoute) for method in r.methods}
    assert {(r["path"], r["method"]) for r in data["routes"]} == expected
    endpoint = next(r for r in data["routes"] if r["path"] == "/api/notes" and r["method"] == "POST")
    assert "requestBody" in endpoint["contract"]
    from app.schemas import NoteCreate
    assert NoteCreate.model_validate(endpoint["request_example"]["value"])
    assert "schemas" in data
    assert all("captured" in r["request_example"]["label"] for r in data["routes"] if r["request_example"])


def test_provider_reported_tokens_and_configurable_cost(system, monkeypatch):
    client, db, auth, t, operator, ordinary = system
    monkeypatch.setenv("LIFE_INBOX_ENGINEERING_PRICING_JSON", json.dumps({"version": "operator-2026-11", "models": {"test-model": {"input_per_million": 1, "output_per_million": 2, "cached_input_per_million": .5}}}))
    with t.provider_call("gemini", "test-model") as usage:
        usage.update(input_tokens=1000, output_tokens=100, cached_tokens=100)
    with pytest.raises(TimeoutError):
        with t.provider_call("gemini", "test-model", retry_attempt=1):
            raise TimeoutError("secret prompt must not be stored")
    flush(system)
    client = sign_in(system)
    data = client.get("/api/engineering/snapshot/ai").json()["data"]
    assert data["summary"]["count"] == 2
    assert data["summary"]["errors"] == 1
    assert data["usage"]["input_tokens"] == 1000
    assert data["usage"]["estimated_cost_usd"] == pytest.approx(.00115)
    assert data["usage"]["retries"] == 1
    assert "secret prompt" not in json.dumps(data)
    assert t.pricing("unknown", 1000, 50) == (None, None)


def test_gemini_actual_attempts_include_usage_and_failures(system, monkeypatch):
    from app import llm
    from types import SimpleNamespace
    calls = iter([
        SimpleNamespace(status_code=503, ok=False, json=lambda:{"error": {"status":"UNAVAILABLE"}}),
        SimpleNamespace(status_code=200, ok=True, json=lambda:{"usageMetadata":{"promptTokenCount":17,"candidatesTokenCount":5},"candidates":[{"content":{"parts":[{"text":"Ready"}]}}]})
    ])
    monkeypatch.setattr("requests.post", lambda *a, **kw:next(calls))
    monkeypatch.setattr(llm.time, "sleep", lambda _:None)
    assert llm._gemini_generate("secret", "private", model="test-model") == "Ready"
    flush(system)
    client=sign_in(system)
    data=client.get("/api/engineering/snapshot/ai").json()["data"]
    assert data["summary"]["count"]==2 and data["summary"]["errors"]==1
    assert data["usage"]["input_tokens"]==17


def test_database_queries_transactions_and_failures_recorded(system):
    client, db, auth, t, operator, ordinary = system
    with db.engine.begin() as conn:
        conn.execute(text("SELECT 1"))
    with pytest.raises(Exception):
        with db.engine.begin() as conn:
            conn.execute(text("SELECT * FROM nonexistent_private_table"))
    flush(system)
    client = sign_in(system)
    rows = client.get("/api/engineering/events?kind=database").json()["events"]
    assert any(r["status"] == "success" and r["duration_ms"] >= 0 for r in rows)
    assert any(r["status"] == "error" for r in rows)
    assert "nonexistent_private_table" not in json.dumps(rows)
    tx = client.get("/api/engineering/events?kind=transaction").json()["events"]
    assert {r["status"] for r in tx} >= {"commit_requested", "rollback_requested"}


def test_search_integrity_and_job_lifecycle(system):
    client, db, auth, t, operator, ordinary = system
    from app.services.jobs import JobService
    db.set_current_owner_id(operator["id"])
    job = JobService.enqueue("ai_analysis", {"private_payload": "never display"}, owner_user_id=operator["id"])
    claimed = JobService.claim_job("test-worker")
    assert claimed["id"] == job["id"]
    JobService.fail_job(job["id"], "secret error", base_backoff=0)
    claimed = JobService.claim_job("test-worker")
    JobService.complete_job(job["id"])
    db.set_current_owner_id(None)
    sign_in(system)
    assert client.get("/api/search?q=example").status_code == 200
    flush(system)
    data = client.get("/api/engineering/snapshot/jobs").json()["data"]["queue"]
    assert data["counts"]["completed"] == 1
    assert data["jobs"][0]["attempts"] == 2
    assert "private_payload" not in json.dumps(data)
    assert "secret error" not in json.dumps(data)
    history = client.get("/api/engineering/events?kind=operation").json()["events"]
    assert {r["component"] for r in history} >= {"jobs.enqueue", "jobs.claim", "jobs.complete", "jobs.fail_or_retry", "search.passages"}


def test_logs_are_metadata_only_and_privileged_access_audited(system):
    client = sign_in(system)
    logging.getLogger("app.test").error("PRIVATE SECRET password=do-not-store")
    client.get("/engineering")
    flush(system)
    logs = client.get("/api/engineering/events?kind=log").json()["events"]
    assert any(r["component"]=="app.test" for r in logs)
    assert "PRIVATE SECRET" not in json.dumps(logs)
    access = client.get("/api/engineering/events?kind=security").json()["events"]
    assert any(r["route"] == "/engineering" for r in access)


@pytest.mark.parametrize("section", ["overview","traffic","performance","logs","traces","database","jobs","ai","search","integrity","security","infrastructure","architecture","slos","decisions","configuration"])
def test_every_console_section_returns_real_or_explicit_unavailable_data(system, section):
    client=sign_in(system)
    result=client.get("/api/engineering/snapshot/"+section)
    assert result.status_code==200, result.text
    assert result.json()["coverage"]["note"].startswith("No events means no observations")


def test_monitoring_endpoints_have_no_write_operations(system):
    from fastapi.routing import APIRoute
    client=sign_in(system)
    assert all(route.methods=={"GET"} for route in client.app.routes if isinstance(route, APIRoute) and route.path.startswith("/api/engineering"))
