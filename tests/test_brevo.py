"""Only fake keys and mocked HTTP; never contact Brevo or a personal database."""
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timedelta, timezone
from types import SimpleNamespace
from uuid import uuid4

import pytest
import requests

from tests.test_assistant import assistant_env, capture, update

NOW = datetime(2030, 1, 2, 12, tzinfo=timezone.utc)


@pytest.fixture()
def brevo_env(assistant_env, monkeypatch):
    from app.integrations import brevo
    monkeypatch.setenv("BREVO_API_KEY", "fake-not-a-real-key")
    monkeypatch.setenv("BREVO_SENDER_EMAIL", "sender@example.com")
    sent = []
    def post(url, **kwargs):
        sent.append((url, kwargs))
        return SimpleNamespace(status_code=201, json=lambda: {"messageId": "<accepted@test>"}, headers={})
    monkeypatch.setattr(brevo.requests, "post", post)
    def get(url, **kwargs):
        data = {"relay":{"enabled":True}} if url.endswith('/account') else {
            "senders":[{"email":"sender@example.com","active":True}]}
        return SimpleNamespace(status_code=200, json=lambda: data)
    monkeypatch.setattr(brevo.requests, "get", get)
    return (*assistant_env, brevo, sent)


def enable(client, **changes):
    response = client.post("/api/alerts/email/settings", json={"provider": "brevo", "address": "recipient@example.com",
        "timezone_name": "Asia/Kolkata", "daily_hour": 9, "include_titles": True, "consent": True, **changes})
    assert response.status_code == 200, response.text
    return response.json()


def task(client, db, due=NOW, text="Explicit reminder title"):
    owner = client.get("/api/auth/me").json()["id"]
    with db.SessionLocal() as session:
        row = db.TaskRecord(owner_user_id=owner, text=text, priority="Medium", status="open", dedup_key=str(uuid4()),
            reminder_at=due.isoformat(), created_at=NOW.isoformat(), updated_at=NOW.isoformat())
        session.add(row); session.commit()
        return row.id


def history(client):
    return client.get("/api/alerts/email/settings").json()["history"]


def test_due_task_restart_timezone_payload_and_no_duplicates(brevo_env):
    client, app, db, brevo, sent = brevo_env
    enable(client)
    task(client, db, NOW + timedelta(minutes=1), "Review <budget>")
    brevo.run_cycle(NOW)
    assert not sent and history(client)[0]["state"] == "pending"
    db.engine.dispose()  # Queue and source survive lost connections/process memory.
    brevo.run_cycle(NOW + timedelta(minutes=2))
    assert len(sent) == 1
    url, request = sent[0]
    assert url == brevo.ENDPOINT and request["headers"]["api-key"] == "fake-not-a-real-key"
    assert request["timeout"] == (5, 20) and request["allow_redirects"] is False
    assert request["json"]["to"] == [{"email": "recipient@example.com"}]
    assert "17:31 IST" in request["json"]["textContent"]
    assert "&lt;budget&gt;" in request["json"]["htmlContent"]
    assert history(client)[0]["state"] == "sent" and history(client)[0]["message_id"] == "<accepted@test>"
    brevo.run_cycle(NOW + timedelta(hours=1))
    assert len(sent) == 1
    assert "fake-not-a-real-key" not in str(client.get("/api/alerts/email/settings").json())


@pytest.mark.parametrize("status,code,retry", [(401,"authentication",False),(403,"authentication",False),
    (400,"provider_rejected",False),(429,"rate_limited",True),(503,"provider_unavailable",True)])
def test_provider_failures_and_bounded_backoff(brevo_env, monkeypatch, status, code, retry):
    client, _, db, brevo, sent = brevo_env
    enable(client); task(client, db)
    calls = []
    def fail(*args, **kwargs):
        calls.append(1)
        return SimpleNamespace(status_code=status, headers={"Retry-After": "120"}, json=lambda: {"message": "private provider detail"})
    monkeypatch.setattr(brevo.requests, "post", fail)
    brevo.run_cycle(NOW)
    row = history(client)[0]
    assert row["state"] == ("pending" if retry else "failed") and row["error_code"] == code
    brevo.run_cycle(NOW + timedelta(seconds=30))
    assert len(calls) == 1
    for minutes in [3, 10, 30, 60, 120]:
        brevo.run_cycle(NOW + timedelta(minutes=minutes))
    assert len(calls) == (5 if retry else 1)
    assert history(client)[0]["state"] == "failed"


@pytest.mark.parametrize("error,expected", [(requests.ReadTimeout("secret"),"uncertain"),
    (requests.ConnectionError("secret"),"uncertain"),(requests.ConnectTimeout("secret"),"pending")])
def test_network_ambiguity_not_blindly_retried(brevo_env, monkeypatch, error, expected):
    client, _, db, brevo, _ = brevo_env
    enable(client); task(client, db)
    def fail(*args, **kwargs): raise error
    monkeypatch.setattr(brevo.requests, "post", fail)
    brevo.run_cycle(NOW)
    assert history(client)[0]["state"] == expected
    assert "secret" not in str(history(client))
    if expected == "uncertain":
        brevo.run_cycle(NOW + timedelta(days=1))
        assert history(client)[0]["attempts"] == 1
        assert client.post(f"/api/alerts/email/deliveries/{history(client)[0]['id']}/retry", json={"confirm":True}).status_code == 409


def test_configuration_validation_and_authorization(brevo_env, monkeypatch):
    client, _, db, brevo, sent = brevo_env
    monkeypatch.delenv("BREVO_API_KEY")
    assert client.post("/api/alerts/email/settings", json={"provider":"brevo","address":"recipient@example.com","consent":True}).status_code == 409
    monkeypatch.setenv("BREVO_API_KEY", "fake")
    monkeypatch.delenv("BREVO_SENDER_EMAIL")
    assert brevo.configuration_error()
    monkeypatch.setenv("BREVO_SENDER_EMAIL", "sender@example.com")
    assert client.post("/api/alerts/email/settings", json={"provider":"brevo","address":"bad","consent":True}).status_code == 422
    assert client.post("/api/alerts/email/settings", json={"provider":"brevo","address":"a@example.com","timezone_name":"no-such-zone","consent":True}).status_code == 422
    enable(client); task_id = task(client, db)
    assert client.post(f"/api/tasks/{task_id}/reminder", json={"reminder_at":"not-a-date"}).status_code == 422
    assert client.post(f"/api/tasks/{task_id}/reminder", json={"reminder_at":"2030-01-03T12:00:00"}).status_code == 422
    monkeypatch.setenv("LIFE_INBOX_REQUIRE_LOGIN", "true")
    assert client.get("/api/alerts/email/settings").status_code == 401
    assert client.post("/api/alerts/email/test", json={"confirm":True,"request_key":str(uuid4())}).status_code == 401
    assert not sent


def test_cancelled_tasks_and_paused_settings_do_not_send(brevo_env):
    client, _, db, brevo, sent = brevo_env
    enable(client)
    task_id = task(client, db, NOW + timedelta(minutes=1))
    brevo.run_cycle(NOW)
    client.post(f"/api/tasks/{task_id}/dismiss")
    brevo.run_cycle(NOW + timedelta(minutes=2))
    assert history(client)[0]["state"] == "cancelled" and not sent
    task(client, db, NOW + timedelta(minutes=3))
    brevo.run_cycle(NOW)
    client.delete("/api/alerts/email/settings")
    brevo.run_cycle(NOW + timedelta(hours=1))
    assert not sent and all(row["state"] == "cancelled" for row in history(client))


def test_concurrent_workers_claim_once(brevo_env):
    client, _, db, brevo, sent = brevo_env
    enable(client); task(client, db)
    with ThreadPoolExecutor(max_workers=2) as pool:
        list(pool.map(lambda _: brevo.run_cycle(NOW), range(2)))
    assert len(sent) == 1 and history(client)[0]["attempts"] == 1


def test_test_email_consent_idempotency_and_cross_owner_retry(brevo_env):
    client, _, db, brevo, sent = brevo_env
    enable(client)
    key = str(uuid4())
    assert client.post("/api/alerts/email/test", json={"confirm":False,"request_key":key}).status_code == 400
    response = client.post("/api/alerts/email/test", json={"confirm":True,"request_key":key})
    assert response.json()["state"] == "sent" and "Accepted by Brevo" in response.json()["message"]
    assert client.post("/api/alerts/email/test", json={"confirm":True,"request_key":key}).json()["state"] == "skipped"
    delivery_id = history(client)[0]["id"]
    client.post("/api/auth/dev-login", json={"email":"other@example.com"})
    assert not history(client)
    assert client.post(f"/api/alerts/email/deliveries/{delivery_id}/retry", json={"confirm":True}).status_code == 404
    assert len(sent) == 1


def test_work_session_opt_in_uses_existing_records(brevo_env):
    client, _, db, brevo, sent = brevo_env
    enable(client)
    capture(client, "Call Meera tomorrow")
    proposal = client.get("/api/assistant/commitments").json()["items"][0]
    plan = update(client, proposal, status="open").json()
    owner = client.get("/api/auth/me").json()["id"]
    with db.SessionLocal() as session:
        session.add(db.WorkSessionRecord(owner_user_id=owner, commitment_id=plan["id"], starts_at=NOW.isoformat(),
            timezone_name="UTC", minutes=25, first_step="Read my explicit reminder", email_reminder=1,
            state="planned", updated_at=NOW.isoformat()))
        session.commit()
    brevo.run_cycle(NOW + timedelta(days=1))  # No 15-minute loss window.
    assert len(sent) == 1 and "Read my explicit reminder" in sent[0][1]["json"]["textContent"]


def test_privacy_changes_and_stale_processing_are_safe(brevo_env):
    client, _, db, brevo, sent = brevo_env
    enable(client); task(client, db, NOW + timedelta(minutes=1), "PRIVATE TITLE")
    brevo.run_cycle(NOW)
    enable(client, include_titles=False)
    brevo.run_cycle(NOW + timedelta(minutes=2))
    assert "PRIVATE TITLE" not in str(sent)
    task(client, db, NOW + timedelta(minutes=10))
    brevo.run_cycle(NOW)
    with db.SessionLocal() as session:
        row = session.scalar(db.select(db.EmailAlertDeliveryRecord).where(db.EmailAlertDeliveryRecord.state == "pending"))
        row.state, row.updated_at = "processing", NOW.isoformat(); session.commit()
    brevo.run_cycle(NOW + timedelta(minutes=20))
    assert history(client)[0]["state"] == "uncertain" and len(sent) == 1


def test_pending_reminder_is_processed_in_a_new_worker_process(brevo_env):
    import subprocess
    import sys
    client, _, db, brevo, sent = brevo_env
    enable(client); task(client, db, NOW + timedelta(minutes=1))
    brevo.run_cycle(NOW)
    db.engine.dispose()
    script = """
from datetime import datetime, timezone
from types import SimpleNamespace
from app.integrations import brevo
def fake_post(*args, **kwargs):
    return SimpleNamespace(status_code=201, json=lambda: {'messageId':'<restarted-worker@test>'}, headers={})
brevo.requests.post = fake_post
brevo.run_cycle(datetime(2030,1,2,12,2,tzinfo=timezone.utc))
"""
    subprocess.run([sys.executable, "-c", script], check=True)
    assert history(client)[0]["state"] == "sent"
    assert history(client)[0]["message_id"] == "<restarted-worker@test>"
    brevo.run_cycle(NOW + timedelta(days=1))
    assert not sent  # The restarted worker already handled the logical reminder.


def test_definite_failure_can_be_retried_after_fixing_configuration(brevo_env, monkeypatch):
    client, _, db, brevo, sent = brevo_env
    enable(client); task(client, db)
    original_post = brevo.requests.post
    monkeypatch.setattr(brevo.requests, "post", lambda *a, **kw: SimpleNamespace(status_code=401, headers={}))
    brevo.run_cycle(NOW)
    row = history(client)[0]
    assert row["state"] == "failed"
    monkeypatch.setattr(brevo.requests, "post", original_post)
    assert client.post(f"/api/alerts/email/deliveries/{row['id']}/retry", json={"confirm":False}).status_code == 400
    assert client.post(f"/api/alerts/email/deliveries/{row['id']}/retry", json={"confirm":True}).status_code == 200
    brevo.run_cycle(NOW + timedelta(minutes=1))
    assert history(client)[0]["state"] == "sent" and history(client)[0]["attempts"] == 2


def test_source_time_change_cancels_old_queue_and_user_isolation(brevo_env):
    client, _, db, brevo, sent = brevo_env
    enable(client); task_id = task(client, db, NOW + timedelta(minutes=1))
    brevo.run_cycle(NOW)
    assert client.post(f"/api/tasks/{task_id}/reminder", json={"reminder_at":(NOW + timedelta(minutes=10)).isoformat()}).status_code == 200
    brevo.run_cycle(NOW + timedelta(minutes=2))
    assert not sent and {r["state"] for r in history(client)} == {"pending", "cancelled"}
    client.post("/api/auth/dev-login", json={"email":"second@example.com"})
    enable(client, address="second-recipient@example.com")
    task(client, db)
    brevo.run_cycle(NOW + timedelta(minutes=2))
    assert len(sent) == 1 and sent[0][1]["json"]["to"] == [{"email":"second-recipient@example.com"}]
    assert len(history(client)) == 1
