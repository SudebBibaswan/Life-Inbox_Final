"""Overview (Home) reads the same tasks as the Calendar and the Tasks page, in a sensible order, with a smarter nudge."""

import importlib
import sys
from datetime import date, timedelta

import pytest
from fastapi.testclient import TestClient

_MODULES = ("app.main", "app.database", "app.auth", "app.config", "app.integrations.calendar", "app.retrieval.ask")


@pytest.fixture()
def env(tmp_path, monkeypatch):
    monkeypatch.setenv("DATABASE_URL", f"sqlite:///{tmp_path / 'home.db'}")
    monkeypatch.setenv("LIFE_INBOX_AUTO_CREATE_TABLES", "1")
    monkeypatch.setenv("LIFE_INBOX_UPLOAD_DIR", str(tmp_path / "uploads"))
    monkeypatch.setenv("LIFE_INBOX_ENV", "local")
    monkeypatch.setenv("LIFE_INBOX_CALENDAR_PROVIDER", "mock")
    monkeypatch.delenv("OPENAI_API_KEY", raising=False)
    for name in _MODULES:
        sys.modules.pop(name, None)
    main = importlib.import_module("app.main")
    database = importlib.import_module("app.database")
    with TestClient(main.app) as client:
        yield client
    database.engine.dispose()
    for name in _MODULES:
        sys.modules.pop(name, None)


def _in(days):
    return (date.today() + timedelta(days=days)).isoformat()


def _make(client, text, days, **extra):
    response = client.post("/api/tasks", json={"text": text, "due_on": _in(days), **extra})
    assert response.status_code == 201, response.text
    return response.json()


def test_home_tasks_carry_the_calendar_fields(env):
    _make(env, "Dentist", 3, start_time="09:30", end_time="10:15", category="Health", due_end_on=_in(4))
    task = env.get("/api/home/workload").json()["tasks"][0]
    assert (task["start_time"], task["end_time"], task["category"], task["due_end_on"]) == ("09:30", "10:15", "Health", _in(4))


def test_coming_up_is_in_date_then_time_order_not_creation_order(env):
    _make(env, "Later", 9)
    _make(env, "Soon, afternoon", 4, start_time="15:00")
    _make(env, "Soon, morning", 4, start_time="08:00")
    _make(env, "Soonest", 3)
    upcoming = env.get("/api/home/workload").json()["attention"]["upcoming"]
    assert [t["text"] for t in upcoming] == ["Soonest", "Soon, morning", "Soon, afternoon", "Later"]


def test_the_nudge_names_the_busiest_day_and_counts_multi_day_tasks(env):
    for name in ("One", "Two"):
        _make(env, name, 5)
    _make(env, "Trip", 4, due_end_on=_in(6))            # covers days 4, 5 and 6
    briefing = env.get("/api/home/workload").json()["briefing"]
    assert briefing["busiest_day"]["date"] == _in(5) and briefing["busiest_day"]["count"] == 3
    assert "Busiest day ahead" in briefing["summary"] and "3 tasks" in briefing["summary"]


def test_a_quiet_week_has_no_busiest_day(env):
    _make(env, "A", 3)
    _make(env, "B", 4)
    briefing = env.get("/api/home/workload").json()["briefing"]
    assert briefing["busiest_day"] is None and "Busiest" not in briefing["summary"]


def test_daily_briefing_is_data_backed_and_excludes_completed_tasks(env):
    overdue = _make(env, "Finish proposal", -1, priority="High")
    _make(env, "Prepare agenda", 0)
    completed = _make(env, "Already done", 0)
    assert env.post(f"/api/tasks/{completed['id']}/complete").status_code == 200

    briefing = env.get("/api/home/workload").json()["briefing"]
    assert briefing["counts"]["overdue"] == 1
    assert briefing["counts"]["today"] == 1
    assert "Already done" not in briefing["summary"]
    assert briefing["focus_suggestion"]["task_id"] == overdue["id"]
    assert briefing["focus_suggestion"]["kind"] == "deterministic_suggestion"


def test_empty_daily_briefing_has_no_invented_focus_or_relationships(env):
    briefing = env.get("/api/home/workload").json()["briefing"]
    assert briefing["focus_suggestion"] is None
    assert briefing["relationships"] == {"pending_commitments": [], "follow_ups": [], "blockers": []}
    assert briefing["summary"] == "No dated open tasks or recorded follow-ups today."


def test_overview_never_shows_another_persons_tasks(env):
    def login(email):
        assert env.post("/api/auth/dev-login", json={"email": email}).status_code == 200

    login("alice@example.com")
    _make(env, "ALICE-ONLY", 3, category="Secret")
    login("bob@example.com")
    home = env.get("/api/home/workload").json()
    assert home["tasks"] == [] and home["attention"]["upcoming"] == []


def test_a_task_found_by_organize_lands_on_tasks_calendar_and_overview_once_accepted(env):
    assert env.post("/api/notes", json={"text": "Renew the car insurance by tomorrow. It is urgent."}).status_code in (200, 201)
    env.post("/api/analyze", json={"only_new": False})
    proposals = env.get("/api/proposals").json()
    assert proposals, "Organize should have found a task in that note"
    # Waiting for a yes: not on any task screen yet.
    assert env.get("/api/tasks?status=open").json() == []
    assert env.get("/api/home/workload").json()["attention"]["today"] == []
    first = proposals[0]["tasks"][0]            # proposals come grouped by the note they were found in
    accepted = env.post("/api/proposals/accept", json={"task_ids": [first["id"]]})
    assert accepted.status_code == 200, accepted.text
    task_id = accepted.json()[0]["id"]
    # Now the same record shows up everywhere.
    assert [t["id"] for t in env.get("/api/tasks?status=open").json()] == [task_id]
    home = env.get("/api/home/workload").json()
    assert [t["id"] for t in home["tasks"] if t["status"] == "open"] == [task_id]
    if accepted.json()[0]["due_on"]:
        day = accepted.json()[0]["due_on"]
        assert task_id in [t["id"] for t in env.get("/api/tasks/calendar", params={"start": day, "end": day}).json()["tasks"]]
    # Completing it from the Tasks side is seen by Overview.
    assert env.post(f"/api/tasks/{task_id}/complete").status_code == 200
    assert [t["status"] for t in env.get("/api/home/workload").json()["tasks"]] == ["completed"]
