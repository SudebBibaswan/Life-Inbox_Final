"""No real SMTP, credentials, calendar accounts or personal inboxes are used."""
from datetime import datetime, timezone
from uuid import uuid4

import pytest
from fastapi.testclient import TestClient

from tests.test_assistant import assistant_env, capture, update


@pytest.fixture()
def alerts(assistant_env, monkeypatch):
    import smtplib
    from app import accounts
    from app.integrations import email_alerts as email
    email._credentials.clear()
    accounts._attempts.clear()
    def forbidden(*args, **kwargs):
        raise AssertionError("Real SMTP is forbidden in tests")
    monkeypatch.setattr(smtplib, "SMTP_SSL", forbidden)
    monkeypatch.setattr(email, "verify_credentials", lambda value: None)
    sent = []
    monkeypatch.setattr(email, "send_email", lambda value, subject, text: sent.append((value.address, subject, text)))
    yield (*assistant_env, email, sent)
    email._credentials.clear()
    accounts._attempts.clear()


def connect(client, **changes):
    result = client.post("/api/alerts/email/settings", json={
        "address": "test-owner@gmail.com", "app_password": "abcdefghijklmnop", "timezone_name": "UTC",
        "daily_hour": 9, "consent": True, "include_titles": False, **changes,
    })
    assert result.status_code == 200, result.text
    return result.json()


def confirmed(client, title, due="2030-01-02"):
    capture(client, "Call the client tomorrow.")
    item = next(i for i in client.get("/api/assistant/commitments").json()["items"] if i["status"] == "proposed")
    return update(client, item, title=title, due_on=due, status="open").json()


def test_digest_is_scheduled_private_once_per_day_and_not_for_proposals(alerts):
    client, _, db, email, sent = alerts
    connect(client)
    assert not sent, "Connecting must not send an email"
    item = confirmed(client, "PRIVATE_ALPHA task")
    email.run_cycle(datetime(2030, 1, 2, 8, 59, tzinfo=timezone.utc))
    assert not sent
    email.run_cycle(datetime(2030, 1, 2, 9, 1, tzinfo=timezone.utc))
    email.run_cycle(datetime(2030, 1, 2, 10, 0, tzinfo=timezone.utc))
    assert len(sent) == 1 and "PRIVATE_ALPHA" not in sent[0][2]
    assert "1 confirmed" in sent[0][2]
    assert db.get_current_owner_id() is None
    email.run_cycle(datetime(2030, 1, 3, 21, 0, tzinfo=timezone.utc))
    assert len(sent) == 1
    update(client, item, status="completed")
    email.run_cycle(datetime(2030, 1, 3, 9, 1, tzinfo=timezone.utc))
    assert len(sent) == 1
    assert client.get("/api/alerts/email/settings").json()["history"][0]["state"] == "accepted"


def test_sending_cap_idempotency_pause_and_reconnect(alerts):
    client, _, _, email, sent = alerts
    connect(client)
    key = str(uuid4())
    def test_request(request_key):
        return client.post("/api/alerts/email/test", json={"confirm": True, "request_key": request_key}).json()
    assert test_request(key)["state"] == "accepted"
    assert test_request(key)["state"] == "skipped"
    assert test_request(str(uuid4()))["state"] == "accepted"
    assert test_request(str(uuid4()))["state"] == "accepted"
    assert test_request(str(uuid4()))["state"] == "skipped"
    assert len(sent) == 3
    email._credentials.clear()  # Simulate a process restart: only secret memory disappears.
    status = client.get("/api/alerts/email/settings").json()
    assert not status["connected"] and status["attempts_today"] == 3
    connect(client)
    assert test_request(str(uuid4()))["state"] == "skipped", "Restart must not reset the budget"
    assert client.delete("/api/alerts/email/settings").json()["preferences"]["enabled"] == 0
    assert client.post("/api/alerts/email/test", json={"confirm": True, "request_key": str(uuid4())}).status_code == 409


def test_smtp_errors_are_uncertain_not_retried_or_logged(alerts, monkeypatch, caplog):
    client, _, _, email, sent = alerts
    connect(client)
    confirmed(client, "PRIVATE task")
    attempts = []
    def fail(*args):
        attempts.append(1)
        raise RuntimeError("abcdefghijklmnop")
    monkeypatch.setattr(email, "send_email", fail)
    email.run_cycle(datetime(2030, 1, 2, 9, tzinfo=timezone.utc))
    email.run_cycle(datetime(2030, 1, 2, 10, tzinfo=timezone.utc))
    assert len(attempts) == 1 and not sent
    status = client.get("/api/alerts/email/settings").json()
    assert status["history"][0]["state"] == "uncertain"
    assert "abcdefghijklmnop" not in str(status) and "abcdefghijklmnop" not in caplog.text


def test_email_owner_isolation_and_title_opt_in(alerts):
    client, app, _, email, sent = alerts
    client.post("/api/auth/dev-login", json={"email": "a@example.com"})
    connect(client, address="owner-a@gmail.com", include_titles=True)
    confirmed(client, "PRIVATE_ALPHA")
    with TestClient(app) as other:
        other.post("/api/auth/dev-login", json={"email": "b@example.com"})
        status = other.get("/api/alerts/email/settings").json()
        assert status["preferences"] is None and status["history"] == []
        connect(other, address="owner-b@gmail.com", include_titles=True)
        confirmed(other, "PRIVATE_BETA")
        email.run_cycle(datetime(2030, 1, 2, 9, tzinfo=timezone.utc))
        assert len(sent) == 2
        for address, _, body in sent:
            assert ("PRIVATE_ALPHA" in body) == (address == "owner-a@gmail.com")
            assert ("PRIVATE_BETA" in body) == (address == "owner-b@gmail.com")
        assert len(other.get("/api/alerts/email/settings").json()["history"]) == 1


def test_email_validation_never_echoes_password_and_requires_confirmation(alerts):
    client, _, _, _, sent = alerts
    bad = client.post("/api/alerts/email/settings", json={"address": "bad", "app_password": "abcdefghijklmnop"})
    assert bad.status_code == 422 and "abcdefghijklmnop" not in bad.text
    denied = client.post("/api/alerts/email/settings", headers={"Origin": "https://other.example"}, json={})
    assert denied.status_code == 403
    connect(client)
    assert client.post("/api/alerts/email/test", json={"confirm": False, "request_key": str(uuid4())}).status_code == 400
    assert sent == []


def test_password_auth_required_private_and_logout_revokes_sessions(alerts, monkeypatch):
    client, app, db, _, _ = alerts
    monkeypatch.setenv("LIFE_INBOX_REQUIRE_LOGIN", "true")
    password = "test-only-password-strong"
    assert client.get("/api/items").status_code == 401
    assert client.get("/api/alerts/email/settings").status_code == 401
    assert client.get("/api/integrations/apps").status_code == 401
    created = client.post("/api/auth/register", json={"email": "person@example.com", "password": password, "display_name": "Person"})
    assert created.status_code == 200 and password not in created.text
    assert "password_hash" not in created.text
    record, digest = db.password_login_record("person@example.com")
    assert digest.startswith("scrypt$") and password not in digest
    capture(client, "Remember to send PRIVATE_ALPHA tomorrow.")
    copied_cookie = client.cookies.get("life_inbox_session")
    assert client.post("/api/auth/logout").status_code == 200
    assert client.get("/api/items").status_code == 401
    with TestClient(app) as copied:
        copied.cookies.set("life_inbox_session", copied_cookie)
        assert copied.get("/api/items").status_code == 401
    wrong = client.post("/api/auth/login", json={"email": "person@example.com", "password": "wrong-password-long"})
    assert wrong.status_code == 401
    assert client.post("/api/auth/login", json={"email": "person@example.com", "password": password}).status_code == 200
    assert "PRIVATE_ALPHA" in str(client.get("/api/items").json())
    assert client.post("/api/auth/dev-login", json={"email": "person@example.com"}).status_code == 403
    with TestClient(app) as other:
        assert other.post("/api/auth/register", json={"email": "another@example.com", "password": password}).status_code == 200
        assert other.get("/api/items").json() == []


def test_password_registration_refuses_existing_identity_and_rate_limits(alerts):
    client, _, _, _, _ = alerts
    client.post("/api/auth/dev-login", json={"email": "legacy@example.com"})
    attempted = client.post("/api/auth/register", json={"email": "legacy@example.com", "password": "long-enough-test-password"})
    assert attempted.status_code == 409
    for _ in range(9):
        response = client.post("/api/auth/login", json={"email": "absent@example.com", "password": "long-enough-test-password"})
        assert response.status_code == 401
    assert client.post("/api/auth/login", json={"email": "absent@example.com", "password": "long-enough-test-password"}).status_code == 429


def test_calendar_export_is_scoped_escaped_and_contains_alarm(alerts):
    client, app, _, _, sent = alerts
    client.post("/api/auth/dev-login", json={"email": "calendar-owner@example.com"})
    item = confirmed(client, "Quote, details; ☕\nBEGIN:VEVENT", due="2030-01-02")
    params = "?local_time=09:00&timezone_name=Asia%2FKolkata&alarm_minutes=30"
    preview = client.get(f"/api/integrations/calendar-file/{item['id']}/preview" + params).json()
    assert "03:30:00+00:00" in preview["utc_start"]
    result = client.get(f"/api/integrations/calendar-file/{item['id']}" + params)
    assert result.status_code == 200
    assert "BEGIN:VALARM" in result.text and "TRIGGER:-PT30M" in result.text
    assert result.text.count("\r\nBEGIN:VEVENT\r\n") == 1
    assert "DTSTART:20300102T033000Z" in result.text
    assert "Quote\\, details\\;" in result.text
    assert all(len(line.encode("utf-8")) <= 75 for line in result.text.split("\r\n"))
    assert client.get(f"/api/integrations/calendar-file/{item['id']}?local_time=99:99").status_code == 422
    assert client.get("/api/integrations/apps").json()["calendar"]["live_connected"] is False
    assert sent == []
    with TestClient(app) as other:
        other.post("/api/auth/dev-login", json={"email": "other-calendar@example.com"})
        assert other.get(f"/api/integrations/calendar-file/{item['id']}").status_code == 404
