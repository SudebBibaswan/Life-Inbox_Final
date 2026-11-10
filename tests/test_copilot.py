"""The copilot: say it, and it is done, in English or Hinglish. Only what you asked for is made, each thing
is read back first, it can be undone, and it only ever sees and touches your own notes and tasks."""

import importlib
import sys
from datetime import datetime, timedelta
from zoneinfo import ZoneInfo

import pytest
from fastapi.testclient import TestClient

from app.copilot import find_clock, understand

_MODULES = ("app.main", "app.database", "app.auth", "app.config", "app.assistant", "app.reminders", "app.retrieval.ask")


@pytest.fixture()
def client(tmp_path, monkeypatch):
    monkeypatch.setenv("DATABASE_URL", f"sqlite:///{tmp_path / 'copilot.db'}")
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


def say(client, message, **extra):
    response = client.post("/api/copilot", json={"message": message, "tz": "Asia/Kolkata", **extra})
    assert response.status_code == 200, response.text
    return response.json()


def test_hinglish_and_english_are_understood():
    u = understand("mujhe kal badminton khelne jana hai, iska ek note aur task banao")
    assert (u["kind"], u["note"], u["task"], u["task_text"], u["timing"]) == ("create", True, True, "Play badminton", "tomorrow")
    assert u["note_text"] == "Mujhe kal badminton khelne jana hai"  # the note keeps your own words
    assert understand("I want to go play badminton tomorrow, make a note and task")["task_text"] == "Go play badminton"
    r = understand("kal shaam 6 baje yaad dila dena Rahul ko call karna hai")
    assert (r["task_text"], r["timing"], r["clock"], r["note"]) == ("Call Rahul", "tomorrow", "18:00", False)
    assert understand("remind karo merko 5pm ki khelne thi")["clock"] == "17:00"
    assert understand("mera goa ka note kholo") == {"kind": "open_notes", "query": "goa"}
    assert understand("tasks kholo") == {"kind": "navigate", "view": "tasks"}
    assert understand("what's due today?")["kind"] == "assistant"
    assert understand("add a task")["kind"] == "unclear"
    assert find_clock("5 baje")[0].hour == 17 and find_clock("subah 7 baje")[0].hour == 7 and find_clock("at 9:15 am")[0].minute == 15


def test_a_note_and_a_task_are_made_linked_and_read_back(client):
    out = say(client, "mujhe kal badminton khelne jana hai, iska ek note aur task banao")
    kinds = [d["kind"] for d in out["done"]]
    assert kinds == ["note", "task"] and out["reply"].startswith("Done! Saved a note and added “Play badminton”")
    note_id, task = out["done"][0]["id"], out["done"][1]
    assert client.get(f"/api/items/{note_id}").json()["raw_text"] == "Mujhe kal badminton khelne jana hai"
    saved = next(t for t in client.get("/api/tasks").json() if t["id"] == task["id"])
    tomorrow = (datetime.now(ZoneInfo("Asia/Kolkata")).date() + timedelta(days=1)).isoformat()
    assert saved["text"] == "Play badminton" and saved["source_item_ids"] == [note_id] and saved["due_on"] == tomorrow

    # Undo takes both back
    assert client.post("/api/copilot/undo", json=out["undo"]).json() == {"tasks": 1, "items": 1}
    assert client.get("/api/tasks").json() == [] and client.get("/api/items").json() == []


def test_remind_me_at_5pm_sets_a_reminder_in_your_time_zone(client):
    out = say(client, "remind me at 5pm to call Papa")
    task = out["done"][0]
    assert task["kind"] == "task" and task["text"] == "Call Papa" and out["reply"].startswith("Okay! I'll remind you")
    when = datetime.fromisoformat(task["reminder_at"].replace("Z", "+00:00")).astimezone(ZoneInfo("Asia/Kolkata"))
    assert (when.hour, when.minute) == (17, 0) and when > datetime.now(ZoneInfo("Asia/Kolkata"))
    assert client.get("/api/items").json() == []  # a reminder is a task, not a note

    # the same request id never makes a second task
    first = say(client, "remind me at 6pm to water the plants", request_id="voice-abc12345")
    again = say(client, "remind me at 6pm to water the plants", request_id="voice-abc12345")
    assert first["done"][0]["id"] == again["done"][0]["id"]


def test_open_my_goa_notes_shows_every_goa_note(client):
    for text in ("Goa trip with Sneha in January", "Goa beach hotels to compare", "Packing list for Goa", "Groceries: milk, eggs"):
        client.post("/api/items", json={"raw_text": text})
    out = say(client, "mera goa ka note kholo")
    assert len(out["results"]) == 3 and out["reply"] == "Here are your 3 notes about Goa."
    assert all("goa" in r["title"].lower() for r in out["results"])
    assert say(client, "open my dentist notes")["reply"] == "I couldn't find a note about Dentist."
    assert say(client, "go to today")["navigate"] == "today"


def test_anything_else_goes_to_ask_and_changes_nothing(client):
    out = say(client, "Move the insurance task to Friday")
    assert out["understood"] == "assistant" and out["assistant"]["intent"]["kind"] == "change_plan"
    assert out["done"] == [] and client.get("/api/tasks").json() == []


def test_copilot_is_private(client):
    client.post("/api/auth/dev-login", json={"email": "alice-cop@example.com"})
    client.post("/api/items", json={"raw_text": "Goa trip with Sneha"})
    mine = say(client, "remind me at 5pm to call Papa")
    client.post("/api/auth/dev-login", json={"email": "bob-cop@example.com"})
    assert say(client, "open my goa notes")["results"] == []
    # Bob's undo cannot touch Alice's task
    assert client.post("/api/copilot/undo", json={"tasks": [mine["done"][0]["id"]]}).json() == {"tasks": 0, "items": 0}
    client.post("/api/auth/dev-login", json={"email": "alice-cop@example.com"})
    assert [t["text"] for t in client.get("/api/tasks").json()] == ["Call Papa"]


WEBM = b"\x1aE\xdf\xa3" + b"\x00" * 200  # a WebM header is enough for the checks; the engine is mocked


def test_speech_is_turned_into_text_on_this_computer(client, monkeypatch):
    from app import speech

    monkeypatch.setattr(speech, "local_installed", lambda: True)
    monkeypatch.setattr(speech, "warm_up", lambda: None)
    monkeypatch.setattr(speech, "_transcribe_local", lambda data: {"text": "Open my Goba's note.", "engine": "local", "language": "hi"})
    assert client.get("/api/copilot/voice").json() == {"engine": "local"}
    heard = client.post("/api/copilot/listen", files={"file": ("command.webm", WEBM, "audio/webm")}).json()
    assert heard == {"text": "Open my Goba's note.", "engine": "local", "language": "hi"}

    # a word heard a little wrong still finds the note
    client.post("/api/items", json={"raw_text": "Planning the Goa trip with Sneha"})
    out = say(client, heard["text"])
    assert [r["title"] for r in out["results"]] == ["Planning the Goa trip with Sneha"]


def test_listen_refuses_what_it_should(client, monkeypatch):
    from app import speech

    monkeypatch.setattr(speech, "local_installed", lambda: False)
    monkeypatch.delenv("OPENAI_API_KEY", raising=False)
    assert client.get("/api/copilot/voice").json() == {"engine": None}
    assert client.post("/api/copilot/listen", files={"file": ("command.webm", WEBM, "audio/webm")}).status_code == 503
    monkeypatch.setattr(speech, "local_installed", lambda: True)
    big = WEBM + b"\x00" * speech.MAX_COMMAND_BYTES
    assert client.post("/api/copilot/listen", files={"file": ("command.webm", big, "audio/webm")}).status_code == 413
    assert client.post("/api/copilot/listen", files={"file": ("notes.txt", b"hello", "text/plain")}).status_code == 422


def test_whisper_english_is_understood_too():
    u = understand("I have to call dad to remind me at 5 pm.")
    assert (u["kind"], u["task_text"], u["clock"], u["note"]) == ("create", "Call dad", "17:00", False)
    v = understand("I have to go to badminton tomorrow, make a note and a task")
    assert (v["note"], v["task"], v["timing"]) == (True, True, "tomorrow")
    assert understand("Open my Goba's Note.") == {"kind": "open_notes", "query": "goba"}


# ---- Found while testing the copilot by hand ----
@pytest.mark.parametrize("phrase", ["show overview", "overview kholo", "go to the overview page", "open overview", "dashboard"])
def test_overview_page_is_understood_even_though_it_ends_in_view(phrase):
    assert understand(phrase) == {"kind": "navigate", "view": "overview"}


def test_page_words_are_still_dropped_after_a_page_name():
    assert understand("go to the library page please")["view"] == "library"
    assert understand("open tasks screen")["view"] == "tasks"


def test_reminder_laga_do_leaves_nothing_behind_in_the_task():
    plan = understand("parso Rohan ko call karna hai reminder laga do")
    assert plan["kind"] == "create" and plan["remind"]
    assert plan["task_text"] == "Call Rohan"


def test_time_of_day_after_a_date_is_not_part_of_the_task():
    plan = understand("add task finish slides by next Monday evening")
    assert plan["task_text"] == "Finish slides"
    assert understand("add a task to call the bank tomorrow morning")["task_text"] == "Call the bank"


def test_an_unrelated_request_is_not_called_already_saved(client):
    # a task linked to the closest note used to be reported as "you already have this"
    say(client, "make a note and task for play badminton tomorrow")
    for message in ("snooze the insurance reminder", "play some music", "set the report task to high priority"):
        reply = say(client, message)["reply"]
        assert "already have this" not in reply and "Play badminton" not in reply


def test_task_questions_are_answered_from_your_open_tasks(client):
    assert "caught up" in say(client, "what tasks do I have?")["reply"]
    say(client, "add a task to pay the rent by Friday")
    say(client, "add a task to call Papa tomorrow")
    listed = say(client, "what tasks do I have?")["reply"]
    assert "2 open tasks" in listed and "Pay the rent" in listed and "Call Papa" in listed
    assert say(client, "how many tasks are open?")["reply"] == "You have 2 open tasks."
    assert "Nothing is overdue" in say(client, "what is overdue?")["reply"]
