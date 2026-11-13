import importlib
import sys
from contextlib import ExitStack

import pytest
from fastapi.testclient import TestClient


MODULES = ("app.main", "app.database", "app.auth", "app.config", "app.demo_workspace")


@pytest.fixture()
def demo_app(tmp_path, monkeypatch):
    monkeypatch.setenv("DATABASE_URL", f"sqlite:///{tmp_path / 'demo.db'}")
    monkeypatch.setenv("LIFE_INBOX_AUTO_CREATE_TABLES", "1")
    monkeypatch.setenv("LIFE_INBOX_ENV", "local")
    monkeypatch.setenv("LIFE_INBOX_ALLOW_DEV_LOGIN", "true")
    monkeypatch.setenv("LIFE_INBOX_ENABLE_DEMO_TOOLS", "true")
    monkeypatch.setenv("LIFE_INBOX_TIMEZONE", "Asia/Kolkata")
    for name in MODULES:
        sys.modules.pop(name, None)
    main = importlib.import_module("app.main")
    database = importlib.import_module("app.database")
    with ExitStack() as stack:
        yield main, database, stack.enter_context(TestClient(main.app))
    database.engine.dispose()
    for name in MODULES:
        sys.modules.pop(name, None)


def _login(client, email):
    assert client.post("/api/auth/dev-login", json={"email": email}).status_code == 200


def test_demo_tools_are_hidden_when_disabled(demo_app, monkeypatch):
    _main, _database, client = demo_app
    monkeypatch.setenv("LIFE_INBOX_ENABLE_DEMO_TOOLS", "false")
    assert client.get("/api/demo-workspace").status_code == 404


def test_demo_workspace_is_idempotent_and_preserves_personal_records(demo_app):
    _main, _database, client = demo_app
    _login(client, "demo-owner@example.com")
    personal = client.post("/api/items", json={"raw_text": "My personal note must remain"}).json()
    headers = {"X-Life-Inbox-Demo": "1"}

    loaded = client.post("/api/demo-workspace/load", headers=headers)
    assert loaded.status_code == 200
    assert loaded.json()["items"] >= 55
    assert loaded.json()["tasks"] == 30
    again = client.post("/api/demo-workspace/load", headers=headers).json()
    assert again["already_loaded"] is True
    assert client.get(f"/api/items/{personal['id']}").status_code == 200

    removed = client.delete("/api/demo-workspace", headers=headers)
    assert removed.status_code == 200 and removed.json()["removed"] is True
    assert client.get(f"/api/items/{personal['id']}").status_code == 200
    assert client.get("/api/tasks?status=all").json() == []


def test_demo_workspace_never_claims_or_deletes_matching_personal_topics(demo_app):
    _main, database, client = demo_app
    _login(client, "demo-owner@example.com")
    owner_id = client.get("/api/auth/me").json()["id"]
    from app.database import TopicRecord
    from datetime import datetime, timezone
    with database.SessionLocal() as session:
        personal_topic = TopicRecord(
            name="Travel", description="Personal topic", owner_user_id=owner_id,
            created_at=datetime.now(timezone.utc).isoformat(),
            updated_at=datetime.now(timezone.utc).isoformat(), archived=0,
        )
        session.add(personal_topic)
        session.commit()
        personal_topic_id = personal_topic.id
    headers = {"X-Life-Inbox-Demo": "1"}
    assert client.post("/api/demo-workspace/load", headers=headers).status_code == 200
    assert client.delete("/api/demo-workspace", headers=headers).status_code == 200
    with database.SessionLocal() as session:
        assert session.get(TopicRecord, personal_topic_id) is not None


def test_demo_workspace_stays_with_its_owner(demo_app):
    _main, _database, client_a = demo_app
    _login(client_a, "alpha-demo@example.com")
    headers = {"X-Life-Inbox-Demo": "1"}
    assert client_a.post("/api/demo-workspace/load", headers=headers).status_code == 200

    with TestClient(_main.app) as client_b:
        _login(client_b, "beta-demo@example.com")
        assert client_b.get("/api/demo-workspace").json()["loaded"] is False
        assert client_b.get("/api/items?limit=200").json() == []
        assert client_b.delete("/api/demo-workspace", headers=headers).json()["removed"] is False

    assert client_a.get("/api/demo-workspace").json()["loaded"] is True


def test_lite_demo_is_small_but_still_shows_every_feature(demo_app):
    _main, _database, client = demo_app
    _login(client, "lite-owner@example.com")
    personal = client.post("/api/items", json={"raw_text": "My personal note must remain"}).json()
    headers = {"X-Life-Inbox-Demo": "1"}

    loaded = client.post("/api/demo-workspace/load?size=lite", headers=headers).json()
    assert loaded["items"] <= 30 and loaded["tasks"] <= 15
    assert loaded["topics"] >= 8 and loaded["parked"] >= 1 and loaded["relations"] >= 1 and loaded["focus_sessions"] >= 1

    counts = client.get("/api/briefing").json()["counts"]
    assert counts["overdue"] >= 1 and counts["today"] >= 1 and counts["upcoming"] >= 1 and counts["unscheduled"] >= 1
    statuses = {task["status"] for task in client.get("/api/tasks?status=all").json()}
    assert {"open", "completed"} <= statuses

    # Switching back to the full showcase replaces only demo rows.
    full = client.post("/api/demo-workspace/refresh?size=full", headers=headers).json()
    assert full["items"] >= 55 and full["tasks"] == 30
    assert client.get(f"/api/items/{personal['id']}").status_code == 200


def test_password_account_can_load_the_lite_showcase_without_demo_tools(demo_app, monkeypatch):
    """The live site has demo tools off; Settings' showcase button still fills the signed-in account."""
    _main, _database, client = demo_app
    monkeypatch.setenv("LIFE_INBOX_ENABLE_DEMO_TOOLS", "false")
    assert client.post("/api/auth/register", json={"email": "showcase@example.com", "password": "showcase-pass-123"}).status_code == 200
    loaded = client.post("/api/demo-profiles/showcase?confirm=LOAD%20FEATURE%20SHOWCASE&size=lite")
    assert loaded.status_code == 200, loaded.text
    assert loaded.json()["items"] <= 30 and loaded.json()["tasks"] <= 15
    counts = client.get("/api/briefing").json()["counts"]
    assert counts["overdue"] >= 1 and counts["today"] >= 1 and counts["upcoming"] >= 1
    assert client.post("/api/demo-profiles/showcase?confirm=wrong&size=lite").status_code == 422
