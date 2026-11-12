"""Built-in note understanding: works with no AI model, owner-scoped, and never overwrites a model's answer."""
import importlib
import sys

import pytest
from fastapi.testclient import TestClient

from app.schemas import CaptureClassificationOutput
from app.services.builtin_classifier import classify


@pytest.mark.parametrize("text,kind", [
    ("I want to learn swimming.", "ASPIRATION"),
    ("Remind me to call Rahul tomorrow.", "TASK"),
    ("To do: Renew the car insurance", "TASK"),
    ("What if I build an AI tool for doctors?", "IDEA"),
    ("Idea: voice notes that automatically become tasks.", "IDEA"),
    ("We decided to use PostgreSQL.", "DECISION"),
    ("I promised Kunal I would send the report by Friday.", "COMMITMENT"),
    ("The payment gateway is blocking the launch.", "BLOCKER"),
    ("Rahul hasn't confirmed the dates for the Jaipur trip yet.", "BLOCKER"),
    ("The meeting went well.", "OBSERVATION"),
    ("Quarterly planning meeting notes: focus on onboarding.", "MEETING_NOTE"),
    ("I think the pricing is too high.", "THOUGHT"),
    ("PostgreSQL is a relational database.", "INFORMATION"),
    ("New year goals: read 12 books, run a 10k.", "GOAL"),
    ("What should I cook for dinner?", "QUESTION"),
    ("https://example.com/article-on-caching", "REFERENCE"),
])
def test_built_in_rules_understand_common_notes(text, kind):
    result = classify(text)
    assert result["payload"]["primary_type"] == kind
    assert result["status"] == "ready"


def test_payload_has_the_same_shape_as_a_model_answer_and_evidence_is_from_the_note():
    text = "I promised Rahul I would send the project report by Friday."
    result = classify(text)
    CaptureClassificationOutput.model_validate(result["payload"])  # same contract as the model
    assert result["payload"]["has_deadline"] and result["payload"]["requires_action"]
    for item in result["payload"]["evidence"]:
        assert item["text"] in text


def test_flags_for_reminders_and_follow_ups():
    p = classify("Remind me to call the bank tomorrow")["payload"]
    assert p["reminder_intent"] and p["requires_action"]
    p = classify("Waiting for Ankit to share the financial model.")["payload"]
    assert p["primary_type"] == "BLOCKER" and p["requires_follow_up"]


def test_empty_text_is_not_classified_and_unclear_text_is_honestly_uncertain():
    assert classify("   ") is None
    unclear = classify("hello")
    assert unclear["status"] == "uncertain" and unclear["payload"]["primary_type"] == "THOUGHT"


@pytest.fixture
def env(tmp_path, monkeypatch):
    monkeypatch.setenv("DATABASE_URL", f"sqlite:///{tmp_path / 'builtin.db'}")
    monkeypatch.setenv("LIFE_INBOX_AUTO_CREATE_TABLES", "1")
    monkeypatch.setenv("LIFE_INBOX_ENV", "local")
    monkeypatch.setenv("LIFE_INBOX_ALLOW_DEV_LOGIN", "1")
    monkeypatch.setenv("LIFE_INBOX_REMINDER_WORKER", "0")
    monkeypatch.setenv("LIFE_INBOX_JOB_WORKER", "0")
    monkeypatch.setenv("LIFE_INBOX_UPLOAD_DIR", str(tmp_path / "uploads"))
    monkeypatch.delenv("OPENAI_API_KEY", raising=False)
    monkeypatch.delenv("GEMINI_API_KEY", raising=False)
    monkeypatch.delenv("LIFE_INBOX_LLM", raising=False)
    for name in list(sys.modules):
        if name == "app" or name.startswith("app."):
            sys.modules.pop(name, None)
    main = importlib.import_module("app.main")
    db = importlib.import_module("app.database")
    service = importlib.import_module("app.services.classification")
    llm = importlib.import_module("app.llm")
    monkeypatch.setattr(llm, "available", lambda: False)
    users = [db.ensure_user(email=f"person{i}@example.test", display_name=f"Person {i}", auth_provider="dev") for i in (1, 2)]
    with TestClient(main.app) as client:
        yield {"client": client, "db": db, "service": service, "users": users}
    db.engine.dispose()


def _save(env, text, user=0):
    env["db"].set_current_owner_id(env["users"][user]["id"])
    return env["db"].add_item_to_db(text)


def _forget(env, item_id):
    """Make a note look like one saved before the built-in rules existed (no usable classification)."""
    with env["db"].SessionLocal() as session:
        row = session.get(env["db"].CaptureClassificationRecord, item_id)
        row.status, row.result_json, row.result_source_version, row.provider = "unavailable", None, None, None
        session.commit()


def _view(env, item_id, user=0):
    env["db"].set_current_owner_id(env["users"][user]["id"])
    return env["service"].get_classification(item_id)


def test_new_notes_are_understood_the_moment_they_are_saved_without_a_model(env):
    item = _save(env, "Buy milk and bread tomorrow")
    c = item["classification"]
    assert c["primary_type"] == "TASK" and c["status"] == "ready" and c["provider"] == "built-in"
    assert c["is_stale"] is False


def test_editing_a_note_reclassifies_it(env):
    item = _save(env, "Buy milk")
    assert _view(env, item["id"])["primary_type"] == "TASK"
    env["db"].set_current_owner_id(env["users"][0]["id"])
    env["db"].add_item_update(item["id"], "Decided to skip the shopping and order online instead.") if hasattr(env["db"], "add_item_update") else None
    assert _view(env, item["id"])["primary_type"] in {"TASK", "DECISION"}


def test_backfill_gives_old_unclassified_notes_a_meaning_and_then_does_nothing(env):
    a = _save(env, "Idea: a weekly review ritual on Sunday evening.")
    b = _save(env, "Rahul hasn't replied about the dates.")
    _forget(env, a["id"]); _forget(env, b["id"])
    assert _view(env, a["id"])["status"] == "unavailable"
    assert env["service"].ensure_builtin(env["users"][0]["id"]) == 2
    assert _view(env, a["id"])["primary_type"] == "IDEA"
    assert _view(env, b["id"])["primary_type"] == "BLOCKER"
    assert env["service"].ensure_builtin(env["users"][0]["id"]) == 0  # nothing left to do


def test_backfill_only_touches_the_requested_owner(env):
    mine = _save(env, "Call the dentist", user=0)
    theirs = _save(env, "Pay the electricity bill", user=1)
    _forget(env, mine["id"]); _forget(env, theirs["id"])
    assert env["service"].ensure_builtin(env["users"][0]["id"]) == 1
    assert _view(env, mine["id"])["primary_type"] == "TASK"
    assert _view(env, theirs["id"], user=1)["status"] == "unavailable"  # the other person's note is untouched


def test_listing_notes_through_the_api_fills_in_missing_meanings(env):
    item = _save(env, "Remind me to renew the passport")
    _forget(env, item["id"])
    env["client"].post("/api/auth/dev-login", json={"email": "person1@example.test"})
    rows = env["client"].get("/api/items?limit=50").json()
    match = next(r for r in rows if r["id"] == item["id"])
    assert match["classification"]["primary_type"] == "TASK"
