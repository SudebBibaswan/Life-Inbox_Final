"""Calendar tasks: the same task records as the Tasks page, with scheduling fields, per-owner."""

import importlib
import sys

import pytest
from fastapi.testclient import TestClient

_MODULES = ("app.main", "app.database", "app.auth", "app.config", "app.integrations.calendar", "app.retrieval.ask")


@pytest.fixture()
def env(tmp_path, monkeypatch):
    monkeypatch.setenv("DATABASE_URL", f"sqlite:///{tmp_path / 'cal.db'}")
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


def _calendar(client, start="2026-11-01", end="2026-11-30"):
    response = client.get("/api/tasks/calendar", params={"start": start, "end": end})
    assert response.status_code == 200, response.text
    return response.json()


def test_calendar_task_is_the_same_record_as_the_tasks_page(env):
    made = env.post("/api/tasks", json={"text": "Dentist", "due_on": "2026-11-12", "start_time": "09:30",
                                        "end_time": "10:15", "priority": "High", "category": "Health"})
    assert made.status_code == 201, made.text
    task = made.json()
    assert (task["due_on"], task["start_time"], task["category"], task["priority"]) == ("2026-11-12", "09:30", "Health", "High")
    # It is listed by the existing Tasks API, and by the calendar range query.
    assert [t["id"] for t in env.get("/api/tasks?status=all").json()] == [task["id"]]
    assert [t["id"] for t in _calendar(env)["tasks"]] == [task["id"]]
    assert _calendar(env)["categories"] == ["Health"]


def test_edit_complete_reopen_and_delete_show_everywhere(env):
    task = env.post("/api/tasks", json={"text": "Write report", "due_on": "2026-11-05"}).json()
    moved = env.patch(f"/api/tasks/{task['id']}", json={"due_on": "2026-11-20", "priority": "Low", "text": "Write the report"})
    assert moved.status_code == 200, moved.text
    assert moved.json()["timing_confirmed"] is True
    assert _calendar(env, "2026-11-01", "2026-11-10")["tasks"] == []
    on_20th = _calendar(env, "2026-11-15", "2026-11-25")["tasks"]
    assert [(t["text"], t["priority"]) for t in on_20th] == [("Write the report", "Low")]

    assert env.post(f"/api/tasks/{task['id']}/complete").status_code == 200
    assert _calendar(env)["tasks"][0]["status"] == "completed"
    assert env.get("/api/tasks?status=completed").json()[0]["id"] == task["id"]
    assert env.post(f"/api/tasks/{task['id']}/reopen").json()["status"] == "open"

    assert env.delete(f"/api/tasks/{task['id']}").json() == {"deleted": task["id"]}
    assert _calendar(env)["tasks"] == []
    assert env.get("/api/tasks?status=all").json() == []
    assert env.delete(f"/api/tasks/{task['id']}").status_code == 404


def test_multi_day_task_appears_in_every_range_it_touches(env):
    env.post("/api/tasks", json={"text": "Trip", "due_on": "2026-11-28", "due_end_on": "2026-12-02"})
    assert len(_calendar(env, "2026-11-01", "2026-11-29")["tasks"]) == 1
    assert len(_calendar(env, "2026-12-01", "2026-12-31")["tasks"]) == 1   # starts before, ends inside
    assert _calendar(env, "2026-12-03", "2026-12-31")["tasks"] == []
    assert _calendar(env, "2026-10-01", "2026-11-27")["tasks"] == []


def test_undated_tasks_stay_off_the_calendar_and_a_blank_day_clears_the_schedule(env):
    env.post("/api/tasks", json={"text": "Someday"})
    assert _calendar(env)["tasks"] == []
    task = env.post("/api/tasks", json={"text": "Timed", "due_on": "2026-11-03", "start_time": "08:00", "end_time": "09:00"}).json()
    cleared = env.patch(f"/api/tasks/{task['id']}", json={"due_on": None}).json()
    assert (cleared["due_on"], cleared["start_time"], cleared["end_time"]) == (None, None, None)


@pytest.mark.parametrize("body", [
    {"text": "x", "start_time": "09:00"},                                          # time without a day
    {"text": "x", "due_on": "2026-11-03", "end_time": "10:00"},                    # end without start
    {"text": "x", "due_on": "2026-11-03", "start_time": "10:00", "end_time": "09:00"},
    {"text": "x", "due_on": "2026-11-03", "due_end_on": "2026-11-02"},
    {"text": "x", "due_on": "2026-13-45"},
    {"text": "x", "due_on": "2026-11-03", "start_time": "25:00"},
    {"text": "   "},
])
def test_invalid_schedules_are_rejected(env, body):
    assert env.post("/api/tasks", json=body).status_code == 422
    assert env.get("/api/tasks?status=all").json() == []


def test_update_rejects_empty_and_unknown_changes(env):
    task = env.post("/api/tasks", json={"text": "A", "due_on": "2026-11-03"}).json()
    assert env.patch(f"/api/tasks/{task['id']}", json={}).status_code == 422
    assert env.patch(f"/api/tasks/{task['id']}", json={"text": "  "}).status_code == 422
    assert env.patch("/api/tasks/9999", json={"text": "B"}).status_code == 404
    assert env.get("/api/tasks?status=all").json()[0]["text"] == "A"


def test_calendar_range_is_validated(env):
    assert env.get("/api/tasks/calendar", params={"start": "2026-11-30", "end": "2026-11-01"}).status_code == 422
    assert env.get("/api/tasks/calendar", params={"start": "2026-02-30", "end": "2026-03-01"}).status_code == 422
    assert env.get("/api/tasks/calendar", params={"start": "2020-01-01", "end": "2026-01-01"}).status_code == 422


def test_calendar_tasks_are_private_to_their_owner(env):
    def login(email):
        response = env.post("/api/auth/dev-login", json={"email": email})
        assert response.status_code == 200, response.text

    login("alice@example.com")
    task = env.post("/api/tasks", json={"text": "ALICE-ONLY", "due_on": "2026-11-12", "category": "Secret"}).json()
    login("bob@example.com")
    assert _calendar(env)["tasks"] == []
    assert _calendar(env)["categories"] == []
    assert env.patch(f"/api/tasks/{task['id']}", json={"text": "hijack"}).status_code == 404
    assert env.delete(f"/api/tasks/{task['id']}").status_code == 404
    assert env.post(f"/api/tasks/{task['id']}/complete").status_code == 404
    login("alice@example.com")
    survivor = _calendar(env)["tasks"][0]
    assert (survivor["text"], survivor["status"]) == ("ALICE-ONLY", "open")
