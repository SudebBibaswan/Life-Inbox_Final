"""Filters, export, weekly summary, revisit, topic suggestions, reminders and scoped Ask."""

import importlib
import sys
from datetime import date, datetime, timedelta, timezone

import pytest
from fastapi.testclient import TestClient

from app.retrieval.timeparse import parse_time_window

_MODULES = ("app.main", "app.database", "app.auth", "app.config", "app.integrations.calendar")


@pytest.fixture()
def env(tmp_path, monkeypatch):
    monkeypatch.setenv("DATABASE_URL", f"sqlite:///{tmp_path / 'features.db'}")
    monkeypatch.setenv("LIFE_INBOX_AUTO_CREATE_TABLES", "1")
    monkeypatch.setenv("LIFE_INBOX_UPLOAD_DIR", str(tmp_path / "uploads"))
    monkeypatch.delenv("OPENAI_API_KEY", raising=False)
    for name in _MODULES:
        sys.modules.pop(name, None)
    main = importlib.import_module("app.main")
    database = importlib.import_module("app.database")
    with TestClient(main.app) as client:
        yield client, database
    database.engine.dispose()
    for name in _MODULES:
        sys.modules.pop(name, None)


def _age(database, item_id: int, days: int) -> None:
    """Make an item look `days` days old."""
    old = (datetime.now(timezone.utc) - timedelta(days=days)).isoformat()
    with database.SessionLocal() as session:
        record = session.get(database.InboxItemRecord, item_id)
        record.created_at = old
        session.commit()


def test_items_can_be_filtered_by_pin_and_date(env):
    client, database = env
    old = client.post("/api/items", json={"raw_text": "Old note"}).json()
    new = client.post("/api/items", json={"raw_text": "New note"}).json()
    _age(database, old["id"], 40)
    client.post(f"/api/items/{new['id']}/pin")

    pinned = client.get("/api/items?pinned=true").json()
    assert [i["id"] for i in pinned] == [new["id"]]
    assert [i["id"] for i in client.get("/api/items?pinned=false").json()] == [old["id"]]

    cutoff = (date.today() - timedelta(days=10)).isoformat()
    assert [i["id"] for i in client.get(f"/api/items?created_after={cutoff}").json()] == [new["id"]]
    assert [i["id"] for i in client.get(f"/api/items?created_before={cutoff}").json()] == [old["id"]]
    assert client.get("/api/items?created_after=nonsense").status_code == 422


def test_export_returns_json_and_markdown(env):
    client, _ = env
    client.post("/api/items", json={"raw_text": "Buy milk tomorrow"})
    as_json = client.get("/api/export")
    assert as_json.status_code == 200
    assert "attachment" in as_json.headers["content-disposition"]
    assert as_json.json()["items"][0]["raw_text"] == "Buy milk tomorrow"
    as_md = client.get("/api/export?format=markdown")
    assert as_md.status_code == 200
    assert "Buy milk tomorrow" in as_md.text and as_md.text.startswith("# Life Inbox export")
    assert client.get("/api/export?format=xml").status_code == 422


def test_weekly_summary_counts_recent_work(env):
    client, database = env
    first = client.post("/api/items", json={"raw_text": "This week note"}).json()
    old = client.post("/api/items", json={"raw_text": "Ancient note"}).json()
    _age(database, old["id"], 30)
    data = client.get("/api/weekly").json()
    assert data["saved"] == 1
    assert data["highlights"][0]["id"] == first["id"]
    assert "You saved 1 item" in data["summary"]


def test_dormant_notes_can_be_kept_and_pinned_ones_are_skipped(env):
    client, database = env
    stale = client.post("/api/items", json={"raw_text": "Stale note"}).json()
    pinned = client.post("/api/items", json={"raw_text": "Pinned stale"}).json()
    fresh = client.post("/api/items", json={"raw_text": "Fresh note"}).json()
    _age(database, stale["id"], 45)
    _age(database, pinned["id"], 45)
    client.post(f"/api/items/{pinned['id']}/pin")

    assert [i["id"] for i in client.get("/api/revisit?days=30").json()] == [stale["id"]]
    assert client.post(f"/api/items/{stale['id']}/keep").status_code == 200
    assert client.get("/api/revisit?days=30").json() == []
    assert fresh["id"] not in [i["id"] for i in client.get("/api/revisit?days=30").json()]
    assert client.post("/api/items/999/keep").status_code == 404


def test_topic_suggestions_need_a_word_in_several_items(env):
    client, _ = env
    for text in ("Plan the gardening beds", "Gardening tools list", "Order gardening soil", "Random other thing"):
        client.post("/api/items", json={"raw_text": text})
    names = [s["name"] for s in client.get("/api/topics/suggestions").json()]
    assert "Gardening" in names
    client.post("/api/topics", json={"name": "Gardening"})
    assert "Gardening" not in [s["name"] for s in client.get("/api/topics/suggestions").json()]


def test_a_reminder_can_be_set_and_cleared(env):
    client, _ = env
    client.post("/api/items", json={"raw_text": "Call CA tomorrow about the advance tax calculation."})
    client.post("/api/analyze")
    task = client.get("/api/tasks").json()[0]
    when = "2030-01-02T09:30:00"
    assert client.post(f"/api/tasks/{task['id']}/reminder", json={"reminder_at": when}).json()["reminder_at"] == when
    cleared = client.delete(f"/api/tasks/{task['id']}/reminder")
    assert cleared.status_code == 200 and cleared.json()["reminder_at"] is None
    assert client.delete("/api/tasks/999/reminder").status_code == 404


def test_ask_can_be_scoped_to_one_item_and_reads_time_phrases(env):
    client, database = env
    a = client.post("/api/items", json={"raw_text": "Car insurance renewal premium is due on Nov 15."}).json()
    b = client.post("/api/items", json={"raw_text": "Health insurance renewal options for parents."}).json()
    scoped = client.post("/api/ask", json={"question": "insurance renewal", "item_id": b["id"]}).json()
    assert scoped["scoped_item_id"] == b["id"]
    assert {c["item_id"] for c in scoped["citations"]} == {b["id"]}
    assert all(c["created_at"] for c in scoped["citations"])

    _age(database, a["id"], 400)
    assert client.post("/api/ask", json={"question": "insurance renewal last year"}).json()["time_window"]["label"] == "last year"
    recent = client.post("/api/ask", json={"question": "insurance renewal in the last 7 days"}).json()
    assert {c["item_id"] for c in recent["citations"]} == {b["id"]}


@pytest.mark.parametrize(
    ("question", "label"),
    [
        ("what did I plan yesterday", "yesterday"),
        ("notes from last week", "last week"),
        ("ideas from last month", "last month"),
        ("in the last 10 days", "the last 10 days"),
        ("what did I save in October", "October 2026"),
    ],
)
def test_time_phrases(question, label):
    window = parse_time_window(question, today=date(2026, 10, 30))
    assert window is not None and window.label == label
    assert window.after < window.before


def test_due_words_are_not_dates():
    assert parse_time_window("what is due today", today=date(2026, 10, 30)) is None
    assert parse_time_window("renew the car insurance", today=date(2026, 10, 30)) is None


def test_share_page_and_manifest_are_served(env):
    client, _ = env
    page = client.get("/share?title=Hi&text=Hello")
    assert page.status_code == 200 and "Saving" in page.text
    manifest = client.get("/manifest.webmanifest")
    assert manifest.status_code == 200
    assert manifest.headers["content-type"].startswith("application/manifest+json")
    assert manifest.json()["share_target"]["action"] == "/share"
