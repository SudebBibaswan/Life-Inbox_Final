"""Fixed clocks, disposable SQLite and fake providers; never a personal inbox."""
import json
import os
import sqlite3
import subprocess
import sys
from datetime import datetime, timedelta, timezone
from uuid import uuid4

from alembic import command
from fastapi.testclient import TestClient

from tests.test_assistant import assistant_env, capture
from tests.test_brevo import brevo_env, enable, task, NOW
from tests.test_migrations import alembic_config

START = datetime(2026, 10, 25, 9, 5, tzinfo=timezone.utc)


def fixed_clock(monkeypatch, moment=START):
    from app import timestamps
    value = [moment]
    monkeypatch.setattr(timestamps, "utc_now", lambda: value[0])
    return value


def test_user_creation_reply_generation_retry_and_process_reload(assistant_env, monkeypatch):
    client, app, db = assistant_env
    from app import assistant_intelligence
    clock = fixed_clock(monkeypatch)
    def interpret(*args, **kwargs):
        clock[0] += timedelta(seconds=12)
        return [], "Saved", {"provider": "local"}
    monkeypatch.setattr(assistant_intelligence, "interpret", interpret)
    key = str(uuid4())
    message = capture(client, "A timestamped test note", request_key=key)
    assert message["created_at"] == START.isoformat()
    assert message["note_saved_at"] == START.isoformat()
    assert message["replied_at"] == (START + timedelta(seconds=12)).isoformat()
    clock[0] += timedelta(days=1)
    assert capture(client, "A timestamped test note", request_key=key) == message
    db.engine.dispose()
    with TestClient(app) as fresh:
        assert fresh.get("/api/assistant/messages").json()[0] == message
    owner = client.get('/api/auth/me').json()['id']
    script = "import json,sys; from app import database as d; d.set_current_owner_id(int(sys.argv[1])); print(json.dumps(d.list_assistant_exchanges()[0]))"
    output = subprocess.run([sys.executable, "-c", script, str(owner)], env={**os.environ, "PYTHON_DOTENV_DISABLED": "1"},
        capture_output=True, text=True, check=True)
    assert json.loads(output.stdout)["replied_at"] == message["replied_at"]


def test_note_edit_read_delete_and_owner_private_activity(assistant_env, monkeypatch):
    client, _, db = assistant_env
    clock = fixed_clock(monkeypatch)
    saved = capture(client, "Remember the timestamp test")
    note_id = saved["source_item_id"]
    before = client.get(f"/api/assistant/notes/{note_id}").json()
    clock[0] += timedelta(minutes=10)
    unchanged = client.get(f"/api/assistant/notes/{note_id}").json()
    assert unchanged == before
    changed = client.put(f"/api/assistant/notes/{note_id}", json={"text": "A corrected timestamp test", "expected_version": before["version"]}).json()
    assert changed["created_at"] == before["created_at"] == START.isoformat()
    assert changed["updated_at"] == clock[0].isoformat()
    messages = client.get('/api/assistant/messages').json()
    assert messages[0]["created_at"] == saved["created_at"]
    assert messages[0]["replied_at"] == saved["replied_at"]
    note_events = [e for e in client.get('/api/assistant/activity').json()['items'] if e.get('entity_id') == note_id and e['title'] == 'Note']
    assert any(e['detail'] == 'updated' and e['occurred_at'] == clock[0].isoformat() for e in note_events)
    clock[0] += timedelta(minutes=1)
    assert client.request('DELETE', f'/api/assistant/notes/{note_id}', json={'confirm':True,'expected_version':changed['version']}).status_code == 200
    events = client.get('/api/assistant/activity').json()['items']
    assert any(e['title'] == 'Note' and e['detail'] == 'deleted' and e['occurred_at'] == clock[0].isoformat() for e in events)
    assert 'corrected timestamp test' not in str(events), 'Deletion events contain no deleted note text'
    client.post('/api/auth/dev-login', json={'email':'other-timestamps@example.com'})
    assert client.get('/api/assistant/activity').json()['items'] == []


def test_date_only_and_offset_free_legacy_values_survive_migration(tmp_path, monkeypatch):
    monkeypatch.delenv('DATABASE_URL', raising=False)
    path = tmp_path / 'legacy.db'; config = alembic_config(path)
    command.upgrade(config, '0021_personal_data_version')
    with sqlite3.connect(path) as connection:
        owner = connection.execute('SELECT id FROM users LIMIT 1').fetchone()[0]
        connection.execute("INSERT INTO assistant_exchanges (owner_user_id,request_key,user_text,reply_text,mode,citations_json,meta_json,created_at) VALUES (?,'legacy','Old note','Old reply','ask_local','[]','{}','2020-01-02')", (owner,))
        connection.execute("INSERT INTO inbox_items (item_type,raw_text,processing_status,owner_user_id,created_at,updated_at) VALUES ('text','Legacy','ready',?,'2020-01-02','2020-01-03T12:00:00')", (owner,))
    command.upgrade(config, 'head')
    with sqlite3.connect(path) as connection:
        assert connection.execute('SELECT created_at,replied_at,updated_at FROM assistant_exchanges').fetchone() == ('2020-01-02', None, None)
        assert connection.execute('SELECT created_at,updated_at FROM inbox_items').fetchone() == ('2020-01-02','2020-01-03T12:00:00')
        assert connection.execute('SELECT count(*) FROM activity_events').fetchone()[0] == 0


def test_task_deadline_and_reminder_are_not_creation_or_view_times(assistant_env, monkeypatch):
    client, _, db = assistant_env
    clock = fixed_clock(monkeypatch)
    owner = client.get('/api/auth/me').json()['id']
    with db.SessionLocal() as session:
        row = db.TaskRecord(owner_user_id=owner, text='Review sample', priority='Low', status='open', dedup_key=str(uuid4()),
            timing_text='2030-01-02', created_at=START.isoformat(), updated_at=START.isoformat())
        session.add(row); session.commit(); task_id = row.id
    clock[0] += timedelta(days=2)
    result = client.get('/api/tasks?status=all').json()[0]
    assert result['created_at'] == result['updated_at'] == START.isoformat()
    assert result['due_on'] == '2030-01-02'
    with db.SessionLocal() as session:
        row = session.get(db.TaskRecord, task_id)
        assert row.due_on is None, 'Read-only normalization must not persist anything'
    response = client.post(f'/api/tasks/{task_id}/reminder', json={'reminder_at':'2030-01-02T17:30:00+05:30'})
    assert response.status_code == 200, response.text
    assert response.json()['reminder_at'] == '2030-01-02T12:00:00+00:00'
    assert response.json()['created_at'] == START.isoformat()


def test_delivery_due_queue_attempt_acceptance_and_unconfirmed_inbox(brevo_env, monkeypatch):
    client, _, db, brevo, sent = brevo_env
    clock = fixed_clock(monkeypatch, NOW)
    enable(client); task(client, db, NOW + timedelta(minutes=1))
    brevo.run_cycle(NOW)
    queued = client.get('/api/alerts/email/settings').json()['history'][0]
    assert queued['created_at'] == NOW.isoformat()
    assert queued['due_at'] == (NOW + timedelta(minutes=1)).isoformat()
    assert queued['accepted_at'] is None and queued['last_attempt_at'] is None and queued['delivered_at'] is None
    clock[0] = NOW + timedelta(minutes=2)
    def accepted(*args):
        clock[0] += timedelta(seconds=15)
        return '<fixed@test>'
    monkeypatch.setattr(brevo, 'send', accepted)
    brevo.run_cycle(NOW + timedelta(minutes=2))
    finished = client.get('/api/alerts/email/settings').json()['history'][0]
    assert finished['last_attempt_at'] == (NOW + timedelta(minutes=2)).isoformat()
    assert finished['accepted_at'] == (NOW + timedelta(minutes=2, seconds=15)).isoformat()
    assert finished['delivered_at'] is None and finished['state'] == 'sent'
    assert finished['due_at'] == queued['due_at'] and finished['created_at'] == queued['created_at']
    clock[0] += timedelta(hours=1)
    brevo.run_cycle(clock[0])
    assert client.get('/api/alerts/email/settings').json()['history'][0] == finished


def test_user_timezone_search_original_workspace_and_read_stability(assistant_env, monkeypatch):
    client, _, _ = assistant_env
    clock = fixed_clock(monkeypatch)
    note = capture(client, 'Timestamp budget sample')
    assert client.put('/api/writing/profile', json={'display_timezone':'Asia/Kolkata'}).status_code == 200
    assert client.get('/api/assistant/settings').json()['display_timezone'] == 'Asia/Kolkata'
    search = client.get('/api/search?q=timestamp').json()[0]
    memory = client.get('/api/items').json()[0]
    assert search['created_at'] == memory['created_at'] == note['created_at']
    clock[0] += timedelta(days=3)
    assert client.get('/inbox').status_code == 200
    assert client.get('/api/items').json() == [memory]
    assert client.put('/api/writing/profile', json={'display_timezone':'Not/AZone'}).status_code == 422
