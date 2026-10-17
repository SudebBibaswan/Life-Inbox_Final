"""The daily loop uses temporary inboxes and mocked providers only."""
from datetime import datetime, timezone

import pytest
from fastapi.testclient import TestClient

from tests.test_assistant import assistant_env
from tests.test_email_accounts_apps import alerts, confirmed, connect


def window(**changes):
    return {"day": "2030-01-02", "start_time": "10:00", "timezone_name": "UTC",
        "available_minutes": 30, "energy": "low", "context": "Tired after class", **changes}


def propose(client, **changes):
    result = client.post("/api/day/preview", json=window(**changes))
    assert result.status_code == 200, result.text
    return result.json()


def approve(client, plan, **changes):
    return client.post("/api/day/confirm", json={key: plan[key] for key in
        ("window_start", "timezone_name", "available_minutes", "blocks")} | changes)


def change(client, row, action, **extra):
    return client.patch(f"/api/day/sessions/{row['id']}", json={"action": action,
        "expected_version": row["updated_at"], **extra})


def test_preview_capacity_review_resume_and_deadlines(assistant_env):
    client, app, _ = assistant_env
    first = confirmed(client, "Submit assignment", due="2030-01-03")
    confirmed(client, "Prepare presentation", due="2030-01-04")
    plan = propose(client)
    assert plan["saved"] is False and plan["mode"] == "local"
    assert client.get("/api/day").json()["sessions"] == []
    assert [b["minutes"] for b in plan["blocks"]] == [10, 10]
    assert "outline" in plan["blocks"][0]["first_step"]
    saved = approve(client, plan)
    assert saved.status_code == 200, saved.text
    row = saved.json()["sessions"][0]
    assert approve(client, plan).status_code == 409, "Double approval must not duplicate sessions"
    started = change(client, row, "start").json()
    progress = {"stopped_after": "Wrote the outline", "next_step": "Draft the introduction",
        "resource_url": "https://example.com/my-brief"}
    paused = change(client, started, "pause", progress=progress)
    assert paused.status_code == 200, paused.text
    assert change(client, started, "done").status_code == 409, "Stale writes rejected"
    with TestClient(app) as fresh:
        state = fresh.get("/api/day").json()
        session = next(s for s in state["sessions"] if s["id"] == row["id"])
        assert session["progress"]["next_step"] == "Draft the introduction"
        assert session["progress"]["resource_url"] == progress["resource_url"]
        new = propose(fresh, day="2030-01-03")
        resumed = next(b for b in new["blocks"] if b["commitment_id"] == first["id"])
        assert resumed["first_step"] == "Draft the introduction"
        saved_again = approve(fresh, new)
        assert saved_again.status_code == 200, saved_again.text
        active = [s for s in fresh.get("/api/day").json()["sessions"] if s["commitment_id"] == first["id"] and s["state"] not in ("done", "skipped")]
        assert len(active) == 1, "Replanning must replace the old paused session"
        assert fresh.get(f"/api/assistant/commitments/{first['id']}").json()["due_on"] == "2030-01-03"


def test_confirm_and_move_validate_boundaries_and_recovery(assistant_env):
    client, _, _ = assistant_env
    item = confirmed(client, "Prepare assignment")
    confirmed(client, "Prepare slides")
    plan = propose(client)
    invalid = [dict(b) for b in plan["blocks"]]; invalid[0]["minutes"] = 90
    assert approve(client, plan, blocks=invalid).status_code == 422
    invalid = [dict(b) for b in plan["blocks"]]; invalid[1]["starts_at"] = invalid[0]["starts_at"]
    assert approve(client, plan, blocks=invalid).status_code == 422
    assert client.get("/api/day").json()["sessions"] == []
    rows = approve(client, plan).json()["sessions"]
    assert change(client, rows[0], "move", starts_at=rows[1]["starts_at"], minutes=10).status_code == 409
    moved = change(client, rows[0], "move", starts_at="2030-01-03T11:00:00+00:00", minutes=5)
    assert moved.status_code == 200, moved.text
    assert client.get(f"/api/assistant/commitments/{item['id']}").json()["due_on"] == item["due_on"]
    assert change(client, moved.json(), "pause", progress={"resource_url": "javascript:alert(1)"}).status_code == 422
    done = change(client, moved.json(), "done")
    assert done.status_code == 200
    assert client.get(f"/api/assistant/commitments/{item['id']}").json()["status"] == "completed"


def test_two_owner_privacy_and_no_partial_confirmation(assistant_env):
    client, _, _ = assistant_env
    client.post("/api/auth/dev-login", json={"email": "first@example.com"})
    item = confirmed(client, "PRIVATE_ALPHA task")
    plan = propose(client)
    row = approve(client, plan).json()["sessions"][0]
    row = change(client, row, "pause", progress={"next_step": "PRIVATE_ALPHA next"}).json()
    client.post("/api/auth/dev-login", json={"email": "second@example.com"})
    assert client.get("/api/day").json()["sessions"] == []
    assert client.get("/api/day").json()["progress"] == []
    assert change(client, row, "start").status_code == 404
    assert client.get(f"/api/day/sessions/{row['id']}/calendar").status_code == 404
    own = confirmed(client, "Second user's work")
    own_plan = propose(client)
    own_plan["blocks"].append({**own_plan["blocks"][0], "commitment_id": item["id"], "starts_at": "2030-01-02T10:15:00+00:00"})
    assert approve(client, own_plan).status_code == 404
    assert client.get("/api/day").json()["sessions"] == [], "A failed batch must roll back entirely"


def test_waiting_blocked_stale_and_timezone_rules(assistant_env):
    client, _, _ = assistant_env
    item = confirmed(client, "Prepare report")
    plan = propose(client, start_time="15:30", timezone_name="Asia/Kolkata")
    assert plan["window_start"] == "2030-01-02T10:00:00+00:00"
    client.patch(f"/api/assistant/commitments/{item['id']}", json={**item, "dependency": "Approval"})
    assert approve(client, plan).status_code == 409
    assert propose(client)["blocks"] == []
    assert client.post("/api/day/preview", json=window(day="2020-01-01")).status_code == 422
    assert client.post("/api/day/preview", json=window(day="2030-03-10", start_time="02:30", timezone_name="America/New_York")).status_code == 422
    assert client.post("/api/day/preview", json=window(day="2030-11-03", start_time="01:30", timezone_name="America/New_York")).status_code == 422


def test_optional_ai_steps_are_bounded_and_corrections_win(assistant_env, monkeypatch):
    from app import assistant_ai as ai
    from app.schemas import DayPlanSuggestions
    client, _, _ = assistant_env
    item = confirmed(client, "Prepare assignment")
    monkeypatch.setattr(ai, "credentials", lambda request: object())
    monkeypatch.setattr(ai, "generate", lambda *a, **kw: DayPlanSuggestions(suggestions=[
        {"commitment_id": item["id"], "steps": ["Read the rubric", "Write a thesis"]}]))
    plan = propose(client)
    assert plan["mode"] == "live" and plan["blocks"][0]["first_step"] == "Read the rubric"
    monkeypatch.setattr(ai, "generate", lambda *a, **kw: DayPlanSuggestions(suggestions=[
        {"commitment_id": 999999, "steps": ["Invented work"]}]))
    fallback = propose(client)
    assert fallback["mode"] == "local" and "Invented" not in str(fallback)


def test_resource_is_reviewed_validated_and_included_in_calendar(assistant_env):
    client, _, _ = assistant_env
    confirmed(client, "Prepare assignment")
    plan = propose(client)
    plan["blocks"][0]["resource_url"] = "javascript:alert(1)"
    assert approve(client, plan).status_code == 422
    plan["blocks"][0]["resource_url"] = "https://example.com/brief"
    row = approve(client, plan).json()["sessions"][0]
    assert client.get("/api/day").json()["progress"][0]["resource_url"] == "https://example.com/brief"
    assert "https://example.com/brief" in client.get(f"/api/day/sessions/{row['id']}/calendar").text
    change(client, row, "pause", progress={"next_step": "User corrected step", "resource_url": "https://example.com/brief"})
    next_plan = propose(client, day="2030-01-03")
    assert next_plan["blocks"][0]["first_step"] == "User corrected step"


def test_session_email_privacy_no_implicit_send_and_owner_routing(alerts):
    client, app, _, email, sent = alerts
    client.post("/api/auth/dev-login", json={"email": "alpha@example.com"})
    connect(client, address="alpha@gmail.com", include_titles=True, daily_hour=19)
    confirmed(client, "PRIVATE_ALPHA assignment", due="2030-01-03")
    alpha = propose(client)
    alpha["blocks"][0]["email_reminder"] = True
    approve(client, alpha)
    with TestClient(app) as other:
        other.post("/api/auth/dev-login", json={"email": "beta@example.com"})
        connect(other, address="beta@gmail.com", include_titles=False, daily_hour=19)
        confirmed(other, "PRIVATE_BETA assignment", due="2030-01-03")
        beta = propose(other)
        approve(other, beta)
        email.run_cycle(datetime(2030, 1, 2, 10, 1, tzinfo=timezone.utc))
        assert len(sent) == 1 and sent[0][0] == "alpha@gmail.com"
        assert "PRIVATE_ALPHA" in sent[0][2] and "PRIVATE_BETA" not in sent[0][2]
        assert other.get("/api/day").json()["sessions"][0]["title"] == "PRIVATE_BETA assignment"


def test_session_email_counts_only_and_quiet_hours(alerts):
    client, _, _, email, sent = alerts
    connect(client, include_titles=False, daily_hour=19)
    confirmed(client, "PRIVATE assignment", due="2030-01-03")
    plan = propose(client, start_time="07:55")
    plan["blocks"][0]["email_reminder"] = True
    row = approve(client, plan).json()["sessions"][0]
    email.run_cycle(datetime(2030, 1, 2, 7, 56, tzinfo=timezone.utc))
    assert not sent
    email.run_cycle(datetime(2030, 1, 2, 8, 1, tzinfo=timezone.utc))
    assert len(sent) == 1 and "PRIVATE" not in sent[0][2] and "Next step:" not in sent[0][2]


def test_scheduled_email_is_opt_in_scoped_once_and_calendar_is_real(alerts, monkeypatch):
    from app import daily
    client, _, _, email, sent = alerts
    connect(client, include_titles=True, daily_hour=19)
    confirmed(client, "Prepare <assignment>", due="2030-01-03")
    plan = propose(client)
    plan["blocks"][0]["email_reminder"] = True
    row = approve(client, plan).json()["sessions"][0]
    email.run_cycle(datetime(2030, 1, 2, 9, 59, tzinfo=timezone.utc))
    assert not sent
    email.run_cycle(datetime(2030, 1, 2, 10, 1, tzinfo=timezone.utc))
    email.run_cycle(datetime(2030, 1, 2, 10, 2, tzinfo=timezone.utc))
    assert len(sent) == 1 and "Next step:" in sent[0][2] and "#today" in sent[0][2]
    calendar = client.get(f"/api/day/sessions/{row['id']}/calendar")
    assert calendar.status_code == 200 and "DTSTART:20300102T100000Z" in calendar.text
    assert "DTEND:20300102T101000Z" in calendar.text and "BEGIN:VALARM" in calendar.text
    assert "First step:" in calendar.text and "text/calendar" in calendar.headers["content-type"]
    moved = change(client, row, "move", starts_at="2030-01-03T11:00:00+00:00", minutes=10).json()
    email.run_cycle(datetime(2030, 1, 3, 11, 16, tzinfo=timezone.utc))
    assert len(sent) == 1, "Do not send stale sessions after fifteen minutes"
    change(client, moved, "skip")
    email.run_cycle(datetime(2030, 1, 3, 11, 1, tzinfo=timezone.utc))
    assert len(sent) == 1
