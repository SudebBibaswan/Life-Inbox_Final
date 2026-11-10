"""Tests for Intelligent Capture Engine, Universal Date Validation,
Semantic Duplicate Detection, and Contextual Note Updates.
"""

from __future__ import annotations

import importlib
import os
import sys
import pytest
from datetime import date, datetime, timezone

from app.attention.dates import parse_timing_phrase
from app.services.date_validation import DateValidationService
from app.services.duplicate import DuplicateDetectionService


_RELOADED_MODULES = (
    "app.main",
    "app.database",
    "app.services.intelligent_capture",
    "app.services.duplicate",
    "app.retrieval.documents",
)


@pytest.fixture()
def app_env(tmp_path, monkeypatch):
    db_file = tmp_path / "test_capture.db"
    monkeypatch.setenv("DATABASE_URL", f"sqlite:///{db_file}")
    monkeypatch.setenv("LIFE_INBOX_AUTO_CREATE_TABLES", "1")
    monkeypatch.setenv("LIFE_INBOX_UPLOAD_DIR", str(tmp_path / "uploads"))
    monkeypatch.setenv("LIFE_INBOX_ENV", "local")
    monkeypatch.setenv("LIFE_INBOX_CALENDAR_PROVIDER", "mock")
    monkeypatch.delenv("OPENAI_API_KEY", raising=False)

    for name in _RELOADED_MODULES:
        sys.modules.pop(name, None)

    db = importlib.import_module("app.database")
    db.init_db()

    user1 = db.ensure_user(email="user1@example.com", display_name="User One", auth_provider="dev")
    user2 = db.ensure_user(email="user2@example.com", display_name="User Two", auth_provider="dev")

    docs = importlib.import_module("app.retrieval.documents")
    ic = importlib.import_module("app.services.intelligent_capture")

    yield {"db": db, "user1": user1, "user2": user2, "docs": docs, "ic": ic}
    db.engine.dispose()
    for name in _RELOADED_MODULES:
        sys.modules.pop(name, None)


# -------------------------------------------------------------
# 1. UNIVERSAL DATE & TIME VALIDATION TESTS
# -------------------------------------------------------------

def test_date_validation_impossible_dates():
    # 45th November
    res1 = DateValidationService.validate_date_time_expression("45th November 2028")
    assert not res1.is_valid
    assert "November only has 30 days" in (res1.error_message or "")

    # 31st February
    res2 = DateValidationService.validate_date_time_expression("31st February 2028")
    assert not res2.is_valid
    assert "February" in (res2.error_message or "")

    # 29th February non-leap year
    res3 = DateValidationService.validate_date_time_expression("29th February 2027")
    assert not res3.is_valid
    assert "2027 is not a leap year" in (res3.error_message or "")

    # 31st April
    res4 = DateValidationService.validate_date_time_expression("31st April 2028")
    assert not res4.is_valid
    assert "April only has 30 days" in (res4.error_message or "")

    # Invalid hour 25:30
    res5 = DateValidationService.validate_date_time_expression("15th November 2028 at 25:30")
    assert not res5.is_valid
    assert "is invalid" in (res5.error_message or "")


def test_date_validation_valid_dates():
    # 29th February in leap year 2028
    res1 = DateValidationService.validate_date_time_expression("29th February 2028")
    assert res1.is_valid
    assert res1.resolved_date == date(2028, 2, 29)

    # 30th April
    res2 = DateValidationService.validate_date_time_expression("30th April 2028")
    assert res2.is_valid
    assert res2.resolved_date == date(2028, 4, 30)

    # 15th November 2028
    res3 = DateValidationService.validate_date_time_expression("15th November 2028")
    assert res3.is_valid
    assert res3.resolved_date == date(2028, 11, 15)

    # Relative date
    res4 = DateValidationService.validate_date_time_expression("Tomorrow at 8 PM")
    assert res4.is_valid
    assert res4.has_time
    assert res4.resolved_time.hour == 20


def test_parse_timing_phrase_impossible_flag():
    parsed = parse_timing_phrase("remind me to watch doraemon on 45th November 2028")
    assert parsed.is_impossible
    assert "November only has 30 days" in (parsed.error_message or "")
    assert parsed.due_date is None


# -------------------------------------------------------------
# 2. SEMANTIC DUPLICATE & INTENT CLASSIFICATION TESTS
# -------------------------------------------------------------

def test_semantic_duplicate_vs_distinct(app_env, monkeypatch):
    db = app_env["db"]
    ic = app_env["ic"]
    user_id = app_env["user1"]["id"]
    monkeypatch.setattr("app.database.require_owner_id", lambda: user_id)

    # Save initial note
    item1 = db.add_item_to_db("Watch Doraemon")
    assert item1["id"] is not None

    # Exact duplicate with different casing & spacing
    analysis_exact = ic.IntelligentCaptureService.analyze_capture("watch   DoRaEmOn", owner_user_id=user_id)
    assert analysis_exact["decision"] in {"EXACT_DUPLICATE", "SEMANTIC_DUPLICATE"}
    assert analysis_exact["suggested_parent_id"] == item1["id"]

    # Semantic duplicate with conversational prefix
    analysis_semantic = ic.IntelligentCaptureService.analyze_capture("I want to watch Doraemon", owner_user_id=user_id)
    assert analysis_semantic["decision"] in {"EXACT_DUPLICATE", "SEMANTIC_DUPLICATE"}
    assert analysis_semantic["suggested_parent_id"] == item1["id"]

    # Completed past event vs intention (Watch Doraemon vs Watched Doraemon yesterday)
    analysis_past = ic.IntelligentCaptureService.analyze_capture("Watched Doraemon yesterday", owner_user_id=user_id)
    assert analysis_past["decision"] == "RELATED_BUT_DISTINCT"

    # Different entity (Watch Doraemon vs Watch Shinchan)
    analysis_entity = ic.IntelligentCaptureService.analyze_capture("Watch Shinchan", owner_user_id=user_id)
    assert analysis_entity["decision"] != "EXACT_DUPLICATE"
    assert analysis_entity["decision"] != "SEMANTIC_DUPLICATE"

    # Direction distinction (Call Rahul vs Rahul called me)
    item_call = db.add_item_to_db("Call Rahul")
    analysis_dir = ic.IntelligentCaptureService.analyze_capture("Rahul called me", owner_user_id=user_id)
    assert analysis_dir["decision"] == "RELATED_BUT_DISTINCT"

    # Synonym duplicate (Buy milk vs Purchase milk)
    item_milk = db.add_item_to_db("Buy milk")
    analysis_milk = ic.IntelligentCaptureService.analyze_capture("Purchase milk", owner_user_id=user_id)
    assert analysis_milk["decision"] in {"EXACT_DUPLICATE", "SEMANTIC_DUPLICATE"}


def test_user_isolation_duplicates(app_env, monkeypatch):
    db = app_env["db"]
    ic = app_env["ic"]
    u1_id = app_env["user1"]["id"]
    u2_id = app_env["user2"]["id"]

    monkeypatch.setattr("app.database.require_owner_id", lambda: u1_id)
    db.add_item_to_db("Secret project notes for Alpha")

    # User 2 checks duplicate
    res_u2 = ic.IntelligentCaptureService.analyze_capture("Secret project notes for Alpha", owner_user_id=u2_id)
    assert res_u2["decision"] == "NEW_INFORMATION"


# -------------------------------------------------------------
# 3. CONTEXTUAL NOTE UPDATES TESTS
# -------------------------------------------------------------

def test_contextual_updates_lifecycle(app_env, monkeypatch):
    db = app_env["db"]
    docs = app_env["docs"]
    user_id = app_env["user1"]["id"]
    monkeypatch.setattr("app.database.require_owner_id", lambda: user_id)

    # Create parent note
    parent = db.add_item_to_db("Jaipur Artisan Connect — Project Plan\nInitial concept and research.")
    parent_id = parent["id"]

    # Add update 1
    upd1 = db.add_item_update(parent_id, "Completed initial market research.", update_type="progress")
    assert upd1 is not None
    assert upd1["item_id"] == parent_id
    assert upd1["content"] == "Completed initial market research."
    assert upd1["update_type"] == "progress"

    # Add update 2
    upd2 = db.add_item_update(parent_id, "Interviewed five artisans. Three expressed interest.", update_type="milestone")
    assert upd2 is not None

    # List updates
    updates = db.list_item_updates(parent_id)
    assert len(updates) == 2
    assert updates[0]["id"] == upd1["id"]
    assert updates[1]["id"] == upd2["id"]

    # Check parent note contains updates in dictionary representation
    fetched = db.get_item_from_db(parent_id)
    assert "updates" in fetched
    assert len(fetched["updates"]) == 2

    # Edit update 1
    edited = db.update_item_update(upd1["id"], "Completed expanded market research with 20 stores.")
    assert edited["content"] == "Completed expanded market research with 20 stores."

    # Delete update 2 (parent should remain intact)
    del_ok = db.delete_item_update(upd2["id"])
    assert del_ok is True
    remaining_updates = db.list_item_updates(parent_id)
    assert len(remaining_updates) == 1
    assert db.get_item_from_db(parent_id) is not None

    # Search within update content
    search_results = db.list_items_from_db(search="market research")
    matched_ids = [r["id"] for r in search_results]
    assert parent_id in matched_ids

    # Ask passages include updates
    passages = docs.load_passages(item_id=parent_id)
    update_passages = [p for p in passages if "note update" in p.source_kind]
    assert len(update_passages) >= 1
    assert "expanded market research" in update_passages[0].passage

    # Deleting parent cascades update records
    db.delete_item_from_db(parent_id)
    with db.SessionLocal() as session:
        from sqlalchemy import select
        orphans = session.scalars(select(db.ItemUpdateRecord).where(db.ItemUpdateRecord.item_id == parent_id)).all()
        assert len(orphans) == 0


def test_contextual_update_suggestion(app_env, monkeypatch):
    db = app_env["db"]
    ic = app_env["ic"]
    user_id = app_env["user1"]["id"]
    monkeypatch.setattr("app.database.require_owner_id", lambda: user_id)

    # User has a project note
    parent = db.add_item_to_db("Jaipur Artisan Connect — Project Plan\nStage 1 plan.")
    parent_id = parent["id"]

    # User inputs a development
    text_dev = "Completed interviews with five artisans. Three are interested."
    analysis = ic.IntelligentCaptureService.analyze_capture(text_dev, owner_user_id=user_id)
    assert analysis["decision"] == "EXISTING_NOTE_UPDATE"
    assert analysis["suggested_parent_id"] == parent_id
    assert "Jaipur Artisan Connect" in analysis["suggested_parent_title"]


def test_ambiguous_project_matches(app_env, monkeypatch):
    db = app_env["db"]
    ic = app_env["ic"]
    user_id = app_env["user1"]["id"]
    monkeypatch.setattr("app.database.require_owner_id", lambda: user_id)

    # User has multiple notes for the same project
    db.add_item_to_db("Jaipur Artisan Connect — Project Plan")
    db.add_item_to_db("Jaipur Artisan Connect — Marketing Strategy")
    db.add_item_to_db("Jaipur Artisan Connect — Customer Research")

    # Ambiguous development input
    text_amb = "Completed the next stage of Jaipur Artisan Connect."
    analysis = ic.IntelligentCaptureService.analyze_capture(text_amb, owner_user_id=user_id)
    assert analysis["decision"] == "AMBIGUOUS_INTENT"
    assert len(analysis["candidate_items"]) >= 2


# -------------------------------------------------------------
# 4. API ENDPOINTS & HTTP CONTRACT TESTS
# -------------------------------------------------------------

def test_api_date_validation_rejects_impossible_date(app_env, monkeypatch):
    import app.main as main
    from app.schemas import InboxItemCreate
    from fastapi.responses import JSONResponse

    user_id = app_env["user1"]["id"]
    monkeypatch.setattr("app.main.require_owner_id", lambda: user_id)
    monkeypatch.setattr("app.database.require_owner_id", lambda: user_id)

    # Capture with impossible date
    resp = main.create_item(payload=InboxItemCreate(raw_text="REMIND ME TO WATCH DORAEMON ON 45TH NOVEMBER 2028."))
    assert isinstance(resp, JSONResponse)
    assert resp.status_code == 400
    import json
    data = json.loads(resp.body.decode("utf-8"))
    assert data["status"] == "invalid_date"
    assert "45TH NOVEMBER 2028" in data["message"] or "November only has 30 days" in data["message"]


def test_api_contextual_updates_crud_and_isolation(app_env, monkeypatch):
    import app.main as main
    from app.schemas import InboxItemCreate, ItemUpdateCreate, ItemUpdateUpdate
    from fastapi import HTTPException

    u1_id = app_env["user1"]["id"]
    u2_id = app_env["user2"]["id"]

    # 1. User 1 creates parent note
    monkeypatch.setattr("app.main.require_owner_id", lambda: u1_id)
    monkeypatch.setattr("app.database.require_owner_id", lambda: u1_id)
    res_parent = main.create_item(payload=InboxItemCreate(raw_text="Jaipur Artisan Connect — Project Plan"))
    parent_id = res_parent["id"]

    # 2. User 1 appends update via create_item_update
    res_upd = main.create_item_update(parent_id, payload=ItemUpdateCreate(content="Completed stage 1 prototype.", update_type="progress"))
    upd_id = res_upd["id"]
    assert res_upd["content"] == "Completed stage 1 prototype."

    # 3. User 1 appends update via create_item(as_update_to=parent_id)
    res_upd2 = main.create_item(payload=InboxItemCreate(raw_text="Interviewed five artisans."), as_update_to=parent_id)
    assert len(res_upd2["updates"]) == 2

    # 4. User 1 lists updates
    res_list = main.get_item_updates(parent_id)
    assert len(res_list) == 2

    # 5. User 1 edits update
    res_edit = main.edit_item_update(parent_id, upd_id, payload=ItemUpdateUpdate(content="Completed stage 1 revised prototype."))
    assert res_edit["content"] == "Completed stage 1 revised prototype."

    # 6. User 2 cannot access or edit User 1's updates (Tenant Isolation)
    monkeypatch.setattr("app.main.require_owner_id", lambda: u2_id)
    monkeypatch.setattr("app.database.require_owner_id", lambda: u2_id)

    with pytest.raises(HTTPException) as exc_get:
        main.get_item_updates(parent_id)
    assert exc_get.value.status_code == 404

    with pytest.raises(HTTPException) as exc_edit:
        main.edit_item_update(parent_id, upd_id, payload=ItemUpdateUpdate(content="Hacked content"))
    assert exc_edit.value.status_code == 404

    with pytest.raises(HTTPException) as exc_del:
        main.remove_item_update(parent_id, upd_id)
    assert exc_del.value.status_code == 404

    # 7. User 1 deletes update
    monkeypatch.setattr("app.main.require_owner_id", lambda: u1_id)
    monkeypatch.setattr("app.database.require_owner_id", lambda: u1_id)
    res_del = main.remove_item_update(parent_id, upd_id)
    assert res_del == {"ok": True}

    # 8. Remaining updates count is 1
    res_list_after = main.get_item_updates(parent_id)
    assert len(res_list_after) == 1


def test_api_task_rejects_impossible_date(app_env, monkeypatch):
    import app.main as main
    from app.schemas import InboxItemCreate, CaptureTaskRequest
    from pydantic import ValidationError

    user_id = app_env["user1"]["id"]
    monkeypatch.setattr("app.main.require_owner_id", lambda: user_id)
    monkeypatch.setattr("app.database.require_owner_id", lambda: user_id)

    # 1. Pydantic level rejection of impossible date (e.g. 29th Feb non-leap year or invalid format)
    with pytest.raises(ValidationError):
        CaptureTaskRequest(text="Buy groceries", priority="High", due_on="2027-02-29")

    # 2. Copilot level rejection of natural language impossible date
    from app.schemas import CopilotRequest
    res_cop = main.copilot(payload=CopilotRequest(message="REMIND ME TO WATCH DORAEMON ON 45TH NOVEMBER 2028."))
    assert "November only has 30 days" in res_cop["reply"]
    assert len(res_cop.get("done") or []) == 0  # 0 tasks or reminders created!


def test_api_capture_analyze_endpoint(app_env, monkeypatch):
    import app.main as main
    from app.schemas import CaptureAnalysisRequest

    user_id = app_env["user1"]["id"]
    monkeypatch.setattr("app.main.require_owner_id", lambda: user_id)
    monkeypatch.setattr("app.database.require_owner_id", lambda: user_id)

    data = main.analyze_capture_input(payload=CaptureAnalysisRequest(text="Remind me to watch Doraemon on 45th November 2028"))
    assert data["is_invalid_date"] is True
    assert "45th November 2028" in data["date_error_message"]


