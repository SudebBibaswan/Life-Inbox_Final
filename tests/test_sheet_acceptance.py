"""The checklist spreadsheet's own "how to test it" examples, written exactly as it words them."""

import importlib
import json
import sys
from types import SimpleNamespace

import pytest
from fastapi.testclient import TestClient

_MODULES = ("app.main", "app.database", "app.auth", "app.config", "app.assistant", "app.assistant_insight",
            "app.reminders", "app.retrieval.ask", "app.organizer", "app.privacy", "app.notifications")


@pytest.fixture()
def client(tmp_path, monkeypatch):
    monkeypatch.setenv("DATABASE_URL", f"sqlite:///{tmp_path / 'sheet.db'}")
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


def note(c, text):
    return c.post("/api/items", json={"raw_text": text}).json()


def ask(c, q):
    return c.post("/api/ask", json={"question": q}).json()


def say(c, m, history=None):
    return c.post("/api/assistant", json={"message": m, "history": history or []}).json()


def test_p4_semantic_question_finds_the_memory(client):
    note(client, "I watched a movie with my father last Sunday.")
    note(client, "Buy milk tomorrow")
    a = ask(client, "When did I spend time watching films with dad?")
    assert a["citations"][0]["excerpt"].startswith("I watched a movie with my father")


def test_p5_no_hotel_saved_says_so_instead_of_showing_an_unrelated_note(client):
    note(client, "Planning a 3-day trip to Jaipur in December with Rahul.")
    a = ask(client, "Which hotel did I book in Jaipur?")
    assert a["confidence"] == "insufficient"
    assert "couldn't find anything about" in a["answer"] and "hotel" in a["answer"]
    assert "booked" not in a["answer"].lower().split("closest")[0]


def test_p5_a_question_the_note_does_answer_is_still_answered(client):
    note(client, "Hotel booked in Jaipur: Lake View, 3 nights from 12 December.")
    a = ask(client, "Which hotel did I book in Jaipur?")
    assert a["confidence"] != "insufficient" and "Lake View" in a["answer"]


def test_p6_a_cancel_that_never_repeats_the_place_still_cancels_the_plan(client):
    plan = note(client, "My Jaipur trip is planned for December.")
    note(client, "The trip is cancelled.")
    assert client.get(f"/api/items/{plan['id']}").json()["outdated"]
    a = ask(client, "What upcoming trips do I have?")
    assert "Jaipur" not in json.dumps([c["excerpt"] for c in a["citations"]])
    assert a["outdated_notice"]


def test_p6_two_trips_only_the_most_recent_matching_plan_is_cancelled(client):
    goa = note(client, "Goa trip with Sneha in January.")
    jaipur = note(client, "Jaipur trip with Rahul in December.")
    note(client, "The trip is cancelled.")
    assert "outdated" not in client.get(f"/api/items/{goa['id']}").json()
    assert client.get(f"/api/items/{jaipur['id']}").json()["outdated"]


def test_p10_plan_my_day_respects_the_three_task_rule(client):
    client.post("/api/assistant/confirm", json={"proposal": {
        "type": "save_preference", "key": "daily_plan_max", "value": "3", "label": "Daily plan: 3 tasks max"}})
    for t in ("pay rent", "call bank", "book tickets", "buy gift", "renew passport"):
        p = say(client, f"Create a task: {t}")["proposal"]
        client.post("/api/assistant/confirm", json={"proposal": p})
    reply = say(client, "Plan my day")
    assert reply["intent"]["kind"] == "plan_day" and reply["mode"] == "answer"
    text = reply["answer"]["answer"]
    assert "your rule: 3 a day, 2 kept for later" in text
    assert [ln for ln in text.splitlines() if ln[:2] in ("1.", "2.", "3.", "4.")] and "4." not in text


def test_t14_whats_stopping_my_jaipur_trip_connects_the_records(client):
    note(client, "Planning the Jaipur trip with Rahul for December. Book train tickets.")
    note(client, "Rahul hasn't confirmed the dates yet.")
    note(client, "The dates are unconfirmed.")
    client.post("/api/analyze")
    reply = say(client, "What's stopping my Jaipur trip?")
    text = reply["answer"]["answer"]
    assert reply["intent"]["kind"] == "blockers"
    assert "Rahul hasn't confirmed the dates" in text
    assert reply["answer"]["citations"]


def test_t17_why_are_you_suggesting_that_i_contact_rahul_shows_the_note_and_a_reason(client):
    note(client, "Rahul hasn't confirmed the dates for the Jaipur trip yet.")
    reply = say(client, "Why are you suggesting that I contact Rahul?")
    text = reply["answer"]["answer"]
    assert reply["intent"]["kind"] == "explain"
    assert "Rahul hasn't confirmed the dates" in text and "still unresolved" in text
    assert reply["answer"]["citations"][0]["excerpt"].startswith("Rahul hasn't confirmed")


def test_t17_with_no_supporting_note_it_says_so(client):
    reply = say(client, "Why are you suggesting that I contact Zorawar?")
    assert reply["answer"]["confidence"] == "insufficient" and not reply["answer"]["citations"]


def test_t13_a_lookup_and_a_multi_memory_question_each_record_latency_tokens_and_cost(client, monkeypatch):
    import openai

    note(client, "Rohan recommended Atomic Habits. Order it this weekend.")
    note(client, "Meera recommended the Deep Work book, read it in November.")
    say(client, "Create a task: renew passport")  # a simple lookup-style request: rules only

    probe = ask(client, "What books did Rohan and Meera recommend?")
    ids = [c["id"] for c in probe["citations"]]
    reply = json.dumps({"answer": "Atomic Habits and Deep Work.", "confidence": "high", "citation_ids": ids[:2]})
    monkeypatch.setenv("OPENAI_API_KEY", "configured-for-test")
    monkeypatch.setattr(openai, "OpenAI", lambda: SimpleNamespace(
        responses=SimpleNamespace(create=lambda **k: SimpleNamespace(output_text=reply))))
    answer = ask(client, "What books did Rohan and Meera recommend?")
    assert answer["mode"] == "llm_grounded"

    stats = {r["route"]: r for r in client.get("/api/quality").json()["route_stats"]}
    assert stats["rules"]["avg_tokens"] == 0 and stats["rules"]["total_cost_usd"] == 0
    assert stats["main_model"]["avg_tokens"] > 150 and stats["main_model"]["total_cost_usd"] > 0
    assert "avg_ms" in stats["rules"] and "avg_ms" in stats["main_model"]
    reply = say(client, "Create a task: file taxes")
    assert reply["route"]["tokens"] == 0 and "cost_usd" in reply["route"]


def test_route_stats_are_private(client):
    client.post("/api/auth/dev-login", json={"email": "alice-route@example.com"})
    say(client, "Create a task: alice only")
    assert client.get("/api/quality").json()["route_stats"]
    client.post("/api/auth/dev-login", json={"email": "bob-route@example.com"})
    assert client.get("/api/quality").json()["route_stats"] == []
