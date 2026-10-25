"""Personal-data reset runs only against temporary databases and temporary uploads."""
import json
from pathlib import Path
from uuid import uuid4

import pytest
from sqlalchemy import delete, select, text
from fastapi.testclient import TestClient

from tests.test_assistant import assistant_env, capture

STAMP = "2030-01-01T12:00:00+00:00"


@pytest.fixture()
def reset_env(assistant_env, monkeypatch):
    monkeypatch.setenv("LIFE_INBOX_EMAIL_WORKER_ENABLED", "false")
    monkeypatch.setenv("LIFE_INBOX_LOCAL_DATA_DIR", str(Path(assistant_env[2].engine.url.database).parent))
    from app import personal_data
    return (*assistant_env, personal_data)


def prepare(client):
    result = client.post("/api/assistant/data/prepare", json={})
    assert result.status_code == 200, result.text
    return result.json()


def clear(client, scope=None, **changes):
    scope = scope or prepare(client)
    return client.post("/api/assistant/data/clear", json={"token": scope["token"], "confirmation": "DELETE ALL MY DATA", **changes})


def seed(client, db):
    from app.capture.storage import store_image_bytes, store_thumbnail_bytes, upload_root
    owner = client.get("/api/auth/me").json()["id"]
    exchange = capture(client, "Call Meera tomorrow. RESET_SENTINEL")
    note = client.post("/api/items", json={"raw_text":"RESET_SENTINEL Second saved information"}).json()
    commitment = client.get("/api/assistant/commitments").json()["items"][0]
    relative = store_image_bytes(b'temporary-image-source', '.png')
    thumb = store_thumbnail_bytes(relative, b'temporary-thumbnail')
    with db.SessionLocal() as session:
        image = db.InboxItemRecord(owner_user_id=owner, item_type="image", original_filename="temporary.png",
            storage_path=relative, processing_status="ready", extracted_text="RESET_SENTINEL OCR", created_at=STAMP)
        run = db.AnalysisRunRecord(owner_user_id=owner, started_at=STAMP, completed_at=STAMP,
            status="succeeded", mode="fallback_no_api_call", result_json='{"private":"RESET_SENTINEL"}')
        topic = db.TopicRecord(owner_user_id=owner, name="RESET_SENTINEL topic", created_at=STAMP, updated_at=STAMP)
        task = db.TaskRecord(owner_user_id=owner, text="RESET_SENTINEL task", priority="High", status="open",
            dedup_key=str(uuid4()), created_at=STAMP, updated_at=STAMP, reminder_at=STAMP)
        session.add_all([image, run, topic, task]); session.flush()
        session.add_all([
            db.ItemInsightRecord(item_id=note["id"], analysis_run_id=run.id, topic_id=topic.id,
                category="work", concise_title="RESET_SENTINEL insight", priority="High", updated_at=STAMP),
            db.ItemRelationRecord(item_id_a=exchange["source_item_id"], item_id_b=note["id"], relation_type="related", score="0.9", created_at=STAMP),
            db.TaskSourceItemRecord(task_id=task.id, item_id=note["id"]),
            db.CalendarActionReceiptRecord(task_id=task.id, draft_id="RESET_SENTINEL", provider="mock", status="confirmed_mock", payload_json='{}', created_at=STAMP),
            db.NoteCategoryRecord(owner_user_id=owner, item_id=note["id"], category="work", updated_at=STAMP),
            db.AssistantEmbeddingRecord(owner_user_id=owner, fingerprint="RESET_SENTINEL", model="test", vector_json="[1,0]"),
            db.PersonalPreferenceRecord(owner_user_id=owner, preferences_json='{"priority_note":"RESET_SENTINEL"}'),
            db.ActivityHistoryRecord(owner_user_id=owner, cleared_at=STAMP),
            db.WorkSessionRecord(owner_user_id=owner, commitment_id=commitment["id"], starts_at=STAMP,
                timezone_name="UTC", minutes=25, first_step="RESET_SENTINEL first step", state="planned", email_reminder=1, updated_at=STAMP),
            db.WorkProgressRecord(owner_user_id=owner, commitment_id=commitment["id"], next_step="RESET_SENTINEL", stopped_after="", resource_url="", updated_at=STAMP),
            db.EmailAlertPreferenceRecord(owner_user_id=owner, address="reset@example.com", timezone_name="UTC", daily_hour=9,
                enabled=1, include_titles=1, provider="brevo"),
        ])
        for state in ("pending", "sent", "failed", "cancelled", "uncertain"):
            session.add(db.EmailAlertDeliveryRecord(owner_user_id=owner, dedupe_key="reset:"+state, kind="work_session",
                state=state, provider="brevo", local_day="2030-01-01", created_at=STAMP, due_at=STAMP,
                next_attempt_at=STAMP, payload_json='{"title":"RESET_SENTINEL"}'))
        session.commit()
    return {"owner":owner, "note":note, "task_id":task.id, "relative":relative, "files":[upload_root()/relative,upload_root()/thumb]}


def test_complete_owner_reset_preserves_other_user_shared_files_and_account(reset_env):
    client, app, db, reset = reset_env
    owned = seed(client, db)
    original_account = client.get("/api/auth/me").json()
    with TestClient(app) as other:
        other.post("/api/auth/dev-login", json={"email":"unrelated@example.com"})
        theirs = other.post("/api/items", json={"raw_text":"OTHER_USER_PRIVATE"}).json()
        with db.SessionLocal() as session:
            session.add(db.InboxItemRecord(owner_user_id=theirs["owner_user_id"], item_type="image", storage_path=owned["relative"], processing_status="ready", created_at=STAMP))
            session.commit()
        scope = prepare(client)
        assert scope["counts"]["email_alert_deliveries"] == 5
        assert scope["shared_files_preserved"] == 2
        response = clear(client, scope)
        assert response.status_code == 200, response.text
        assert response.json()["shared_files_preserved"] == 2
        assert all(path.exists() for path in owned["files"])
        assert other.get(f"/api/items/{theirs['id']}").json()["raw_text"] == "OTHER_USER_PRIVATE"
        assert "OTHER_USER_PRIVATE" not in Path(response.json()["backup_path"], "records.json").read_text()
    account = client.get("/api/auth/me").json()
    assert account["email"] == original_account["email"] and account["data_version"] == original_account["data_version"] + 1
    assert all(count == 0 for count in prepare(client)["counts"].values())
    assert client.get("/api/assistant/messages").json() == []
    assert client.get("/api/assistant/commitments").json()["items"] == []
    assert client.get("/api/search?q=RESET_SENTINEL").json() == []
    assert client.post("/api/ask", json={"question":"RESET_SENTINEL"}).json()["confidence"] == "insufficient"
    assert client.get("/api/assistant/activity").json()["items"] == []
    assert client.get("/inbox").status_code == 200
    assert client.get("/").status_code == 200
    assert clear(client, scope).status_code == 409  # Consumed generation cannot replay.
    db.engine.dispose()
    import subprocess
    import sys
    script = "import json; from app import database as db; db.set_current_owner_id(db.get_or_create_default_owner_id()); print(json.dumps(db.list_items_from_db(limit=None)))"
    assert json.loads(subprocess.check_output([sys.executable, "-c", script], text=True)) == []
    with TestClient(app) as fresh:
        assert fresh.get("/api/items").json() == []
        assert fresh.get("/api/assistant/messages").json() == []
        assert fresh.post("/api/items", json={"raw_text":"NEW_CLEAN_NOTE"}).status_code == 200
    with db.engine.connect() as connection:
        assert not connection.exec_driver_sql("PRAGMA foreign_key_check").all()


def test_exclusive_uploads_thumbnails_and_all_rows_beyond_limits(reset_env):
    client, _, db, _ = reset_env
    owned = seed(client, db)
    with db.SessionLocal() as session:
        session.add_all(db.InboxItemRecord(owner_user_id=owned["owner"], item_type="text", raw_text=f"OLD_{i}",
            processing_status="ready", created_at=STAMP) for i in range(510))
        session.commit()
    response = clear(client)
    assert response.status_code == 200, response.text
    assert response.json()["deleted"]["inbox_items"] == 513
    assert response.json()["files_deleted"] == 2
    assert all(not path.exists() for path in owned["files"])
    backup = Path(response.json()["backup_path"])
    assert (backup/"records.json").is_file() and (backup/"file-0").is_file()
    assert client.get(f"/api/items/{owned['note']['id']}").status_code == 404
    assert clear(client).status_code == 200


@pytest.mark.parametrize("environment", [None, "production", "beta", "unknown", ""])
def test_unsafe_environments_refuse_without_deletion(reset_env, monkeypatch, environment):
    client, _, _, _ = reset_env
    note = client.post("/api/items", json={"raw_text":"PRESERVE"}).json()
    if environment is None:
        monkeypatch.delenv("LIFE_INBOX_ENV", raising=False)
    else:
        monkeypatch.setenv("LIFE_INBOX_ENV", environment)
    # Preserve authenticated identity when switching away from local mode.
    if environment in ("production", "beta", "unknown", ""):
        monkeypatch.setenv("LIFE_INBOX_ENV", "local")
        client.post("/api/auth/dev-login", json={"email":"reset-safety@example.com"})
        monkeypatch.setenv("LIFE_INBOX_ENV", environment)
    assert client.post("/api/assistant/data/prepare", json={}).status_code == 403


def test_confirmation_cancel_token_ownership_and_authentication(reset_env, monkeypatch):
    client, _, db, _ = reset_env
    owned = seed(client, db)
    scope = prepare(client)
    assert clear(client, scope, confirmation="delete all my data").status_code == 400
    assert client.get(f"/api/items/{owned['note']['id']}").status_code == 200
    assert clear(client, {"token":"forged.token"}).status_code == 409
    client.post("/api/auth/dev-login", json={"email":"different@example.com"})
    assert clear(client, scope).status_code == 409
    client.post("/api/auth/logout")
    monkeypatch.setenv("LIFE_INBOX_REQUIRE_LOGIN", "true")
    assert client.post("/api/assistant/data/prepare", json={}).status_code == 401
    assert clear(client, scope).status_code == 401


def test_file_failure_rolls_back_and_restores_prior_files(reset_env, monkeypatch):
    client, _, db, _ = reset_env
    owned = seed(client, db)
    original = Path.unlink
    def fail_second(path, *args, **kwargs):
        if path == owned["files"][1]:
            raise PermissionError("test file is locked")
        return original(path, *args, **kwargs)
    monkeypatch.setattr(Path, "unlink", fail_second)
    response = clear(client)
    assert response.status_code == 500
    assert all(path.exists() for path in owned["files"])
    assert client.get(f"/api/items/{owned['note']['id']}").status_code == 200


def test_database_failure_restores_files_and_keeps_data(reset_env, monkeypatch):
    client, _, db, _ = reset_env
    owned = seed(client, db)
    scope = prepare(client)
    from sqlalchemy.orm import Session
    def fail_commit(session):
        raise RuntimeError("database commit refused")
    with monkeypatch.context() as patched:
        patched.setattr(Session, "commit", fail_commit)
        response = clear(client, scope)
    assert response.status_code == 500
    assert all(path.exists() for path in owned["files"])
    assert client.get(f"/api/items/{owned['note']['id']}").status_code == 200


def test_backup_failure_makes_no_changes(reset_env, monkeypatch):
    client, _, db, reset = reset_env
    owned = seed(client, db)
    def fail_copy(*args, **kwargs): raise PermissionError("backup unavailable")
    monkeypatch.setattr(reset.shutil, "copy2", fail_copy)
    assert clear(client).status_code == 500
    assert all(path.exists() for path in owned["files"])
    assert client.get(f"/api/items/{owned['note']['id']}").status_code == 200


def test_reset_stops_pending_email_and_refuses_inflight_send(reset_env, monkeypatch):
    client, _, db, _ = reset_env
    owned = seed(client, db)
    with db.SessionLocal() as session:
        row = session.scalar(select(db.EmailAlertDeliveryRecord).where(db.EmailAlertDeliveryRecord.state == "pending"))
        row.state = "processing"; session.commit()
    assert clear(client).status_code == 409
    with db.SessionLocal() as session:
        row = session.scalar(select(db.EmailAlertDeliveryRecord).where(db.EmailAlertDeliveryRecord.state == "processing"))
        row.state = "uncertain"; session.commit()
    assert clear(client).status_code == 200
    from app.integrations import brevo
    sent = []
    monkeypatch.setattr(brevo.requests, "post", lambda *args, **kwargs: sent.append(1))
    brevo.run_cycle()
    assert not sent


def test_reset_invalidates_old_request_context_and_preserves_new_writes(reset_env):
    import contextvars
    client, _, db, _ = reset_env
    owner = client.get("/api/auth/me").json()["id"]
    old_context = contextvars.Context()
    old_context.run(db.set_current_owner_id, owner)
    assert clear(client).status_code == 200
    with pytest.raises(db.PersonalDataResetError):
        old_context.run(db.add_item_to_db, "STALE_PRIVATE_WRITE")
    session = db.SessionLocal()
    session.add(db.InboxItemRecord(owner_user_id=owner, item_type="text", raw_text="STALE_COMMIT", processing_status="ready", created_at=STAMP))
    with pytest.raises(db.PersonalDataResetError):
        old_context.run(session.commit)
    session.rollback(); session.close()
    assert client.get("/api/search?q=STALE_COMMIT").json() == []
    assert client.post("/api/items", json={"raw_text":"New context works"}).status_code == 200


def test_legacy_copies_only_when_ownership_can_be_proven(reset_env):
    client, _, db, _ = reset_env
    note = client.post("/api/items", json={"raw_text":"Migrated note"}).json()
    with db.engine.begin() as connection:
        connection.exec_driver_sql("CREATE TABLE notes (id INTEGER PRIMARY KEY, text TEXT, created_at TEXT, updated_at TEXT)")
        connection.execute(text("INSERT INTO notes VALUES (:id,'Migrated note',:created,NULL)"), {"id":note["id"],"created":note["created_at"]})
        connection.exec_driver_sql("INSERT INTO notes VALUES (9999,'Unattributed legacy record','1900-01-01',NULL)")
    response = clear(client)
    assert response.status_code == 200, response.text
    assert response.json()["deleted"]["notes"] == 1
    with db.engine.connect() as connection:
        assert connection.exec_driver_sql("SELECT id FROM notes").scalars().all() == [9999]


def test_session_credentials_calendar_context_and_infrastructure(reset_env):
    import time
    import hashlib
    from app import assistant_ai as ai
    from app.integrations import email_alerts, calendar
    client, _, db, _ = reset_env
    owned = seed(client, db)
    owner = owned["owner"]
    ai._sessions["reset-test-token"] = ai.Credentials("fake-private-key", "test-model", owner, time.time()+60)
    email_alerts._credentials[owner] = email_alerts.GmailCredentials("reset@example.com", "fake-password")
    draft = calendar.CalendarEventDraft("reset-test-draft", owned["task_id"], "Private title", "2030-01-01", "2030-01-02", "Private description", "UTC", "mock")
    calendar.store_draft(draft, owner)
    client.cookies.set(ai.COOKIE, "reset-test-token")
    code = Path("app/main.py")
    code_hash = hashlib.sha256(code.read_bytes()).hexdigest()
    unrelated = Path(db.engine.url.database).parent / "unrelated.txt"
    unrelated.write_text("Keep this unrelated file")
    response = clear(client)
    assert response.status_code == 200, response.text
    assert "reset-test-token" not in ai._sessions and owner not in email_alerts._credentials
    assert calendar.get_draft("reset-test-draft", owner) is None
    assert unrelated.read_text() == "Keep this unrelated file"
    assert hashlib.sha256(code.read_bytes()).hexdigest() == code_hash
    assert client.get("/api/auth/me").status_code == 200


def test_recovery_restores_rolled_back_files_but_not_committed_deletions(reset_env):
    import shutil
    client, _, db, reset = reset_env
    owned = seed(client, db)
    backup = Path(db.engine.url.database).parent / "reset-backups" / uuid4().hex
    backup.mkdir(parents=True)
    for index, path in enumerate(owned["files"]):
        shutil.copy2(path, backup/f"file-{index}")
    journal = {"status":"prepared", "owner":owned["owner"], "version":0, "files":[str(path) for path in owned["files"]]}
    (backup/"recovery.json").write_text(json.dumps(journal))
    owned["files"][0].unlink()  # Simulate a crash before the SQLite transaction committed.
    reset.recover_interrupted_resets()
    assert all(path.exists() for path in owned["files"])
    assert json.loads((backup/"recovery.json").read_text())["status"] == "recovered"
    response = clear(client)
    assert response.status_code == 200, response.text
    actual_backup = Path(response.json()["backup_path"])
    journal = json.loads((actual_backup/"recovery.json").read_text())
    journal["status"] = "prepared"  # Crash after DB commit, before marking the manifest.
    (actual_backup/"recovery.json").write_text(json.dumps(journal))
    reset.recover_interrupted_resets()
    assert all(not path.exists() for path in owned["files"])
    assert client.get("/api/items").json() == []


def test_unsafe_upload_reference_refuses_reset(reset_env, tmp_path):
    client, _, db, _ = reset_env
    owner = client.get("/api/auth/me").json()["id"]
    unrelated = tmp_path / "private-config.txt"
    unrelated.write_text("Never remove this")
    with db.SessionLocal() as session:
        session.add(db.InboxItemRecord(owner_user_id=owner, item_type="pdf", storage_path=str(unrelated), processing_status="ready", created_at=STAMP))
        session.commit()
    assert client.post("/api/assistant/data/prepare", json={}).status_code == 409
    assert unrelated.read_text() == "Never remove this"


def test_non_sqlite_database_refused(reset_env, monkeypatch):
    from types import SimpleNamespace
    client, _, db, _ = reset_env
    with monkeypatch.context() as patched:
        patched.setattr(db, "engine", SimpleNamespace(dialect=SimpleNamespace(name="postgresql")))
        assert client.post("/api/assistant/data/prepare", json={}).status_code == 403


def test_normalized_local_configuration_and_safe_diagnostics(reset_env, monkeypatch):
    from app.config import load_config, require_login
    client, _, _, _ = reset_env
    redirect = client.get('/apps', follow_redirects=False)
    assert redirect.status_code == 307 and redirect.headers['location'] == '/#apps'
    monkeypatch.setenv('LIFE_INBOX_ENV', '  LOCAL  ')
    assert load_config(strict=False).environment == 'local'
    assert not require_login()
    result = prepare(client)
    assert result['diagnostics'] == {'environment':'local', 'database':'SQLite',
        'identity':'Life Inbox', 'location':'Permitted local data directory'}
    assert clear(client, result).status_code == 200


@pytest.mark.parametrize('value,expected', [(None, 'not explicitly configured'),
    ('', 'not explicitly configured'), ('invalid', 'is invalid'),
    (' PRODUCTION ', 'blocked in production'), ('beta', 'blocked in production')])
def test_environment_diagnostics_are_specific(reset_env, monkeypatch, value, expected):
    from fastapi import HTTPException
    _, _, _, reset = reset_env
    if value is None:
        monkeypatch.delenv('LIFE_INBOX_ENV', raising=False)
    else:
        monkeypatch.setenv('LIFE_INBOX_ENV', value)
    with pytest.raises(HTTPException, match=expected):
        reset._local_database()


def test_database_directory_and_identity_fail_closed(reset_env, monkeypatch, tmp_path):
    from fastapi import HTTPException
    from sqlalchemy import create_engine
    client, _, db, reset = reset_env
    item = client.post('/api/items', json={'raw_text':'Preserve guarded record'}).json()
    allowed = tmp_path / 'dedicated'; allowed.mkdir()
    with monkeypatch.context() as patch:
        patch.setenv('LIFE_INBOX_LOCAL_DATA_DIR', str(allowed))
        response = client.post('/api/assistant/data/prepare', json={})
        assert response.status_code == 403 and 'outside the permitted' in response.json()['detail']
        assert str(tmp_path) not in response.text
    unrelated = create_engine(f"sqlite:///{tmp_path / 'unrelated.db'}")
    with unrelated.begin() as connection:
        connection.exec_driver_sql('CREATE TABLE unrelated (id INTEGER)')
    with monkeypatch.context() as patch:
        patch.setattr(db, 'engine', unrelated)
        with pytest.raises(HTTPException, match='not an identified Life Inbox schema'):
            reset._local_database()
    unrelated.dispose()
    assert client.get(f"/api/items/{item['id']}").status_code == 200


def test_unidentified_and_non_sqlite_connections(reset_env, monkeypatch):
    from fastapi import HTTPException
    from types import SimpleNamespace
    _, _, db, reset = reset_env
    for kind, database, message in [('sqlite', None, 'could not be identified'),
            ('sqlite', ':memory:', 'could not be identified'), ('postgresql', None, 'not SQLite')]:
        with monkeypatch.context() as patch:
            patch.setattr(db, 'engine', SimpleNamespace(dialect=SimpleNamespace(name=kind),
                url=SimpleNamespace(database=database, query={})))
            with pytest.raises(HTTPException, match=message):
                reset._local_database()


def test_database_identity_uses_actual_connection_not_changed_cwd(reset_env, monkeypatch, tmp_path):
    _, _, db, reset = reset_env
    expected = Path(db.engine.url.database).resolve()
    elsewhere = tmp_path / 'elsewhere'; elsewhere.mkdir()
    monkeypatch.chdir(elsewhere)
    assert reset._local_database() == expected


@pytest.mark.parametrize('directory', ['relative-folder', ''])
def test_invalid_permitted_data_directory(reset_env, monkeypatch, directory):
    from fastapi import HTTPException
    _, _, _, reset = reset_env
    monkeypatch.setenv('LIFE_INBOX_LOCAL_DATA_DIR', directory or str(Path.cwd()))
    with pytest.raises(HTTPException, match='directory is invalid'):
        reset._local_database()


def test_password_account_and_normal_creation_survive_reset(reset_env):
    client, _, _, _ = reset_env
    credentials = {"email":"reset-account@example.com", "password":"long-test-password", "display_name":"Reset Test"}
    assert client.post("/api/auth/register", json=credentials).status_code == 200
    capture(client, "Call Meera tomorrow.")
    assert clear(client).status_code == 200
    assert client.post("/api/auth/logout").status_code == 200
    assert client.post("/api/auth/login", json=credentials).status_code == 200
    assert client.get("/api/assistant/messages").json() == []
    capture(client, "Call Priya tomorrow.")
    assert client.get("/api/assistant/commitments").json()["items"]
    assert client.post("/api/analyze").status_code == 200
    tasks = client.get("/api/tasks").json()
    assert tasks
    assert client.post(f"/api/tasks/{tasks[0]['id']}/reminder", json={"reminder_at":STAMP}).status_code == 200


def test_active_capture_refuses_reset_without_deleting(reset_env):
    client, _, db, _ = reset_env
    note = client.post("/api/items", json={"raw_text":"Wait for processing"}).json()
    with db.SessionLocal() as session:
        row = session.get(db.InboxItemRecord, note["id"])
        row.processing_status = "processing"; session.commit()
    assert clear(client).status_code == 409
    assert client.get(f"/api/items/{note['id']}").status_code == 200
