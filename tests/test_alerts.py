"""The navbar's notifications: reminders that went off, overdue and due-today tasks, tasks Organize
found, heads-ups. Read state sticks, finished tasks drop out, and nobody sees anyone else's."""

import importlib
import sys
from datetime import datetime, timedelta, timezone

import pytest
from fastapi.testclient import TestClient

_MODULES = ("app.main", "app.database", "app.auth", "app.config", "app.assistant", "app.reminders", "app.retrieval.ask")


@pytest.fixture()
def client(tmp_path, monkeypatch):
    monkeypatch.setenv("DATABASE_URL", f"sqlite:///{tmp_path / 'alerts.db'}")
    monkeypatch.setenv("LIFE_INBOX_AUTO_CREATE_TABLES", "1")
    monkeypatch.setenv("LIFE_INBOX_UPLOAD_DIR", str(tmp_path / "uploads"))
    monkeypatch.setenv("LIFE_INBOX_REMINDER_WORKER", "0")
    monkeypatch.delenv("OPENAI_API_KEY", raising=False)
    for name in _MODULES:
        sys.modules.pop(name, None)
    main = importlib.import_module("app.main")
    database = importlib.import_module("app.database")
    with TestClient(main.app) as test_client:
        yield test_client
    database.engine.dispose()
    for name in _MODULES:
        sys.modules.pop(name, None)


def capture_task(client, text, **task):
    note = client.post("/api/items", json={"raw_text": text}).json()
    return client.post(f"/api/items/{note['id']}/task", json=task).json()


def test_alerts_show_what_needs_you_and_read_state_sticks(client):
    from app.attention.dates import today_in_configured_tz

    today = today_in_configured_tz()
    client.post("/api/auth/dev-login", json={"email": "alice-alerts@example.com"})
    late = capture_task(client, "ALICE_LATE pay the electricity bill", due_on=(today - timedelta(days=2)).isoformat())
    due = capture_task(client, "ALICE_TODAY call the bank", due_on=today.isoformat())
    rang = capture_task(client, "ALICE_RANG take a pill",
                        reminder_at=(datetime.now(timezone.utc) - timedelta(minutes=10)).isoformat())
    capture_task(client, "ALICE_LATER renew passport", reminder_at=(datetime.now(timezone.utc) + timedelta(days=1)).isoformat())
    client.post("/api/items", json={"raw_text": "Renew car insurance before Friday. Send reimbursement documents."})
    client.post("/api/analyze")  # Organize proposes the tasks in that note

    feed = client.get("/api/alerts").json()
    kinds = {a["kind"]: a for a in feed["items"]}
    assert kinds["reminder"]["task_id"] == rang["id"]  # only the reminder that already went off
    assert kinds["overdue"]["task_id"] == late["id"] and kinds["overdue"]["detail"] == "Overdue by 2 days"
    assert kinds["today"]["task_id"] == due["id"]
    assert kinds["proposal"]["title"].startswith("2 tasks found") and kinds["proposal"]["go"] == "organize"
    assert "ALICE_LATER" not in str(feed)
    assert feed["unread"] == len(feed["items"])
    assert [a["kind"] for a in feed["items"]][:3] == ["reminder", "overdue", "today"]  # most urgent first

    one = client.post("/api/alerts/read", json={"keys": [kinds["today"]["key"]]}).json()
    assert one["unread"] == feed["unread"] - 1
    assert next(a for a in one["items"] if a["kind"] == "today")["read"]

    client.post(f"/api/tasks/{late['id']}/complete")  # done: its alert goes away
    assert all(a.get("task_id") != late["id"] for a in client.get("/api/alerts").json()["items"])

    everything = client.post("/api/alerts/read", json={"all": True}).json()
    assert everything["unread"] == 0
    assert client.get("/api/alerts").json()["unread"] == 0  # read stays read

    client.post("/api/auth/dev-login", json={"email": "bob-alerts@example.com"})
    bob = client.get("/api/alerts").json()
    assert bob == {"items": [], "unread": 0} and "ALICE" not in str(bob)
    marked = client.post("/api/alerts/read", json={"keys": [kinds["reminder"]["key"]]}).json()
    assert marked == {"items": [], "unread": 0}

    client.post("/api/auth/dev-login", json={"email": "alice-alerts@example.com"})
    assert client.get("/api/alerts").json()["unread"] == 0  # Bob's call changed nothing of Alice's


def test_alerts_respect_the_heads_up_switch(client):
    client.post("/api/auth/dev-login", json={"email": "carol-alerts@example.com"})
    # heads-ups are off until the person turns them on
    assert client.get("/api/heads-up").json()["paused"] is True
    client.put("/api/notifications", json={"heads_up": True})
    note = client.post("/api/items", json={"raw_text": "Rahul hasn't confirmed the dates for the Jaipur trip yet."}).json()
    from app import database as db

    with db.SessionLocal() as session:
        session.get(db.InboxItemRecord, note["id"]).created_at = (datetime.now(timezone.utc) - timedelta(days=4)).isoformat()
        session.commit()
    heads = [a for a in client.get("/api/alerts").json()["items"] if a["kind"] == "heads-up"]
    assert heads and heads[0]["title"] == "Waiting on Rahul" and heads[0]["detail"] == "Waiting 4 days"
    client.put("/api/notifications", json={"heads_up": False})
    assert not any(a["kind"] == "heads-up" for a in client.get("/api/alerts").json()["items"])
