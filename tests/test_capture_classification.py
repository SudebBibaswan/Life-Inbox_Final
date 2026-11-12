"""Real persistence/job/API paths, with provider responses mocked (not a model benchmark)."""
import importlib
import json
import sys

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import func, select


@pytest.fixture
def env(tmp_path, monkeypatch):
    monkeypatch.setenv("DATABASE_URL", f"sqlite:///{tmp_path / 'classification.db'}")
    monkeypatch.setenv("LIFE_INBOX_AUTO_CREATE_TABLES", "1")
    monkeypatch.setenv("LIFE_INBOX_ENV", "local")
    monkeypatch.setenv("LIFE_INBOX_ALLOW_DEV_LOGIN", "1")
    monkeypatch.setenv("LIFE_INBOX_REMINDER_WORKER", "0")
    monkeypatch.setenv("LIFE_INBOX_JOB_WORKER", "0")
    monkeypatch.setenv("LIFE_INBOX_ENGINEERING_CONSOLE_ENABLED", "0")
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
    auth = importlib.import_module("app.auth")
    monkeypatch.setattr(llm, "available", lambda: False)
    monkeypatch.setattr(llm, "provider", lambda: "gemini")
    monkeypatch.setattr(llm, "model_name", lambda *a: "configured-gemini-model")
    calls = []
    def unexpected(*args, **kwargs):
        raise AssertionError("Provider must be mocked explicitly")
    monkeypatch.setattr(llm, "complete", unexpected)
    users = [db.ensure_user(email=f"person{i}@example.test", display_name=f"Person {i}", auth_provider="dev") for i in (1,2)]
    with TestClient(main.app) as client:
        yield {"client": client, "db": db, "service": service, "llm": llm, "auth": auth, "users": users, "calls": calls, "mp": monkeypatch}
    db.engine.dispose()


def answer(kind="TASK", evidence="Call Rahul", confidence=.94, secondary=None):
    return {"primary_type": kind, "secondary_types": secondary or [], "intent_summary": "Meaning of the saved capture.",
        "confidence": confidence, "requires_action": kind in {"TASK", "COMMITMENT"},
        "requires_follow_up": False, "has_deadline": False, "reminder_intent": False,
        "explanation": "Supported by the explicit wording.",
        "evidence": [{"text": evidence, "supports": kind}] if kind != "OTHER" else []}


def enable(env, output):
    env["mp"].setattr(env["llm"], "available", lambda: True)
    def complete(prompt, **kwargs):
        env["calls"].append(prompt)
        return json.dumps(output) if isinstance(output, dict) else output
    env["mp"].setattr(env["llm"], "complete", complete)


def save(env, text):
    db=env["db"]
    db.set_current_owner_id(env["users"][0]["id"])
    return db.add_item_to_db(text)


def run(env):
    from app.services.jobs import BackgroundJobWorker
    return BackgroundJobWorker().process_one()


def view(env, item):
    env["db"].set_current_owner_id(env["users"][0]["id"])
    return env["service"].get_classification(item["id"])


@pytest.mark.parametrize("text,kind", [
    ("I want to learn swimming.","ASPIRATION"),
    ("Remind me to call Rahul tomorrow.","TASK"),
    ("What if I build an AI tool for doctors?","IDEA"),
    ("We decided to use PostgreSQL.","DECISION"),
    ("I promised Kunal I would send the report.","COMMITMENT"),
    ("The payment gateway is blocking the launch.","BLOCKER"),
    ("The meeting went well.","OBSERVATION"),
    ("I think the pricing is too high.","THOUGHT"),
    ("PostgreSQL is a relational database.","INFORMATION"),
])
def test_requested_meanings_through_real_queue_with_mocked_provider(env, text, kind):
    enable(env, answer(kind, text))
    item=save(env,text)
    assert item["classification"]["status"]=="queued"
    assert run(env)
    c=view(env,item)
    assert c["primary_type"]==kind and c["status"]=="ready"
    assert c["provider"]=="gemini" and c["model"]=="configured-gemini-model"
    assert c["classified_at"] and len(c["source_version"])==64
    assert env["db"].get_item_from_db(item["id"])["raw_text"]==text
    assert env["db"].list_tasks_from_db("all")==[]
    assert len(env["calls"])==1


@pytest.mark.parametrize("text", ["Swimming.","Rahul.","Maybe launch in March.","This could work.","Need to think about pricing."])
def test_ambiguous_inputs_remain_unresolved(env,text):
    enable(env,answer("OTHER",confidence=.25))
    item=save(env,text);run(env)
    c=view(env,item)
    assert c["primary_type"]=="GENERAL_NOTE" and c["status"]=="unresolved"
    assert c["requires_action"] is False


def test_multiple_intents_require_grounded_evidence(env):
    text="I promised Rahul that I would prepare the presentation by Friday."
    output=answer("COMMITMENT","I promised Rahul",secondary=["TASK"])
    output.update(evidence=[{"text":"I promised Rahul","supports":"COMMITMENT"},{"text":"prepare the presentation","supports":"TASK"}],has_deadline=True)
    enable(env,output);item=save(env,text);run(env)
    c=view(env,item)
    assert c["secondary_types"]==["TASK"] and c["has_deadline"]


@pytest.mark.parametrize("output", ["invalid JSON", {"primary_type":"TASK"}, answer("INVALID"),
    {**answer(),"confidence":"0.99"}, {**answer(),"evidence":[{"text":"not in source","supports":"TASK"}]}])
def test_malformed_missing_unsupported_and_fabricated_evidence_fail_safely(env,output):
    enable(env,output);item=save(env,"Call Rahul");run(env)
    assert view(env,item)["status"]=="failed"
    assert env["db"].get_item_from_db(item["id"])["raw_text"]=="Call Rahul"


@pytest.mark.parametrize("confidence,status,kind",[(.95,"ready","TASK"),(.7,"uncertain","TASK"),(.3,"unresolved","GENERAL_NOTE")])
def test_confidence_thresholds(env,confidence,status,kind):
    enable(env,answer(confidence=confidence));item=save(env,"Call Rahul");run(env)
    c=view(env,item)
    assert (c["status"],c["primary_type"])==(status,kind)


def test_ai_unavailable_never_prevents_save_and_can_retry_after_connection(env):
    item=save(env,"Call Rahul")
    assert item["classification"]["status"]=="unavailable"
    assert item["classification"]["primary_type"]=="TASK"
    enable(env,answer())
    env["service"].schedule(item["id"],env["users"][0]["id"],retry=True);run(env)
    assert view(env,item)["primary_type"]=="TASK"


@pytest.mark.parametrize(("text", "primary", "secondary"), [
    ("I completed the report and sent it to Rahul.", "COMPLETED_ACTION", "TASK"),
    ("The EntropyAI prototype is blocked because the testing dataset is incomplete.", "BLOCKER", "DEPENDENCY"),
    ("I decided to use subscription pricing because it creates predictable recurring revenue.", "DECISION", "PROJECT_UPDATE"),
    ("I am waiting for Ankit to share the financial model.", "DEPENDENCY", "FOLLOW_UP"),
    ("Here is a reference link about database indexing.", "REFERENCE", "INFORMATION"),
    ("Remember this: my preferred working hours are 9 AM to 5 PM.", "PREFERENCE", None),
])
def test_provisional_meaning_is_useful_without_a_model(env, text, primary, secondary):
    item = save(env, text)
    meaning = item["classification"]
    assert meaning["primary_type"] == primary
    assert meaning["primary_type"] != "OTHER"
    if secondary:
        assert secondary in meaning["secondary_types"]


def test_duplicate_processing_reuses_version_without_extra_calls(env):
    enable(env,answer());item=save(env,"Call Rahul");run(env)
    for _ in range(3):
        env["service"].schedule(item["id"],env["users"][0]["id"],retry=True)
        env["service"].process({"item_id":item["id"],"source_version":view(env,item)["source_version"]},env["users"][0]["id"])
    assert len(env["calls"])==1
    with env["db"].SessionLocal() as s:
        assert s.scalar(select(func.count()).select_from(env["db"].CaptureClassificationRecord))==1


def test_transient_failure_uses_existing_bounded_retry_queue(env):
    enable(env,answer());item=save(env,"Call Rahul")
    env["mp"].setattr(env["llm"],"complete",lambda *a,**k: (_ for _ in ()).throw(TimeoutError("private error")))
    run(env)
    assert view(env,item)["status"]=="failed"
    from app.services.jobs import JobService
    jobs=JobService.list_jobs(owner_user_id=env["users"][0]["id"])
    assert jobs[0]["attempts"]==1 and jobs[0]["status"]=="pending"
    with env["db"].SessionLocal() as s:
        j=s.get(env["db"].BackgroundJobRecord,jobs[0]["id"]);j.run_at="2000-01-01";s.commit()
    enable(env,answer());run(env)
    assert view(env,item)["status"]=="ready"


def test_edit_stales_previous_classification_and_reclassifies(env):
    enable(env,answer());item=save(env,"Call Rahul");run(env)
    version=view(env,item)["source_version"]
    updated=env["db"].update_item_in_db(item["id"],"We decided to use PostgreSQL.")
    assert updated["classification"]["is_stale"]
    assert updated["classification"]["source_version"]!=version
    enable(env,answer("DECISION","We decided"));run(env)
    assert view(env,item)["primary_type"]=="DECISION" and not view(env,item)["is_stale"]


def test_edit_during_provider_call_discards_obsolete_result(env):
    enable(env,answer());item=save(env,"Call Rahul")
    def edit_then_reply(*a,**k):
        env["db"].update_item_in_db(item["id"],"We decided to use PostgreSQL.")
        return json.dumps(answer())
    env["mp"].setattr(env["llm"],"complete",edit_then_reply)
    run(env)
    assert view(env,item)["primary_type"] == "DECISION"
    assert view(env,item)["status"]=="queued"


def test_user_correction_and_source_version_conflict(env):
    from app.schemas import ClassificationCorrection
    enable(env,answer());item=save(env,"Call Rahul");run(env)
    version=view(env,item)["source_version"]
    corrected=env["service"].correct(item["id"],ClassificationCorrection(primary_type="REFERENCE",source_version=version))
    assert corrected["user_corrected"] and corrected["primary_type"]=="REFERENCE"
    env["db"].update_item_in_db(item["id"],"Call Rahul about pricing")
    enable(env,answer());run(env)
    assert view(env,item)["primary_type"]=="REFERENCE" and view(env,item)["is_stale"]
    with pytest.raises(ValueError):
        env["service"].correct(item["id"],ClassificationCorrection(primary_type="TASK",source_version=version))


def test_classification_is_private_in_both_directions(env):
    client,auth=env["client"],env["auth"]
    item=save(env,"Call Rahul")
    for method in ("GET","POST","PATCH"):
        client.cookies.set(auth.SESSION_COOKIE,auth.create_session_token(env["users"][1]["id"]))
        kwargs={"json":{"primary_type":"TASK","source_version":item["classification"]["source_version"]}} if method=="PATCH" else {}
        assert client.request(method,f'/api/items/{item["id"]}/classification',**kwargs).status_code==404
    env["db"].set_current_owner_id(env["users"][1]["id"])
    other=env["db"].add_item_to_db("Person two private source")
    client.cookies.set(auth.SESSION_COOKIE,auth.create_session_token(env["users"][0]["id"]))
    assert client.get(f'/api/items/{other["id"]}/classification').status_code==404


def test_downstream_metadata_and_deletion(env):
    enable(env,answer());item=save(env,"Call Rahul about the pricing plan");run(env)
    client,auth=env["client"],env["auth"]
    client.cookies.set(auth.SESSION_COOKIE,auth.create_session_token(env["users"][0]["id"]))
    assert client.get('/api/items').json()[0]["classification"]["primary_type"]=="TASK"
    assert client.get('/api/search?q=Rahul').json()[0]["classification"]["primary_type"]=="TASK"
    env["mp"].setattr(env["llm"],"available",lambda:False)
    ask=client.post('/api/ask',json={"question":"What about Rahul?"})
    assert ask.status_code==200
    assert ask.json()["citations"][0]["classification"]["primary_type"]=="TASK"
    assert client.get('/api/topics').status_code==200
    task=client.post(f'/api/items/{item["id"]}/task',json={"text":"Call Rahul"})
    assert task.status_code==200
    assert task.json()["sources"][0]["classification"]["primary_type"]=="TASK"
    env["db"].set_current_owner_id(env["users"][0]["id"])
    assert env["db"].delete_item_from_db(item["id"])
    with env["db"].SessionLocal() as s:
        assert s.get(env["db"].CaptureClassificationRecord,item["id"]) is None


def test_capture_api_save_and_enqueue_failure_preserves_note(env):
    client,auth=env["client"],env["auth"]
    client.cookies.set(auth.SESSION_COOKIE,auth.create_session_token(env["users"][0]["id"]))
    env["mp"].setattr(env["service"],"schedule",lambda *a,**k: (_ for _ in ()).throw(RuntimeError("queue down")))
    response=client.post('/api/items',json={"raw_text":"I want to learn swimming."})
    assert response.status_code==200
    assert client.get(f'/api/items/{response.json()["id"]}').status_code==200


def test_intelligence_status_and_backfill_are_owner_scoped(env):
    client, auth = env["client"], env["auth"]
    env["db"].set_current_owner_id(env["users"][0]["id"])
    save(env, "A general historical note.")
    client.cookies.set(auth.SESSION_COOKIE, auth.create_session_token(env["users"][0]["id"]))
    status = client.get('/api/intelligence/status')
    assert status.status_code == 200
    assert status.json()["library_records"] == 1
    queued = client.post('/api/intelligence/backfill?limit=10')
    assert queued.status_code == 200
    client.cookies.set(auth.SESSION_COOKIE, auth.create_session_token(env["users"][1]["id"]))
    assert client.get('/api/intelligence/status').json()["library_records"] == 0


def test_backfill_repairs_an_old_blank_classification_row(env):
    db, service = env["db"], env["service"]
    item = save(env, "I completed the report and sent it to Rahul.")
    with db.SessionLocal() as session:
        row = session.get(db.CaptureClassificationRecord, item["id"])
        row.status = "ready"
        row.result_json = None
        row.result_source_version = None
        row.extraction_status = "ready"
        row.extraction_source_version = row.source_version
        session.commit()
    # The old row is still intelligible before a worker can run.
    assert service.get_classification(item["id"])["primary_type"] == "COMPLETED_ACTION"
    report = service.schedule_entity_backfill(env["users"][0]["id"], limit=10)
    assert report["queued_for_evaluation"] == 1
    with db.SessionLocal() as session:
        row = session.get(db.CaptureClassificationRecord, item["id"])
        assert row.result_json is not None


def test_note_only_prompt_and_redacted_evidence(env):
    save(env,"UNRELATED_PRIVATE_SENTINEL")
    enable(env,answer("INFORMATION","[email hidden]"))
    item=save(env,"Contact example@example.test for details")
    run(env)
    prompt=env["calls"][0]
    assert "UNRELATED_PRIVATE_SENTINEL" not in prompt
    assert "example@example.test" not in prompt
    assert view(env,item)["status"]=="ready"


def test_rich_capture_uses_extracted_source_not_inferred_image_description(env):
    enable(env,answer("INFORMATION","PostgreSQL is a relational database."))
    db=env["db"];db.set_current_owner_id(env["users"][0]["id"])
    with db.SessionLocal() as s:
        item=db.InboxItemRecord(item_type="image",raw_text="INFERRED_DESCRIPTION_NOT_EVIDENCE",
            extracted_text="PostgreSQL is a relational database.",ai_description="OTHER_INFERRED_DESCRIPTION",
            processing_status="ready",owner_user_id=env["users"][0]["id"],created_at="2026-11-11T00:00:00+00:00")
        s.add(item);s.commit();item_id=item.id
    run(env)
    assert "INFERRED_DESCRIPTION_NOT_EVIDENCE" not in env["calls"][0]
    assert "OTHER_INFERRED_DESCRIPTION" not in env["calls"][0]
    assert env["service"].get_classification(item_id)["primary_type"]=="INFORMATION"


def test_gemini_connection_timeout_is_retryable(env):
    assert env["service"]._transient(env["llm"].GeminiAPIError(None,"Connection timed out"))
    assert not env["service"]._transient(env["llm"].GeminiAPIError(403,"Access denied"))


def test_contextual_update_invalidates_the_source_version(env):
    enable(env,answer());item=save(env,"Call Rahul");run(env)
    old=view(env,item)["source_version"]
    env["db"].add_item_update(item["id"],"We decided to use PostgreSQL.")
    assert view(env,item)["is_stale"] and view(env,item)["source_version"]!=old
    enable(env,answer("DECISION","We decided"));run(env)
    assert view(env,item)["primary_type"]=="DECISION"


def test_worker_restores_owner_and_uses_only_the_job_owners_context(env):
    enable(env,answer());item=save(env,"Call Rahul")
    db=env["db"];db.set_current_owner_id(env["users"][1]["id"])
    def complete(prompt, **kwargs):
        assert db.get_current_owner_id()==env["users"][0]["id"]
        return json.dumps(answer())
    env["mp"].setattr(env["llm"],"complete",complete)
    run(env)
    assert db.get_current_owner_id()==env["users"][1]["id"]
    assert view(env,item)["primary_type"]=="TASK"


def test_source_versions_preserve_whitespace_and_update_boundaries(env):
    from types import SimpleNamespace
    source=env["service"].source
    item=SimpleNamespace(item_type="text",raw_text="Call Rahul",extracted_text=None)
    first=source(item,[])[1]
    item.raw_text="Call Rahul "
    assert source(item,[])[1]!=first
    item.raw_text="Call Rahul\n\nTomorrow"
    combined=source(item,[])[1]
    item.raw_text="Call Rahul"
    assert source(item,[{"content":"Tomorrow"}])[1]!=combined
