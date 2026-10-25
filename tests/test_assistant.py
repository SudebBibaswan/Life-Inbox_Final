"""Assistant journeys against isolated databases, never live services."""
import importlib
import sys
from datetime import date, timedelta
from uuid import uuid4

import pytest
from fastapi.testclient import TestClient


@pytest.fixture()
def assistant_env(tmp_path, monkeypatch):
    monkeypatch.setenv("DATABASE_URL", f"sqlite:///{tmp_path / 'assistant.db'}")
    monkeypatch.setenv("LIFE_INBOX_AUTO_CREATE_TABLES", "1")
    monkeypatch.setenv("LIFE_INBOX_ENV", "local")
    monkeypatch.setenv("LIFE_INBOX_ALLOW_DEV_LOGIN", "true")
    monkeypatch.setenv("LIFE_INBOX_TIMEZONE", "UTC")
    monkeypatch.delenv("OPENAI_API_KEY", raising=False)
    names = ("app.main", "app.database", "app.auth", "app.config", "app.retrieval.ask")
    for name in names:
        sys.modules.pop(name, None)
    main = importlib.import_module("app.main")
    db = importlib.import_module("app.database")
    with TestClient(main.app) as client:
        yield client, main.app, db
    db.engine.dispose()
    for name in names:
        sys.modules.pop(name, None)


def capture(client, text, **extra):
    response = client.post("/api/assistant/messages", json={
        "text": text, "intent": "capture", "request_key": str(uuid4()), **extra,
    })
    assert response.status_code == 200, response.text
    return response.json()


def update(client, item, **changes):
    return client.patch(f"/api/assistant/commitments/{item['id']}", json={**item, **changes})


def test_clear_activity_preserves_sources_and_allows_new_activity(assistant_env):
    client, app, db = assistant_env
    capture(client, "Call Meera tomorrow.")
    before = {path: client.get(path).json() for path in (
        "/api/items", "/api/tasks?status=all", "/api/assistant/messages", "/api/assistant/commitments")}
    assert client.get("/api/assistant/activity").json()["items"]
    assert client.post("/api/assistant/activity/clear", json={"confirm": False}).status_code == 400
    assert client.get("/api/assistant/activity").json()["items"]
    assert client.post("/api/assistant/activity/clear", json={"confirm": True}).status_code == 200
    assert client.get("/api/assistant/activity").json() == {"items": []}
    db.engine.dispose()
    with TestClient(app) as fresh:
        assert fresh.get("/api/assistant/activity").json() == {"items": []}
    for path, original in before.items():
        assert client.get(path).json() == original
    assert client.post("/api/assistant/activity/clear", json={"confirm": True}).status_code == 200
    capture(client, "A new saved detail")
    events = client.get("/api/assistant/activity").json()["items"]
    assert len(events) == 1 and events[0]["title"] == "A new saved detail"


def test_clear_activity_exact_old_note_scenario_persists_after_reconnect(assistant_env):
    client, app, db = assistant_env
    titles = ["The book Priya recommended is The Design of Everyday Things.",
              "Need to prepare for stats quiz.", "Meet deepesh for morning jog at 5 am."]
    originals = [capture(client, title) for title in titles]
    capture(client, "What am I waiting for?", intent="ask")
    feed = client.get("/api/assistant/activity").json()["items"]
    assert set(titles + ["What am I waiting for?"]) <= {event["title"] for event in feed}
    before = client.get("/api/assistant/messages").json()
    assert client.post("/api/assistant/activity/clear", json={"confirm": False}).status_code == 400
    assert client.get("/api/assistant/activity").json()["items"] == feed
    assert client.post("/api/assistant/activity/clear", json={"confirm": True}).status_code == 200
    for _ in range(2):
        assert client.get("/api/assistant/activity").json()["items"] == []
        assert client.get("/api/items").status_code == 200
        assert client.get("/api/assistant/activity").json()["items"] == []
    db.engine.dispose()
    with TestClient(app) as restarted:
        assert restarted.get("/api/assistant/activity").json()["items"] == []
        assert restarted.get("/api/assistant/messages").json() == before
        # A new Python process has no shared ORM session or frontend memory.
        import subprocess
        import json
        output = subprocess.check_output([sys.executable, "-c",
            "import json; from app import database as db; "
            "db.set_current_owner_id(db.get_or_create_default_owner_id()); "
            "print(json.dumps(db.list_activity_history()))"], text=True)
        assert json.loads(output) == {"items": []}
        for original, title in zip(originals, titles):
            assert restarted.get(f"/api/items/{original['source_item_id']}").json()["raw_text"] == title
        capture(restarted, "A genuinely new activity")
        assert [event["title"] for event in restarted.get("/api/assistant/activity").json()["items"]] == ["A genuinely new activity"]


def test_clear_activity_is_owner_scoped_and_rejects_cross_site(assistant_env):
    client, _, _ = assistant_env
    client.post("/api/auth/dev-login", json={"email": "activity-a@example.com"})
    capture(client, "Owner A private detail")
    a_feed = client.get("/api/assistant/activity").json()
    client.post("/api/auth/dev-login", json={"email": "activity-b@example.com"})
    capture(client, "Owner B private detail")
    assert client.post("/api/assistant/activity/clear", json={"confirm": True},
                       headers={"Origin": "https://foreign.example"}).status_code == 403
    assert client.get("/api/assistant/activity").json()["items"]
    assert client.post("/api/assistant/activity/clear", json={"confirm": True, "owner_user_id": 1}).status_code == 200
    assert client.get("/api/assistant/activity").json()["items"] == []
    client.post("/api/auth/dev-login", json={"email": "activity-a@example.com"})
    assert client.get("/api/assistant/activity").json() == a_feed


def test_activity_without_session_fails_closed(assistant_env, monkeypatch):
    client, _, _ = assistant_env
    monkeypatch.setenv("LIFE_INBOX_REQUIRE_LOGIN", "true")
    assert client.get("/api/assistant/activity").status_code == 401
    assert client.post("/api/assistant/activity/clear", json={"confirm": True}).status_code == 401


def test_activity_clear_failure_keeps_feed(assistant_env, monkeypatch):
    client, _, db = assistant_env
    capture(client, "Keep this saved information")
    original = client.get("/api/assistant/activity").json()
    def fail():
        raise RuntimeError("private database details")
    monkeypatch.setattr(db, "clear_activity_history", fail)
    response = client.post("/api/assistant/activity/clear", json={"confirm": True})
    assert response.status_code == 500
    assert "private database details" not in response.text
    assert client.get("/api/assistant/activity").json() == original


def test_capture_review_complete_reopen_persists(assistant_env):
    client, app, _ = assistant_env
    text = "Send Meera the proposal tomorrow. Waiting for Acme to send assets Friday."
    exchange = capture(client, text)
    assert client.get(f"/api/items/{exchange['source_item_id']}").json()["raw_text"] == text
    board = client.get("/api/assistant/commitments").json()
    assert len(board["items"]) == 2
    assert {item["kind"] for item in board["items"]} == {"commitment", "waiting"}
    assert all(item["status"] == "proposed" for item in board["items"])
    proposal = next(item for item in board["items"] if item["kind"] == "commitment")
    assert proposal["due_on"] == (date.fromisoformat(board["reference_date"]) + timedelta(days=1)).isoformat()
    corrected = update(client, proposal, title="Send the final quote", context="Meera / Acme",
                       due_on="2026-12-01", status="open").json()
    assert corrected["title"] == "Send the final quote"
    assert corrected["due_on"] == "2026-12-01"
    with TestClient(app) as fresh:
        assert fresh.get("/api/assistant/messages").json()[0]["text"] == text
        saved = next(item for item in fresh.get("/api/assistant/commitments").json()["items"] if item["id"] == proposal["id"])
        assert saved["context"] == "Meera / Acme"
        assert update(fresh, saved, status="completed").json()["status"] == "completed"
        assert update(fresh, saved, status="open").json()["due_on"] == "2026-12-01"
    # Assistant suggestions don't silently create legacy tasks.
    assert client.get("/api/tasks").json() == []


def test_retries_are_idempotent_and_conflicting_keys_rejected(assistant_env):
    client, _, _ = assistant_env
    key = str(uuid4())
    first = capture(client, "Call Meera today", request_key=key)
    second = capture(client, "Call Meera today", request_key=key)
    assert first == second
    assert len(client.get("/api/items").json()) == 1
    assert len(client.get("/api/assistant/commitments").json()["items"]) == 1
    assert client.post("/api/assistant/messages", json={
        "text": "Different text", "intent": "capture", "request_key": key,
    }).status_code == 409


def test_original_survives_failed_interpretation(assistant_env, monkeypatch):
    client, _, _ = assistant_env
    import app.assistant as assistant

    def fail(_):
        raise RuntimeError("Fragile extraction failed")

    monkeypatch.setattr(assistant, "propose_commitments", fail)
    exchange = capture(client, "Send the report tomorrow")
    assert exchange["mode"] == "capture_failed"
    assert "saved" in exchange["reply"]
    assert client.get(f"/api/items/{exchange['source_item_id']}").json()["raw_text"] == "Send the report tomorrow"
    assert client.get("/api/assistant/commitments").json()["items"] == []


def test_questions_have_citations_and_do_not_become_captured_facts(assistant_env):
    client, _, _ = assistant_env
    source = capture(client, "Meera recommended the book Designing Interfaces.")
    answer = capture(client, "What book did Meera recommend?", intent="ask")
    assert answer["mode"] == "ask_local"
    assert answer["citations"][0]["item_id"] == source["source_item_id"]
    assert answer["source_item_id"] is None
    assert len(client.get("/api/items").json()) == 1
    missing = capture(client, "What about volcanoes on Venus?", intent="ask")
    assert missing["citations"] == []
    assert "couldn't find a saved record" in missing["reply"]
    client.delete(f"/api/items/{source['source_item_id']}")
    messages = client.get("/api/assistant/messages").json()
    assert all(not m["citations"] for m in messages)
    assert messages[0]["source_item_id"] is None


def test_invalid_dates_and_validation_fail_safely(assistant_env):
    client, _, _ = assistant_env
    capture(client, "Send the report on 2026-99-99.")
    item = client.get("/api/assistant/commitments").json()["items"][0]
    assert item["due_on"] is None
    assert item["timing_text"] == "2026-99-99"
    assert update(client, item, due_on="2026-99-99").status_code == 422
    assert update(client, item, title="   ").status_code == 422
    assert update(client, item, status="sent").status_code == 422
    assert client.post("/api/assistant/messages", json={
        "text": "   ", "intent": "capture", "request_key": str(uuid4()),
    }).status_code == 422


def test_draft_is_explicitly_unsent_and_based_on_correction(assistant_env):
    client, _, _ = assistant_env
    capture(client, "Follow up on Meera's proposal tomorrow.")
    item = client.get("/api/assistant/commitments").json()["items"][0]
    update(client, item, title="Acme homepage quote", status="open")
    response = client.get(f"/api/assistant/commitments/{item['id']}/draft").json()
    assert response["sent"] is False
    assert response["mode"] == "template"
    assert "Acme homepage quote" in response["text"]
    assert response["source_item_id"] == item["source_item_id"]
    assert client.delete(f"/api/items/{item['source_item_id']}").status_code == 204
    after_delete = client.get("/api/assistant/commitments").json()["items"][0]
    assert after_delete["source_item_id"] is None
    assert after_delete["title"] == "Acme homepage quote"


def test_plain_memories_are_not_tasks_and_status_answers_use_corrections(assistant_env):
    client, _, _ = assistant_env
    capture(client, "The book Priya recommended was Designing Interfaces.")
    assert client.get("/api/assistant/commitments").json()["items"] == []
    capture(client, "Send the report today.")
    board = client.get("/api/assistant/commitments").json()
    item = board["items"][0]
    before = capture(client, "What needs attention today?", intent="ask")
    assert "No confirmed commitments" in before["reply"]
    update(client, item, title="Send the revised Acme quote", due_on=board["reference_date"], status="open")
    answer = capture(client, "What needs attention today?", intent="ask")
    assert answer["mode"] == "ask_commitments"
    assert "revised Acme quote" in answer["reply"]
    assert "Send the report" not in answer["reply"]
    assert answer["citations"][0]["item_id"] == item["source_item_id"]


def test_assistant_two_user_isolation_and_nonlocal_auth(assistant_env, monkeypatch):
    client, app, _ = assistant_env
    client.post("/api/auth/dev-login", json={"email": "a@example.com"})
    source_a = capture(client, "Follow up on SECRET_ALPHA proposal tomorrow.")
    item_a = client.get("/api/assistant/commitments").json()["items"][0]
    with TestClient(app) as other:
        other.post("/api/auth/dev-login", json={"email": "b@example.com"})
        assert other.get("/api/assistant/messages").json() == []
        assert other.get("/api/assistant/commitments").json()["items"] == []
        assert update(other, item_a, status="completed").status_code == 404
        assert other.get(f"/api/assistant/commitments/{item_a['id']}/draft").status_code == 404
        assert other.get(f"/api/items/{source_a['source_item_id']}").status_code == 404
        answer = capture(other, "What is SECRET_ALPHA?", intent="ask")
        assert answer["citations"] == []
        own = capture(other, "Send the SECRET_BETA report today.")
        assert "SECRET_ALPHA" not in str(other.get("/api/assistant/commitments").json())
        assert own["id"] not in {m["id"] for m in client.get("/api/assistant/messages").json()}
    monkeypatch.setenv("LIFE_INBOX_ENV", "beta")
    with TestClient(app) as anonymous:
        for method, path, payload in [
            ("GET", "/api/assistant/messages", None),
            ("GET", "/api/assistant/commitments", None),
            ("POST", "/api/assistant/messages", {"text": "Hi", "request_key": str(uuid4())}),
            ("PATCH", f"/api/assistant/commitments/{item_a['id']}", item_a),
            ("GET", f"/api/assistant/commitments/{item_a['id']}/draft", None),
        ]:
            assert anonymous.request(method, path, json=payload).status_code == 401


def test_new_home_and_original_workspace_available(assistant_env):
    client, _, _ = assistant_env
    assert "A little less on your mind" in client.get("/").text
    assert "Add Note" in client.get("/inbox").text
    assert client.get("/static/assistant.js").status_code == 200
    assert client.get("/static/assistant.css").status_code == 200
    assert client.get("/api/assistant/settings").json() == {"timezone": "UTC", "display_timezone": "UTC", "timestamp_storage": "UTC", "reminder_delivery": "in_app"}
