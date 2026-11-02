"""Filters, export, weekly summary, revisit, topic suggestions, reminders and scoped Ask."""

import importlib
import sys
from datetime import date, datetime, timedelta, timezone

import pytest
from fastapi.testclient import TestClient

from app.retrieval.timeparse import parse_time_window
from tests.analysis_helpers import analyze_and_add

_MODULES = ("app.main", "app.database", "app.auth", "app.config", "app.integrations.calendar")


@pytest.fixture()
def env(tmp_path, monkeypatch):
    monkeypatch.setenv("DATABASE_URL", f"sqlite:///{tmp_path / 'features.db'}")
    monkeypatch.setenv("LIFE_INBOX_AUTO_CREATE_TABLES", "1")
    monkeypatch.setenv("LIFE_INBOX_UPLOAD_DIR", str(tmp_path / "uploads"))
    monkeypatch.delenv("OPENAI_API_KEY", raising=False)
    for name in _MODULES:
        sys.modules.pop(name, None)
    main = importlib.import_module("app.main")
    database = importlib.import_module("app.database")
    with TestClient(main.app) as client:
        yield client, database
    database.engine.dispose()
    for name in _MODULES:
        sys.modules.pop(name, None)


def _age(database, item_id: int, days: int) -> None:
    """Make an item look `days` days old."""
    old = (datetime.now(timezone.utc) - timedelta(days=days)).isoformat()
    with database.SessionLocal() as session:
        record = session.get(database.InboxItemRecord, item_id)
        record.created_at = old
        session.commit()


def test_items_can_be_filtered_by_pin_and_date(env):
    client, database = env
    old = client.post("/api/items", json={"raw_text": "Old note"}).json()
    new = client.post("/api/items", json={"raw_text": "New note"}).json()
    _age(database, old["id"], 40)
    client.post(f"/api/items/{new['id']}/pin")

    pinned = client.get("/api/items?pinned=true").json()
    assert [i["id"] for i in pinned] == [new["id"]]
    assert [i["id"] for i in client.get("/api/items?pinned=false").json()] == [old["id"]]

    cutoff = (date.today() - timedelta(days=10)).isoformat()
    assert [i["id"] for i in client.get(f"/api/items?created_after={cutoff}").json()] == [new["id"]]
    assert [i["id"] for i in client.get(f"/api/items?created_before={cutoff}").json()] == [old["id"]]
    assert client.get("/api/items?created_after=nonsense").status_code == 422


def test_export_returns_json_and_markdown(env):
    client, _ = env
    client.post("/api/items", json={"raw_text": "Buy milk tomorrow"})
    as_json = client.get("/api/export")
    assert as_json.status_code == 200
    assert "attachment" in as_json.headers["content-disposition"]
    assert as_json.json()["items"][0]["raw_text"] == "Buy milk tomorrow"
    as_md = client.get("/api/export?format=markdown")
    assert as_md.status_code == 200
    assert "Buy milk tomorrow" in as_md.text and as_md.text.startswith("# Life Inbox export")
    assert client.get("/api/export?format=xml").status_code == 422


def test_weekly_summary_counts_recent_work(env):
    client, database = env
    first = client.post("/api/items", json={"raw_text": "This week note"}).json()
    old = client.post("/api/items", json={"raw_text": "Ancient note"}).json()
    _age(database, old["id"], 30)
    data = client.get("/api/weekly").json()
    assert data["saved"] == 1
    assert data["highlights"][0]["id"] == first["id"]
    assert "You saved 1 item" in data["summary"]


def test_dormant_notes_can_be_kept_and_pinned_ones_are_skipped(env):
    client, database = env
    stale = client.post("/api/items", json={"raw_text": "Stale note"}).json()
    pinned = client.post("/api/items", json={"raw_text": "Pinned stale"}).json()
    fresh = client.post("/api/items", json={"raw_text": "Fresh note"}).json()
    _age(database, stale["id"], 45)
    _age(database, pinned["id"], 45)
    client.post(f"/api/items/{pinned['id']}/pin")

    assert [i["id"] for i in client.get("/api/revisit?days=30").json()] == [stale["id"]]
    assert client.post(f"/api/items/{stale['id']}/keep").status_code == 200
    assert client.get("/api/revisit?days=30").json() == []
    assert fresh["id"] not in [i["id"] for i in client.get("/api/revisit?days=30").json()]
    assert client.post("/api/items/999/keep").status_code == 404


def test_topic_suggestions_need_a_word_in_several_items(env):
    client, _ = env
    for text in ("Plan the gardening beds", "Gardening tools list", "Order gardening soil", "Random other thing"):
        client.post("/api/items", json={"raw_text": text})
    names = [s["name"] for s in client.get("/api/topics/suggestions").json()]
    assert "Gardening" in names
    client.post("/api/topics", json={"name": "Gardening"})
    assert "Gardening" not in [s["name"] for s in client.get("/api/topics/suggestions").json()]


def test_a_reminder_can_be_set_and_cleared(env):
    client, _ = env
    client.post("/api/items", json={"raw_text": "Call CA tomorrow about the advance tax calculation."})
    analyze_and_add(client)
    task = client.get("/api/tasks").json()[0]
    when = "2030-01-02T09:30:00"
    assert client.post(f"/api/tasks/{task['id']}/reminder", json={"reminder_at": when}).json()["reminder_at"] == when
    cleared = client.delete(f"/api/tasks/{task['id']}/reminder")
    assert cleared.status_code == 200 and cleared.json()["reminder_at"] is None
    assert client.delete("/api/tasks/999/reminder").status_code == 404


def test_ask_can_be_scoped_to_one_item_and_reads_time_phrases(env):
    client, database = env
    a = client.post("/api/items", json={"raw_text": "Car insurance renewal premium is due on Nov 15."}).json()
    b = client.post("/api/items", json={"raw_text": "Health insurance renewal options for parents."}).json()
    scoped = client.post("/api/ask", json={"question": "insurance renewal", "item_id": b["id"]}).json()
    assert scoped["scoped_item_id"] == b["id"]
    assert {c["item_id"] for c in scoped["citations"]} == {b["id"]}
    assert all(c["created_at"] for c in scoped["citations"])

    _age(database, a["id"], 400)
    assert client.post("/api/ask", json={"question": "insurance renewal last year"}).json()["time_window"]["label"] == "last year"
    recent = client.post("/api/ask", json={"question": "insurance renewal in the last 7 days"}).json()
    assert {c["item_id"] for c in recent["citations"]} == {b["id"]}


@pytest.mark.parametrize(
    ("question", "label"),
    [
        ("what did I plan yesterday", "yesterday"),
        ("notes from last week", "last week"),
        ("ideas from last month", "last month"),
        ("in the last 10 days", "the last 10 days"),
        ("what did I save in October", "October 2026"),
    ],
)
def test_time_phrases(question, label):
    window = parse_time_window(question, today=date(2026, 10, 30))
    assert window is not None and window.label == label
    assert window.after < window.before


def test_due_words_are_not_dates():
    assert parse_time_window("what is due today", today=date(2026, 10, 30)) is None
    assert parse_time_window("renew the car insurance", today=date(2026, 10, 30)) is None


def test_share_page_and_manifest_are_served(env):
    client, _ = env
    page = client.get("/share?title=Hi&text=Hello")
    assert page.status_code == 200 and "Saving" in page.text
    manifest = client.get("/manifest.webmanifest")
    assert manifest.status_code == 200
    assert manifest.headers["content-type"].startswith("application/manifest+json")
    assert manifest.json()["share_target"]["action"] == "/share"


def test_note_history_lists_earlier_texts_and_restores_them(env):
    client, _ = env
    note = client.post("/api/items", json={"raw_text": "First draft"}).json()
    client.put(f"/api/items/{note['id']}", json={"raw_text": "Second draft"})
    client.put(f"/api/items/{note['id']}", json={"raw_text": "Second draft"})  # no change, no version
    client.put(f"/api/items/{note['id']}", json={"raw_text": "Third draft"})

    history = client.get(f"/api/items/{note['id']}/history").json()
    assert [v["raw_text"] for v in history] == ["Second draft", "First draft"]

    restored = client.post(f"/api/items/{note['id']}/restore/{history[1]['id']}")
    assert restored.status_code == 200
    assert restored.json()["raw_text"] == "First draft"
    # The text that was replaced by the restore is itself kept, so a restore can be undone.
    after = client.get(f"/api/items/{note['id']}/history").json()
    assert after[0]["raw_text"] == "Third draft"

    assert client.post(f"/api/items/{note['id']}/restore/9999").status_code == 404
    assert client.get("/api/items/9999/history").status_code == 404


def test_deleting_a_note_removes_its_history(env):
    client, database = env
    note = client.post("/api/items", json={"raw_text": "One"}).json()
    client.put(f"/api/items/{note['id']}", json={"raw_text": "Two"})
    assert client.delete(f"/api/items/{note['id']}").status_code == 204
    with database.SessionLocal() as session:
        assert session.query(database.ItemVersionRecord).count() == 0


def test_bulk_task_actions_change_many_tasks_and_skip_unknown_ids(env):
    client, _ = env
    client.post("/api/items", json={"raw_text": "Call the dentist tomorrow. Pay the electricity bill Friday."})
    client.post("/api/items", json={"raw_text": "Email Priya the budget. Book flights for March."})
    analyze_and_add(client)
    ids = [t["id"] for t in client.get("/api/tasks").json()]
    assert len(ids) >= 2

    done = client.post("/api/tasks/bulk", json={"ids": ids[:2] + [9999], "action": "complete"})
    assert done.status_code == 200
    assert sorted(t["id"] for t in done.json()) == sorted(ids[:2])
    assert all(t["status"] == "completed" for t in done.json())

    reopened = client.post("/api/tasks/bulk", json={"ids": ids[:2], "action": "reopen"})
    assert all(t["status"] == "open" for t in reopened.json())

    gone = client.post("/api/tasks/bulk", json={"ids": ids[:1], "action": "dismiss"}).json()
    assert gone[0]["status"] == "dismissed"

    assert client.post("/api/tasks/bulk", json={"ids": [], "action": "complete"}).status_code == 422
    assert client.post("/api/tasks/bulk", json={"ids": ids[:1], "action": "explode"}).status_code == 422


def test_reminder_and_snooze_reject_text_that_is_not_a_date(env):
    client, _ = env
    client.post("/api/items", json={"raw_text": "Call the dentist tomorrow."})
    analyze_and_add(client)
    task_id = client.get("/api/tasks").json()[0]["id"]
    assert client.post(f"/api/tasks/{task_id}/reminder", json={"reminder_at": "garbage-text"}).status_code == 422
    assert client.post(f"/api/tasks/{task_id}/snooze", json={"until": "not-a-date!!"}).status_code == 422
    assert client.post(f"/api/tasks/{task_id}/reminder", json={"reminder_at": "2030-01-02T09:30:00"}).status_code == 200
    assert client.post(f"/api/tasks/{task_id}/snooze", json={"until": "2030-01-05"}).status_code == 200
    assert client.get("/api/attention").status_code == 200


def test_item_date_filters_reject_impossible_dates(env):
    client, _ = env
    assert client.get("/api/items?created_after=2026-13-45").status_code == 422
    assert client.get("/api/items?created_before=2026-02-30").status_code == 422
    assert client.get("/api/items?created_after=2026-02-28").status_code == 200


def test_time_window_survives_odd_years_and_january_rollover():
    assert parse_time_window("what did I save in march 0000", today=date(2026, 1, 15)) is None
    assert parse_time_window("in march 99999", today=date(2026, 1, 15)) is None
    window = parse_time_window("last month", today=date(2026, 1, 15))
    assert (window.after, window.before) == ("2025-12-01", "2026-01-01")
    assert parse_time_window("in december", today=date(2026, 1, 15)).after == "2025-12-01"


def test_healthz_reports_ready_when_the_database_answers(env):
    client, _ = env
    response = client.get("/healthz")
    assert response.status_code == 200
    assert response.json() == {"status": "ok"}


def test_expensive_endpoints_are_limited_per_owner_outside_local_mode(env, monkeypatch):
    client, _ = env
    import app.auth as auth

    monkeypatch.setattr(auth, "_cost_limits_enabled", lambda: True)
    monkeypatch.setattr(auth, "cost_limiter", auth.AttemptLimiter(max_attempts=2, window_seconds=600))
    client.post("/api/items", json={"raw_text": "Call the dentist tomorrow."})
    assert analyze_and_add(client).status_code == 200
    assert analyze_and_add(client).status_code == 200
    third = analyze_and_add(client)
    assert third.status_code == 429
    assert "Retry-After" in third.headers
    # A different expensive bucket has its own allowance.
    assert client.post("/api/ask", json={"question": "what is planned"}).status_code == 200


def test_storage_path_check_rejects_a_sibling_directory(tmp_path, monkeypatch):
    monkeypatch.setenv("LIFE_INBOX_UPLOAD_DIR", str(tmp_path / "uploads"))
    from app.capture import storage

    (tmp_path / "uploads").mkdir()
    (tmp_path / "uploads-evil").mkdir()
    (tmp_path / "uploads-evil" / "x.txt").write_text("secret")
    with pytest.raises(ValueError):
        storage.resolve_storage_path("../uploads-evil/x.txt")


def test_import_adds_new_notes_and_skips_copies_empties_and_oversize(env):
    client, _ = env
    client.post("/api/items", json={"raw_text": "Already here"})
    body = {"texts": ["Already here", "A fresh note", "  ", "x" * 2001, "A fresh note", "Another one"]}
    result = client.post("/api/import", json=body)
    assert result.status_code == 200
    assert result.json() == {"imported": 2, "duplicates": 2, "too_long": 1, "empty": 1}
    texts = sorted(i["raw_text"] for i in client.get("/api/items").json())
    assert texts == ["A fresh note", "Already here", "Another one"]
    assert client.post("/api/import", json={"texts": []}).status_code == 422


def test_static_files_are_always_revalidated_so_releases_never_mix(env):
    client, _ = env
    assert client.get("/static/styles.css").headers["cache-control"] == "no-cache"
    assert client.get("/static/app.js").headers["cache-control"] == "no-cache"
    assert client.get("/api/health").headers["cache-control"] == "no-store"


def test_page_links_to_versioned_assets_so_browsers_never_keep_old_ones(env):
    client, _ = env
    html = client.get("/").text
    assert "/static/styles.css?v=" in html
    assert "/static/app.js?v=" in html
    assert client.get("/static/styles.css?v=anything").status_code == 200


def test_a_topic_you_add_is_used_when_the_inbox_is_organized(env):
    client, _ = env
    client.post("/api/items", json={"raw_text": "Renew car insurance by Nov 15"})
    client.post("/api/items", json={"raw_text": "Compare two insurance quotes before paying"})
    client.post("/api/items", json={"raw_text": "Buy groceries for the weekend"})
    assert client.post("/api/topics", json={"name": "Insurance"}).status_code in (200, 201)

    result = analyze_and_add(client).json()
    buckets = {b["name"]: b for b in result["buckets"]}
    assert "Insurance" in buckets
    texts = " ".join(n["title"].lower() for n in buckets["Insurance"]["notes"])
    assert "car insurance" in texts and "insurance quotes" in texts
    assert "groceries" not in texts


def test_custom_topic_matching_is_whole_word_and_handles_phrases_and_plurals():
    from app.organizer import bucket_for_text, custom_topic_for_text

    assert custom_topic_for_text("Pay the home loan EMI", ("Home loan",)) == "Home loan"
    assert custom_topic_for_text("Two insurance quotes", ("Quote",)) == "Quote"
    assert custom_topic_for_text("Travelling to Goa", ("Goa trip",)) is None
    assert custom_topic_for_text("artistic hobby", ("Art",)) is None
    # without a matching topic, the built-in buckets still decide
    assert bucket_for_text("Book a hotel in Jaipur", ("Insurance",)) == "Travel"


def test_library_items_can_be_sorted_by_date(env):
    client, database = env
    first = client.post("/api/items", json={"raw_text": "First"}).json()
    second = client.post("/api/items", json={"raw_text": "Second"}).json()
    third = client.post("/api/items", json={"raw_text": "Third"}).json()
    _age(database, first["id"], 3)
    _age(database, second["id"], 2)
    client.put(f"/api/items/{first['id']}", json={"raw_text": "First, edited just now"})

    ids = lambda sort: [i["id"] for i in client.get(f"/api/items?sort={sort}").json()]
    assert ids("oldest") == [first["id"], second["id"], third["id"]]
    assert ids("newest") == [third["id"], second["id"], first["id"]]
    assert ids("edited")[0] == first["id"]
    assert client.get("/api/items").json()[0]["id"] == first["id"]  # default unchanged
    assert client.get("/api/items?sort=random").status_code == 422

    client.post(f"/api/items/{second['id']}/pin")
    assert ids("newest")[0] == second["id"]  # pinned still lead


def test_items_can_be_filtered_to_one_local_day_and_counted_per_day(env):
    client, database = env
    a = client.post("/api/items", json={"raw_text": "Late on the 29th in India"}).json()
    b = client.post("/api/items", json={"raw_text": "Morning of the 30th in India"}).json()
    c = client.post("/api/items", json={"raw_text": "Another day"}).json()
    stamps = {a["id"]: "2026-10-29T17:00:00+00:00",   # 22:30 IST on the 29th
              b["id"]: "2026-10-29T20:00:00+00:00",   # 01:30 IST on the 30th
              c["id"]: "2026-10-12T08:00:00+00:00"}
    with database.SessionLocal() as session:
        for item_id, stamp in stamps.items():
            session.get(database.InboxItemRecord, item_id).created_at = stamp
        session.commit()

    # The 30th in India (UTC+5:30) runs from 18:30 UTC on the 29th to 18:30 UTC on the 30th
    day = client.get("/api/items?created_after=2026-10-29T18:30:00.000Z&created_before=2026-10-30T18:30:00.000Z").json()
    assert [i["id"] for i in day] == [b["id"]]
    assert client.get("/api/items?created_after=2026-10-29T25:00:00Z").status_code == 422

    counts = client.get("/api/items/calendar?month=2026-10&tz_offset=-330").json()["days"]
    assert counts == {"2026-10-29": 1, "2026-10-30": 1, "2026-10-12": 1}
    assert client.get("/api/items/calendar?month=2026-13").status_code == 422


def test_topics_flag_the_ones_you_made_and_removed_ones_disappear(env):
    client, _ = env
    topics = client.get("/api/topics").json()
    assert topics and not any(t["is_custom"] for t in topics)

    created = client.post("/api/topics", json={"name": "Insurance"}).json()
    assert created["is_custom"] is True
    listed = {t["name"]: t for t in client.get("/api/topics").json()}
    assert listed["Insurance"]["is_custom"] is True
    assert listed["Work"]["is_custom"] is False
    assert client.post("/api/topics", json={"name": "work"}).status_code == 409  # same name, different case

    assert client.patch(f"/api/topics/{created['id']}", json={"archived": True}).status_code == 200
    assert "Insurance" not in [t["name"] for t in client.get("/api/topics").json()]


def test_topic_suggestions_use_the_model_when_a_key_is_set_and_fall_back_when_it_fails(env, monkeypatch):
    client, _ = env
    for i in range(4):
        client.post("/api/items", json={"raw_text": f"Plan the Goa trip, day {i}"})
    ids = [n["id"] for n in client.get("/api/items?limit=50").json()]

    import app.main as main
    monkeypatch.setenv("OPENAI_API_KEY", "test-key")
    calls = []

    def fake(notes, existing, limit=4):
        calls.append(len(notes))
        return [{"name": "Trips", "item_ids": ids[:3]}]

    monkeypatch.setattr(main, "suggest_topics_with_openai", fake)
    got = client.get("/api/topics/suggestions").json()
    assert got == [{"name": "Trips", "item_count": 3, "item_ids": ids[:3]}]

    monkeypatch.setattr(main, "suggest_topics_with_openai", lambda *a, **k: None)
    assert isinstance(client.get("/api/topics/suggestions").json(), list)  # local fallback, no crash


def test_ai_topic_suggestions_are_validated_and_cached(monkeypatch):
    import json
    import app.organizer as organizer

    monkeypatch.setenv("OPENAI_API_KEY", "test-key")
    organizer._SUGGESTION_CACHE.clear()
    notes = [{"id": i, "text": f"trip {i}"} for i in range(1, 6)]
    calls = []

    class FakeResponse:
        output_text = json.dumps({"suggestions": [
            {"name": "Trips", "note_ids": [1, 2, 3, 99]},   # 99 is not a real note
            {"name": "Work", "note_ids": [1, 2, 3]},         # already a topic
            {"name": "Tiny", "note_ids": [1, 2]},            # fewer than 3 notes
        ]})

    class FakeClient:
        class responses:
            @staticmethod
            def create(**kwargs):
                calls.append(1)
                return FakeResponse()

    import openai
    monkeypatch.setattr(openai, "OpenAI", lambda: FakeClient())
    got = organizer.suggest_topics_with_openai(notes, ["Work"])
    assert got == [{"name": "Trips", "item_ids": [1, 2, 3]}]
    organizer.suggest_topics_with_openai(notes, ["Work"])
    assert len(calls) == 1  # second call came from the cache
    organizer._SUGGESTION_CACHE.clear()


_LONG_TEXT = (
    "The quarterly review covered three things. Revenue grew twelve percent compared with the last quarter, "
    "mostly because the renewals team closed the large contracts early. Hiring slowed down on purpose, and the "
    "team agreed to wait until the budget review on 15 November before opening new roles. The biggest risk is "
    "the vendor migration, which depends on a security audit that has not been scheduled yet. Everyone should send "
    "their migration estimates to Priya before Friday so the plan can be finalised."
)


def test_summary_is_made_kept_apart_and_cleared_when_the_text_changes(env):
    client, _ = env
    short = client.post("/api/items", json={"raw_text": "Buy milk"}).json()
    assert client.post(f"/api/items/{short['id']}/summary").status_code == 422  # already short

    note = client.post("/api/items", json={"raw_text": _LONG_TEXT}).json()
    done = client.post(f"/api/items/{note['id']}/summary")
    assert done.status_code == 200
    body = done.json()
    bullets = [line for line in body["ai_description"].splitlines() if line.startswith("- ")]
    assert 1 <= len(bullets) <= 4
    assert body["raw_text"] == _LONG_TEXT          # the original is untouched
    assert body["updated_at"] == note["updated_at"]  # a summary is not an edit

    edited = client.put(f"/api/items/{note['id']}", json={"raw_text": _LONG_TEXT + " One more thing to add."}).json()
    assert edited["ai_description"] is None        # the old summary no longer matches

    client.post(f"/api/items/{note['id']}/summary")
    cleared = client.delete(f"/api/items/{note['id']}/summary").json()
    assert cleared["ai_description"] is None
    assert client.post("/api/items/99999/summary").status_code == 404


def test_summary_uses_the_model_when_available_and_falls_back_when_it_fails(env, monkeypatch):
    client, _ = env
    import app.organizer as organizer
    note = client.post("/api/items", json={"raw_text": _LONG_TEXT}).json()

    monkeypatch.setattr(organizer, "summarize_with_openai", lambda text, title=None: "- Revenue grew 12%.\n- Hiring waits for 15 November.")
    got = client.post(f"/api/items/{note['id']}/summary").json()
    assert got["ai_description"].startswith("- Revenue grew 12%.")

    monkeypatch.setattr(organizer, "summarize_with_openai", lambda text, title=None: None)
    fallback = client.post(f"/api/items/{note['id']}/summary").json()
    assert fallback["ai_description"].startswith("- ")

