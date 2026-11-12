"""Feature 3: Relationship Detection, Contextual Connections, Lifecycle, Ask/Search/Today, and Isolation tests."""

import importlib
import json
import sys
from contextlib import contextmanager

import pytest
from fastapi.testclient import TestClient

_MODULES = (
    "app.main",
    "app.database",
    "app.auth",
    "app.config",
    "app.llm",
    "app.assistant",
    "app.retrieval.ask",
    "app.retrieval.search",
    "app.retrieval.understanding",
    "app.services.classification",
    "app.services.extraction",
    "app.services.relationships",
    "app.services.search",
    "app.services.jobs",
    "app.attention.headsup",
)


@contextmanager
def _app_env(tmp_path, monkeypatch, *, dev_login=False):
    monkeypatch.setenv("DATABASE_URL", f"sqlite:///{tmp_path / 'relationships.db'}")
    monkeypatch.setenv("LIFE_INBOX_AUTO_CREATE_TABLES", "1")
    monkeypatch.setenv("LIFE_INBOX_UPLOAD_DIR", str(tmp_path / "uploads"))
    monkeypatch.setenv("LIFE_INBOX_ALLOW_DEV_LOGIN", "true" if dev_login else "false")
    monkeypatch.setenv("LIFE_INBOX_ENV", "local")
    monkeypatch.delenv("OPENAI_API_KEY", raising=False)
    for name in _MODULES:
        sys.modules.pop(name, None)
    main = importlib.import_module("app.main")
    database = importlib.import_module("app.database")
    llm = importlib.import_module("app.llm")
    jobs = importlib.import_module("app.services.jobs")
    try:
        with TestClient(main.app) as client:
            yield {
                "client": client,
                "main": main,
                "db": database,
                "llm": llm,
                "jobs": jobs,
                "new_client": lambda: TestClient(main.app),
            }
    finally:
        database.engine.dispose()
        for name in _MODULES:
            sys.modules.pop(name, None)


@pytest.fixture()
def env(tmp_path, monkeypatch):
    with _app_env(tmp_path, monkeypatch, dev_login=False) as ctx:
        yield ctx


@pytest.fixture()
def multi_env(tmp_path, monkeypatch):
    with _app_env(tmp_path, monkeypatch, dev_login=True) as ctx:
        alice = ctx["new_client"]()
        bob = ctx["new_client"]()
        assert alice.post("/api/auth/dev-login", json={"email": "alice@example.com"}).status_code == 200
        assert bob.post("/api/auth/dev-login", json={"email": "bob@example.com"}).status_code == 200
        yield {**ctx, "alice": alice, "bob": bob}


def _save_note(client, text: str):
    resp = client.post("/api/items", json={"raw_text": text})
    assert resp.status_code == 200, resp.text
    return resp.json()


# 1. Multi-note project grouping & zero duplicate project nodes
def test_multi_note_project_grouping_and_single_project_node(env):
    c = env["client"]
    db = env["db"]

    n1 = _save_note(c, "Started working on Masters Union project pricing model.")
    n2 = _save_note(c, "Ankit is contributing market research for the Masters Union project.")
    n3 = _save_note(c, "Need to finalize Masters Union project presentation by Friday.")

    rels = c.get("/api/relationships", params={"project": "Masters Union"}).json()
    assert len(rels) >= 2
    assert all("Masters Union" in ((r.get("context_project_name") or "") + " " + r["target_label"]) for r in rels)

    with db.SessionLocal() as session:
        proj_nodes = session.query(db.EntityNodeRecord).filter(
            db.EntityNodeRecord.entity_type == "project",
        ).all()
        masters_nodes = [p for p in proj_nodes if "masters union" in p.normalized_name.lower()]
        assert len(masters_nodes) == 1

    item1_rels = c.get(f"/api/items/{n1['id']}/relationships").json()
    assert item1_rels["item_id"] == n1["id"]
    item3 = c.get(f"/api/items/{n3['id']}").json()
    assert item3["relationships"]["total"] >= 1

    ask = c.post("/api/ask", json={"question": "What do I have for Masters Union project?"}).json()
    assert ask["confidence"] != "insufficient"
    assert len(ask["citations"]) >= 2
    assert len(ask.get("relationships", [])) >= 1


def test_project_state_card_is_owner_scoped_and_source_linked(env):
    c = env["client"]
    first = _save_note(
        c,
        "For Campus Launch, I promised Aarav I would send the vendor comparison by Monday.",
    )
    second = _save_note(
        c,
        "The prototype review depends on venue quotations for Campus Launch. Waiting on Zoya for them.",
    )

    response = c.get("/api/projects/Campus%20Launch/state")
    assert response.status_code == 200, response.text
    state = response.json()
    assert state["project"] == "Campus Launch"
    assert state["found"] is True
    assert {person["name"] for person in state["people"]} >= {"Aarav", "Zoya"}
    assert state["commitments"]
    assert state["blockers"]
    assert {source["item_id"] for source in state["sources"]} >= {first["id"], second["id"]}
    assert all(entry["source_item_id"] for entry in state["recent_evidence"])


def test_project_state_card_does_not_include_another_users_sources(multi_env):
    alice, bob = multi_env["alice"], multi_env["bob"]
    alice_item = _save_note(alice, "For ChaiOS, I promised Meera the launch brief.")
    bob_item = _save_note(bob, "For ChaiOS, I promised Rohan a private budget.")

    state = alice.get("/api/projects/ChaiOS/state").json()
    assert state["found"] is True
    source_ids = {source["item_id"] for source in state["sources"]}
    assert alice_item["id"] in source_ids
    assert bob_item["id"] not in source_ids
    assert "Rohan" not in {person["name"] for person in state["people"]}


# 2. Commitment direction fidelity (User -> Rahul vs Ankit -> User)
def test_commitment_direction_fidelity_and_ask_direction(env):
    c = env["client"]
    note = _save_note(c, "I promised Rahul I would send the report by Friday. Ankit promised me the market data.")
    rels = c.get(f"/api/items/{note['id']}/relationships").json()["relationships"]

    user_promised = [r for r in rels if r["relation_type"] == "USER_PROMISED_TO_PERSON"]
    person_promised = [r for r in rels if r["relation_type"] == "PERSON_PROMISED_TO_USER"]
    assert any(r["source_label"] == "User" and r["target_label"] == "Rahul" for r in user_promised)
    assert any(r["source_label"] == "Ankit" and r["target_label"] == "User" for r in person_promised)
    assert not any(r["source_label"] == "Rahul" for r in person_promised)

    ask_mine = c.post("/api/ask", json={"question": "What did I promise Rahul?"}).json()
    assert "report" in ask_mine["answer"].lower()
    assert any(r["relation_type"] == "USER_PROMISED_TO_PERSON" for r in ask_mine.get("relationships", []))


# 3. Dependency linking & Task relationship context + Heads-Up integration
def test_dependency_linking_and_task_relationship_context(env):
    c = env["client"]
    note = _save_note(
        c,
        "Submit proposal depends on financial projections for Masters Union project. Waiting on Ankit for market research.",
    )
    rels = c.get(f"/api/items/{note['id']}/relationships").json()["relationships"]
    assert any(r["relation_type"] == "TASK_DEPENDS_ON" for r in rels)
    assert any(r["relation_type"] == "USER_WAITING_FOR_PERSON" and r["target_label"] == "Ankit" for r in rels)

    task_resp = c.post(
        f"/api/items/{note['id']}/task",
        json={"text": "Submit proposal for Masters Union project"},
    )
    assert task_resp.status_code == 200, task_resp.text
    task = task_resp.json()
    assert task.get("relationship_context") is not None
    assert "Ankit" in task["relationship_context"]["people"]
    assert len(task["relationship_context"]["dependencies"]) >= 1

    attention = c.get("/api/attention").json()
    assert "relationships" in attention
    assert len(attention["relationships"]["waiting_or_blocked"]) >= 1


# 4. Chronological dependency resolution preserving history
def test_chronological_dependency_resolution_preserves_history(env):
    c = env["client"]
    n1 = _save_note(c, "Financial projections depend on market research. Waiting on Ankit to send market research.")
    initial = c.get(f"/api/items/{n1['id']}/relationships").json()["relationships"]
    waiting = [r for r in initial if r["relation_type"] in {"USER_WAITING_FOR_PERSON", "TASK_BLOCKED_BY_PERSON", "TASK_DEPENDS_ON"}]
    assert waiting and all(r["status"] == "ACTIVE" for r in waiting)

    n2 = _save_note(c, "Ankit sent market research today.")
    updated = c.get(f"/api/items/{n1['id']}/relationships", params={"include_inactive": "true"}).json()["relationships"]
    resolved = [r for r in updated if r["status"] == "RESOLVED"]
    assert len(resolved) >= 1
    assert any(r["resolved_by_item_id"] == n2["id"] for r in resolved)
    assert any(
        any(h["previous_status"] == "ACTIVE" and h["new_status"] == "RESOLVED" for h in r.get("history", []))
        for r in resolved
    )

    catch_up = c.get("/api/relationships/catch-me-up").json()
    assert len(catch_up["resolved_blockers"]) >= 1


# 5. Multi-person separation (meeting attendance vs specific responsibility)
def test_multi_person_separation_does_not_misassign_responsibility(env):
    c = env["client"]
    note = _save_note(c, "Met with Nisha and Rahul about the client launch. Rahul will send the deck tomorrow.")
    rels = c.get(f"/api/items/{note['id']}/relationships").json()["relationships"]

    met_people = {r["target_label"] for r in rels if r["relation_type"] == "USER_MET_PERSON"}
    assert {"Nisha", "Rahul"} <= met_people

    responsible = [r for r in rels if r["relation_type"] == "PERSON_RESPONSIBLE_FOR_ACTION"]
    assert any(r["source_label"] == "Rahul" and "deck" in r["target_label"].lower() for r in responsible)
    assert not any(r["source_label"] == "Nisha" for r in responsible)

    ask = c.post("/api/ask", json={"question": "Who is responsible for the deck?"}).json()
    assert "rahul" in ask["answer"].lower()
    assert not any(r["source_label"] == "Nisha" and r["relation_type"] == "PERSON_RESPONSIBLE_FOR_ACTION" for r in ask.get("relationships", []))


# 6. Ambiguous discussion does NOT invent tasks or commitments
def test_ambiguous_discussion_does_not_invent_tasks_or_commitments(env):
    c = env["client"]
    note = _save_note(c, "Had a quick chat with Dev about Q3 hiring options.")
    rels = c.get(f"/api/items/{note['id']}/relationships").json()["relationships"]

    assert c.get("/api/tasks").json() == []
    assert not any(
        r["relation_type"] in {"USER_PROMISED_TO_PERSON", "PERSON_PROMISED_TO_USER", "PERSON_RESPONSIBLE_FOR_TASK"}
        for r in rels
    )


# 7. Decision + reason + chronological superseding preserving history
def test_decision_with_reason_and_superseding_history(env):
    c = env["client"]
    d1 = _save_note(
        c,
        "For SaaS launch, decided to use annual pricing because enterprise buyers prefer annual contracts.",
    )
    r1 = c.get(f"/api/items/{d1['id']}/relationships").json()["relationships"]
    assert any(r["relation_type"] == "DECISION_HAS_REASON" and r["status"] == "ACTIVE" for r in r1)

    d2 = _save_note(
        c,
        "For SaaS launch, switched from annual pricing to subscription pricing because of predictable recurring revenue.",
    )
    decisions_after = c.get("/api/relationships/decisions").json()["decisions"]
    statuses = {d["decision"].lower(): d["status"] for d in decisions_after}
    assert any("subscription" in k and v == "ACTIVE" for k, v in statuses.items())

    old_hist = c.get(f"/api/items/{d1['id']}/relationships", params={"include_inactive": "true"}).json()["relationships"]
    assert any(
        r["status"] == "SUPERSEDED"
        and any(h["new_status"] == "SUPERSEDED" for h in r.get("history", []))
        for r in old_hist
    )
    assert d2["id"] != d1["id"]


# 8. Uncertain / speculative event & attendance guard
def test_uncertain_event_stays_uncertain_and_not_confirmed_in_ask(env):
    c = env["client"]
    note = _save_note(c, "Maybe Rahul and I should play kabaddi this weekend.")
    rels = c.get(f"/api/items/{note['id']}/relationships").json()["relationships"]
    assert len(rels) >= 1
    assert all(r["status"] == "UNCERTAIN" for r in rels)

    ask = c.post("/api/ask", json={"question": "Did Rahul and I play kabaddi?"}).json()
    assert "confirmed" not in ask["answer"].lower() or "tentative" in ask["answer"].lower() or "uncertain" in ask["answer"].lower()
    assert "maybe" in ask["answer"].lower() or "uncertain" in ask["answer"].lower() or "tentative" in ask["answer"].lower()

    _save_note(c, "Scheduled dinner with Maya on Friday.")
    dinner_ask = c.post("/api/ask", json={"question": "What happened at dinner with Maya?"}).json()
    assert "attended" not in dinner_ask["answer"].lower()


# 9. Source note edit staleness & refresh
def test_source_note_edit_refreshes_relationships_without_stale_leakage(env):
    c = env["client"]
    note = _save_note(c, "Waiting on Rahul for financial projections.")
    rels1 = c.get(f"/api/items/{note['id']}/relationships").json()["relationships"]
    assert any(r["target_label"] == "Rahul" and r["status"] == "ACTIVE" for r in rels1)

    edited = c.put(f"/api/items/{note['id']}", json={"raw_text": "Waiting on Ankit for financial projections."})
    assert edited.status_code == 200
    rels_active = c.get(f"/api/items/{note['id']}/relationships").json()["relationships"]
    assert any(r["target_label"] == "Ankit" and r["status"] == "ACTIVE" for r in rels_active)
    assert not any(r["target_label"] == "Rahul" and r["status"] == "ACTIVE" for r in rels_active)

    rels_all = c.get(f"/api/items/{note['id']}/relationships", params={"include_inactive": "true"}).json()["relationships"]
    assert any(r["target_label"] == "Rahul" and r["status"] == "INVALIDATED" for r in rels_all)


# 10. Idempotent processing (zero duplicates) & unresolved bare first name across unrelated notes
def test_idempotent_sync_and_unresolved_first_name_safety(env):
    c = env["client"]
    db = env["db"]
    from app.services.relationships import sync_item_relationships

    note = _save_note(c, "I promised Rahul I would send the agenda.")
    first = c.get(f"/api/items/{note['id']}/relationships").json()["relationships"]

    uid = db.get_or_create_default_owner_id()
    db.set_current_owner_id(uid)
    with db.SessionLocal() as session:
        rec = session.get(db.InboxItemRecord, note["id"])
        sync_item_relationships(session, rec)
        sync_item_relationships(session, rec)
        session.commit()

    second = c.get(f"/api/items/{note['id']}/relationships").json()["relationships"]
    assert len(second) == len(first)

    n2 = _save_note(c, "Saw Rahul at the airport.")
    with db.SessionLocal() as session:
        rahul_nodes = session.query(db.EntityNodeRecord).filter(
            db.EntityNodeRecord.entity_type == "person",
            db.EntityNodeRecord.normalized_name == "rahul",
        ).all()
        assert len(rahul_nodes) >= 1
        assert all(node.ambiguity_status == "unresolved_identity" and node.canonical_key is None for node in rahul_nodes)
    assert n2["id"] != note["id"]


# 11. Two-user isolation across all relationship APIs, tasks, Ask, Search, and Heads-Up
def test_two_user_isolation_for_relationships(multi_env):
    alice = multi_env["alice"]
    bob = multi_env["bob"]

    a_note = _save_note(
        alice,
        "For Project Falcon, I promised Nisha to deliver the prototype. Decided to use PostgreSQL because of reliability.",
    )
    a_rels = alice.get(f"/api/items/{a_note['id']}/relationships").json()["relationships"]
    assert len(a_rels) >= 1
    rel_id = a_rels[0]["id"]

    assert bob.get("/api/relationships").json() == []
    assert bob.get(f"/api/items/{a_note['id']}/relationships").status_code == 404
    assert bob.patch(f"/api/relationships/{rel_id}", json={"user_confirmed": True}).status_code == 404
    assert bob.post(f"/api/relationships/{rel_id}/dismiss").status_code == 404
    assert bob.get("/api/relationships/decisions").json() == {"decisions": []}

    catch_up_bob = bob.get("/api/relationships/catch-me-up").json()
    assert catch_up_bob["pending_commitments"] == []
    assert catch_up_bob["waiting_or_blocked"] == []

    bob_ask = bob.post("/api/ask", json={"question": "What did I promise Nisha for Project Falcon?"}).json()
    assert bob_ask["confidence"] == "insufficient"
    assert "Nisha" not in bob_ask["answer"]
    assert "Falcon" not in bob_ask["answer"]
    assert bob_ask.get("relationships", []) == []


def test_saved_place_restores_project_context_in_catch_up_and_ask(env):
    c = env["client"]
    note = _save_note(c, "For Project Falcon, finish the onboarding checklist before the client review.")
    task = c.post(f"/api/items/{note['id']}/task", json={"text": "Finish Falcon onboarding checklist"})
    assert task.status_code == 200
    saved = c.post("/api/saved-places", json={
        "project": "Project Falcon",
        "current_objective": "Prepare for the client review",
        "last_completed_step": "Drafted the onboarding checklist",
        "unfinished_work": "Complete the compliance section",
        "decisions": "Use the revised onboarding flow",
        "blockers": "Waiting for client branding",
        "people": ["Nisha"],
        "next_action": "Ask Nisha for the brand assets",
        "item_ids": [note["id"]],
        "task_ids": [task.json()["id"]],
    })
    assert saved.status_code == 200, saved.text
    place = saved.json()
    assert place["project"] == "Project Falcon"

    catch_up = c.get("/api/relationships/catch-me-up")
    assert catch_up.status_code == 200
    assert catch_up.json()["saved_places"][0]["next_action"] == "Ask Nisha for the brand assets"

    ask = c.post("/api/ask", json={"question": "Resume Project Falcon"})
    assert ask.status_code == 200, ask.text
    assert ask.json()["saved_places"][0]["id"] == place["id"]

    updated = c.post("/api/saved-places", json={
        "id": place["id"], "project": "Project Falcon", "next_action": "Send Nisha the checklist",
    })
    assert updated.status_code == 200
    assert c.get("/api/saved-places").json()["saved_places"][0]["next_action"] == "Send Nisha the checklist"
    assert c.delete(f"/api/saved-places/{place['id']}").status_code == 204


def test_saved_places_are_owner_scoped(multi_env):
    alice, bob = multi_env["alice"], multi_env["bob"]
    saved = alice.post("/api/saved-places", json={"project": "Alice private project", "next_action": "Keep working"})
    assert saved.status_code == 200
    assert bob.get("/api/saved-places").json() == {"saved_places": []}
    assert bob.get("/api/relationships/catch-me-up").json()["saved_places"] == []
    assert bob.delete(f"/api/saved-places/{saved.json()['id']}").status_code == 404


def test_ask_task_count_uses_tasks_without_note_or_model(env):
    c = env["client"]
    first = _save_note(c, "First task source.")
    second = _save_note(c, "Second task source.")
    assert c.post(f"/api/items/{first['id']}/task", json={"text": "First open task"}).status_code == 200
    assert c.post(f"/api/items/{second['id']}/task", json={"text": "Second open task"}).status_code == 200

    answer = c.post("/api/ask", json={"question": "How many tasks do I have?"})
    assert answer.status_code == 200, answer.text
    data = answer.json()
    assert data["answer"] == "You have 2 open tasks."
    assert data["confidence"] == "high"
    assert data["mode"] == "extractive_fallback"
    assert data["engine"]["used_model"] is False
    assert data["engine"]["notice"] == "Answered directly from your open Tasks."


def test_ask_today_plan_uses_due_tasks_without_note_or_model(env):
    from app.attention.dates import today_in_configured_tz

    c = env["client"]
    today = today_in_configured_tz().isoformat()
    first = _save_note(c, "Task source one.")
    second = _save_note(c, "Task source two.")
    assert c.post(f"/api/items/{first['id']}/task", json={"text": "Send the proposal", "priority": "High", "due_on": today}).status_code == 200
    assert c.post(f"/api/items/{second['id']}/task", json={"text": "Update the spreadsheet", "priority": "Low", "due_on": today}).status_code == 200

    answer = c.post("/api/ask", json={"question": "What should I do today?"})
    assert answer.status_code == 200, answer.text
    data = answer.json()
    assert data["answer"].startswith("Today, focus on: Send the proposal (due today)")
    assert "Update the spreadsheet (due today)" in data["answer"]
    assert data["confidence"] == "high"
    assert data["engine"]["used_model"] is False
    assert data["engine"]["notice"] == "Answered directly from your open Tasks."


def test_ask_task_queries_use_structured_records_without_note_search(env):
    c = env["client"]
    undated = _save_note(c, "Unscheduled task source.")
    dated = _save_note(c, "Scheduled task source.")
    assert c.post(f"/api/items/{undated['id']}/task", json={"text": "Sort receipts", "priority": "Medium"}).status_code == 200
    assert c.post(f"/api/items/{dated['id']}/task", json={"text": "File taxes", "priority": "High", "due_on": "2030-01-31"}).status_code == 200

    answer = c.post("/api/ask", json={"question": "Which tasks have no due date?"})
    assert answer.status_code == 200, answer.text
    data = answer.json()
    assert data["answer"] == "Open tasks without a due date (1): Sort receipts."
    assert "File taxes" not in data["answer"]
    assert data["engine"]["used_model"] is False


def test_ask_overall_status_uses_task_facts_without_note_search(env):
    from app.attention.dates import today_in_configured_tz

    c = env["client"]
    source = _save_note(c, "Status task source.")
    today = today_in_configured_tz().isoformat()
    task = c.post(f"/api/items/{source['id']}/task", json={"text": "Send update", "due_on": today})
    assert task.status_code == 200

    answer = c.post("/api/ask", json={"question": "How am I doing overall?"})
    assert answer.status_code == 200, answer.text
    data = answer.json()
    assert data["answer"] == "Overall: You have 1 open task, 0 completed, 1 due today. Your next focus is what is due today."
    assert data["confidence"] == "high"
    assert data["engine"]["used_model"] is False


# 12. Deleted source note invalidation & scrubbing (both direct item and resolver note)
def test_deleted_source_note_invalidates_and_restores_unresolved_dependency(env):
    c = env["client"]
    db = env["db"]

    blocker_note = _save_note(c, "Proposal submission depends on legal review. Waiting on Ankit for legal review.")
    resolver_note = _save_note(c, "Ankit finished legal review today.")

    resolved_rels = c.get(f"/api/items/{blocker_note['id']}/relationships").json()["relationships"]
    assert any(r["status"] == "RESOLVED" for r in resolved_rels)

    assert c.delete(f"/api/items/{resolver_note['id']}").status_code == 204
    after_resolver_delete = c.get(f"/api/items/{blocker_note['id']}/relationships").json()["relationships"]
    assert all(r["resolved_by_item_id"] is None for r in after_resolver_delete)
    assert any(r["status"] == "ACTIVE" for r in after_resolver_delete)

    with db.SessionLocal() as session:
        dead_rels = session.query(db.RelationshipRecord).filter(
            db.RelationshipRecord.source_item_id == resolver_note["id"]
        ).all()
        assert all(r.status == "INVALIDATED" and r.evidence_excerpt == "" for r in dead_rels)

    assert c.delete(f"/api/items/{blocker_note['id']}").status_code == 204
    assert c.get("/api/relationships").json() == []


# 13. Mocked Gemini worker integration + user Confirm / Correct / Dismiss durability
def test_mocked_ai_relationship_extraction_and_user_controls(env, monkeypatch):
    c = env["client"]
    llm = env["llm"]
    jobs = env["jobs"]

    text = "I promised Priya I would review the Q4 budget for Atlas project."
    mock_payload = {
        "primary_type": "COMMITMENT",
        "secondary_types": [],
        "confidence": 0.92,
        "status": "ready",
        "explanation": "Commitment to Priya for Atlas project.",
        "intent_summary": "Review Q4 budget for Atlas.",
        "evidence": [{"text": text, "supports": "COMMITMENT"}],
        "suggested_actions": [],
        "extraction": {
            "people": [{"name": "Priya", "role": "stakeholder", "evidence": text, "confidence": 0.95}],
            "projects": [{"name": "Atlas", "evidence": text, "confidence": 0.9}],
            "commitments": [
                {"description": "review the Q4 budget", "recipient": "Priya", "evidence": text, "confidence": 0.93}
            ],
            "relationships": [
                {
                    "relation_type": "USER_PROMISED_TO_PERSON",
                    "source_label": "User",
                    "source_type": "person",
                    "target_label": "Priya",
                    "target_type": "person",
                    "role": "review the Q4 budget",
                    "project": "Atlas",
                    "evidence": text,
                    "basis": "explicit",
                    "status": "ACTIVE",
                    "confidence": 0.95,
                }
            ],
        },
    }

    monkeypatch.setattr(llm, "available", lambda: True)
    monkeypatch.setattr(llm, "provider", lambda: "gemini")
    monkeypatch.setattr(llm, "model_name", lambda: "configured-gemini-model")
    monkeypatch.setattr(llm, "complete", lambda *args, **kwargs: json.dumps(mock_payload))

    note = _save_note(c, text)
    worker = jobs.BackgroundJobWorker()
    assert worker.process_one() is True

    rels = c.get(f"/api/items/{note['id']}/relationships").json()["relationships"]
    assert any(r["target_label"] == "Priya" and r["relation_type"] == "USER_PROMISED_TO_PERSON" for r in rels)

    target_rel = next(r for r in rels if r["target_label"] == "Priya")
    confirmed = c.patch(
        f"/api/relationships/{target_rel['id']}",
        json={"user_confirmed": True, "role": "review the Q4 budget carefully"},
    )
    assert confirmed.status_code == 200
    assert confirmed.json()["user_confirmed"] is True
    assert confirmed.json()["user_corrected"] is True
    assert confirmed.json()["role"] == "review the Q4 budget carefully"

    dismissed = c.post(f"/api/relationships/{target_rel['id']}/dismiss")
    assert dismissed.status_code == 200
    assert dismissed.json()["dismissed"] is True
    remaining = c.get(f"/api/items/{note['id']}/relationships").json()["relationships"]
    assert all(r["id"] != target_rel["id"] for r in remaining)
