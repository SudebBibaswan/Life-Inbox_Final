"""Scanned PDFs (page citations), image understanding, and server-side reminders."""

import importlib
import io
import json
import sys
from datetime import datetime, timedelta, timezone
from types import SimpleNamespace

import pytest
from fastapi.testclient import TestClient
from PIL import Image
from pypdf import PdfReader, PdfWriter

from tests.image_fixtures import make_png_bytes
from tests.pdf_fixtures import make_text_pdf

_MODULES = ("app.main", "app.database", "app.auth", "app.config", "app.assistant",
            "app.reminders", "app.retrieval.ask", "app.capture.image_extract", "app.capture.pdf_extract")


@pytest.fixture()
def client(tmp_path, monkeypatch):
    monkeypatch.setenv("DATABASE_URL", f"sqlite:///{tmp_path / 'capture.db'}")
    monkeypatch.setenv("LIFE_INBOX_AUTO_CREATE_TABLES", "1")
    monkeypatch.setenv("LIFE_INBOX_UPLOAD_DIR", str(tmp_path / "uploads"))
    monkeypatch.setenv("LIFE_INBOX_REMINDER_WORKER", "0")
    monkeypatch.delenv("OPENAI_API_KEY", raising=False)
    monkeypatch.delenv("LIFE_INBOX_ENABLE_VISION", raising=False)
    for name in _MODULES:
        sys.modules.pop(name, None)
    main = importlib.import_module("app.main")
    database = importlib.import_module("app.database")
    with TestClient(main.app) as test_client:
        yield test_client
    database.engine.dispose()
    for name in _MODULES:
        sys.modules.pop(name, None)


def scanned_pdf(pages: int = 3, text_page: int | None = None) -> bytes:
    """A PDF whose pages are pictures (like a scan); one page can hold real text instead."""
    writer = PdfWriter()
    for number in range(1, pages + 1):
        if number == text_page:
            writer.add_page(PdfReader(io.BytesIO(make_text_pdf("Typed page with real text"))).pages[0])
            continue
        picture = Image.new("RGB", (400, 520), (250, 250, 250))
        buffer = io.BytesIO()
        picture.save(buffer, format="PDF")
        writer.add_page(PdfReader(io.BytesIO(buffer.getvalue())).pages[0])
    out = io.BytesIO()
    writer.write(out)
    return out.getvalue()


def fake_ocr(by_call):
    calls = iter(by_call)

    def run_ocr(data):
        text = next(calls, "")
        return {"text": text, "provider": "tesseract", "available": True, "note": None if text else "no text"}

    return run_ocr


def upload_pdf(client, data, name="scan.pdf"):
    return client.post("/api/items/pdf", files={"file": (name, data, "application/pdf")}).json()


# ---- W4: scanned PDFs ----------------------------------------------------------------------------

def test_scanned_pdf_is_read_page_by_page_and_answers_cite_the_page(client, monkeypatch):
    from app.capture import image_extract

    monkeypatch.setattr(image_extract, "run_ocr", fake_ocr([
        "Policy schedule and premium details",
        "Claim limit is 5,00,000 rupees per year with room rent capped at 25,000",
        "Exclusions and waiting periods",
    ]))
    item = upload_pdf(client, scanned_pdf(3))
    assert item["processing_status"] == "ready"
    pages = item["capture_meta"]["pages"]
    assert [p["page"] for p in pages] == [1, 2, 3] and all(p["source"] == "ocr" for p in pages)
    assert "read by OCR" in item["capture_meta"]["doubts"][0]

    ask = client.post("/api/ask", json={"question": "What is the claim limit per year?"}).json()
    top = ask["citations"][0]
    assert top["page"] == 2 and "page 2" in top["source_kind"]
    assert top["preview_url"].endswith("#page=2")


def test_mixed_pdf_reads_typed_pages_directly_and_scanned_pages_by_ocr(client, monkeypatch):
    from app.capture import image_extract

    monkeypatch.setattr(image_extract, "run_ocr", fake_ocr(["Scanned appendix about warranty terms"]))
    item = upload_pdf(client, scanned_pdf(2, text_page=1))
    assert [(p["page"], p["source"]) for p in item["capture_meta"]["pages"]] == [(1, "text"), (2, "ocr")]
    assert "Typed page" in item["extracted_text"] and "warranty" in item["extracted_text"]


def test_scanned_pdf_without_ocr_fails_clearly_and_can_be_retried(client, monkeypatch):
    from app.capture import image_extract

    unavailable = {"text": "", "provider": "none", "available": False, "note": "OCR not configured (install Tesseract)."}
    monkeypatch.setattr(image_extract, "run_ocr", lambda data: unavailable)
    item = upload_pdf(client, scanned_pdf(2))
    assert item["processing_status"] == "failed"
    assert "scan" in item["error_message"] and "OCR" in item["error_message"]
    assert client.get(f"/api/items/{item['id']}/file").status_code == 200  # the original is kept

    monkeypatch.setattr(image_extract, "run_ocr", fake_ocr(["Page one text", "Page two text"]))
    again = client.post(f"/api/items/{item['id']}/retry").json()
    assert again["processing_status"] == "ready" and len(again["capture_meta"]["pages"]) == 2


def test_text_pdfs_still_work_and_get_page_numbers(client):
    item = upload_pdf(client, make_text_pdf("Renewal date is 15 March for the policy"), "typed.pdf")
    assert item["processing_status"] == "ready"
    assert item["capture_meta"]["pages"][0] == {"page": 1, "text": item["extracted_text"], "source": "text"}
    assert not item["capture_meta"]["doubts"]


# ---- W3: images ------------------------------------------------------------------------------------

def _upload_image(client, name="invite.png"):
    return client.post("/api/items/image", files={"file": (name, make_png_bytes(), "image/png")}).json()


def test_image_keeps_text_found_what_it_shows_and_doubts_apart(client, monkeypatch):
    from app.capture import image_extract

    monkeypatch.setattr(image_extract, "run_ocr", lambda data: {
        "text": "Q4 planning review\nThu 12 Nov\n3:00 pm Room 4B", "provider": "tesseract", "available": True, "note": None})
    meta = _upload_image(client)["capture_meta"]
    assert meta["kind"] == "image" and "Q4 planning review" in meta["text_found"]
    assert meta["facts"]["times"] == ["3:00 pm"] and meta["facts"]["dates"] == ["12 Nov"]
    assert "12 Nov" in meta["shows"] and meta["shows_source"] == "local"
    assert any("no year" in d for d in meta["doubts"])


def test_image_without_readable_text_says_so(client, monkeypatch):
    from app.capture import image_extract

    # Independent of this computer: say OCR finds nothing, whether or not Tesseract is installed.
    monkeypatch.setattr(image_extract, "run_ocr", lambda data: {
        "text": "", "provider": "none", "available": False, "note": "OCR not configured."})
    meta = _upload_image(client)["capture_meta"]
    assert meta["text_found"] == "" and any("No text could be read" in d for d in meta["doubts"])


def test_vision_only_runs_when_someone_turns_it_on(client, monkeypatch):
    import openai

    calls = []

    def create(**kwargs):
        calls.append(kwargs)
        return SimpleNamespace(output_text=json.dumps(
            {"shows": "A meeting invite for a planning review.", "uncertain": ["The year is not visible."]}))

    monkeypatch.setattr(openai, "OpenAI", lambda: SimpleNamespace(responses=SimpleNamespace(create=create)))
    monkeypatch.setenv("OPENAI_API_KEY", "configured-for-test")

    _upload_image(client)
    assert calls == []  # a key alone never sends a picture anywhere

    monkeypatch.setenv("LIFE_INBOX_ENABLE_VISION", "1")
    item = _upload_image(client, "invite2.png")
    assert len(calls) == 1
    content = calls[0]["input"][0]["content"]
    assert content[1]["type"] == "input_image" and "untrusted data" in content[0]["text"]
    meta = item["capture_meta"]
    assert meta["shows"] == "A meeting invite for a planning review." and meta["shows_source"] == "vision"
    assert "The year is not visible." in meta["doubts"]
    assert item["ai_description"] == meta["shows"]


# ---- W5: reminders the server sends ------------------------------------------------------------------

def _task_with_reminder(client, text, when):
    from app.assistant import apply_proposal  # noqa: F401  (imported so the module is loaded for the app)

    proposal = client.post("/api/assistant", json={"message": f"Create a task: {text}"}).json()["proposal"]
    task = client.post("/api/assistant/confirm", json={"proposal": proposal}).json()["task"]
    response = client.post(f"/api/tasks/{task['id']}/reminder", json={"reminder_at": when})
    assert response.status_code == 200, response.text
    return task


def _log(client):
    return {r["text"]: r for r in client.get("/api/reminders").json()}


def test_due_reminder_is_delivered_once_even_with_the_page_closed(client):
    from app import reminders

    past = (datetime.now(timezone.utc) - timedelta(minutes=5)).isoformat()
    future = (datetime.now(timezone.utc) + timedelta(days=2)).isoformat()
    _task_with_reminder(client, "Renew car insurance", past)
    _task_with_reminder(client, "Pay electricity bill", future)
    assert _log(client)["Renew car insurance"]["status"] == "scheduled"

    first = reminders.run_due_reminders()
    again = reminders.run_due_reminders()
    assert first["delivered"] == 1 and again["delivered"] == 0
    log = _log(client)
    assert log["Renew car insurance"]["status"] == "delivered" and log["Renew car insurance"]["channels"] == ["in_app"]
    assert log["Pay electricity bill"]["status"] == "scheduled"


def test_completed_tasks_and_changed_reminders_are_not_sent(client):
    from app import reminders

    past = (datetime.now(timezone.utc) - timedelta(minutes=5)).isoformat()
    done = _task_with_reminder(client, "Already finished", past)
    client.post(f"/api/tasks/{done['id']}/complete")
    assert reminders.run_due_reminders()["delivered"] == 0
    assert _log(client)["Already finished"]["status"] == "cancelled"


def test_failing_channel_is_retried_then_marked_failed_and_logged(client, monkeypatch):
    from app import reminders

    monkeypatch.setenv("LIFE_INBOX_SMTP_HOST", "smtp.invalid")
    client.put("/api/notifications", json={"email": True})
    past = (datetime.now(timezone.utc) - timedelta(minutes=5)).isoformat()
    _task_with_reminder(client, "Call Papa", past)

    def broken(to, subject, body):
        raise RuntimeError("SMTP down (password=hunter2 should never be shown in full)")

    start = datetime.now(timezone.utc)
    first = reminders.run_due_reminders(start, emailer=broken)
    assert first == {"delivered": 1, "retrying": 1, "failed": 0, "held": 0}  # in-app worked, email will retry
    assert _log(client)["Call Papa"]["status"] == "delivered"

    # Not due for another attempt yet: nothing happens.
    assert reminders.run_due_reminders(start + timedelta(seconds=30), emailer=broken) == {"delivered": 0, "retrying": 0, "failed": 0, "held": 0}
    second = reminders.run_due_reminders(start + timedelta(minutes=3), emailer=broken)
    third = reminders.run_due_reminders(start + timedelta(minutes=10), emailer=broken)
    assert second["retrying"] == 1 and third["failed"] == 1

    ok = []
    reminders.run_due_reminders(start + timedelta(hours=1), emailer=lambda *a: ok.append(a))
    assert ok == []  # a failed delivery is final; it is not sent again behind your back
    row = _log(client)["Call Papa"]
    assert row["email_status"] == "failed" and row["error"] == "Email couldn't be sent."
    assert "hunter2" not in client.get("/api/reminders").text


def test_email_goes_only_to_the_owner_and_only_when_both_server_and_person_allow_it(client, monkeypatch):
    from app import reminders

    client.post("/api/auth/dev-login", json={"email": "alice-remind@example.com"})
    past = (datetime.now(timezone.utc) - timedelta(minutes=5)).isoformat()
    _task_with_reminder(client, "Alice reminder", past)
    sent = []
    assert reminders.run_due_reminders(emailer=lambda *a: sent.append(a))["delivered"] == 1
    assert sent == []  # no SMTP settings: only the in-app channel exists

    other = (datetime.now(timezone.utc) - timedelta(minutes=4)).isoformat()
    _task_with_reminder(client, "Alice second", other)
    monkeypatch.setenv("LIFE_INBOX_SMTP_HOST", "smtp.example.com")
    reminders.run_due_reminders(emailer=lambda *a: sent.append(a))
    assert sent == []  # the server can send email, but Alice hasn't turned email on

    client.put("/api/notifications", json={"email": True})
    third = (datetime.now(timezone.utc) - timedelta(minutes=3)).isoformat()
    _task_with_reminder(client, "Alice third", third)
    reminders.run_due_reminders(emailer=lambda *a: sent.append(a))
    assert [s[0] for s in sent] == ["alice-remind@example.com"] and "Alice third" in sent[0][1]


def test_reminder_logs_are_private(client):
    from app import reminders

    client.post("/api/auth/dev-login", json={"email": "alice-log@example.com"})
    _task_with_reminder(client, "Alice private reminder", (datetime.now(timezone.utc) - timedelta(minutes=1)).isoformat())
    client.post("/api/auth/dev-login", json={"email": "bob-log@example.com"})
    _task_with_reminder(client, "Bob reminder", (datetime.now(timezone.utc) - timedelta(minutes=1)).isoformat())
    assert reminders.run_due_reminders()["delivered"] == 2

    assert list(_log(client)) == ["Bob reminder"]
    client.post("/api/auth/dev-login", json={"email": "alice-log@example.com"})
    assert list(_log(client)) == ["Alice private reminder"]


def test_date_only_reminders_mean_nine_in_the_morning_and_the_worker_can_be_turned_off(client, monkeypatch):
    from app import reminders

    monkeypatch.setenv("LIFE_INBOX_TIMEZONE", "Asia/Kolkata")
    due = reminders.parse_reminder("2026-11-05")
    assert due == datetime(2026, 11, 5, 3, 30, tzinfo=timezone.utc)
    assert reminders.parse_reminder("not a date") is None

    worker = reminders.ReminderWorker(interval=0.01).start()  # LIFE_INBOX_REMINDER_WORKER=0 in this test
    assert not worker._thread.is_alive()
    monkeypatch.setenv("LIFE_INBOX_REMINDER_WORKER", "1")
    live = reminders.ReminderWorker(interval=0.01).start()
    assert live._thread.is_alive()
    live.stop()


def test_a_capture_can_be_made_a_task_with_priority_due_date_and_reminder(client):
    client.post("/api/auth/dev-login", json={"email": "alice-cap@example.com"})
    note = client.post("/api/items", json={"raw_text": "Remind me to take a pill at 9pm"}).json()
    body = {"priority": "High", "due_on": "2030-01-31", "reminder_at": "2030-01-31T09:00:00+05:30"}
    task = client.post(f"/api/items/{note['id']}/task", json=body).json()
    assert task["text"] == "Remind me to take a pill at 9pm"
    assert (task["priority"], task["due_on"], task["reminder_at"]) == ("High", "2030-01-31", "2030-01-31T09:00:00+05:30")
    assert task["timing_confirmed"] and task["source_item_ids"] == [note["id"]]

    again = client.post(f"/api/items/{note['id']}/task", json={**body, "priority": "Low"}).json()
    assert again["id"] == task["id"] and again["priority"] == "Low"  # one task per capture, the latest choice wins

    client.post("/api/analyze")  # organizing never makes a second task from the same note
    assert [t["id"] for t in client.get("/api/tasks?status=all").json()] == [task["id"]]

    assert client.post(f"/api/items/{note['id']}/task", json={"due_on": "next friday"}).status_code == 422

    client.post("/api/auth/dev-login", json={"email": "bob-cap@example.com"})
    stolen = client.post(f"/api/items/{note['id']}/task", json=body)
    assert stolen.status_code == 404 and "pill" not in stolen.text
    assert client.get("/api/tasks?status=all").json() == []


def test_notes_land_in_a_specific_topic_without_any_model(client):
    client.post("/api/auth/dev-login", json={"email": "topics@example.com"})
    texts = {
        "Butter chicken recipe: marinate the chicken overnight, then cook it in butter and cream": "Food & Cooking",
        "Remind me to take a pill at 9pm": "Health",
        "Pay the electricity bill": "Money & Admin",
        "Task list for the week is already done": "Personal / Reference",  # "ask" and "read" hide inside these words
    }
    ids = {client.post("/api/items", json={"raw_text": t}).json()["id"]: topic for t, topic in texts.items()}
    result = client.post("/api/analyze").json()
    placed = {entry["id"]: bucket["name"] for bucket in result["buckets"] for entry in bucket["notes"]}
    assert placed == ids


def test_the_quiet_organize_after_a_capture_sends_only_new_notes(client, monkeypatch):
    import re

    import openai

    sent = []

    class FakeResponses:
        def create(self, **kwargs):
            notes_part = kwargs["input"].split("Saved notes:")[1]  # the template's own example ids are not notes
            sent.append(notes_part)
            ids = [int(i) for i in re.findall(r'"id": (\d+)', notes_part)]
            notes = [{"id": i, "title": f"note {i}", "priority": "Low", "tags": [], "rationale": "r"} for i in ids]
            return SimpleNamespace(output_text=json.dumps({
                "buckets": [{"name": "Food & Cooking", "notes": notes}], "todos": [],
                "priority_view": {"High": [], "Medium": [], "Low": [{"id": i, "title": f"note {i}"} for i in ids]}}))

    monkeypatch.setenv("OPENAI_API_KEY", "test-key")
    monkeypatch.setattr(openai, "OpenAI", lambda *a, **k: SimpleNamespace(responses=FakeResponses()))
    client.post("/api/auth/dev-login", json={"email": "quiet@example.com"})
    first = client.post("/api/items", json={"raw_text": "Butter chicken recipe"}).json()["id"]
    client.post("/api/analyze?only_new=true")
    second = client.post("/api/items", json={"raw_text": "Paneer tikka recipe"}).json()["id"]
    result = client.post("/api/analyze?only_new=true").json()

    assert f'"id": {first}' in sent[0] and f'"id": {second}' in sent[1] and f'"id": {first}' not in sent[1]
    assert sorted(e["id"] for b in result["buckets"] for e in b["notes"]) == [first, second]
    client.post("/api/analyze?only_new=true")
    assert len(sent) == 2  # nothing new: no call at all


def test_claude_on_this_computer_gets_only_the_prompt(monkeypatch, tmp_path):
    import subprocess

    from app import llm

    monkeypatch.delenv("OPENAI_API_KEY", raising=False)
    monkeypatch.setenv("LIFE_INBOX_LLM", "claude")
    monkeypatch.setattr(llm.shutil, "which", lambda name: "/usr/local/bin/claude")
    seen = {}

    def fake_run(command, **kwargs):
        seen.update(command=command, **kwargs)
        return SimpleNamespace(stdout=json.dumps({"is_error": False, "result": '{"ok": true}'}), stderr="")

    monkeypatch.setattr(subprocess, "run", fake_run)
    assert llm.provider() == "claude" and llm.complete("hello") == '{"ok": true}'
    assert seen["input"] == "hello" and seen["command"][seen["command"].index("--tools") + 1] == ""
    assert seen["command"][seen["command"].index("--model") + 1] == "haiku"
    assert "life-inbox-llm-" in seen["cwd"]  # an empty folder: no project files or CLAUDE.md

    monkeypatch.setattr(subprocess, "run", lambda *a, **k: SimpleNamespace(stdout=json.dumps({"is_error": True, "result": "Not logged in"}), stderr=""))
    with pytest.raises(RuntimeError, match="Not logged in"):
        llm.complete("hello")
    monkeypatch.delenv("LIFE_INBOX_LLM")
    assert llm.provider() is None


def test_organize_proposes_tasks_and_adds_only_what_the_person_accepts(client):
    client.post("/api/auth/dev-login", json={"email": "alice-prop@example.com"})
    note = client.post("/api/items", json={"raw_text": "Renew car insurance before Friday. Send reimbursement documents."}).json()
    client.post("/api/analyze")
    assert client.get("/api/tasks?status=all").json() == []  # nothing is added until you say so
    groups = client.get("/api/proposals").json()
    assert len(groups) == 1 and groups[0]["item_ids"] == [note["id"]]
    proposed = groups[0]["tasks"]
    assert len(proposed) == 2 and all(t["status"] == "proposed" for t in proposed)

    keep, drop = proposed[0]["id"], proposed[1]["id"]
    client.post("/api/auth/dev-login", json={"email": "bob-prop@example.com"})
    assert client.post("/api/proposals/accept", json={"task_ids": [keep]}).json() == []  # not Bob's to accept
    assert client.get("/api/proposals").json() == []

    client.post("/api/auth/dev-login", json={"email": "alice-prop@example.com"})
    added = client.post("/api/proposals/accept", json={"task_ids": [keep]}).json()
    assert [t["id"] for t in added] == [keep] and added[0]["status"] == "open"
    assert [t["id"] for t in client.post("/api/proposals/decline", json={"task_ids": [drop]}).json()] == [drop]

    client.post("/api/analyze")  # a declined task is not proposed again, an added one not duplicated
    assert client.get("/api/proposals").json() == []
    assert [t["id"] for t in client.get("/api/tasks?status=all").json()] == [keep]
