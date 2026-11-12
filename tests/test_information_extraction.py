"""Extraction through the shared worker, with mocked provider outputs and real persistence."""
import json

import pytest
from sqlalchemy import func, select

from test_capture_classification import env, answer, enable, save, run


def entity(name, evidence, **extra):
    return {"name":name,"evidence":evidence,"confidence":.96,**extra}


def fact(description, evidence, **extra):
    return {"description":description,"evidence":evidence,"confidence":.94,**extra}


def understand(env, text, data):
    enable(env,{**answer("INFORMATION",text),"extraction":data})
    item=save(env,text)
    assert run(env)
    return item, extracted(env,item)


def extracted(env,item):
    from app.services.extraction import get
    env["db"].set_current_owner_id(env["users"][0]["id"])
    return get(item["id"])


def test_entity_index_groups_current_people_mentions_by_name(env):
    from app.services.extraction import list_entity_index

    first = "Rahul will send the proposal."
    second = "I met Rahul to review the proposal."
    understand(env, first, {"people": [entity("Rahul", first)]})
    second_item, _ = understand(env, second, {"people": [entity("Rahul", second)]})
    env["db"].set_current_owner_id(env["users"][0]["id"])
    people = list_entity_index("people")
    rahul = next(row for row in people if row["normalized_name"] == "rahul")
    assert rahul["source_count"] == 2


def test_people_questions_and_entity_followup_use_complete_index_not_text_search(env):
    from app.retrieval.ask import build_grounded_answer

    people = ("Rahul", "Ankit", "Professor Meera", "Nisha", "Dev", "Kunal", "Aditya")
    items = {}
    for person in people:
        text = f"I discussed the weekly plan with {person}."
        items[person] = understand(env, text, {"people": [entity(person, text)]})[0]
    # A second Rahul mention must aggregate by distinct source records.
    second = "Rahul shared a follow-up update."
    second_item, _ = understand(env, second, {"people": [entity("Rahul", second)]})
    env["db"].set_current_owner_id(env["users"][0]["id"])

    listing = build_grounded_answer("Who are all the people in my Library?")
    assert listing["decision_route"] == "deterministic_entity_index"
    assert {row["name"] for row in listing["entities"]} == set(people)
    assert next(row for row in listing["entities"] if row["name"] == "Rahul")["source_count"] == 2

    followup = build_grounded_answer(
        "There is Rahul also right?",
        history=[{"role": "user", "text": "Who are all the people in my Library?"}],
    )
    assert followup["decision_route"] == "deterministic_entity_confirmation"
    assert "Yes" in followup["answer"] and "2 notes" in followup["answer"]
    assert {source["item_id"] for source in followup["source_records"]} == {items["Rahul"]["id"], second_item["id"]}


def test_people_index_returns_only_people_co_mentioned_with_the_requested_project(env):
    from app.retrieval.ask import build_grounded_answer

    project_text = "Meera and Kabir are working on ChaiOS."
    understand(env, project_text, {
        "people": [entity("Meera", project_text), entity("Kabir", project_text)],
        "projects": [entity("ChaiOS", project_text)],
    })
    unrelated_text = "Rohan is working on a separate project."
    understand(env, unrelated_text, {"people": [entity("Rohan", unrelated_text)]})
    env["db"].set_current_owner_id(env["users"][0]["id"])

    answer = build_grounded_answer("Who are all the people involved in ChaiOS?")

    assert answer["decision_route"] == "deterministic_project_people_index"
    assert [entry["name"] for entry in answer["entities"]] == ["Kabir", "Meera"]
    assert "Rohan" not in answer["answer"]


def test_entity_index_diagnostics_counts_only_current_extractions(env):
    from app.services.classification import entity_index_diagnostics

    text = "Rahul is in this note."
    item, _ = understand(env, text, {"people": [entity("Rahul", text)]})
    env["db"].set_current_owner_id(env["users"][0]["id"])
    report = entity_index_diagnostics(env["users"][0]["id"])
    assert report["library_records"] == 1
    assert report["processed"] == 1 and report["entity_mentions"] == 1
    env["db"].update_item_in_db(item["id"], "Ankit replaces Rahul.")
    report = entity_index_diagnostics(env["users"][0]["id"])
    assert report["stale"] == 1 and report["complete"] is False


def test_local_people_fallback_only_indexes_explicit_names():
    from app.services.extraction import heuristic_people

    data = heuristic_people("I promised Rahul a report and Professor Meera asked for an update.")
    assert {row["name"] for row in data["people"]} == {"Rahul", "Professor Meera"}
    assert heuristic_people("the project is delayed") == {}


def test_account_reset_is_owner_scoped_and_keeps_login(env):
    from app.database import clear_current_owner_data

    item = save(env, "A note that will be erased.")
    env["db"].set_current_owner_id(env["users"][0]["id"])
    result = clear_current_owner_data()
    assert result["deleted_items"] == 1
    assert env["db"].list_items_from_db() == []
    # The reset removes content, not the current user's login row.
    assert env["db"].get_user_by_id(env["users"][0]["id"])["id"] == env["users"][0]["id"]


def test_single_call_extracts_people_actions_commitment_and_deadline(env):
    text="I promised Rahul I would prepare the presentation and send it to Ankit by Friday."
    data={"people":[entity("Rahul",text),entity("Ankit",text,role="recipient")],
        "actions":[fact("Prepare presentation",text),fact("Send presentation",text,recipient="Ankit",deadline="Friday")],
        "commitments":[fact("Send the presentation",text)],
        "dates":[{"original_expression":"Friday","kind":"deadline","evidence":text,"confidence":.9}]}
    item,result=understand(env,text,data)
    assert len(env["calls"])==1
    assert len(result["data"]["people"])==2 and len(result["data"]["actions"])==2
    assert result["source_record_id"]==item["id"] and result["extraction_version"]==1
    assert result["extracted_at"] and result["model"]=="configured-gemini-model"
    assert env["db"].list_tasks_from_db("all")==[]
    assert "organisations" not in result["data"]


def test_first_names_are_searchable_mentions_not_merged_identities(env):
    from app.services.extraction import find_mentions
    for text in ("Rahul will send the proposal.","I met Rahul at the cafe."):
        _,result=understand(env,text,{"people":[entity("Rahul",text)]})
        person=result["data"]["people"][0]
        assert person["resolution_status"]=="unresolved_identity" and "canonical_key" not in person
    mentions=find_mentions("Rahul","people")["mentions"]
    assert len(mentions)==2 and all(m["canonical_key"] is None for m in mentions)


def test_entity_retrieval_matches_name_inside_question_without_partial_name_matches():
    from app.services.extraction import matches_entity
    metadata={"is_stale":False,"data":{"people":[
        {"name":"Rahul","basis":"explicit","evidence":"I promised Rahul"}
    ]}}
    assert matches_entity("What did I do with Rahul?",metadata,"I promised Rahul to go for a walk.")
    assert not matches_entity("What did I do with Rahulya?",metadata,"I promised Rahul to go for a walk.")


def test_org_spelling_variants_and_existing_project_topic(env):
    db=env["db"];db.set_current_owner_id(env["users"][0]["id"])
    topic=db.create_topic_in_db("Life Inbox")
    keys=[]
    for org in ("Masters Union","Masters' Union"):
        text=f"Meet at {org} in Gurgaon to discuss LifeInbox intelligence module."
        _,result=understand(env,text,{"organisations":[entity(org,text)],"places":[entity("Gurgaon",text)],
            "projects":[entity("LifeInbox",text,workstream="intelligence module")]})
        keys.append(result["data"]["organisations"][0]["canonical_key"])
        assert result["data"]["projects"][0]["topic_id"]==topic["id"]
    assert keys[0]==keys[1]


@pytest.mark.parametrize("status",["confirmed","tentative","suggested","rejected"])
def test_decision_status_and_literal_reason_are_preserved(env,status):
    text="We decided to use PostgreSQL because it provides better relational data management."
    _,result=understand(env,text,{"decisions":[{**fact("Use PostgreSQL",text),"status":status,
        "reason":"it provides better relational data management","context":"Database selection"}]})
    assert result["data"]["decisions"][0]["status"]==status


def test_tentative_cannot_be_promoted_and_questions_stay_unresolved(env):
    text="Maybe we should use PostgreSQL. Subscription or one-time pricing is still an open question."
    _,result=understand(env,text,{"decisions":[{**fact("Use PostgreSQL",text),"status":"confirmed"}],
        "questions":[fact("Which pricing model?",text,status="confirmed")],
        "alternatives":[fact("Subscription",text),fact("One-time pricing",text)]})
    assert result["data"]["decisions"][0]["status"]=="tentative"
    assert result["data"]["questions"][0]["status"]=="unresolved"


def test_blockers_dependencies_pending_response_and_responsibility(env):
    text="I cannot finish the proposal until Ankit sends research data. The vendor API is also down."
    _,result=understand(env,text,{"people":[entity("Ankit",text,role="responsible")],
        "blockers":[fact("Research data missing",text,status="waiting"),fact("Vendor API down",text)],
        "dependencies":[fact("Ankit sends research data",text,responsible_person="Ankit",status="waiting")],
        "pending_responses":[fact("Waiting for research data",text,responsible_person="Ankit",status="waiting")]})
    assert len(result["data"]["blockers"])==2
    assert result["data"]["dependencies"][0]["responsible_person"]=="Ankit"


def test_decision_without_reason_promise_without_deadline_and_quantities(env):
    text="We decided to launch Life Inbox. I promised Rahul a report. The budget is ₹5 lakh."
    _,result=understand(env,text,{"decisions":[{**fact("Launch Life Inbox",text),"status":"confirmed"}],
        "commitments":[fact("A report for Rahul",text)],
        "quantities":[{"value":"₹5 lakh","evidence":text,"confidence":.9}]})
    assert "reason" not in result["data"]["decisions"][0]
    assert "deadline" not in result["data"]["commitments"][0]
    assert result["data"]["quantities"][0]["value"]=="₹5 lakh"


@pytest.mark.parametrize("expression,kind,status,date_value,time_value",[
    ("2026-11-20","deadline","resolved","2026-11-20",None),
    ("tomorrow","date","resolved","2026-11-12",None),
    ("next Friday","event_date","requires_confirmation",None,None),
    ("03/04/2027","date","requires_confirmation",None,None),
    ("31 February 2027","date","invalid",None,None),
    ("25:30","time","invalid",None,None),
    ("at 5pm","time","time_only",None,"17:00:00"),
    ("2026-11-20 at 5pm","event_date","resolved","2026-11-20","17:00:00"),
    ("every Monday","recurrence","requires_resolution",None,None),
    ("from 3pm to 5pm","time_range","requires_resolution",None,None),
    ("at 5pm PST","time","requires_resolution",None,None),
    ("2026-11-20T17:00:00+05:30","event_date","requires_resolution",None,None),
])
def test_dates_use_existing_validator_and_capture_anchor(expression,kind,status,date_value,time_value):
    from app.services.extraction import validate_output
    payload={"dates":[{"original_expression":expression,"kind":kind,"evidence":expression,"confidence":.9}]}
    data,_=validate_output(payload,expression,"2026-11-11T10:00:00+05:30","Asia/Kolkata")
    row=data["dates"][0]
    assert row["status"]==status and row["timezone"]=="Asia/Kolkata"
    if date_value: assert row["resolved_date"]==date_value
    if time_value: assert row["resolved_time"]==time_value
    if kind=="time": assert row["resolved_date"] is None and row["resolved_datetime"] is None
    if kind=="date": assert row["resolved_datetime"] is None


def test_daylight_saving_clock_time_is_not_confirmed():
    from app.services.extraction import validate_output
    text="2026-11-01 at 1:30am"
    data,_=validate_output({"dates":[{"original_expression":text,"kind":"event_date","evidence":text,"confidence":.9}]},
        text,"2026-10-20T10:00:00-04:00","America/New_York")
    assert data["dates"][0]["status"]=="requires_confirmation"
    assert data["dates"][0]["resolved_datetime"] is None


@pytest.mark.parametrize("data",[
    {"unsupported_type":[]}, {"people":[entity("Rahul Sharma","Rahul will send it.")]},
    {"actions":[fact("Send it","Rahul will send it.",responsible_person="Ankit")]},
    {"people":[entity("Rahul","not in the note")]},
    {"dates":[{"original_expression":"tomorrow","kind":"invented","evidence":"tomorrow","confidence":.9}]},
])
def test_unsupported_or_invented_attributes_rejected(data):
    from app.services.extraction import validate_output
    with pytest.raises(ValueError):
        validate_output(data,"Rahul will send it. tomorrow","2026-11-11T10:00:00+05:30","Asia/Kolkata")


def test_invalid_extraction_preserves_valid_classification_and_original(env):
    text="Rahul will send it."
    item,result=understand(env,text,{"people":[entity("Ankit",text)]})
    assert result["status"]=="failed"
    assert env["service"].get_classification(item["id"])["status"]=="ready"
    assert env["db"].get_item_from_db(item["id"])["raw_text"]==text


def test_extraction_only_retry_reuses_classification_and_one_call_for_all_types(env):
    from app.services.classification import schedule
    text="Rahul will send it."
    item,_=understand(env,text,{"people":[entity("Ankit",text)]})
    enable(env,{"people":[entity("Rahul",text)]})
    schedule(item["id"],env["users"][0]["id"],retry=True,extract=True);run(env)
    assert extracted(env,item)["data"]["people"][0]["name"]=="Rahul"
    assert "Do not reclassify" in env["calls"][1]
    schedule(item["id"],env["users"][0]["id"],retry=True,extract=True)
    assert len(env["calls"])==2
    with env["db"].SessionLocal() as s:
        assert s.scalar(select(func.count()).select_from(env["db"].CaptureClassificationRecord))==1
        assert s.scalar(select(func.count()).select_from(env["db"].ExtractedMentionRecord))==1


def test_staleness_deletion_and_mentions_invalidation(env):
    from app.services.extraction import find_mentions
    item,_=understand(env,"Rahul is waiting.",{"people":[entity("Rahul","Rahul is waiting.")]})
    env["db"].update_item_in_db(item["id"],"Ankit has replied.")
    assert extracted(env,item)["is_stale"]
    assert find_mentions("Rahul")["mentions"]==[]
    assert env["db"].delete_item_from_db(item["id"])
    run(env)  # a queued obsolete source is safely ignored
    with env["db"].SessionLocal() as s:
        assert s.scalar(select(func.count()).select_from(env["db"].ExtractedMentionRecord))==0


def test_owner_isolation_for_mentions_and_all_extraction_routes(env):
    text="Rahul works at Masters Union."
    item,result=understand(env,text,{"people":[entity("Rahul",text)],"organisations":[entity("Masters Union",text)]})
    client,auth=env["client"],env["auth"]
    client.cookies.set(auth.SESSION_COOKIE,auth.create_session_token(env["users"][1]["id"]))
    for method in ("GET","POST","PATCH"):
        kwargs={"json":{"source_version":result["source_version"],"extraction":{}}} if method=="PATCH" else {}
        assert client.request(method,f'/api/items/{item["id"]}/extraction',**kwargs).status_code==404
    assert client.get('/api/entities/mentions?name=Rahul').json()["mentions"]==[]
    assert client.get('/api/entities/mentions?name=MastersUnion').json()["mentions"]==[]


def test_user_correction_survives_reprocessing_and_rejects_old_version(env):
    from app.schemas import ExtractionCorrection
    from app.services.extraction import correct,SourceConflict,find_mentions
    item,result=understand(env,"Rahul is waiting.",{"people":[entity("Rahul","Rahul is waiting.")]})
    correction=ExtractionCorrection(source_version=result["source_version"],extraction={})
    assert correct(item["id"],correction)["user_corrected"]
    assert find_mentions("Rahul")["mentions"]==[]
    env["db"].update_item_in_db(item["id"],"Rahul has replied.")
    assert extracted(env,item)["is_stale"]
    with pytest.raises(SourceConflict): correct(item["id"],correction)


def test_ai_unavailable_capture_still_saves_and_no_false_extractions(env):
    item=save(env,"Need a proposal for Rahul.")
    value=extracted(env,item)
    assert value["status"]=="unavailable" and value["data"]=={}
    assert env["calls"]==[]


def test_indexed_lookup_search_ask_and_task_metadata(env):
    text="Meeting at Masters Union in Gurgaon about Life Inbox."
    item,_=understand(env,text,{"organisations":[entity("Masters Union",text)],"places":[entity("Gurgaon",text)],"projects":[entity("Life Inbox",text)]})
    client,auth=env["client"],env["auth"]
    client.cookies.set(auth.SESSION_COOKIE,auth.create_session_token(env["users"][0]["id"]))
    assert client.get('/api/entities/mentions?name=MastersUnion').json()["mentions"][0]["item_id"]==item["id"]
    hits=client.get('/api/search?q=MastersUnion').json()
    assert hits[0]["extraction"]["data"]["organisations"][0]["name"]=="Masters Union"
    env["mp"].setattr(env["llm"],"available",lambda:False)
    response=client.post('/api/ask',json={"question":"Where is Masters Union?"})
    assert response.status_code==200
    assert response.json()["citations"][0]["extraction"]["source_record_id"]==item["id"]
    task=client.post(f'/api/items/{item["id"]}/task',json={"text":"Attend meeting"})
    assert task.status_code==200
    assert task.json()["sources"][0]["extraction"]["source_record_id"]==item["id"]


def test_extraction_only_timeout_retries_without_reclassifying(env):
    from app.services.classification import schedule
    item,_=understand(env,"Rahul is waiting.",{"people":[entity("Ankit","Rahul is waiting.")]})
    env["mp"].setattr(env["llm"],"complete",lambda *a,**k: (_ for _ in ()).throw(TimeoutError("private provider error")))
    schedule(item["id"],env["users"][0]["id"],retry=True,extract=True);run(env)
    assert extracted(env,item)["status"]=="failed"
    assert env["service"].get_classification(item["id"])["status"]=="ready"
    with env["db"].SessionLocal() as s:
        job=s.scalar(select(env["db"].BackgroundJobRecord).where(env["db"].BackgroundJobRecord.status=="pending"))
        assert job.attempts==1
        job.run_at="2000-01-01";s.commit()
    enable(env,{"people":[entity("Rahul","Rahul is waiting.")]});run(env)
    assert extracted(env,item)["status"]=="ready"


def test_invalid_json_on_extraction_retry_is_visible_and_does_not_lose_classification(env):
    from app.services.classification import schedule
    item,_=understand(env,"Rahul is waiting.",{"people":[entity("Ankit","Rahul is waiting.")]})
    enable(env,"not json")
    schedule(item["id"],env["users"][0]["id"],retry=True,extract=True);run(env)
    assert extracted(env,item)["status"]=="failed"
    assert env["service"].get_classification(item["id"])["primary_type"]=="INFORMATION"


def test_edit_during_provider_call_discards_both_obsolete_outputs(env):
    text="Rahul is waiting."
    enable(env,{**answer("INFORMATION",text),"extraction":{"people":[entity("Rahul",text)]}})
    item=save(env,text)
    def edited(*a,**k):
        env["db"].update_item_in_db(item["id"],"Ankit has replied.")
        return json.dumps({**answer("INFORMATION",text),"extraction":{"people":[entity("Rahul",text)]}})
    env["mp"].setattr(env["llm"],"complete",edited);run(env)
    assert extracted(env,item)["data"]=={}
    assert extracted(env,item)["status"]=="queued"


def test_correction_api_and_clearing_override_restore_retained_ai_data(env):
    item,value=understand(env,"Rahul is waiting.",{"people":[entity("Rahul","Rahul is waiting.")]})
    client,auth=env["client"],env["auth"]
    client.cookies.set(auth.SESSION_COOKIE,auth.create_session_token(env["users"][0]["id"]))
    path=f'/api/items/{item["id"]}/extraction'
    corrected=client.patch(path,json={"source_version":value["source_version"],"extraction":{}})
    assert corrected.status_code==200 and corrected.json()["data"]=={}
    cleared=client.delete(path+'/correction?source_version='+value["source_version"])
    assert cleared.status_code==200 and cleared.json()["data"]["people"][0]["name"]=="Rahul"
    assert cleared.json()["user_corrected"] is False


def test_contradictory_decisions_are_not_silently_resolved(env):
    text="We decided to use PostgreSQL. Later, we decided to use SQLite instead."
    _,value=understand(env,text,{"decisions":[{**fact("Use PostgreSQL","We decided to use PostgreSQL."),"status":"confirmed"},
        {**fact("Use SQLite","we decided to use SQLite instead."),"status":"confirmed"}]})
    assert len(value["data"]["decisions"])==2


def test_fullnames_and_responsibility_are_never_invented(env):
    text="Someone needs to send the report."
    _,value=understand(env,text,{"actions":[fact("Send report",text)]})
    assert "responsible_person" not in value["data"]["actions"][0]


def test_inferred_mentions_do_not_enter_entity_index(env):
    from app.services.extraction import find_mentions
    _,value=understand(env,"Rahul may be the owner.",{"people":[entity("Rahul","Rahul may be the owner.",basis="inferred",confidence=.5)]})
    assert value["status"]=="uncertain"
    assert find_mentions("Rahul")["mentions"]==[]


@pytest.mark.parametrize("text,basis,status",[("Should we use PostgreSQL?","explicit","unresolved"),
    ("We decided to use PostgreSQL.","inferred","uncertain")])
def test_unresolved_or_inferred_claim_cannot_be_a_confirmed_decision(text,basis,status):
    from app.services.extraction import validate_output
    data,_=validate_output({"decisions":[{**fact("Use PostgreSQL",text,basis=basis),"status":"confirmed"}]},
        text,"2026-11-11T10:00:00+05:30","Asia/Kolkata")
    assert data["decisions"][0]["status"]==status


def test_relative_date_with_contextual_updates_does_not_silently_rebase():
    from app.services.extraction import validate_output
    text="Tomorrow.\n\nLater update."
    data,status=validate_output({"dates":[{"original_expression":"Tomorrow","kind":"deadline","evidence":"Tomorrow.","confidence":.9}]},
        text,"2026-11-11T10:00:00+05:30","Asia/Kolkata",mixed_sources=True)
    assert data["dates"][0]["resolved_date"] is None
    assert data["dates"][0]["status"]=="requires_resolution" and status=="uncertain"
