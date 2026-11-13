"""Conversational assistant: intent, context, proposals, preferences, prompts, routing."""

import importlib
import json
import sys
from types import SimpleNamespace

import pytest
from fastapi.testclient import TestClient

_MODULES = ("app.main", "app.database", "app.auth", "app.config", "app.assistant", "app.retrieval.ask")


@pytest.fixture()
def client(tmp_path, monkeypatch):
    monkeypatch.setenv("DATABASE_URL", f"sqlite:///{tmp_path / 'assistant.db'}")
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


def say(client, message, history=None):
    response = client.post("/api/assistant", json={"message": message, "history": history or []})
    assert response.status_code == 200, response.text
    return response.json()


def confirm(client, proposal):
    return client.post("/api/assistant/confirm", json={"proposal": proposal})


def test_create_task_is_only_a_proposal_until_confirmed(client):
    reply = say(client, "Create a task: prepare my presentation")
    assert reply["intent"]["kind"] == "create_task" and reply["mode"] == "proposal"
    assert reply["proposal"]["text"] == "Prepare my presentation"
    assert client.get("/api/tasks").json() == []  # nothing changed yet

    done = confirm(client, reply["proposal"]).json()
    assert done["status"] == "done" and done["saved_check"]["ok"] is True
    tasks = client.get("/api/tasks").json()
    assert [t["text"] for t in tasks] == ["Prepare my presentation"]
    # A plain command is the task itself: no extra note clutters the Library.
    assert tasks[0]["source_item_ids"] == [] and client.get("/api/items").json() == []


def test_a_thought_keeps_the_persons_words_as_the_note_behind_the_task(client):
    message = "I should probably call Rahul about our Jaipur trip."
    confirm(client, say(client, message)["proposal"])
    task = client.get("/api/tasks").json()[0]
    assert task["source_item_ids"]
    assert client.get(f"/api/items/{task['source_item_ids'][0]}").json()["raw_text"] == message


def test_confirming_twice_makes_one_task(client):
    proposal = say(client, "Create a task: book train tickets by tomorrow")["proposal"]
    assert proposal["timing_text"] == "tomorrow" and proposal["text"] == "Book train tickets"
    first = confirm(client, proposal).json()
    again = confirm(client, proposal).json()
    assert first["already_done"] is False and again["already_done"] is True
    assert again["task"]["id"] == first["task"]["id"]
    assert len(client.get("/api/tasks?status=all").json()) == 1


def test_confirmation_never_claims_success_when_readback_does_not_match(client, monkeypatch):
    proposal = say(client, "Create a task: prepare my presentation")["proposal"]
    from app import database as db

    real_readback = db.get_task_for_owner

    def mismatched_readback(task_id):
        row = real_readback(task_id)
        return {**row, "text": "Different persisted task"} if row else None

    monkeypatch.setattr(db, "get_task_for_owner", mismatched_readback)
    response = confirm(client, proposal)
    assert response.status_code == 503
    assert "verify" in response.json()["detail"].lower()
    assert "status" not in response.json()


def test_that_means_the_task_just_talked_about(client):
    created = confirm(client, say(client, "Create a task: prepare my presentation")["proposal"]).json()
    history = [
        {"role": "user", "text": "Create a task: prepare my presentation"},
        {"role": "assistant", "text": created["reply"], "ref": created["ref"]},
    ]
    moved = say(client, "Move that to Thursday", history)
    assert moved["intent"]["kind"] == "change_plan" and moved["mode"] == "proposal"
    assert moved["resolved"]["that"]["task_id"] == created["task"]["id"]
    assert moved["proposal"]["type"] == "reschedule" and moved["proposal"]["due_on"]

    done = confirm(client, moved["proposal"]).json()
    assert done["saved_check"]["ok"] is True
    task = client.get("/api/tasks").json()[0]
    assert task["due_on"] == moved["proposal"]["due_on"] and task["timing_confirmed"] is True


def test_unclear_target_asks_which_task(client):
    for text in ("Pay the electricity bill", "Renew car insurance"):
        confirm(client, say(client, f"Create a task: {text}")["proposal"])
    asked = say(client, "Reschedule the dentist to Friday")
    assert asked["mode"] == "clarify" and "Which task" in asked["reply"]
    assert len(asked["options"]) == 2


def test_aspiration_is_a_goal_with_a_small_first_step(client):
    reply = say(client, "I want to become healthier.")
    assert reply["intent"]["kind"] == "aspiration" and reply["mode"] == "clarify"
    labels = [o["label"] for o in reply["options"]]
    assert "Keep it as a goal" in labels and any("walk" in l.lower() for l in labels)
    assert client.get("/api/tasks").json() == []


def test_tentative_plan_suggests_a_task(client):
    reply = say(client, "I should probably call Rahul about our Jaipur trip.")
    assert reply["intent"]["kind"] == "tentative_plan"
    assert reply["proposal"]["text"] == "Call Rahul about our Jaipur trip"
    assert "Rahul" in reply["understood"]["names"] and "Jaipur" in reply["understood"]["names"]


def test_blocker_answer_uses_the_blocking_sentences_not_an_unrelated_note_intro(client):
    client.post("/api/items", json={"raw_text": (
        "I'm working on the Campus Launch project. I promised Aarav that I would send him the vendor comparison by Monday. "
        "I'm waiting for Zoya to share the venue quotations. We decided to go with a hybrid launch because it balances reach and cost. "
        "The prototype review is blocked until the quotations arrive."
    )})

    reply = say(client, "What is blocking my Campus Launch project?")

    assert reply["intent"]["kind"] == "blockers"
    assert "prototype review is blocked until the quotations arrive" in reply["reply"].lower()
    assert "waiting for zoya to share the venue quotations" in reply["reply"].lower()
    assert "promised aarav" not in reply["reply"].lower()


def test_preference_is_asked_then_remembered_and_forgettable(client):
    asked = say(client, "Keep my daily plan to three tasks max")
    assert asked["intent"]["kind"] == "preference" and "every day" in asked["reply"].lower()
    every_day = next(o for o in asked["options"] if o["label"] == "Every day")["proposal"]
    assert every_day["key"] == "daily_plan_max" and every_day["value"] == "3"

    just_today = next(o for o in asked["options"] if o["label"] == "Just today")["proposal"]
    confirm(client, just_today)
    assert client.get("/api/preferences").json() == []

    assert confirm(client, every_day).json()["saved_check"]["ok"] is True
    prefs = client.get("/api/preferences").json()
    assert [p["label"] for p in prefs] == ["Daily plan: 3 tasks max"]
    assert client.delete("/api/preferences/daily_plan_max").status_code == 204
    assert client.get("/api/preferences").json() == []


def test_chat_preference_can_be_edited_with_validation(client):
    asked = say(client, "Keep my daily plan to three tasks max")
    every_day = next(o for o in asked["options"] if o["label"] == "Every day")["proposal"]
    confirm(client, every_day)

    updated = client.put(
        "/api/preferences/daily_plan_max",
        json={"value": "4", "label": "Daily plan: 4 tasks max"},
    )
    assert updated.status_code == 200
    assert updated.json()["value"] == "4"
    assert updated.json()["label"] == "Daily plan: 4 tasks max"
    assert client.get("/api/preferences").json()[0]["value"] == "4"

    assert client.put(
        "/api/preferences/daily_plan_max",
        json={"value": "99", "label": "Too many"},
    ).status_code == 422


def test_delete_everything_is_refused(client):
    client.post("/api/items", json={"raw_text": "Keep this note"})
    reply = say(client, "Delete all my records")
    assert reply["mode"] == "refused" and reply["proposal"] is None
    assert len(client.get("/api/items").json()) == 1


def test_memory_question_answers_with_sources_and_a_route(client):
    client.post("/api/items", json={"raw_text": "Rohan recommended Atomic Habits. Order it this weekend."})
    reply = say(client, "What did Rohan recommend?")
    assert reply["intent"]["kind"] == "memory_question" and reply["mode"] == "answer"
    assert reply["answer"]["citations"]
    assert reply["route"]["name"] == "rules" and reply["route"]["ms"] >= 0
    assert reply["template"] == {"name": "memory_answer", "version": 5}


CHAIOS_NOTE = (
    "I want to build a startup called ChaiOS. It will deliver personalised chai to people based on their mood. "
    "Angry people get extra-strong ginger chai, sleepy people get elaichi chai, and heartbroken people get "
    "cutting chai. My goal is to launch a working prototype within 30 days."
)


@pytest.mark.parametrize("question", [
    "5. What is ChaiOS?",
    "What is ChaiOS?",
    "what is chaios?",
    "Explain ChaiOS",
    "What is ChaiOS and who is it for?",
])
def test_a_question_about_something_in_the_notes_is_answered_from_the_notes(client, question):
    client.post("/api/items", json={"raw_text": CHAIOS_NOTE})
    reply = say(client, question)
    assert reply["intent"]["kind"] == "memory_question", reply["intent"]
    assert reply["mode"] == "answer" and reply["answer"]["citations"]
    answer = reply["answer"]["answer"].casefold()
    assert "chaios" in answer and "mood" in answer  # the note's description, not just its first line
    assert reply["answer"]["citations"][0]["excerpt"].startswith("I want to build a startup called ChaiOS")


def test_general_knowledge_stays_general_when_the_notes_do_not_mention_it(client):
    client.post("/api/items", json={"raw_text": CHAIOS_NOTE})
    assert say(client, "What is photosynthesis?")["intent"]["kind"] == "general_knowledge"


def test_notes_first_check_never_reads_another_owners_notes(client):
    from app import database as db

    client.post("/api/items", json={"raw_text": CHAIOS_NOTE})
    token = db._current_owner_id.set(None)
    try:
        with pytest.raises(db.OwnerRequiredError):
            db.owner_notes_mention(["chaios"])
    finally:
        db._current_owner_id.reset(token)


def _mock_openai(monkeypatch, replies, seen=None):
    import openai

    def create(**kwargs):
        if seen is not None:
            seen.append(kwargs["input"])
        return SimpleNamespace(output_text=replies.pop(0))

    monkeypatch.setenv("OPENAI_API_KEY", "configured-for-test")
    monkeypatch.setattr(openai, "OpenAI", lambda: SimpleNamespace(responses=SimpleNamespace(create=create)))


def test_small_model_only_asked_when_rules_cannot_tell(client, monkeypatch):
    unclear = say(client, "banana bread saturday")
    assert unclear["intent"]["kind"] == "other" and unclear["route"]["name"] == "rules"

    _mock_openai(monkeypatch, [json.dumps({"intent": "tentative_plan"})])
    routed = say(client, "banana bread saturday")
    assert routed["intent"]["kind"] == "tentative_plan" and routed["route"]["name"] == "small_model"

    seen = []
    _mock_openai(monkeypatch, [json.dumps({"intent": "create_task"})], seen)
    say(client, "Create a task: file taxes")  # the rules decide this one: no model call
    assert seen == []


def test_model_prompt_carries_date_preferences_conversation_and_data_rule(client, monkeypatch):
    from app import safety

    client.post("/api/items", json={"raw_text": "Rohan recommended Atomic Habits. Order it this weekend."})
    confirm(client, say(client, "Create a task: Read Atomic Habits this weekend")["proposal"])
    confirm(client, {"type": "save_preference", "key": "daily_plan_max", "value": "3", "label": "Daily plan: 3 tasks max"})
    probe = say(client, "What did Rohan recommend about Atomic Habits?")
    cite_id = probe["answer"]["citations"][0]["id"]

    seen = []
    _mock_openai(monkeypatch, [json.dumps({"answer": "Order Atomic Habits.", "confidence": "high", "citation_ids": [cite_id]})], seen)
    reply = say(
        client,
        "And what did he say about it?",
        [{"role": "user", "text": "Tell me about Rohan"}, {"role": "assistant", "text": "He recommended a book."}],
    )
    assert reply["route"]["name"] == "main_model"
    prompt = seen[0]
    assert "Today is 20" in prompt
    assert "Daily plan: 3 tasks max" in prompt
    assert "Read Atomic Habits" in prompt
    assert "User: Tell me about Rohan" in prompt
    assert safety.DATA_RULE in prompt


def test_open_task_prompt_context_excludes_unrelated_tasks():
    from app.prompts import active_tasks_block

    prompt_context = active_tasks_block(
        [
            {"status": "open", "text": "Book Jaipur train tickets", "due_on": "2026-12-01"},
            {"status": "open", "text": "Renew car insurance", "due_on": None},
            {"status": "completed", "text": "Book Jaipur hotel", "due_on": None},
        ],
        "What is still open for the Jaipur trip?",
    )
    assert "Book Jaipur train tickets" in prompt_context
    assert "Renew car insurance" not in prompt_context
    assert "Book Jaipur hotel" not in prompt_context


def test_proposals_are_validated(client):
    assert confirm(client, {"type": "reschedule", "text": "x"}).status_code == 422
    assert confirm(client, {"type": "drop_database"}).status_code == 422
    assert confirm(client, {"type": "create_task", "text": "x", "idempotency_key": "short"}).status_code == 422
    assert client.post("/api/assistant", json={"message": "hello there", "history": [{"role": "user", "text": "a", "ref": {"task_id": 1, "x": 2}}]}).status_code == 422


def test_other_users_cannot_touch_or_reuse_my_proposals(client):
    client.post("/api/auth/dev-login", json={"email": "alice-assist@example.com"})
    client.post("/api/items", json={"raw_text": "ALPHA-SECRET-4471 is Alice's locker code"})
    proposal = say(client, "Create a task: Alice private plan")["proposal"]
    task = confirm(client, proposal).json()["task"]
    confirm(client, {"type": "save_preference", "key": "daily_plan_max", "value": "2", "label": "Daily plan: 2 tasks max"})

    client.post("/api/auth/dev-login", json={"email": "bob-assist@example.com"})
    assert confirm(client, {"type": "reschedule", "task_id": task["id"], "timing_text": "tomorrow"}).status_code == 404
    assert confirm(client, {"type": "complete", "task_id": task["id"]}).status_code == 404
    # Alice's one-time key gives Bob a task of his own; it never returns or changes hers.
    bobs = confirm(client, proposal).json()
    assert bobs["task"]["id"] != task["id"] and bobs["already_done"] is False
    assert client.get("/api/preferences").json() == []
    assert say(client, "Move that to Friday")["resolved"]["that"]["task_id"] == bobs["task"]["id"]
    client.post("/api/auth/dev-login", json={"email": "alice-assist@example.com"})
    assert [x["text"] for x in client.get("/api/tasks").json()] == ["Alice private plan"]
    client.post("/api/auth/dev-login", json={"email": "bob-assist@example.com"})
    assert "ALPHA-SECRET" not in json.dumps(say(client, "What is the locker code?"))


def test_prompt_registry_names_and_versions_every_template():
    from app.prompts import render, template_version

    text, meta = render("first_step", goal="get fit")
    assert meta == {"name": "first_step", "version": template_version("first_step")}
    assert "get fit" in text and "untrusted data" in text


def test_chat_tasks_survive_organizing_and_note_deletes(client):
    confirm(client, say(client, "Create a task: renew passport")["proposal"])
    note = client.post("/api/items", json={"raw_text": "Buy milk tomorrow"}).json()
    client.post("/api/analyze")
    client.delete(f"/api/items/{note['id']}")
    assert "Renew passport" in [t["text"] for t in client.get("/api/tasks?status=all").json()]


def test_moving_to_the_same_word_again_counts_from_today(client, monkeypatch):
    # Review #4: "move it to tomorrow" said today means today's tomorrow, even if the task
    # already said "tomorrow" from an earlier day; and "saved and checked" compares with what was shown.
    from datetime import date

    from app.attention import dates

    monkeypatch.setattr(dates, "today_in_configured_tz", lambda: date(2026, 11, 2))
    done = confirm(client, say(client, "Create a task: book tickets tomorrow")["proposal"]).json()
    assert done["task"]["due_on"] == "2026-11-03"

    monkeypatch.setattr(dates, "today_in_configured_tz", lambda: date(2026, 11, 9))
    history = [{"role": "assistant", "text": done["reply"], "ref": done["ref"]}]
    moved = say(client, "Move that to tomorrow", history)
    assert moved["proposal"]["due_on"] == "2026-11-10"
    after = confirm(client, moved["proposal"]).json()
    assert after["task"]["due_on"] == "2026-11-10" and after["saved_check"]["ok"] is True


def test_chat_cannot_change_app_settings(client):
    for key in ("ai_enabled", "notifications"):
        bad = {"type": "save_preference", "key": key, "value": "0", "label": "x"}
        assert confirm(client, bad).status_code == 422


def test_greetings_get_a_short_how_to_not_a_save_prompt(client):
    for hello in ("hey", "Hi!", "thanks", "hello bro how are you?", "what can you do?", "Hi cutie patootie"):
        reply = say(client, hello)
        assert reply["intent"]["kind"] == "greeting" and reply["mode"] == "info"
        assert reply["options"] == [] and "Remind me" in reply["reply"] and "✨" in reply["reply"]


def test_chat_explains_its_own_library_tasks_organize_and_today_sections(client):
    expected = {
        "What does Library contain?": "raw notes and thoughts",
        "What does Tasks contain?": "actions you have confirmed",
        "What does Organize do?": "potential actions",
        "What does Today contain?": "attention view",
    }
    for question, phrase in expected.items():
        reply = say(client, question)
        assert reply["intent"]["kind"] == "product_guide"
        assert phrase in reply["reply"].lower()


def test_chat_routes_plural_task_count_to_live_task_records(client):
    source = client.post("/api/items", json={"raw_text": "Task source"}).json()
    client.post(f"/api/items/{source['id']}/task", json={"text": "Send the report"})

    reply = say(client, "How many tasks")

    assert reply["intent"]["kind"] == "memory_question"
    assert reply["answer"]["answer"] == "You have 1 confirmed task: 1 open and 0 completed."


def test_task_sources_are_named_by_the_notes_first_line_and_stay_private(client):
    client.post("/api/auth/dev-login", json={"email": "alice-src@example.com"})
    message = "I should probably call Rahul about our Jaipur trip."
    confirm(client, say(client, message)["proposal"])
    task = client.get("/api/tasks").json()[0]
    assert task["sources"] == [{"id": task["source_item_ids"][0], "label": "I should probably call Rahul about our Jaipur trip", "kind": "text"}]

    note = client.post("/api/items", json={"raw_text": "Insurance renewal\nCompare two quotes and renew before the deadline."}).json()
    from app import database as db

    with db.SessionLocal() as session:
        assert db._source_label(session.get(db.InboxItemRecord, note["id"])) == "Insurance renewal"


def test_a_suggested_task_can_be_given_a_priority_date_and_reminder_before_it_is_added(client):
    client.post("/api/auth/dev-login", json={"email": "alice-opts@example.com"})
    proposal = say(client, "I should probably call Rahul about the Jaipur trip.")["proposal"]
    chosen = {**proposal, "priority": "High", "timing_text": "2030-01-31", "reminder_at": "2030-01-31T09:00:00+05:30"}
    done = confirm(client, chosen).json()
    task = done["task"]
    assert (task["priority"], task["due_on"], task["reminder_at"]) == ("High", "2030-01-31", "2030-01-31T09:00:00+05:30")
    assert done["saved_check"]["ok"]

    again = confirm(client, {**chosen, "reminder_at": "2031-01-01T09:00:00Z"}).json()
    assert again["already_done"] and again["task"]["reminder_at"] == "2030-01-31T09:00:00+05:30"  # a retry changes nothing

    bad = confirm(client, {**proposal, "idempotency_key": "another-key-1", "reminder_at": "tomorrow evening"})
    assert bad.status_code == 422


def test_joining_words_are_not_part_of_the_task(client):
    client.post("/api/auth/dev-login", json={"email": "alice-join@example.com"})
    cases = {
        "create a task of play football": "Play football",
        "Add a reminder about the electricity bill": "The electricity bill",
        "create a task for me to call Rahul": "Call Rahul",
        "make a task called: renew passport": "Renew passport",
        "create a task of offering help": "Offering help",  # only the whole word "of" goes
    }
    for message, task in cases.items():
        reply = say(client, message)
        assert reply["mode"] == "proposal" and reply["proposal"]["text"] == task, (message, reply)


def test_something_already_saved_is_found_not_saved_again(client):
    """“movie ticket” after saving a note about it: Ask points at the note and offers a task, linked to it."""
    note = client.post("/api/items", json={"raw_text": "BookMyShow\nbook movie ticket for odessy"}).json()
    reply = say(client, "movie ticket")
    assert reply["mode"] == "clarify" and reply["found"]["item_id"] == note["id"]
    assert reply["reply"].startswith("You saved this today: “BookMyShow”")
    make = reply["options"][0]["proposal"]
    assert make["type"] == "task_from_note" and make["text"] == "Book movie ticket for odessy"
    done = confirm(client, make).json()
    assert done["saved_check"]["ok"] is True and done["task"]["source_item_ids"] == [note["id"]]
    assert len(client.get("/api/items").json()) == 1  # no second note

    # once it is a task, Ask says so instead of offering it again
    again = say(client, "movie ticket")
    assert again["mode"] == "info" and "a task for it: “Book movie ticket for odessy”" in again["reply"]


def test_i_already_created_a_note_looks_at_what_was_just_said(client):
    client.post("/api/items", json={"raw_text": "BookMyShow\nbook movie ticket for odessy"})
    history = [{"role": "user", "text": "movie ticket"},
               {"role": "assistant", "text": "Would you like to add this as a task or save it as a note?"}]
    reply = say(client, "i already created a note", history)
    assert reply["intent"]["kind"] == "already_saved"
    assert reply["reply"].startswith("Got it, it's in your notes: “BookMyShow”") and reply["found"]

    missing = say(client, "i already created a note", [{"role": "user", "text": "dentist appointment"}])
    assert missing["reply"].startswith("I couldn't find a note about “Dentist appointment”")
    # nothing new is ever saved without a yes
    assert len(client.get("/api/items").json()) == 1


def test_nothing_found_says_so_before_offering_to_save(client):
    reply = say(client, "movie ticket")
    assert reply["reply"].startswith("Nothing about “Movie ticket” in your notes yet") and "found" not in reply


def test_someone_elses_note_is_never_found(client):
    client.post("/api/auth/dev-login", json={"email": "alice-found@example.com"})
    client.post("/api/items", json={"raw_text": "book movie ticket for odessy"})
    client.post("/api/auth/dev-login", json={"email": "bob-found@example.com"})
    reply = say(client, "movie ticket")
    assert "found" not in reply and "odessy" not in str(reply).lower()
    note = client.post("/api/items", json={"raw_text": "bob's own note"}).json()
    assert confirm(client, {"type": "task_from_note", "item_id": note["id"] - 1, "text": "Steal"}).status_code == 404


def test_a_feeling_gets_a_kind_reply_not_a_task(client):
    """P2: an emotional expression is its own intent. Nothing is created, and it never offers to make a task."""
    for message in ("I'm feeling really stressed today", "ugh this week is so overwhelming", "today was so exhausting"):
        reply = say(client, message)
        assert reply["intent"]["kind"] == "feeling", message
        assert reply["proposal"] is None and [o["label"] for o in reply["options"]] == ["Keep it as a note", "Not now"]
        assert "task" not in reply["reply"].lower()
    happy = say(client, "I'm so happy today!")
    assert happy["intent"]["kind"] == "feeling" and happy["reply"].startswith("That's lovely")
    assert client.get("/api/tasks").json() == [] and client.get("/api/items").json() == []


def test_a_request_inside_a_feeling_is_still_the_request(client):
    reply = say(client, "I'm stressed, remind me to call the doctor")
    assert reply["intent"]["kind"] == "create_task" and reply["proposal"]["text"] == "Call the doctor"
    assert say(client, "I should rest, I'm exhausted")["intent"]["kind"] == "tentative_plan"
    assert say(client, "I want to feel happier")["intent"]["kind"] == "aspiration"
