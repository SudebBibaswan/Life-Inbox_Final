"""Outdated plans, Today heads-ups with evidence, and the knowledge graph."""

import importlib
import sys
from datetime import date

import pytest
from fastapi.testclient import TestClient

from app.attention.graph import build_graph
from app.attention.headsup import build_heads_up
from tests.analysis_helpers import analyze_and_add

_MODULES = ("app.main", "app.database", "app.auth", "app.config", "app.assistant", "app.retrieval.ask")


@pytest.fixture()
def client(tmp_path, monkeypatch):
    monkeypatch.setenv("DATABASE_URL", f"sqlite:///{tmp_path / 'today.db'}")
    monkeypatch.setenv("LIFE_INBOX_AUTO_CREATE_TABLES", "1")
    monkeypatch.setenv("LIFE_INBOX_UPLOAD_DIR", str(tmp_path / "uploads"))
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


PLAN = "Planning the Jaipur trip with Rahul for December. Book train tickets and check hotels near Hawa Mahal."


# ---- P6: outdated ----------------------------------------------------------------------------

def test_a_cancel_note_marks_the_older_plan_outdated(client):
    plan = client.post("/api/items", json={"raw_text": PLAN}).json()
    other = client.post("/api/items", json={"raw_text": "Buy milk and eggs"}).json()
    cancel = client.post("/api/items", json={"raw_text": "The Jaipur trip is cancelled."}).json()

    marked = client.get(f"/api/items/{plan['id']}").json()
    assert marked["outdated"]["by_item_id"] == cancel["id"]
    assert "outdated" not in client.get(f"/api/items/{other['id']}").json()
    assert "outdated" not in cancel

    ask = client.post("/api/ask", json={"question": "What is the plan for the Jaipur trip?"}).json()
    assert ask["outdated_notice"]


def test_back_on_undoes_the_mark_and_deleting_the_cancel_note_does_too(client):
    plan = client.post("/api/items", json={"raw_text": PLAN}).json()
    cancel = client.post("/api/items", json={"raw_text": "Jaipur trip with Rahul called off"}).json()
    assert client.get(f"/api/items/{plan['id']}").json()["outdated"]

    assert "outdated" not in client.post(f"/api/items/{plan['id']}/back-on").json()

    again = client.post("/api/items", json={"raw_text": "Rahul says the Jaipur trip is cancelled again"}).json()
    assert client.get(f"/api/items/{plan['id']}").json()["outdated"]["by_item_id"] == again["id"]
    client.delete(f"/api/items/{again['id']}")
    assert "outdated" not in client.get(f"/api/items/{plan['id']}").json()
    assert client.get(f"/api/items/{cancel['id']}").status_code == 200


def test_ordinary_notes_are_never_marked(client):
    first = client.post("/api/items", json={"raw_text": "Jaipur trip packing list"}).json()
    client.post("/api/items", json={"raw_text": "Jaipur trip: hotel booked near Hawa Mahal"})
    client.post("/api/items", json={"raw_text": "Cancelled my gym membership"})
    assert "outdated" not in client.get(f"/api/items/{first['id']}").json()


def test_outdated_plans_leave_today(client):
    plan = client.post("/api/items", json={"raw_text": "Book Jaipur train tickets tomorrow for the trip with Rahul"}).json()
    analyze_and_add(client)
    tasks = client.get("/api/tasks").json()
    assert any(plan["id"] in t["source_item_ids"] for t in tasks)
    client.post("/api/items", json={"raw_text": "The Jaipur trip with Rahul is cancelled"})
    board = client.get("/api/attention").json()
    live = board["today"] + board["upcoming"] + board["overdue"] + board["unscheduled"]
    assert all(plan["id"] not in t["source_item_ids"] for t in live)
    assert any(plan["id"] in t["source_item_ids"] for t in board["outdated"])


# ---- P9 / T17 / P10: heads-ups --------------------------------------------------------------

TODAY = date(2026, 11, 2)


def _task(i, text, due=None, sources=(), status="open", priority="Medium"):
    return {"id": i, "text": text, "due_on": due, "source_item_ids": list(sources), "status": status,
            "priority": priority, "snoozed_until": None}


def _item(i, text, created="2026-11-01T09:00:00+00:00", **extra):
    return {"id": i, "title": None, "raw_text": text, "extracted_text": None, "created_at": created, **extra}


def test_deadline_heads_up_names_the_open_parts_and_its_evidence():
    items = [_item(1, "Report due Fri 6 Nov, send to Meera")]
    tasks = [
        _task(10, "Send the project report", "2026-11-06", [1], priority="High"),
        _task(11, "Collect the survey data", None, [1]),
        _task(12, "Write the conclusion", None, [1]),
    ]
    out = build_heads_up(items, tasks, today=TODAY)
    deadline = out["heads_up"][0]
    assert deadline["kind"] == "deadline" and deadline["label"] == "Deadline in 4 days"
    assert "2 related parts still open" in deadline["title"]
    kinds = [e["kind"] for e in deadline["evidence"]]
    assert kinds[0] == "note" and kinds.count("task") == 3


def test_waiting_and_promises_come_from_notes_with_their_age():
    items = [
        _item(1, "Rahul hasn't confirmed the dates yet", created="2026-10-28T10:00:00+00:00"),
        _item(2, "I should call Papa about the property tax.", created="2026-10-30T10:00:00+00:00"),
        _item(3, "I need to renew the passport", created="2026-10-30T10:00:00+00:00"),
        _item(4, "Rahul still pending", created="2026-11-02T08:00:00+00:00"),  # too new to nag about
        _item(5, "I should book the dentist", outdated={"by_item_id": 9}),
    ]
    tasks = [_task(20, "Renew the passport", None, [3])]
    out = build_heads_up(items, tasks, today=TODAY)
    by_kind = {}
    for h in out["heads_up"]:
        by_kind.setdefault(h["kind"], []).append(h)
    assert [h["title"] for h in by_kind["waiting"]] == ["Waiting on Rahul for 5 days"]
    assert [h["title"] for h in by_kind["promise"]] == ["Call Papa about the property tax"]
    assert by_kind["promise"][0]["evidence"][0]["item_id"] == 2


def test_daily_rule_caps_the_plan(client):
    for text in ("Pay the electricity bill", "Renew car insurance", "Collect the survey data"):
        proposal = client.post("/api/assistant", json={"message": f"Create a task: {text}"}).json()["proposal"]
        client.post("/api/assistant/confirm", json={"proposal": proposal})
    assert client.get("/api/heads-up").json()["plan"]["limit"] is None

    client.post("/api/assistant/confirm", json={"proposal": {
        "type": "save_preference", "key": "daily_plan_max", "value": "2", "label": "Daily plan: 2 tasks max"}})
    plan = client.get("/api/heads-up").json()["plan"]
    assert plan["limit"] == 2 and len(plan["tasks"]) == 2 and plan["held_back"] == 1
    assert plan["rule"] == "Your rule: 2 tasks a day"


# ---- T14: graph -------------------------------------------------------------------------------

def test_graph_links_people_places_notes_and_tasks_with_sources():
    items = [
        _item(1, PLAN),
        _item(2, "Rahul hasn't confirmed the dates for Jaipur yet"),
        _item(3, "Buy milk"),
    ]
    tasks = [_task(10, "Book train tickets", None, [1])]
    graph = build_graph(items, tasks)
    labels = {n["label"] for n in graph["nodes"] if n["kind"] in ("person", "place")}
    assert {"Rahul", "Jaipur"} <= labels
    assert all(e["source_item_ids"] for e in graph["edges"])
    assert not any(n.get("item_id") == 3 for n in graph["nodes"])

    focused = build_graph(items, tasks, focus="Jaipur")
    assert any(b.get("waiting_on") == "Rahul" for b in focused["blockers"])
    assert any(b.get("open_task") == "Book train tickets" for b in focused["blockers"])


def test_graph_and_heads_up_are_owner_scoped(client):
    client.post("/api/auth/dev-login", json={"email": "alice-graph@example.com"})
    client.post("/api/items", json={"raw_text": "Waiting on Zorawar for the Udaipur villa keys"})
    assert any(n["label"] == "Zorawar" for n in client.get("/api/graph").json()["nodes"])

    client.post("/api/auth/dev-login", json={"email": "bob-graph@example.com"})
    assert client.get("/api/graph").json()["nodes"] == []
    assert client.get("/api/graph", params={"focus": "Udaipur"}).json()["nodes"] == []
    assert "Zorawar" not in str(client.get("/api/heads-up").json())


def test_heads_up_does_not_repeat_what_needs_you_now_already_shows():
    tasks = [
        _task(1, "Pay the premium", "2026-10-31", priority="High"),  # overdue: listed under Needs you now
        _task(4, "Pay the bill", "2026-11-02"),  # due today: also there
        _task(2, "Send the report", "2026-11-04"),
    ]
    titles = [h["title"] for h in build_heads_up([], tasks, today=TODAY)["heads_up"]]
    assert titles == ["Send the report is due in 2 days"]

def test_tasks_from_one_note_make_one_heads_up():
    items = [_item(1, "Insurance renewal: compare quotes and pay the premium")]
    tasks = [
        _task(1, "Insurance renewal", "2026-11-04", [1]),
        _task(2, "Compare quotes", "2026-11-04", [1]),
        _task(3, "Pay the premium", None, [1]),
    ]
    heads = build_heads_up(items, tasks, today=TODAY)["heads_up"]
    assert len([h for h in heads if h["kind"] == "deadline"]) == 1
    assert "2 related parts still open" in heads[0]["title"]


def test_book_and_film_titles_are_not_people():
    items = [_item(1, "Reading list: Rohan recommended Atomic Habits. Need to order it."),
             _item(2, "Met Rohan yesterday about the Jaipur trip")]
    labels = {n["label"] for n in build_graph(items, [])["nodes"] if n["kind"] in ("person", "place")}
    assert labels == {"Rohan", "Jaipur"}


def test_heads_up_rows_have_a_short_line_and_a_reason():
    items = [_item(1, "Insurance renewal: compare quotes and pay the premium")]
    tasks = [_task(1, "Insurance renewal", "2026-11-04", [1]), _task(2, "Compare quotes", None, [1])]
    h = build_heads_up(items, tasks, today=TODAY)["heads_up"][0]
    assert h["short"] == "Insurance renewal" and h["when"] == "In 2 days"
    assert h["why"] == "From your note of 1 Nov · 1 more open from the same note"


def test_the_apps_own_image_description_is_not_mined_for_names():
    items = [_item(1, "Q4 review\n\n[AI description — inferred]\nOCR not configured (install Pillow + pytesseract + Tesseract).")]
    assert build_graph(items, [])["nodes"] == []
    assert build_heads_up([_item(2, "x\n\n[AI description — inferred]\nI should call Papa", created="2026-10-30T00:00:00+00:00")], [], today=TODAY)["heads_up"] == []


def test_the_same_words_stored_twice_are_read_once():
    item = {"id": 1, "title": "Rahul hasn't confirmed the dates", "raw_text": "Rahul hasn't confirmed the dates",
            "extracted_text": "Rahul hasn't confirmed the dates", "created_at": "2026-10-28T00:00:00+00:00"}
    from app.attention.headsup import _text

    assert _text(item) == "Rahul hasn't confirmed the dates"
