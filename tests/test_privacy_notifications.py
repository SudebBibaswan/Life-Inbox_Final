"""S4 privacy (redaction, AI switch, send log) and S7 notification controls."""

import importlib
import json
import sys
from datetime import datetime, timedelta, timezone
from types import SimpleNamespace

import pytest
from fastapi.testclient import TestClient

_MODULES = ("app.main", "app.database", "app.auth", "app.config", "app.assistant", "app.reminders",
            "app.retrieval.ask", "app.organizer", "app.privacy", "app.notifications")


@pytest.fixture()
def client(tmp_path, monkeypatch):
    monkeypatch.setenv("DATABASE_URL", f"sqlite:///{tmp_path / 'privacy.db'}")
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


def mock_openai(monkeypatch, reply):
    import openai

    sent = []

    def create(**kwargs):
        sent.append(kwargs["input"])
        return SimpleNamespace(output_text=reply(kwargs) if callable(reply) else reply)

    monkeypatch.setenv("OPENAI_API_KEY", "configured-for-test")
    monkeypatch.setattr(openai, "OpenAI", lambda: SimpleNamespace(responses=SimpleNamespace(create=create)))
    return sent


NOTE = "Rahul's new number is +91 98765 43210 and his email is rahul@example.com. Hotel booked in Jaipur."


# ---- S4 ------------------------------------------------------------------------------------------

def test_redaction_hides_private_details_but_keeps_dates_and_amounts():
    from app.privacy import redact

    text, counts = redact("Call +91 98765 43210, mail a@b.co, card 4111 1111 1111 1111, key sk-abcdef1234567890. Pay ₹5,00,000 by 12 Nov 2026.")
    assert "98765" not in text and "a@b.co" not in text and "4111" not in text and "sk-abc" not in text
    assert "₹5,00,000" in text and "12 Nov 2026" in text
    assert counts == {"key": 1, "email": 1, "number": 1, "phone": 1}


def test_what_is_sent_to_ai_is_redacted_logged_and_the_note_is_unchanged(client, monkeypatch):
    note = client.post("/api/items", json={"raw_text": NOTE}).json()
    probe = client.post("/api/ask", json={"question": "Where is the hotel booked?"}).json()
    cite = probe["citations"][0]["id"]
    sent = mock_openai(monkeypatch, json.dumps({"answer": "In Jaipur.", "confidence": "high", "citation_ids": [cite]}))

    answer = client.post("/api/ask", json={"question": "Where is the hotel booked? Call 9876543210 if needed"}).json()
    assert answer["mode"] == "llm_grounded"
    assert "98765 43210" not in sent[0] and "rahul@example.com" not in sent[0] and "9876543210" not in sent[0]
    assert "[phone hidden]" in sent[0] and "[email hidden]" in sent[0]
    assert client.get(f"/api/items/{note['id']}").json()["raw_text"] == NOTE

    last = client.get("/api/privacy").json()["last_sent"][0]
    assert last["feature"] == "ask" and last["template"] == "memory_answer v2"
    assert last["hidden"]["phone"] >= 2 and last["hidden"]["email"] == 1
    assert "9876543210" not in last["preview"] and "[phone hidden]" in last["preview"]


def test_switching_ai_off_stops_every_call_and_the_app_still_works(client, monkeypatch):
    client.post("/api/items", json={"raw_text": NOTE})
    sent = mock_openai(monkeypatch, "{}")
    assert client.put("/api/privacy", json={"ai_enabled": False}).json()["ai_enabled"] is False

    ask = client.post("/api/ask", json={"question": "Where is the hotel booked?"}).json()
    assert ask["mode"] == "extractive_fallback" and ask["citations"]
    analysis = client.post("/api/analyze").json()
    assert analysis["mode"] == "fallback_no_api_call"
    client.post("/api/assistant", json={"message": "banana bread saturday"})
    assert sent == [] and client.get("/api/privacy").json()["last_sent"] == []

    assert client.put("/api/privacy", json={"ai_enabled": True}).json()["ai_enabled"] is True
    assert "Use AI" not in json.dumps(client.get("/api/preferences").json())  # a setting, not "about you"


def test_organize_prompt_comes_from_the_registry_and_is_logged(client, monkeypatch):
    client.post("/api/items", json={"raw_text": NOTE})
    sent = mock_openai(monkeypatch, "not json")  # bad output falls back to rules
    analysis = client.post("/api/analyze").json()
    assert analysis["mode"] == "fallback_after_api_error"
    assert "organization engine" in sent[0] and "[phone hidden]" in sent[0]
    assert client.get("/api/privacy").json()["last_sent"][0]["template"] == "organize v2"


def test_send_log_is_private(client, monkeypatch):
    client.post("/api/auth/dev-login", json={"email": "alice-priv@example.com"})
    client.post("/api/items", json={"raw_text": "ALPHA-PRIVATE hotel in Jaipur"})
    mock_openai(monkeypatch, "not json")
    client.post("/api/analyze")
    assert client.get("/api/privacy").json()["last_sent"]

    client.post("/api/auth/dev-login", json={"email": "bob-priv@example.com"})
    assert client.get("/api/privacy").json()["last_sent"] == []


# ---- S7 ------------------------------------------------------------------------------------------

def test_notification_defaults_and_validation(client):
    defaults = client.get("/api/notifications").json()
    # proactive heads-ups are opt-in: off until the person turns them on
    assert defaults == {"heads_up": False, "heads_up_max": 6, "quiet_start": None, "quiet_end": None,
                        "browser": True, "email": False}
    assert client.put("/api/notifications", json={"quiet_start": "22:00"}).status_code == 422
    assert client.put("/api/notifications", json={"quiet_start": "25:00", "quiet_end": "08:00"}).status_code == 422
    assert client.put("/api/notifications", json={"heads_up_max": 0}).status_code == 422
    assert client.put("/api/notifications", json={"surprise": True}).status_code == 422
    saved = client.put("/api/notifications", json={"quiet_start": "22:00", "quiet_end": "08:00", "browser": False}).json()
    assert saved["quiet_start"] == "22:00" and saved["browser"] is False
    cleared = client.put("/api/notifications", json={"clear_quiet_hours": True}).json()
    assert cleared["quiet_start"] is None and cleared["quiet_end"] is None


def test_quiet_hours_hold_reminders_until_they_end(client, monkeypatch):
    from app import reminders

    monkeypatch.setenv("LIFE_INBOX_TIMEZONE", "UTC")
    client.put("/api/notifications", json={"quiet_start": "22:00", "quiet_end": "08:00"})
    proposal = client.post("/api/assistant", json={"message": "Create a task: call Papa"}).json()["proposal"]
    task = client.post("/api/assistant/confirm", json={"proposal": proposal}).json()["task"]
    client.post(f"/api/tasks/{task['id']}/reminder", json={"reminder_at": "2026-11-01T22:30:00+00:00"})

    night = datetime(2026, 11, 1, 23, 0, tzinfo=timezone.utc)
    assert reminders.run_due_reminders(night)["held"] == 1
    morning = datetime(2026, 11, 2, 8, 1, tzinfo=timezone.utc)
    assert reminders.run_due_reminders(morning)["delivered"] == 1


def test_heads_up_can_be_paused_or_capped(client):
    assert client.get("/api/heads-up").json()["paused"] is True  # off until turned on
    client.put("/api/notifications", json={"heads_up": True})
    for text in ("Pay the electricity bill in 2 days", "Renew car insurance in 3 days", "Send the report in 4 days"):
        proposal = client.post("/api/assistant", json={"message": f"Create a task: {text}"}).json()["proposal"]
        client.post("/api/assistant/confirm", json={"proposal": proposal})
    assert len(client.get("/api/heads-up").json()["heads_up"]) == 3

    client.put("/api/notifications", json={"heads_up_max": 1})
    assert len(client.get("/api/heads-up").json()["heads_up"]) == 1
    client.put("/api/notifications", json={"heads_up": False})
    paused = client.get("/api/heads-up").json()
    assert paused["paused"] is True and paused["heads_up"] == []


def test_notification_settings_are_per_person(client):
    client.post("/api/auth/dev-login", json={"email": "alice-notify@example.com"})
    client.put("/api/notifications", json={"email": True, "heads_up": True})
    client.post("/api/auth/dev-login", json={"email": "bob-notify@example.com"})
    assert client.get("/api/notifications").json()["email"] is False
    assert client.get("/api/heads-up").json()["paused"] is True


def test_proactive_heads_ups_are_opt_in(client):
    """S7: nothing proactive is shown until the person turns heads-ups on, and turning them off stops them again."""
    proposal = client.post("/api/assistant", json={"message": "Create a task: Send the report in 2 days"}).json()["proposal"]
    client.post("/api/assistant/confirm", json={"proposal": proposal})
    off = client.get("/api/heads-up").json()
    assert off["paused"] is True and off["heads_up"] == []
    assert not any(a["kind"] == "heads-up" for a in client.get("/api/alerts").json()["items"])
    client.put("/api/notifications", json={"heads_up": True})
    assert [h["short"] for h in client.get("/api/heads-up").json()["heads_up"]] == ["Send the report"]
