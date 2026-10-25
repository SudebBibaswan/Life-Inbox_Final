"""Owner-only local reset with recoverable file cleanup and no schema deletion."""
import base64
import hashlib
import hmac
import json
import os
from pathlib import Path
import re
import secrets
import shutil
import time

from fastapi import APIRouter, HTTPException, Request, Response
from pydantic import BaseModel, ConfigDict, Field
from sqlalchemy import MetaData, Table, delete, exists, inspect, select

PHRASE = "DELETE ALL MY DATA"
router = APIRouter(prefix="/api/assistant/data", tags=["personal data"])


class ClearRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")
    confirmation: str = Field(max_length=80)
    token: str = Field(min_length=1, max_length=2000)


def _local_database():
    from app import database as db
    from app.config import environment_name
    environment = environment_name(default="")
    if not environment:
        raise HTTPException(403, "Local environment is not explicitly configured. Add LIFE_INBOX_ENV=local to the project-root .env and restart Uvicorn. Process settings take precedence; check that .env loading is enabled.")
    if environment in {"production", "beta"}:
        raise HTTPException(403, "Reset is blocked in production and beta environments.")
    if environment != "local":
        raise HTTPException(403, "LIFE_INBOX_ENV is invalid. Use local only for an explicitly identified local development installation, then restart Uvicorn.")
    if db.engine.dialect.name != "sqlite":
        raise HTTPException(403, "The active database is not SQLite. Local reset is disabled; no database was changed.")
    name = db.engine.url.database
    if not name or name == ":memory:" or str(name).startswith(("\\\\", "//")) or db.engine.url.query:
        raise HTTPException(403, "The active database file could not be identified safely. Use a file-backed local SQLite DATABASE_URL and restart Uvicorn.")
    project = Path(__file__).resolve().parents[1]
    configured_root = os.getenv("LIFE_INBOX_LOCAL_DATA_DIR")
    root = Path(configured_root).expanduser() if configured_root else project / "data"
    if not root.is_absolute() or not root.is_dir() or root.resolve() in {Path(root.anchor), project}:
        raise HTTPException(403, "The permitted local data directory is invalid. LIFE_INBOX_LOCAL_DATA_DIR must identify a dedicated existing absolute data directory.")
    root = root.resolve()
    if str(root).startswith(("\\\\", "//")):
        raise HTTPException(403, "The permitted data directory is on network storage. Reset requires a local data directory.")
    try:
        # PRAGMA identifies the file actually opened by SQLAlchemy, even when its
        # URL was relative and the process working directory subsequently changed.
        with db.engine.connect() as connection:
            databases = connection.exec_driver_sql("PRAGMA database_list").all()
            active = next((row[2] for row in databases if row[1] == "main"), None)
            if not active:
                raise HTTPException(403, "The active SQLite database path could not be identified.")
            path = Path(active).resolve()
            if str(path).startswith(("\\\\", "//")):
                raise HTTPException(403, "The active SQLite database is on network storage. Local reset is disabled.")
            if not path.is_relative_to(root) or path == root:
                raise HTTPException(403, "The active database is outside the permitted local data directory. Verify DATABASE_URL and LIFE_INBOX_LOCAL_DATA_DIR; the application will not switch databases.")
            if not path.is_file() or path != Path(name).resolve():
                raise HTTPException(403, "The active SQLite file does not match its configured identity. Restart from the project directory and verify DATABASE_URL.")
            inspector = inspect(connection)
            required = {table.name: set(table.c.keys()) for table in db.Base.metadata.sorted_tables}
            tables = set(inspector.get_table_names())
            if any(table not in tables or not columns.issubset({c["name"] for c in inspector.get_columns(table)})
                   for table, columns in required.items()):
                raise HTTPException(403, "The database is not an identified Life Inbox schema. Verify the active database and apply python -m alembic upgrade head before retrying.")
    except HTTPException:
        raise
    except Exception:
        raise HTTPException(403, "The active database identity could not be verified. Check local database access and migrations; reset remains disabled.") from None
    return path


def _environment(request):
    path = _local_database()
    if not request.client or request.client.host not in {"127.0.0.1", "::1", "localhost", "testclient"}:
        raise HTTPException(403, "Open the local application at 127.0.0.1 to clear your data.")
    origin = request.headers.get("origin")
    from urllib.parse import urlparse
    if request.headers.get("sec-fetch-site") == "cross-site" or (origin and
        (urlparse(origin).netloc != request.url.netloc or urlparse(origin).scheme != request.url.scheme)):
        raise HTTPException(403, "Open data management from this application.")
    return path


def _signature(value):
    from app.config import load_config
    return hmac.new(load_config(strict=False).session_secret.encode(), value.encode(), hashlib.sha256).hexdigest()


def _token(owner, version, path):
    value = base64.urlsafe_b64encode(json.dumps({"owner": owner, "version": version,
        "expires": time.time() + 600, "database": hashlib.sha256(str(path).encode()).hexdigest(),
        "nonce": secrets.token_hex(16)}).encode()).decode()
    return value + "." + _signature(value)


def _validate_token(token, owner, version, path):
    try:
        value, signature = token.rsplit(".", 1)
        if not hmac.compare_digest(signature, _signature(value)):
            raise ValueError()
        data = json.loads(base64.urlsafe_b64decode(value))
        if data["owner"] != owner or data["version"] != version or data["expires"] < time.time() or data["database"] != hashlib.sha256(str(path).encode()).hexdigest():
            raise ValueError()
    except Exception:
        raise HTTPException(409, "Confirmation expired or the selected account changed. Open Clear All My Data again.") from None


def _scope(session, owner):
    """Complete inventory of current personal-data tables; derived ownership follows parents."""
    from app import database as db
    item_ids = select(db.InboxItemRecord.id).where(db.InboxItemRecord.owner_user_id == owner)
    task_ids = select(db.TaskRecord.id).where(db.TaskRecord.owner_user_id == owner)
    scopes = {}
    for table in db.Base.metadata.sorted_tables:
        if table.name not in {"users", "password_credentials"} and "owner_user_id" in table.c:
            scopes[table.name] = (table, table.c.owner_user_id == owner)
    for model, criterion in (
        (db.ItemInsightRecord, db.ItemInsightRecord.item_id.in_(item_ids)),
        (db.ItemRelationRecord, db.ItemRelationRecord.item_id_a.in_(item_ids) | db.ItemRelationRecord.item_id_b.in_(item_ids)),
        (db.TaskSourceItemRecord, db.TaskSourceItemRecord.task_id.in_(task_ids) | db.TaskSourceItemRecord.item_id.in_(item_ids)),
        (db.CalendarActionReceiptRecord, db.CalendarActionReceiptRecord.task_id.in_(task_ids)),
    ):
        scopes[model.__tablename__] = (model.__table__, criterion)
    # Migration 0003 retained legacy copies. Delete only demonstrably owned copies.
    if inspect(session.connection()).has_table("notes"):
        legacy = Table("notes", MetaData(), autoload_with=session.connection())
        owned = exists(select(db.InboxItemRecord.id).where(db.InboxItemRecord.owner_user_id == owner,
            db.InboxItemRecord.id == legacy.c.id, db.InboxItemRecord.created_at == legacy.c.created_at,
            db.InboxItemRecord.item_type == "text"))
        scopes["notes"] = (legacy, owned)
    return scopes


def _snapshot(session, scopes):
    return {name: [dict(row) for row in session.execute(select(table).where(criterion)).mappings()]
            for name, (table, criterion) in scopes.items()}


def _file_plan(session, owner):
    from app import database as db
    from app.capture.storage import upload_root, thumbnail_relative_path
    root = upload_root().resolve()
    def candidates(relative):
        parts = Path(relative).parts
        if len(parts) != 2 or parts[0] not in {"pdfs", "images", "audio"} or not re.fullmatch(r"[a-f0-9]{32}\.[A-Za-z0-9]{1,6}", parts[1]):
            raise HTTPException(409, "An upload has an unrecognized storage path. No data was cleared; repair its file reference first.")
        paths = [root / relative]
        if parts[0] == "images":
            paths.append(root / thumbnail_relative_path(relative))
        for path in paths:
            if path.is_symlink() or not path.resolve().is_relative_to(root):
                raise HTTPException(409, "An upload path is unsafe. No data was cleared.")
        return paths
    references = session.execute(select(db.InboxItemRecord.owner_user_id, db.InboxItemRecord.storage_path).where(
        db.InboxItemRecord.storage_path.is_not(None))).all()
    foreign = set()
    for row_owner, relative in references:
        if row_owner != owner:
            foreign.add(os.path.normcase(str((root / relative).resolve())))
            if Path(relative).parts and Path(relative).parts[0] == "images":
                foreign.add(os.path.normcase(str((root / thumbnail_relative_path(relative)).resolve())))
    files, shared = {}, set()
    for row_owner, relative in references:
        if row_owner != owner:
            continue
        for path in candidates(relative):
            key = os.path.normcase(str(path.resolve()))
            if key in foreign:
                shared.add(key)
            elif path.is_file():
                files[key] = path
    return list(files.values()), len(shared), root


def _forget_context(owner, task_ids=()):
    from app import assistant_ai as ai, writing
    from app.integrations import email_alerts, calendar
    with ai._lock:
        for token, value in list(ai._sessions.items()):
            if value.owner == owner:
                ai._sessions.pop(token, None)
    email_alerts.forget_owner()
    with writing._live_lock:
        writing._live_requests.pop(owner, None)
    draft_ids = [key for key, (draft_owner, _) in list(calendar._DRAFTS.items()) if draft_owner == owner]
    for key in draft_ids:
        calendar._DRAFTS.pop(key, None)
        calendar._DRAFT_VERSIONS.pop(key, None)
        if hasattr(calendar._ADAPTER, "_confirmed"):
            calendar._ADAPTER._confirmed.pop(key, None)
    if hasattr(calendar._ADAPTER, "_confirmed"):
        for key, draft in list(calendar._ADAPTER._confirmed.items()):
            if draft.task_id in task_ids:
                calendar._ADAPTER._confirmed.pop(key, None)


def recover_interrupted_resets():
    """Recover files after a crash rolled back the DB transaction; never resurrect a committed reset."""
    from app import database as db
    from app.capture.storage import upload_root
    try:
        path = _local_database()
    except HTTPException:
        return
    backup_root = path.parent / "reset-backups"
    if not backup_root.is_dir():
        return
    root = upload_root().resolve()
    for folder in backup_root.iterdir():
        if not folder.is_dir() or folder.is_symlink() or not re.fullmatch(r"[a-f0-9]{32}", folder.name):
            continue
        journal = folder / "recovery.json"
        if not journal.is_file():
            continue
        try:
            data = json.loads(journal.read_text(encoding="utf-8"))
            if data.get("status") != "prepared":
                continue
            with db.SessionLocal() as session:
                session.connection().exec_driver_sql("BEGIN IMMEDIATE")
                user = session.get(db.UserRecord, data["owner"])
                if user and user.data_version == data["version"]:
                    allowed = set()
                    from app.capture.storage import thumbnail_relative_path
                    for relative in session.scalars(select(db.InboxItemRecord.storage_path).where(
                        db.InboxItemRecord.owner_user_id == user.id, db.InboxItemRecord.storage_path.is_not(None))):
                        allowed.add((root / relative).resolve())
                        if Path(relative).parts[0] == "images":
                            allowed.add((root / thumbnail_relative_path(relative)).resolve())
                    for index, value in enumerate(data["files"]):
                        target = Path(value)
                        if target.is_symlink() or not target.resolve().is_relative_to(root) or target.resolve() not in allowed:
                            raise ValueError("Unsafe recovery path")
                        if not target.exists():
                            target.parent.mkdir(parents=True, exist_ok=True)
                            shutil.copy2(folder / f"file-{index}", target)
                    data["status"] = "recovered"
                else:
                    data["status"] = "committed"
            journal.write_text(json.dumps(data), encoding="utf-8")
        except Exception:
            import logging
            logging.getLogger(__name__).error("A personal-data reset needs manual recovery from its private backup.")


@router.post("/prepare")
def prepare(request: Request, response: Response):
    from app import database as db
    owner = db.require_owner_id()
    path = _environment(request)
    with db.SessionLocal() as session:
        version = session.get(db.UserRecord, owner).data_version
        snapshot = _snapshot(session, _scope(session, owner))
        files, shared, _ = _file_plan(session, owner)
    response.headers["Cache-Control"] = "no-store"
    return {"token": _token(owner, version, path),
            "diagnostics": {"environment": "local", "database": "SQLite", "identity": "Life Inbox", "location": "Permitted local data directory"},
            "counts": {key: len(rows) for key, rows in snapshot.items()},
            "files": len(files), "shared_files_preserved": shared,
            "legacy_policy": "Only legacy copies with proven ownership are deleted; unattributed or other-owner copies are preserved.",
            "preserved": ["Account and sign-in infrastructure", "Other users and shared files", "Application code, environment secrets and schema history"],
            "backup_policy": "An owner-only backup is kept outside served/upload directories. Existing backups and external copies are not erased."}


@router.post("/clear")
def clear(payload: ClearRequest, request: Request, response: Response):
    from app import database as db, assistant_ai
    from app.integrations import email_alerts
    owner = db.require_owner_id()
    path = _environment(request)
    if payload.confirmation != PHRASE:
        raise HTTPException(400, "Type DELETE ALL MY DATA exactly to confirm.")
    removed = []
    backup = None
    committed = False
    # The Gmail worker holds this lock through sends; wait for it before checking DB state.
    with email_alerts._send_lock, db.SessionLocal() as session:
        try:
            session.connection().exec_driver_sql("BEGIN IMMEDIATE")
            user = session.get(db.UserRecord, owner)
            _validate_token(payload.token, owner, user.data_version, path)
            if session.scalar(select(db.InboxItemRecord.id).where(
                db.InboxItemRecord.owner_user_id == owner, db.InboxItemRecord.processing_status == "processing").limit(1)):
                raise HTTPException(409, "A capture is being processed. Wait for it to finish before clearing data.")
            if session.scalar(select(db.EmailAlertDeliveryRecord.id).where(
                db.EmailAlertDeliveryRecord.owner_user_id == owner,
                db.EmailAlertDeliveryRecord.state.in_(("processing", "reserved"))).limit(1)):
                raise HTTPException(409, "An email send is in progress or unresolved. Wait for it to finish or review its status before clearing data.")
            scopes = _scope(session, owner)
            snapshot = _snapshot(session, scopes)
            files, shared, upload_root = _file_plan(session, owner)
            backup_root = path.parent / "reset-backups"
            if backup_root.resolve().is_relative_to(upload_root) or backup_root.resolve().is_relative_to(Path(__file__).parent):
                raise HTTPException(409, "Cannot create a private backup outside the active storage directories.")
            backup = backup_root / secrets.token_hex(16)
            backup.mkdir(mode=0o700, parents=True)
            (backup / "records.json").write_text(json.dumps(snapshot, ensure_ascii=False, indent=2), encoding="utf-8")
            for index, source in enumerate(files):
                shutil.copy2(source, backup / f"file-{index}")
            (backup / "files.json").write_text(json.dumps([str(p) for p in files]), encoding="utf-8")
            journal_data = {"owner": owner, "version": user.data_version, "status": "prepared", "files": [str(p) for p in files]}
            (backup / "recovery.json").write_text(json.dumps(journal_data), encoding="utf-8")
            # All bytes have a recovery copy before touching active storage.
            for index, source in enumerate(files):
                source.unlink()
                removed.append((source, backup / f"file-{index}"))
            # Remove legacy copies while their owned parent rows still exist.
            if "notes" in scopes:
                table, criterion = scopes.pop("notes")
                session.execute(delete(table).where(criterion))
            for table in reversed(db.Base.metadata.sorted_tables):
                if table.name in scopes:
                    _, criterion = scopes[table.name]
                    session.execute(delete(table).where(criterion))
            user.data_version += 1
            session.info["personal_data_reset"] = True
            session.commit()
            committed = True
        except Exception as error:
            session.rollback()
            recovery_failed = False
            if not committed:
                for source, saved in removed:
                    try:
                        source.parent.mkdir(parents=True, exist_ok=True)
                        shutil.copy2(saved, source)
                    except OSError:
                        recovery_failed = True
            if recovery_failed:
                raise HTTPException(500, "Reset failed and file recovery needs attention. Your database was rolled back. Ask the local administrator to inspect reset-backups in the configured data directory.") from None
            if isinstance(error, HTTPException):
                raise
            raise HTTPException(500, "Reset failed. Database changes were rolled back and removed uploads restored. No success was reported.") from None
    db.set_current_owner_id(owner)  # New requests/context use the new generation.
    _forget_context(owner, {row["id"] for row in snapshot.get("tasks", [])})
    journal_data["status"] = "committed"
    try:
        (backup / "recovery.json").write_text(json.dumps(journal_data), encoding="utf-8")
    except OSError:
        pass  # Startup compares the persisted version, so it won't restore committed data.
    response.delete_cookie(assistant_ai.COOKIE)
    response.headers["Cache-Control"] = "no-store"
    return {"message": "Your Life Inbox is ready for a fresh start.",
            "detail": "Your selected personal application data has been cleared.",
            "deleted": {key: len(rows) for key, rows in snapshot.items()}, "files_deleted": len(removed),
            "shared_files_preserved": shared, "backup_path": str(backup),
            "external_copies": "Backups, previously sent email, downloaded calendar files, provider logs and other external copies remain."}
