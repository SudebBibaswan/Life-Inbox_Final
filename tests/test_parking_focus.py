import importlib
import sys
from contextlib import ExitStack
from types import SimpleNamespace

import pytest
from fastapi.testclient import TestClient


@pytest.fixture
def app_env(tmp_path, monkeypatch):
    monkeypatch.setenv("DATABASE_URL", f"sqlite:///{tmp_path / 'parking-focus.db'}")
    monkeypatch.setenv("LIFE_INBOX_AUTO_CREATE_TABLES", "1")
    monkeypatch.setenv("LIFE_INBOX_UPLOAD_DIR", str(tmp_path / "uploads"))
    monkeypatch.setenv("LIFE_INBOX_ENV", "local")
    monkeypatch.setenv("LIFE_INBOX_CALENDAR_PROVIDER", "mock")
    monkeypatch.delenv("OPENAI_API_KEY", raising=False)
    for name in ("app.main", "app.database", "app.auth", "app.config", "app.integrations.calendar", "app.retrieval.ask"):
        sys.modules.pop(name, None)
    main = importlib.import_module("app.main")
    database = importlib.import_module("app.database")
    with ExitStack() as stack:
        def make_client():
            return stack.enter_context(TestClient(main.app))
        yield SimpleNamespace(main=main, db=database, make_client=make_client)
    database.engine.dispose()
    for name in ("app.main", "app.database", "app.auth", "app.config", "app.integrations.calendar", "app.retrieval.ask"):
        sys.modules.pop(name, None)


def _login(client, email):
    response = client.post("/api/auth/dev-login", json={"email": email})
    assert response.status_code == 200, response.text


def test_parking_preserves_item_and_is_owner_scoped(app_env):
    client = app_env.make_client()
    _login(client, "parking-a@example.test")
    item = client.post("/api/items", json={"raw_text": "A thought to revisit"}).json()
    parked = client.post(f"/api/items/{item['id']}/park")
    assert parked.status_code == 200
    assert parked.json()["is_parked"] is True
    assert parked.json()["raw_text"] == item["raw_text"]
    assert client.get("/api/items?q=revisit").json()[0]["id"] == item["id"]
    assert client.get("/api/parking-lot?q=revisit").json()[0]["id"] == item["id"]

    _login(client, "parking-b@example.test")
    assert client.get("/api/parking-lot").json() == []
    assert client.post(f"/api/items/{item['id']}/unpark").status_code == 404

    _login(client, "parking-a@example.test")
    unparked = client.post(f"/api/items/{item['id']}/unpark").json()
    assert unparked.get("is_parked", False) is False
    assert unparked["raw_text"] == "A thought to revisit"
    assert client.get("/api/parking-lot").json() == []


def test_focus_session_recovers_transitions_and_stats(app_env):
    client = app_env.make_client()
    _login(client, "focus@example.test")
    started = client.post("/api/focus/sessions", json={"duration_seconds": 900}).json()
    session_id = started["id"]
    assert started["status"] == "running"
    assert client.get("/api/focus").json()["active"]["id"] == session_id
    assert client.post("/api/focus/sessions", json={"duration_seconds": 1500}).status_code == 409
    paused = client.post(f"/api/focus/sessions/{session_id}/pause").json()
    assert paused["status"] == "paused"
    resumed = client.post(f"/api/focus/sessions/{session_id}/resume").json()
    assert resumed["status"] == "running"
    finished = client.post(f"/api/focus/sessions/{session_id}/finish").json()
    assert finished["status"] == "completed"
    assert client.post(f"/api/focus/sessions/{session_id}/finish").json()["status"] == "completed"
    summary = client.get("/api/focus").json()
    assert summary["active"] is None
    assert summary["completed_sessions_today"] == 1
    assert summary["focus_seconds_today"] == finished["elapsed_seconds"]


def test_cancelled_focus_session_is_not_completed_stat(app_env):
    client = app_env.make_client()
    _login(client, "focus-cancel@example.test")
    started = client.post("/api/focus/sessions", json={"duration_seconds": 900}).json()
    cancelled = client.post(f"/api/focus/sessions/{started['id']}/cancel").json()
    assert cancelled["status"] == "cancelled"
    summary = client.get("/api/focus").json()
    assert summary["completed_sessions_today"] == 0
    assert summary["focus_seconds_today"] == 0


def test_focus_task_and_session_are_private_to_their_owner(app_env):
    client = app_env.make_client()
    _login(client, "focus-owner-a@example.test")
    item = client.post("/api/items", json={"raw_text": "Prepare the demo"}).json()
    task = client.post(f"/api/items/{item['id']}/task", json={"text": "Prepare the demo", "priority": "High"}).json()
    started = client.post("/api/focus/sessions", json={"duration_seconds": 900, "task_id": task["id"]}).json()

    _login(client, "focus-owner-b@example.test")
    assert client.get("/api/focus").json()["active"] is None
    assert client.post(f"/api/focus/sessions/{started['id']}/pause").status_code == 404
    assert client.post("/api/focus/sessions", json={"duration_seconds": 900, "task_id": task["id"]}).status_code == 404

    _login(client, "focus-owner-a@example.test")
    assert client.get("/api/focus").json()["active"]["task_id"] == task["id"]
