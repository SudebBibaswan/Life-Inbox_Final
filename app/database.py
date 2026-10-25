import hashlib
import json
import os
import re
from contextvars import ContextVar
from datetime import datetime, timezone
from pathlib import Path
from typing import Optional

_current_owner_id: ContextVar[Optional[int]] = ContextVar(
    "life_inbox_owner_id", default=None
)
_current_data_version: ContextVar[Optional[int]] = ContextVar("life_inbox_data_version", default=None)

from sqlalchemy import (
    CheckConstraint,
    Column,
    ForeignKey,
    Integer,
    Text,
    UniqueConstraint,
    create_engine,
    delete,
    event,
    or_,
    select,
)
from sqlalchemy.engine import Engine
from sqlalchemy.orm import Session, declarative_base, sessionmaker, object_session
from sqlalchemy import inspect as sa_inspect
from app.timestamps import utc_now_iso, parse_instant

from app.capture.pipeline import (
    ANALYZABLE_STATUSES,
    ANALYZABLE_TYPES,
    STATUS_CAPTURED,
    STATUS_FAILED,
    STATUS_PROCESSING,
    STATUS_READY,
    IMAGE_ITEM_TYPE,
    PDF_ITEM_TYPE,
    URL_ITEM_TYPE,
    VOICE_ITEM_TYPE,
)
from app.capture.storage import delete_stored_file
from app.similarity import find_item_relations


DEFAULT_DB_PATH = Path(__file__).resolve().parent.parent / "data" / "life_inbox.db"
DEFAULT_DATABASE_URL = f"sqlite:///{DEFAULT_DB_PATH}"
DATABASE_URL = os.getenv("DATABASE_URL", DEFAULT_DATABASE_URL)
AUTO_CREATE_TABLES = os.getenv(
    "LIFE_INBOX_AUTO_CREATE_TABLES", ""
).strip().lower() in {"1", "true", "yes"}


def _connect_args(database_url: str) -> dict:
    if database_url.startswith("sqlite"):
        return {"check_same_thread": False}
    return {}


engine = create_engine(DATABASE_URL, connect_args=_connect_args(DATABASE_URL))
SessionLocal = sessionmaker(bind=engine, expire_on_commit=False)
Base = declarative_base()


@event.listens_for(Engine, "connect")
def _enable_sqlite_foreign_keys(dbapi_connection, connection_record):
    """SQLite only enforces CASCADE when foreign_keys pragma is on."""
    if dbapi_connection.__class__.__module__.startswith("sqlite3"):
        cursor = dbapi_connection.cursor()
        cursor.execute("PRAGMA foreign_keys=ON")
        cursor.close()


TEXT_ITEM_TYPE = "text"
READY_STATUS = STATUS_READY
ANALYSIS_RUNNING = "running"
ANALYSIS_SUCCEEDED = "succeeded"
ANALYSIS_FAILED = "failed"
TASK_OPEN = "open"
TASK_COMPLETED = "completed"
TASK_DISMISSED = "dismissed"
TASK_STATUSES = {TASK_OPEN, TASK_COMPLETED, TASK_DISMISSED}
DEFAULT_OWNER_EMAIL = "local@life-inbox.local"


class LifecycleTimes:
    created_at = Column(Text, nullable=True)
    updated_at = Column(Text, nullable=True)


class ActivityEventRecord(Base):
    __tablename__ = "activity_events"
    id = Column(Integer, primary_key=True)
    owner_user_id = Column(Integer, ForeignKey("users.id"), nullable=False, index=True)
    entity_kind = Column(Text, nullable=False)
    entity_id = Column(Integer)
    action = Column(Text, nullable=False)
    occurred_at = Column(Text, nullable=False)


class AssistantExchangeRecord(Base):
    __tablename__ = "assistant_exchanges"
    __table_args__ = (UniqueConstraint("owner_user_id", "request_key", name="uq_assistant_request"),)

    id = Column(Integer, primary_key=True)
    owner_user_id = Column(Integer, ForeignKey("users.id"), nullable=False, index=True)
    request_key = Column(Text, nullable=False)
    user_text = Column(Text, nullable=False)
    reply_text = Column(Text, nullable=False)
    mode = Column(Text, nullable=False)
    source_item_id = Column(Integer, ForeignKey("inbox_items.id", ondelete="SET NULL"))
    citations_json = Column(Text, nullable=False, default="[]")
    meta_json = Column(Text, nullable=False, default="{}")
    created_at = Column(Text, nullable=False)
    updated_at = Column(Text)
    replied_at = Column(Text)


class CommitmentRecord(Base):
    __tablename__ = "assistant_commitments"
    __table_args__ = (
        CheckConstraint("status IN ('proposed','open','completed','cancelled')", name="ck_commitment_status"),
        CheckConstraint("kind IN ('commitment','waiting','follow_up')", name="ck_commitment_kind"),
    )

    id = Column(Integer, primary_key=True)
    owner_user_id = Column(Integer, ForeignKey("users.id"), nullable=False, index=True)
    exchange_id = Column(Integer, ForeignKey("assistant_exchanges.id", ondelete="CASCADE"), nullable=False)
    source_item_id = Column(Integer, ForeignKey("inbox_items.id", ondelete="SET NULL"))
    title = Column(Text, nullable=False)
    context = Column(Text, nullable=False, default="")
    kind = Column(Text, nullable=False)
    status = Column(Text, nullable=False, default="proposed")
    timing_text = Column(Text)
    due_on = Column(Text)
    details_json = Column(Text, nullable=False, default="{}")
    target_commitment_id = Column(Integer, ForeignKey("assistant_commitments.id", ondelete="SET NULL"))
    created_at = Column(Text, nullable=False)
    updated_at = Column(Text, nullable=False)


class ActivityHistoryRecord(Base):
    __tablename__ = "activity_history"
    owner_user_id = Column(Integer, ForeignKey("users.id"), primary_key=True)
    cleared_at = Column(Text, nullable=False)


def clear_activity_history():
    owner = require_owner_id()
    with SessionLocal() as session:
        row = session.get(ActivityHistoryRecord, owner)
        if row is None:
            row = ActivityHistoryRecord(owner_user_id=owner)
            session.add(row)
        row.cleared_at = utc_now_iso()
        session.commit()
        return {"cleared_at": row.cleared_at}


def list_activity_history():
    owner = require_owner_id()
    with SessionLocal() as session:
        row = session.get(ActivityHistoryRecord, owner)
        cutoff = row.cleared_at if row else ""
        events = []
        recorded = list(session.scalars(select(ActivityEventRecord).where(
            ActivityEventRecord.owner_user_id == owner).order_by(ActivityEventRecord.occurred_at.desc()).limit(500)))
        tracked_plans = {event.entity_id for event in recorded if event.entity_kind == "commitment"}
        captured_notes = set(session.scalars(select(AssistantExchangeRecord.source_item_id).where(
            AssistantExchangeRecord.owner_user_id == owner, AssistantExchangeRecord.mode.like("capture%"))))
        for event in recorded:
            if event.entity_kind == "note" and event.action == "created" and event.entity_id in captured_notes:
                continue  # The conversation's saved-capture entry already represents this event.
            if event.occurred_at > cutoff:
                events.append({"date": event.occurred_at, "occurred_at": event.occurred_at,
                    "title": event.entity_kind.replace("_", " ").capitalize(),
                    "detail": event.action.replace("_", " "), "entity_id": event.entity_id})
        for exchange in session.scalars(select(AssistantExchangeRecord).where(
            AssistantExchangeRecord.owner_user_id == owner,
            or_(AssistantExchangeRecord.created_at > cutoff, AssistantExchangeRecord.replied_at > cutoff),
            or_(~AssistantExchangeRecord.mode.like("capture%"),
                AssistantExchangeRecord.source_item_id.in_(_owned_item_ids(owner))),
        ).order_by(AssistantExchangeRecord.created_at.desc()).limit(100)):
            source = _owned_item(session, exchange.source_item_id, owner) if exchange.source_item_id else None
            if exchange.mode.startswith("capture") and source is None:
                continue
            current = _exchange_to_dict(session, exchange, owner)
            if exchange.created_at > cutoff:
                events.append({"date": exchange.created_at, "replied_at": exchange.replied_at, "title": source.raw_text if source and exchange.mode.startswith("capture") else exchange.user_text,
                           "detail": "Saved capture" if exchange.mode.startswith("capture") else "Assistant request",
                           "reply": current["reply"], "verification": current["meta"].get("verification"),
                               "recovery": current["meta"].get("recovery")})
            elif exchange.replied_at and exchange.replied_at > cutoff:
                events.append({"date": exchange.replied_at, "occurred_at": exchange.replied_at,
                    "title": "Assistant response", "detail": "Response persisted", "reply": current["reply"]})
        for item in session.scalars(select(CommitmentRecord).where(
            CommitmentRecord.owner_user_id == owner,
            CommitmentRecord.updated_at > cutoff,
        ).order_by(CommitmentRecord.updated_at.desc()).limit(100)):
            if item.id in tracked_plans:
                continue
            events.append({"date": item.updated_at, "title": item.title,
                           "detail": f"{item.status} · {item.kind.replace('_', ' ')} · {item.due_on or 'No date set'}",
                           "verification": json.loads(item.details_json).get("verification")})
        events.sort(key=lambda event: event["date"], reverse=True)
        return {"items": events[:100]}


class PersonalPreferenceRecord(LifecycleTimes, Base):
    __tablename__ = "personal_preferences"
    owner_user_id = Column(Integer, ForeignKey("users.id"), primary_key=True)
    preferences_json = Column(Text, nullable=False, default="{}")


class NoteCategoryRecord(LifecycleTimes, Base):
    __tablename__ = "note_categories"
    item_id = Column(Integer, ForeignKey("inbox_items.id", ondelete="CASCADE"), primary_key=True)
    owner_user_id = Column(Integer, ForeignKey("users.id"), nullable=False, index=True)
    category = Column(Text, nullable=False)
    updated_at = Column(Text, nullable=False)


class WorkSessionRecord(LifecycleTimes, Base):
    __tablename__ = "work_sessions"
    id = Column(Integer, primary_key=True)
    owner_user_id = Column(Integer, ForeignKey("users.id"), nullable=False, index=True)
    commitment_id = Column(Integer, ForeignKey("assistant_commitments.id", ondelete="CASCADE"), nullable=False)
    starts_at = Column(Text, nullable=False)
    timezone_name = Column(Text, nullable=False)
    minutes = Column(Integer, nullable=False)
    first_step = Column(Text, nullable=False)
    email_reminder = Column(Integer, nullable=False, default=0)
    state = Column(Text, nullable=False, default="planned")
    updated_at = Column(Text, nullable=False)


class WorkProgressRecord(LifecycleTimes, Base):
    __tablename__ = "work_progress"
    commitment_id = Column(Integer, ForeignKey("assistant_commitments.id", ondelete="CASCADE"), primary_key=True)
    owner_user_id = Column(Integer, ForeignKey("users.id"), nullable=False, index=True)
    stopped_after = Column(Text, nullable=False, default="")
    next_step = Column(Text, nullable=False, default="")
    resource_url = Column(Text, nullable=False, default="")
    updated_at = Column(Text, nullable=False)


class AssistantEmbeddingRecord(Base):
    __tablename__ = "assistant_embeddings"
    __table_args__ = (UniqueConstraint("owner_user_id", "fingerprint", "model", name="uq_assistant_embedding"),)
    id = Column(Integer, primary_key=True)
    owner_user_id = Column(Integer, ForeignKey("users.id"), nullable=False, index=True)
    fingerprint = Column(Text, nullable=False)
    model = Column(Text, nullable=False)
    vector_json = Column(Text, nullable=False)


class EmailAlertPreferenceRecord(LifecycleTimes, Base):
    __tablename__ = "email_alert_preferences"
    owner_user_id = Column(Integer, ForeignKey("users.id"), primary_key=True)
    address = Column(Text, nullable=False)
    timezone_name = Column(Text, nullable=False)
    daily_hour = Column(Integer, nullable=False)
    enabled = Column(Integer, nullable=False, default=0)
    include_titles = Column(Integer, nullable=False, default=0)
    provider = Column(Text, nullable=False, default="gmail", server_default="gmail")


class EmailAlertDeliveryRecord(Base):
    __tablename__ = "email_alert_deliveries"
    __table_args__ = (UniqueConstraint("owner_user_id", "dedupe_key", name="uq_email_alert_delivery"),)
    id = Column(Integer, primary_key=True)
    owner_user_id = Column(Integer, ForeignKey("users.id"), nullable=False, index=True)
    dedupe_key = Column(Text, nullable=False)
    local_day = Column(Text, nullable=False)
    kind = Column(Text, nullable=False)
    state = Column(Text, nullable=False)
    created_at = Column(Text, nullable=False)
    provider = Column(Text, nullable=False, default="gmail", server_default="gmail")
    due_at = Column(Text)
    next_attempt_at = Column(Text)
    attempts = Column(Integer, nullable=False, default=0, server_default="0")
    message_id = Column(Text)
    error_code = Column(Text)
    updated_at = Column(Text)
    last_attempt_at = Column(Text)
    accepted_at = Column(Text)
    delivered_at = Column(Text)
    payload_json = Column(Text, nullable=False, default="{}", server_default="{}")


class PasswordCredentialRecord(LifecycleTimes, Base):
    __tablename__ = "password_credentials"
    user_id = Column(Integer, ForeignKey("users.id"), primary_key=True)
    password_hash = Column(Text, nullable=False)
    session_version = Column(Integer, nullable=False, default=0)


class UserRecord(LifecycleTimes, Base):
    __tablename__ = "users"
    __table_args__ = (
        UniqueConstraint("email", name="uq_users_email"),
        {"sqlite_autoincrement": True},
    )

    id = Column(Integer, primary_key=True, autoincrement=True)
    email = Column(Text, nullable=False)
    display_name = Column(Text, nullable=False)
    auth_provider = Column(Text, nullable=False)
    data_version = Column(Integer, nullable=False, default=0, server_default="0")
    created_at = Column(Text, nullable=False)


class InboxItemRecord(Base):
    __tablename__ = "inbox_items"
    __table_args__ = {"sqlite_autoincrement": True}

    id = Column(Integer, primary_key=True, autoincrement=True)
    item_type = Column(Text, nullable=False)
    title = Column(Text, nullable=True)
    raw_text = Column(Text, nullable=True)
    source_url = Column(Text, nullable=True)
    original_filename = Column(Text, nullable=True)
    mime_type = Column(Text, nullable=True)
    processing_status = Column(Text, nullable=False)
    error_message = Column(Text, nullable=True)
    storage_path = Column(Text, nullable=True)
    extracted_text = Column(Text, nullable=True)
    ai_description = Column(Text, nullable=True)
    owner_user_id = Column(Integer, ForeignKey("users.id"), nullable=True)
    created_at = Column(Text, nullable=False)
    updated_at = Column(Text, nullable=True)


class AnalysisRunRecord(Base):
    __tablename__ = "analysis_runs"
    __table_args__ = {"sqlite_autoincrement": True}

    id = Column(Integer, primary_key=True, autoincrement=True)
    started_at = Column(Text, nullable=False)
    completed_at = Column(Text, nullable=True)
    status = Column(Text, nullable=False)
    mode = Column(Text, nullable=False)
    result_json = Column(Text, nullable=True)
    owner_user_id = Column(Integer, ForeignKey("users.id"), nullable=True)


class TopicRecord(Base):
    __tablename__ = "topics"
    __table_args__ = (
        UniqueConstraint("name", "owner_user_id", name="uq_topics_name_owner"),
        {"sqlite_autoincrement": True},
    )

    id = Column(Integer, primary_key=True, autoincrement=True)
    name = Column(Text, nullable=False)
    description = Column(Text, nullable=True)
    owner_user_id = Column(Integer, ForeignKey("users.id"), nullable=True)
    created_at = Column(Text, nullable=False)
    updated_at = Column(Text, nullable=False)
    archived = Column(Integer, nullable=False, default=0)


class ItemInsightRecord(LifecycleTimes, Base):
    __tablename__ = "item_insights"

    item_id = Column(
        Integer,
        ForeignKey("inbox_items.id", ondelete="CASCADE"),
        primary_key=True,
    )
    analysis_run_id = Column(
        Integer,
        ForeignKey("analysis_runs.id"),
        nullable=False,
    )
    category = Column(Text, nullable=False)
    concise_title = Column(Text, nullable=False)
    priority = Column(Text, nullable=False)
    topic_id = Column(Integer, ForeignKey("topics.id"), nullable=True)
    tags_json = Column(Text, nullable=True)
    rationale = Column(Text, nullable=True)
    user_title = Column(Text, nullable=True)
    user_topic_id = Column(Integer, ForeignKey("topics.id"), nullable=True)
    user_priority = Column(Text, nullable=True)
    user_tags_json = Column(Text, nullable=True)
    needs_review = Column(Integer, nullable=False, default=0)
    updated_at = Column(Text, nullable=False)


class ItemRelationRecord(LifecycleTimes, Base):
    __tablename__ = "item_relations"
    __table_args__ = (
        UniqueConstraint(
            "item_id_a",
            "item_id_b",
            "relation_type",
            name="uq_item_relations_pair_type",
        ),
        {"sqlite_autoincrement": True},
    )

    id = Column(Integer, primary_key=True, autoincrement=True)
    item_id_a = Column(
        Integer,
        ForeignKey("inbox_items.id", ondelete="CASCADE"),
        nullable=False,
    )
    item_id_b = Column(
        Integer,
        ForeignKey("inbox_items.id", ondelete="CASCADE"),
        nullable=False,
    )
    relation_type = Column(Text, nullable=False)
    score = Column(Text, nullable=False)
    created_at = Column(Text, nullable=False)
    dismissed = Column(Integer, nullable=False, default=0)


class TaskRecord(Base):
    __tablename__ = "tasks"
    __table_args__ = (
        CheckConstraint(
            "priority IN ('High', 'Medium', 'Low')",
            name="ck_tasks_priority",
        ),
        CheckConstraint(
            "status IN ('open', 'completed', 'dismissed')",
            name="ck_tasks_status",
        ),
        UniqueConstraint("dedup_key"),
        {"sqlite_autoincrement": True},
    )

    id = Column(Integer, primary_key=True, autoincrement=True)
    text = Column(Text, nullable=False)
    priority = Column(Text, nullable=False)
    timing_text = Column(Text, nullable=True)
    ai_timing_text = Column(Text, nullable=True)
    timing_confirmed = Column(Integer, nullable=False, default=0)
    due_on = Column(Text, nullable=True)
    due_confidence = Column(Text, nullable=True)
    snoozed_until = Column(Text, nullable=True)
    reminder_at = Column(Text, nullable=True)
    status = Column(Text, nullable=False)
    dedup_key = Column(Text, nullable=False)
    owner_user_id = Column(Integer, ForeignKey("users.id"), nullable=True)
    created_at = Column(Text, nullable=False)
    updated_at = Column(Text, nullable=False)


class CalendarActionReceiptRecord(Base):
    __tablename__ = "calendar_action_receipts"
    __table_args__ = {"sqlite_autoincrement": True}

    id = Column(Integer, primary_key=True, autoincrement=True)
    draft_id = Column(Text, nullable=False)
    task_id = Column(
        Integer,
        ForeignKey("tasks.id", ondelete="CASCADE"),
        nullable=False,
    )
    provider = Column(Text, nullable=False)
    status = Column(Text, nullable=False)
    payload_json = Column(Text, nullable=False)
    created_at = Column(Text, nullable=False)


class TaskSourceItemRecord(Base):
    __tablename__ = "task_source_items"

    task_id = Column(
        Integer,
        ForeignKey("tasks.id", ondelete="CASCADE"),
        primary_key=True,
    )
    item_id = Column(
        Integer,
        ForeignKey("inbox_items.id", ondelete="CASCADE"),
        primary_key=True,
    )


DEFAULT_TOPIC_NAMES = (
    "Work",
    "Money & Admin",
    "Learning",
    "Shopping & Errands",
    "Health",
    "Travel",
    "Ideas",
    "People",
    "Personal / Reference",
)


def set_current_owner_id(owner_user_id: Optional[int]) -> None:
    _current_owner_id.set(owner_user_id)
    with SessionLocal() as session:
        version = session.scalar(select(UserRecord.data_version).where(UserRecord.id == owner_user_id)) if owner_user_id is not None else None
    _current_data_version.set(version)


def get_current_owner_id() -> Optional[int]:
    return _current_owner_id.get()


def _user_to_dict(user: UserRecord) -> dict:
    return {
        "id": user.id,
        "email": user.email,
        "display_name": user.display_name,
        "auth_provider": user.auth_provider,
        "data_version": user.data_version,
        "created_at": user.created_at,
    }


def get_user_by_id(user_id: int) -> Optional[dict]:
    with SessionLocal() as session:
        user = session.get(UserRecord, user_id)
        return _user_to_dict(user) if user else None


def get_user_by_email(email: str) -> Optional[dict]:
    with SessionLocal() as session:
        user = session.scalar(
            select(UserRecord).where(UserRecord.email == email.strip().lower())
        )
        return _user_to_dict(user) if user else None


def ensure_user(
    *,
    email: str,
    display_name: str,
    auth_provider: str,
) -> dict:
    cleaned = email.strip().lower()
    with SessionLocal() as session:
        user = session.scalar(
            select(UserRecord).where(UserRecord.email == cleaned)
        )
        if user is None:
            user = UserRecord(
                email=cleaned,
                display_name=display_name.strip() or cleaned,
                auth_provider=auth_provider,
                created_at=utc_now_iso(),
            )
            session.add(user)
            session.commit()
        return _user_to_dict(user)


def get_or_create_default_owner_id() -> int:
    user = ensure_user(
        email=DEFAULT_OWNER_EMAIL,
        display_name="Local Owner",
        auth_provider="local",
    )
    return user["id"]


class OwnerRequiredError(PermissionError):
    """No owner is bound to the current request; user data is off limits."""


class PersonalDataResetError(RuntimeError):
    """A request predates the owner's personal-data reset."""


@event.listens_for(Session, "before_commit")
def _reject_pre_reset_commit(session):
    """Serialize local commits against reset, including requests already waiting on SQLite."""
    owner = _current_owner_id.get()
    if owner is None or session.info.get("personal_data_reset"):
        return
    connection = session.connection()
    if connection.dialect.name == "sqlite" and not connection.connection.driver_connection.in_transaction:
        connection.exec_driver_sql("BEGIN IMMEDIATE")
    current = connection.execute(select(UserRecord.data_version).where(UserRecord.id == owner)).scalar()
    if current != _current_data_version.get():
        raise PersonalDataResetError("Your personal data was cleared. Reload before continuing.")


def require_owner_id() -> int:
    """Return the bound owner. Never falls back to Local Owner.

    Only the HTTP middleware decides when Local Owner applies (local mode with
    no session). Everywhere else, a missing owner fails closed.
    """
    owner = get_current_owner_id()
    if owner is None:
        raise OwnerRequiredError("Authentication required.")
    with SessionLocal() as session:
        current = session.scalar(select(UserRecord.data_version).where(UserRecord.id == owner))
    if current != _current_data_version.get():
        raise PersonalDataResetError("Your personal data was cleared. Reload before continuing.")
    return owner


def _owned_item(session, item_id: int, owner_id: int) -> Optional["InboxItemRecord"]:
    item = session.get(InboxItemRecord, item_id)
    if item is None or item.owner_user_id != owner_id:
        return None
    return item


def _owned_task(session, task_id: int, owner_id: int) -> Optional["TaskRecord"]:
    task = session.get(TaskRecord, task_id)
    if task is None or task.owner_user_id != owner_id:
        return None
    return task


def _owned_topic(session, topic_id: int, owner_id: int) -> Optional["TopicRecord"]:
    topic = session.get(TopicRecord, topic_id)
    if topic is None or topic.owner_user_id != owner_id:
        return None
    return topic


def _owned_item_ids(owner_id: int):
    return select(InboxItemRecord.id).where(
        InboxItemRecord.owner_user_id == owner_id
    )


def _owned_topic_ids(session, owner_id: int) -> set[int]:
    return set(
        session.scalars(
            select(TopicRecord.id).where(TopicRecord.owner_user_id == owner_id)
        )
    )


def ensure_default_topics(session, owner_user_id: Optional[int] = None) -> None:
    """Seed missing default topics for one owner.

    A name already exists only when this owner has it. Another user's Work
    is not reused and does not block this owner's copy.
    """
    owner = owner_user_id if owner_user_id is not None else require_owner_id()
    existing_names = set(
        session.scalars(
            select(TopicRecord.name).where(TopicRecord.owner_user_id == owner)
        )
    )
    missing = [
        name for name in DEFAULT_TOPIC_NAMES if name not in existing_names
    ]
    if not missing:
        return
    now = utc_now_iso()
    for name in missing:
        session.add(
            TopicRecord(
                name=name,
                description=None,
                owner_user_id=owner,
                created_at=now,
                updated_at=now,
                archived=0,
            )
        )
    session.flush()


def init_db():
    """Prepare the DB connection.

    Alembic owns schema evolution. Table auto-creation is opt-in for isolated
    automated tests via LIFE_INBOX_AUTO_CREATE_TABLES=1.
    """
    if AUTO_CREATE_TABLES:
        Base.metadata.create_all(bind=engine)
        with SessionLocal() as session:
            owner = ensure_user(
                email=DEFAULT_OWNER_EMAIL,
                display_name="Local Owner",
                auth_provider="local",
            )
            ensure_default_topics(session, owner_user_id=owner["id"])
            session.commit()


def _item_to_dict(item: InboxItemRecord) -> dict:
    return {
        "id": item.id,
        "item_type": item.item_type,
        "title": item.title,
        "raw_text": item.raw_text,
        "source_url": item.source_url,
        "original_filename": item.original_filename,
        "mime_type": item.mime_type,
        "processing_status": item.processing_status,
        "error_message": item.error_message,
        "storage_path": item.storage_path,
        "extracted_text": item.extracted_text,
        "ai_description": item.ai_description,
        "owner_user_id": item.owner_user_id,
        "created_at": item.created_at,
        "updated_at": item.updated_at,
    }


def add_item_to_db(raw_text: str) -> dict:
    now = utc_now_iso()
    owner_id = require_owner_id()
    with SessionLocal() as session:
        item = InboxItemRecord(
            item_type=TEXT_ITEM_TYPE,
            raw_text=raw_text,
            processing_status=READY_STATUS,
            owner_user_id=owner_id,
            created_at=now,
        )
        session.add(item)
        session.commit()
        return _item_to_dict(item)


def list_items_from_db(
    search: Optional[str] = None,
    item_type: Optional[str] = None,
    category: Optional[str] = None,
    priority: Optional[str] = None,
    processing_status: Optional[str] = None,
    limit: Optional[int] = 100,
    offset: int = 0,
) -> list[dict]:
    owner_id = require_owner_id()
    with SessionLocal() as session:
        statement = select(InboxItemRecord).where(
            InboxItemRecord.owner_user_id == owner_id
        )

        if category or priority:
            statement = statement.join(
                ItemInsightRecord,
                ItemInsightRecord.item_id == InboxItemRecord.id,
            )

        search_text = (search or "").strip()
        if search_text:
            statement = statement.where(
                or_(
                    InboxItemRecord.raw_text.icontains(
                        search_text,
                        autoescape=True,
                    ),
                    InboxItemRecord.title.icontains(
                        search_text,
                        autoescape=True,
                    ),
                    InboxItemRecord.extracted_text.icontains(
                        search_text,
                        autoescape=True,
                    ),
                    InboxItemRecord.original_filename.icontains(
                        search_text,
                        autoescape=True,
                    ),
                )
            )
        if item_type:
            statement = statement.where(
                InboxItemRecord.item_type == item_type
            )
        if category:
            statement = statement.where(
                ItemInsightRecord.category == category
            )
        if priority:
            statement = statement.where(
                ItemInsightRecord.priority == priority
            )
        if processing_status:
            statement = statement.where(
                InboxItemRecord.processing_status == processing_status
            )

        statement = statement.order_by(InboxItemRecord.id.asc()).offset(offset)
        if limit is not None:
            statement = statement.limit(limit)
        items = session.scalars(statement).all()
        return [_item_to_dict(item) for item in items]


def compute_inbox_fingerprint(session=None) -> str:
    """Stable hash of current inbox content used to detect stale analysis."""
    owner_id = require_owner_id()

    def _fingerprint(active_session) -> str:
        items = active_session.scalars(
            select(InboxItemRecord)
            .where(InboxItemRecord.owner_user_id == owner_id)
            .order_by(InboxItemRecord.id.asc())
        ).all()
        payload = [
            [
                item.id,
                item.item_type,
                item.raw_text or "",
                item.title or "",
                item.source_url or "",
                item.processing_status,
                item.updated_at or item.created_at,
            ]
            for item in items
        ]
        encoded = json.dumps(payload, ensure_ascii=False, separators=(",", ":"))
        return hashlib.sha256(encoded.encode("utf-8")).hexdigest()

    if session is not None:
        return _fingerprint(session)
    with SessionLocal() as owned_session:
        return _fingerprint(owned_session)


def update_item_in_db(item_id: int, raw_text: str) -> Optional[dict]:
    owner_id = require_owner_id()
    with SessionLocal() as session:
        item = _owned_item(session, item_id, owner_id)
        if item is None or item.item_type != TEXT_ITEM_TYPE:
            return None

        from app.note_management import record_edit
        record_edit(session, item, owner_id)
        item.raw_text = raw_text
        item.updated_at = utc_now_iso()
        session.commit()
        from app.harness import verify_saved
        verify_saved(get_item_from_db, item_id, {"raw_text": raw_text})
        return _item_to_dict(item)


def _remove_orphan_tasks(session, item_ids: list[int]) -> None:
    """Drop source links for deleted items and remove tasks with no sources."""
    if not item_ids:
        return

    affected_task_ids = session.scalars(
        select(TaskSourceItemRecord.task_id).where(
            TaskSourceItemRecord.item_id.in_(item_ids)
        )
    ).all()
    for link in session.scalars(
        select(TaskSourceItemRecord).where(
            TaskSourceItemRecord.item_id.in_(item_ids)
        )
    ).all():
        session.delete(link)
    session.flush()

    for task_id in sorted(set(affected_task_ids)):
        remaining = session.scalars(
            select(TaskSourceItemRecord.item_id).where(
                TaskSourceItemRecord.task_id == task_id
            )
        ).all()
        if remaining:
            task = session.get(TaskRecord, task_id)
            if task is not None:
                task.dedup_key = _task_dedup_key(list(remaining), task.text)
            continue
        task = session.get(TaskRecord, task_id)
        if task is not None:
            session.delete(task)


def delete_item_from_db(item_id: int) -> bool:
    owner_id = require_owner_id()
    with SessionLocal() as session:
        item = _owned_item(session, item_id, owner_id)
        if item is None:
            return False

        insight = session.get(ItemInsightRecord, item_id)
        if insight is not None:
            session.delete(insight)
        _remove_orphan_tasks(session, [item_id])
        storage_path = item.storage_path
        session.delete(item)
        session.commit()
        delete_unreferenced_stored_file(storage_path)
        from app.harness import verify_deleted
        verify_deleted(get_item_from_db, item_id)
        return True


def _item_to_note(item: dict) -> dict:
    return {
        "id": item["id"],
        "text": item["raw_text"],
        "created_at": item["created_at"],
        "updated_at": item["updated_at"],
    }


def add_note_to_db(text: str) -> dict:
    return _item_to_note(add_item_to_db(text))


def list_notes_from_db() -> list[dict]:
    """Analyzable ready items exposed in the legacy note shape for the organizer."""
    notes = []
    for item in list_items_from_db(limit=None, offset=0):
        if item["item_type"] not in ANALYZABLE_TYPES:
            continue
        if item["processing_status"] not in ANALYZABLE_STATUSES:
            continue
        text = item.get("extracted_text") or item.get("raw_text")
        if not text:
            continue
        notes.append(
            {
                "id": item["id"],
                "text": text,
                "created_at": item["created_at"],
            }
        )
    return notes


def update_note_in_db(note_id: int, text: str) -> Optional[dict]:
    item = update_item_in_db(note_id, text)
    return _item_to_note(item) if item is not None else None


def delete_note_from_db(note_id: int) -> bool:
    return delete_item_from_db(note_id)


def start_analysis_run() -> int:
    started_at = utc_now_iso()
    owner_id = require_owner_id()
    with SessionLocal() as session:
        run = AnalysisRunRecord(
            started_at=started_at,
            status=ANALYSIS_RUNNING,
            mode="pending",
            owner_user_id=owner_id,
        )
        session.add(run)
        session.commit()
        return run.id


def _topic_id_by_name(session, name: str) -> Optional[int]:
    owner_id = require_owner_id()
    ensure_default_topics(session, owner_user_id=owner_id)
    topic = session.scalars(
        select(TopicRecord).where(
            TopicRecord.name == name,
            TopicRecord.owner_user_id == owner_id,
        )
    ).first()
    if topic is not None:
        return topic.id
    now = utc_now_iso()
    topic = TopicRecord(
        name=name,
        description="Created from AI organization",
        owner_user_id=owner_id,
        created_at=now,
        updated_at=now,
        archived=0,
    )
    session.add(topic)
    session.flush()
    return topic.id


def _normalize_task_text(text: str) -> str:
    cleaned = re.sub(r"[^a-z0-9\s]+", " ", (text or "").lower())
    return re.sub(r"\s+", " ", cleaned).strip()


def complete_analysis_run(run_id: int, result: dict) -> dict:
    completed_at = utc_now_iso()
    owner_id = require_owner_id()
    with SessionLocal() as session:
        run = session.get(AnalysisRunRecord, run_id)
        if (
            run is None
            or run.status != ANALYSIS_RUNNING
            or run.owner_user_id != owner_id
        ):
            raise ValueError("Analysis run is not available for completion")

        ensure_default_topics(session, owner_user_id=owner_id)

        for bucket in result["buckets"]:
            topic_id = _topic_id_by_name(session, bucket["name"])
            for analyzed_item in bucket["notes"]:
                item_id = analyzed_item["id"]
                if _owned_item(session, item_id, owner_id) is None:
                    raise ValueError(
                        f"Analysis references missing item {item_id}"
                    )
                insight = session.get(ItemInsightRecord, item_id)
                if insight is None:
                    insight = ItemInsightRecord(
                        item_id=item_id,
                        needs_review=0,
                    )
                    session.add(insight)
                insight.analysis_run_id = run_id
                # AI fields always refresh; user overrides are preserved.
                insight.category = bucket["name"]
                insight.concise_title = analyzed_item["title"]
                insight.priority = analyzed_item["priority"]
                insight.topic_id = topic_id
                tags = analyzed_item.get("tags") or []
                insight.tags_json = json.dumps(tags, ensure_ascii=False)
                insight.rationale = analyzed_item.get("rationale") or (
                    f"Grouped under “{bucket['name']}” based on the note content."
                )
                insight.needs_review = 0
                insight.updated_at = completed_at
                item = _owned_item(session, item_id, owner_id)
                if item is not None and insight.user_title is None:
                    item.title = analyzed_item["title"]

        for todo in result["todos"]:
            source_item_ids = sorted(set(todo["source_note_ids"]))
            if not source_item_ids:
                continue
            for item_id in source_item_ids:
                if _owned_item(session, item_id, owner_id) is None:
                    raise ValueError(
                        f"Task references missing item {item_id}"
                    )

            dedup_key = _task_dedup_key(source_item_ids, todo["task"])
            task = session.scalars(
                select(TaskRecord).where(
                    TaskRecord.dedup_key == dedup_key,
                    TaskRecord.owner_user_id == owner_id,
                )
            ).first()

            if task is None:
                # Durable match: same sources + similar normalized wording.
                candidates = session.scalars(
                    select(TaskRecord)
                    .join(TaskSourceItemRecord)
                    .where(
                        TaskRecord.owner_user_id == owner_id,
                        TaskSourceItemRecord.item_id.in_(source_item_ids),
                    )
                    .distinct()
                    .order_by(TaskRecord.id.asc())
                ).all()
                target_norm = _normalize_task_text(todo["task"])
                for candidate in candidates:
                    candidate_sources = set(
                        session.scalars(
                            select(TaskSourceItemRecord.item_id).where(
                                TaskSourceItemRecord.task_id == candidate.id
                            )
                        ).all()
                    )
                    if candidate_sources != set(source_item_ids):
                        continue
                    if _normalize_task_text(candidate.text) == target_norm:
                        task = candidate
                        break
                    # Soft wording drift still maps to the same durable task.
                    left = set(target_norm.split())
                    right = set(_normalize_task_text(candidate.text).split())
                    if left and right and len(left & right) / len(left | right) >= 0.6:
                        task = candidate
                        break

            if task is None:
                from app.attention.dates import parse_timing_phrase

                parsed_timing = parse_timing_phrase(todo.get("when"))
                task = TaskRecord(
                    text=todo["task"],
                    priority=todo["priority"],
                    timing_text=todo["when"],
                    ai_timing_text=todo["when"],
                    timing_confirmed=0,
                    due_on=parsed_timing.normalized_iso,
                    due_confidence=parsed_timing.confidence,
                    status=TASK_OPEN,
                    dedup_key=dedup_key,
                    owner_user_id=owner_id,
                    created_at=completed_at,
                    updated_at=completed_at,
                )
                session.add(task)
                session.flush()
                for item_id in source_item_ids:
                    session.add(
                        TaskSourceItemRecord(
                            task_id=task.id,
                            item_id=item_id,
                        )
                    )
            else:
                from app.attention.dates import parse_timing_phrase

                task.text = todo["task"]
                task.priority = todo["priority"]
                task.ai_timing_text = todo["when"]
                if not task.timing_confirmed:
                    task.timing_text = todo["when"]
                    parsed_timing = parse_timing_phrase(todo.get("when"))
                    task.due_on = parsed_timing.normalized_iso
                    task.due_confidence = parsed_timing.confidence
                task.dedup_key = dedup_key
                task.updated_at = completed_at
                linked = set(
                    session.scalars(
                        select(TaskSourceItemRecord.item_id).where(
                            TaskSourceItemRecord.task_id == task.id
                        )
                    ).all()
                )
                for item_id in source_item_ids:
                    if item_id not in linked:
                        session.add(
                            TaskSourceItemRecord(
                                task_id=task.id,
                                item_id=item_id,
                            )
                        )

        _refresh_owner_relations(session, owner_id, completed_at)

        fingerprint = compute_inbox_fingerprint(session)
        persisted = {
            **result,
            "inbox_fingerprint": fingerprint,
        }
        run.completed_at = completed_at
        run.status = ANALYSIS_SUCCEEDED
        run.mode = result["mode"]
        run.result_json = json.dumps(persisted, ensure_ascii=False)
        session.commit()
        return {
            **result,
            "analysis_run_id": run_id,
            "generated_at": completed_at,
            "is_stale": False,
            "inbox_fingerprint": fingerprint,
        }


def _refresh_owner_relations(session, owner_id: int, now: str) -> None:
    """Recompute deterministic relations among one owner's items only.

    A relation row must never connect items of different owners. Dismissed
    rows are kept only when both endpoints belong to this owner; any
    cross-owner row touching this owner's items is removed, dismissed or not.
    """
    owned_items = session.scalars(
        select(InboxItemRecord).where(InboxItemRecord.owner_user_id == owner_id)
    ).all()
    owned_ids = {item.id for item in owned_items}
    touching = session.scalars(
        select(ItemRelationRecord).where(
            or_(
                ItemRelationRecord.item_id_a.in_(_owned_item_ids(owner_id)),
                ItemRelationRecord.item_id_b.in_(_owned_item_ids(owner_id)),
            )
        )
    ).all()
    for relation in touching:
        same_owner = (
            relation.item_id_a in owned_ids and relation.item_id_b in owned_ids
        )
        if not same_owner or not relation.dismissed:
            session.delete(relation)
    session.flush()

    items = [_item_to_dict(item) for item in owned_items]
    for relation in find_item_relations(items):
        if (
            relation["item_id_a"] not in owned_ids
            or relation["item_id_b"] not in owned_ids
        ):
            continue
        existing = session.scalars(
            select(ItemRelationRecord).where(
                ItemRelationRecord.item_id_a == relation["item_id_a"],
                ItemRelationRecord.item_id_b == relation["item_id_b"],
                ItemRelationRecord.relation_type == relation["relation_type"],
            )
        ).first()
        if existing is not None:
            if existing.dismissed:
                continue
            existing.score = relation["score"]
            continue
        session.add(
            ItemRelationRecord(
                item_id_a=relation["item_id_a"],
                item_id_b=relation["item_id_b"],
                relation_type=relation["relation_type"],
                score=relation["score"],
                created_at=now,
                dismissed=0,
            )
        )
    session.flush()


def fail_analysis_run(run_id: int) -> None:
    completed_at = utc_now_iso()
    owner_id = require_owner_id()
    with SessionLocal() as session:
        run = session.get(AnalysisRunRecord, run_id)
        if (
            run is None
            or run.status != ANALYSIS_RUNNING
            or run.owner_user_id != owner_id
        ):
            return
        run.completed_at = completed_at
        run.status = ANALYSIS_FAILED
        run.mode = "error"
        run.result_json = None
        session.commit()


def get_latest_successful_analysis() -> Optional[dict]:
    owner_id = require_owner_id()
    with SessionLocal() as session:
        run = session.scalars(
            select(AnalysisRunRecord)
            .where(
                AnalysisRunRecord.status == ANALYSIS_SUCCEEDED,
                AnalysisRunRecord.owner_user_id == owner_id,
            )
            .order_by(
                AnalysisRunRecord.completed_at.desc(),
                AnalysisRunRecord.id.desc(),
            )
            .limit(1)
        ).first()
        if run is None:
            return None
        stored = json.loads(run.result_json)
        fingerprint = stored.pop("inbox_fingerprint", None)
        current = compute_inbox_fingerprint(session)
        return {
            **stored,
            "analysis_run_id": run.id,
            "generated_at": run.completed_at,
            "is_stale": fingerprint != current,
            "inbox_fingerprint": fingerprint,
        }


def _task_dedup_key(source_item_ids: list[int], task_text: str = "") -> str:
    fingerprint = json.dumps(
        {
            "sources": sorted(set(source_item_ids)),
            "task": _normalize_task_text(task_text),
        },
        sort_keys=True,
        separators=(",", ":"),
    )
    return hashlib.sha256(fingerprint.encode("utf-8")).hexdigest()


def _ensure_task_due_fields(task: TaskRecord) -> None:
    """Normalize due_on from timing_text when missing."""
    from app.attention.dates import parse_timing_phrase

    if task.due_on and task.due_confidence:
        return
    parsed = parse_timing_phrase(task.timing_text)
    task.due_on = parsed.normalized_iso
    task.due_confidence = parsed.confidence


def _task_to_dict(session, task: TaskRecord) -> dict:
    # Response normalization must not dirty ORM records during a read.
    due_on, confidence = task.due_on, task.due_confidence
    if not due_on or not confidence:
        from app.attention.dates import parse_timing_phrase
        parsed = parse_timing_phrase(task.timing_text)
        due_on, confidence = parsed.normalized_iso, parsed.confidence
    source_item_ids = session.scalars(
        select(TaskSourceItemRecord.item_id)
        .where(TaskSourceItemRecord.task_id == task.id)
        .order_by(TaskSourceItemRecord.item_id.asc())
    ).all()
    return {
        "id": task.id,
        "text": task.text,
        "priority": task.priority,
        "timing_text": task.timing_text,
        "ai_timing_text": task.ai_timing_text,
        "timing_confirmed": bool(task.timing_confirmed),
        "due_on": due_on,
        "due_confidence": confidence,
        "snoozed_until": task.snoozed_until,
        "reminder_at": task.reminder_at,
        "status": task.status,
        "source_item_ids": list(source_item_ids),
        "created_at": task.created_at,
        "updated_at": task.updated_at,
    }


def list_tasks_from_db(status_filter: str = TASK_OPEN) -> list[dict]:
    if status_filter not in TASK_STATUSES | {"all"}:
        raise ValueError("Unsupported task status")

    owner_id = require_owner_id()
    with SessionLocal() as session:
        statement = (
            select(TaskRecord)
            .where(TaskRecord.owner_user_id == owner_id)
            .order_by(TaskRecord.id.asc())
        )
        if status_filter != "all":
            statement = statement.where(TaskRecord.status == status_filter)
        tasks = session.scalars(statement).all()
        return [_task_to_dict(session, task) for task in tasks]


def get_task_from_db(task_id):
    owner = require_owner_id()
    with SessionLocal() as session:
        row = _owned_task(session, task_id, owner)
        return _task_to_dict(session, row) if row else None


def set_task_status(task_id: int, task_status: str) -> Optional[dict]:
    if task_status not in TASK_STATUSES:
        raise ValueError("Unsupported task status")

    owner_id = require_owner_id()
    with SessionLocal() as session:
        task = _owned_task(session, task_id, owner_id)
        if task is None:
            return None
        if task.status != task_status:
            task.status = task_status
            task.updated_at = utc_now_iso()
            session.commit()
        return _task_to_dict(session, task)


def add_pdf_item_to_db(
    original_filename: str,
    storage_path: str,
    mime_type: str,
) -> dict:
    """Persist uploaded PDF metadata before text extraction."""
    now = utc_now_iso()
    with SessionLocal() as session:
        item = InboxItemRecord(
            item_type=PDF_ITEM_TYPE,
            original_filename=original_filename,
            storage_path=storage_path,
            mime_type=mime_type,
            processing_status=STATUS_CAPTURED,
            owner_user_id=require_owner_id(),
            created_at=now,
        )
        session.add(item)
        session.commit()
        return _item_to_dict(item)


def complete_pdf_item_processing(
    item_id: int,
    *,
    title: str,
    raw_text: str,
    extracted_text: str,
    mime_type: Optional[str],
) -> Optional[dict]:
    owner_id = require_owner_id()
    with SessionLocal() as session:
        item = _owned_item(session, item_id, owner_id)
        if item is None:
            return None
        item.title = title
        item.raw_text = raw_text
        item.extracted_text = extracted_text
        item.mime_type = mime_type
        item.processing_status = STATUS_READY
        item.error_message = None
        item.updated_at = utc_now_iso()
        session.commit()
        return _item_to_dict(item)


def add_image_item_to_db(
    original_filename: str,
    storage_path: str,
    mime_type: str,
) -> dict:
    """Persist uploaded image metadata before OCR/description."""
    now = utc_now_iso()
    with SessionLocal() as session:
        item = InboxItemRecord(
            item_type=IMAGE_ITEM_TYPE,
            original_filename=original_filename,
            storage_path=storage_path,
            mime_type=mime_type,
            processing_status=STATUS_CAPTURED,
            owner_user_id=require_owner_id(),
            created_at=now,
        )
        session.add(item)
        session.commit()
        return _item_to_dict(item)


def complete_image_item_processing(
    item_id: int,
    *,
    title: str,
    raw_text: str,
    extracted_text: str,
    ai_description: str,
    mime_type: Optional[str],
) -> Optional[dict]:
    owner_id = require_owner_id()
    with SessionLocal() as session:
        item = _owned_item(session, item_id, owner_id)
        if item is None:
            return None
        item.title = title
        item.raw_text = raw_text
        item.extracted_text = extracted_text
        item.ai_description = ai_description
        item.mime_type = mime_type
        item.processing_status = STATUS_READY
        item.error_message = None
        item.updated_at = utc_now_iso()
        session.commit()
        return _item_to_dict(item)


def add_voice_item_to_db(
    original_filename: str,
    storage_path: str,
    mime_type: str,
) -> dict:
    """Persist uploaded voice note metadata before transcription."""
    now = utc_now_iso()
    with SessionLocal() as session:
        item = InboxItemRecord(
            item_type=VOICE_ITEM_TYPE,
            original_filename=original_filename,
            storage_path=storage_path,
            mime_type=mime_type,
            processing_status=STATUS_CAPTURED,
            owner_user_id=require_owner_id(),
            created_at=now,
        )
        session.add(item)
        session.commit()
        return _item_to_dict(item)


def complete_voice_item_processing(
    item_id: int,
    *,
    title: str,
    raw_text: str,
    extracted_text: str,
    mime_type: Optional[str],
) -> Optional[dict]:
    owner_id = require_owner_id()
    with SessionLocal() as session:
        item = _owned_item(session, item_id, owner_id)
        if item is None:
            return None
        item.title = title
        item.raw_text = raw_text
        item.extracted_text = extracted_text
        item.mime_type = mime_type
        item.processing_status = STATUS_READY
        item.error_message = None
        item.updated_at = utc_now_iso()
        session.commit()
        return _item_to_dict(item)


def update_item_extracted_text(
    item_id: int,
    extracted_text: str,
) -> Optional[dict]:
    """User edit of extracted/OCR/transcript text (facts), preserving AI description."""
    cleaned = extracted_text.strip()
    owner_id = require_owner_id()
    with SessionLocal() as session:
        item = _owned_item(session, item_id, owner_id)
        if item is None:
            return None
        if item.item_type not in {IMAGE_ITEM_TYPE, VOICE_ITEM_TYPE, PDF_ITEM_TYPE}:
            return None
        item.extracted_text = cleaned
        if item.item_type == IMAGE_ITEM_TYPE and item.ai_description:
            item.raw_text = (
                f"{cleaned}\n\n[AI description — inferred]\n{item.ai_description}"
                if cleaned
                else f"[AI description — inferred]\n{item.ai_description}"
            )
        else:
            item.raw_text = cleaned
        item.updated_at = utc_now_iso()
        session.commit()
        return _item_to_dict(item)


def add_url_item_to_db(url: str) -> dict:
    """Persist URL first (captured), then return the row for processing."""
    now = utc_now_iso()
    with SessionLocal() as session:
        item = InboxItemRecord(
            item_type=URL_ITEM_TYPE,
            source_url=url,
            processing_status=STATUS_CAPTURED,
            owner_user_id=require_owner_id(),
            created_at=now,
        )
        session.add(item)
        session.commit()
        return _item_to_dict(item)


def mark_item_processing(item_id: int) -> Optional[dict]:
    owner_id = require_owner_id()
    with SessionLocal() as session:
        item = _owned_item(session, item_id, owner_id)
        if item is None:
            return None
        item.processing_status = STATUS_PROCESSING
        item.error_message = None
        item.updated_at = utc_now_iso()
        session.commit()
        return _item_to_dict(item)


def complete_url_item_processing(
    item_id: int,
    *,
    title: str,
    raw_text: str,
    mime_type: Optional[str],
    final_url: Optional[str] = None,
) -> Optional[dict]:
    owner_id = require_owner_id()
    with SessionLocal() as session:
        item = _owned_item(session, item_id, owner_id)
        if item is None:
            return None
        item.title = title
        item.raw_text = raw_text
        item.extracted_text = raw_text
        item.mime_type = mime_type
        if final_url:
            item.source_url = final_url
        item.processing_status = STATUS_READY
        item.error_message = None
        item.updated_at = utc_now_iso()
        session.commit()
        return _item_to_dict(item)


def fail_item_processing(item_id: int, error_message: str) -> Optional[dict]:
    owner_id = require_owner_id()
    with SessionLocal() as session:
        item = _owned_item(session, item_id, owner_id)
        if item is None:
            return None
        item.processing_status = STATUS_FAILED
        item.error_message = error_message[:1000]
        item.updated_at = utc_now_iso()
        session.commit()
        return _item_to_dict(item)


def get_item_from_db(item_id: int) -> Optional[dict]:
    owner_id = require_owner_id()
    with SessionLocal() as session:
        item = _owned_item(session, item_id, owner_id)
        if item is None:
            return None
        return _item_to_dict(item)


def confirm_task_timing(
    task_id: int,
    timing_text: Optional[str] = None,
) -> Optional[dict]:
    from app.attention.dates import parse_timing_phrase

    owner_id = require_owner_id()
    with SessionLocal() as session:
        task = _owned_task(session, task_id, owner_id)
        if task is None:
            return None
        if timing_text is not None:
            task.timing_text = timing_text
        parsed = parse_timing_phrase(task.timing_text)
        task.due_on = parsed.normalized_iso
        task.due_confidence = "high" if parsed.due_date else parsed.confidence
        task.timing_confirmed = 1
        task.updated_at = utc_now_iso()
        session.commit()
        return _task_to_dict(session, task)


def snooze_task_in_db(task_id: int, until_iso_date: str) -> Optional[dict]:
    owner_id = require_owner_id()
    with SessionLocal() as session:
        task = _owned_task(session, task_id, owner_id)
        if task is None:
            return None
        task.snoozed_until = until_iso_date
        task.reminder_at = until_iso_date
        task.updated_at = utc_now_iso()
        session.commit()
        return _task_to_dict(session, task)


def set_task_reminder_in_db(task_id: int, reminder_iso_date: str) -> Optional[dict]:
    owner_id = require_owner_id()
    with SessionLocal() as session:
        task = _owned_task(session, task_id, owner_id)
        if task is None:
            return None
        task.reminder_at = reminder_iso_date
        task.updated_at = utc_now_iso()
        session.commit()
        return _task_to_dict(session, task)


def get_attention_board() -> dict:
    from app.attention.dates import (
        classify_attention_bucket,
        parse_timing_phrase,
        today_in_configured_tz,
    )
    from datetime import date as date_cls

    today = today_in_configured_tz()
    board = {
        "today": [],
        "upcoming": [],
        "overdue": [],
        "unscheduled": [],
        "snoozed": [],
        "needs_confirmation": [],
        "reference_date": today.isoformat(),
    }
    for task in list_tasks_from_db(status_filter=TASK_OPEN):
        parsed = parse_timing_phrase(task.get("timing_text"))
        due = None
        if task.get("due_on"):
            try:
                due = date_cls.fromisoformat(task["due_on"])
            except ValueError:
                due = parsed.due_date
        else:
            due = parsed.due_date
        snoozed = None
        if task.get("snoozed_until"):
            try:
                snoozed = date_cls.fromisoformat(task["snoozed_until"])
            except ValueError:
                snoozed = None
        bucket = classify_attention_bucket(due, reference=today, snoozed_until=snoozed)
        entry = {
            **task,
            "original_timing_phrase": task.get("timing_text"),
            "normalized_due_on": due.isoformat() if due else None,
            "due_confidence": task.get("due_confidence") or parsed.confidence,
            "needs_confirmation": (
                (not task.get("timing_confirmed"))
                and parsed.needs_confirmation
            ),
            "attention_bucket": bucket,
            "parse_note": parsed.note,
        }
        board[bucket].append(entry)
        if entry["needs_confirmation"]:
            board["needs_confirmation"].append(entry)
    return board


def get_daily_briefing() -> dict:
    board = get_attention_board()
    priority_rank = {"High": 0, "Medium": 1, "Low": 2}
    focus = sorted(
        board["overdue"] + board["today"],
        key=lambda item: (
            priority_rank.get(item.get("priority"), 9),
            item.get("normalized_due_on") or "9999",
        ),
    )
    suggestions = []
    for item in focus[:5]:
        reason = []
        if item["attention_bucket"] == "overdue":
            reason.append("overdue")
        if item["attention_bucket"] == "today":
            reason.append("due today")
        if item.get("priority") == "High":
            reason.append("high priority")
        suggestions.append(
            {
                "task_id": item["id"],
                "text": item["text"],
                "priority": item["priority"],
                "reason": ", ".join(reason) or "on your attention list",
            }
        )
    return {
        "reference_date": board["reference_date"],
        "counts": {
            "overdue": len(board["overdue"]),
            "today": len(board["today"]),
            "upcoming": len(board["upcoming"]),
            "unscheduled": len(board["unscheduled"]),
            "snoozed": len(board["snoozed"]),
            "needs_confirmation": len(board["needs_confirmation"]),
        },
        "focus": focus[:10],
        "priority_suggestions": suggestions,
        "summary": (
            f"{len(board['overdue'])} overdue, {len(board['today'])} due today, "
            f"{len(board['upcoming'])} upcoming."
        ),
    }


def save_calendar_receipt(
    *,
    draft_id: str,
    task_id: int,
    provider: str,
    status: str,
    payload: dict,
) -> dict:
    now = utc_now_iso()
    owner_id = require_owner_id()
    with SessionLocal() as session:
        if _owned_task(session, task_id, owner_id) is None:
            raise ValueError("Task not found")
        receipt = CalendarActionReceiptRecord(
            draft_id=draft_id,
            task_id=task_id,
            provider=provider,
            status=status,
            payload_json=json.dumps(payload),
            created_at=now,
        )
        session.add(receipt)
        session.commit()
        return {
            "id": receipt.id,
            "draft_id": receipt.draft_id,
            "task_id": receipt.task_id,
            "provider": receipt.provider,
            "status": receipt.status,
            "payload": payload,
            "created_at": receipt.created_at,
        }


def _topic_to_dict(topic: TopicRecord, item_count: int = 0) -> dict:
    return {
        "id": topic.id,
        "name": topic.name,
        "description": topic.description,
        "archived": bool(topic.archived),
        "item_count": item_count,
        "created_at": topic.created_at,
        "updated_at": topic.updated_at,
    }


def list_topics_from_db(include_archived: bool = False) -> list[dict]:
    owner_id = require_owner_id()
    with SessionLocal() as session:
        ensure_default_topics(session, owner_user_id=owner_id)
        session.commit()
        statement = (
            select(TopicRecord)
            .where(TopicRecord.owner_user_id == owner_id)
            .order_by(TopicRecord.name.asc())
        )
        if not include_archived:
            statement = statement.where(TopicRecord.archived == 0)
        topics = session.scalars(statement).all()
        owned_topic_ids = _owned_topic_ids(session, owner_id)
        counts = {}
        for insight in session.scalars(_owned_insights(owner_id)).all():
            effective_topic = _insight_to_dict(insight, owned_topic_ids)[
                "effective_topic_id"
            ]
            if effective_topic is None:
                continue
            counts[effective_topic] = counts.get(effective_topic, 0) + 1
        return [
            _topic_to_dict(topic, counts.get(topic.id, 0)) for topic in topics
        ]


def create_topic_in_db(name: str, description: Optional[str] = None) -> dict:
    now = utc_now_iso()
    owner_id = require_owner_id()
    with SessionLocal() as session:
        ensure_default_topics(session, owner_user_id=owner_id)
        existing = session.scalars(
            select(TopicRecord).where(
                TopicRecord.name == name,
                TopicRecord.owner_user_id == owner_id,
            )
        ).first()
        if existing is not None:
            if existing.archived:
                existing.archived = 0
                existing.description = description
                existing.updated_at = now
                session.commit()
                return _topic_to_dict(existing)
            raise ValueError("Topic already exists")
        topic = TopicRecord(
            name=name,
            description=description,
            owner_user_id=owner_id,
            created_at=now,
            updated_at=now,
            archived=0,
        )
        session.add(topic)
        session.commit()
        return _topic_to_dict(topic)


def update_topic_in_db(
    topic_id: int,
    name: Optional[str] = None,
    description: Optional[str] = None,
    archived: Optional[bool] = None,
) -> Optional[dict]:
    owner_id = require_owner_id()
    with SessionLocal() as session:
        topic = session.get(TopicRecord, topic_id)
        if topic is not None and topic.owner_user_id != owner_id:
            return None
        if topic is None:
            return None
        if name is not None:
            topic.name = name
        if description is not None:
            topic.description = description
        if archived is not None:
            topic.archived = 1 if archived else 0
        topic.updated_at = utc_now_iso()
        session.commit()
        return _topic_to_dict(topic)


def _parse_tags(raw: Optional[str]) -> list[str]:
    if not raw:
        return []
    try:
        value = json.loads(raw)
    except json.JSONDecodeError:
        return []
    if not isinstance(value, list):
        return []
    return [str(tag) for tag in value]


def _owned_insights(owner_id: int):
    return select(ItemInsightRecord).where(
        ItemInsightRecord.item_id.in_(_owned_item_ids(owner_id))
    )


def _insight_to_dict(
    insight: ItemInsightRecord,
    owned_topic_ids: Optional[set[int]] = None,
) -> dict:
    """Serialize an insight; topic references outside the owner are dropped."""

    def _own_topic(topic_id: Optional[int]) -> Optional[int]:
        if topic_id is None or owned_topic_ids is None:
            return topic_id
        return topic_id if topic_id in owned_topic_ids else None

    topic_id = _own_topic(insight.topic_id)
    user_topic_id = _own_topic(insight.user_topic_id)
    effective_title = insight.user_title or insight.concise_title
    effective_priority = insight.user_priority or insight.priority
    effective_topic_id = user_topic_id if user_topic_id is not None else topic_id
    effective_tags = (
        _parse_tags(insight.user_tags_json)
        if insight.user_tags_json is not None
        else _parse_tags(insight.tags_json)
    )
    return {
        "item_id": insight.item_id,
        "analysis_run_id": insight.analysis_run_id,
        "category": insight.category,
        "concise_title": insight.concise_title,
        "priority": insight.priority,
        "topic_id": topic_id,
        "tags": _parse_tags(insight.tags_json),
        "rationale": insight.rationale,
        "user_title": insight.user_title,
        "user_topic_id": user_topic_id,
        "user_priority": insight.user_priority,
        "user_tags": (
            _parse_tags(insight.user_tags_json)
            if insight.user_tags_json is not None
            else None
        ),
        "effective_title": effective_title,
        "effective_priority": effective_priority,
        "effective_topic_id": effective_topic_id,
        "effective_tags": effective_tags,
        "needs_review": bool(insight.needs_review),
        "updated_at": insight.updated_at,
        "has_user_overrides": any(
            [
                insight.user_title is not None,
                user_topic_id is not None,
                insight.user_priority is not None,
                insight.user_tags_json is not None,
            ]
        ),
    }


def get_item_insight(item_id: int) -> Optional[dict]:
    owner_id = require_owner_id()
    with SessionLocal() as session:
        if _owned_item(session, item_id, owner_id) is None:
            return None
        insight = session.get(ItemInsightRecord, item_id)
        if insight is None:
            return None
        return _insight_to_dict(insight, _owned_topic_ids(session, owner_id))


def update_item_insight_overrides(
    item_id: int,
    user_title: Optional[str] = None,
    user_topic_id: Optional[int] = None,
    user_priority: Optional[str] = None,
    user_tags: Optional[list[str]] = None,
    clear_overrides: bool = False,
    needs_review: Optional[bool] = None,
) -> Optional[dict]:
    owner_id = require_owner_id()
    with SessionLocal() as session:
        item = _owned_item(session, item_id, owner_id)
        if item is None:
            return None
        insight = session.get(ItemInsightRecord, item_id)
        if insight is None:
            return None
        if clear_overrides:
            insight.user_title = None
            insight.user_topic_id = None
            insight.user_priority = None
            insight.user_tags_json = None
        else:
            if user_title is not None:
                insight.user_title = user_title
            if user_topic_id is not None:
                if _owned_topic(session, user_topic_id, owner_id) is None:
                    raise ValueError("Topic not found")
                insight.user_topic_id = user_topic_id
            if user_priority is not None:
                insight.user_priority = user_priority
            if user_tags is not None:
                insight.user_tags_json = json.dumps(
                    user_tags, ensure_ascii=False
                )
        if needs_review is not None:
            insight.needs_review = 1 if needs_review else 0
        insight.updated_at = utc_now_iso()
        if insight.user_title:
            item.title = insight.user_title
        session.commit()
        return _insight_to_dict(insight, _owned_topic_ids(session, owner_id))


def _relation_to_dict(row: ItemRelationRecord) -> dict:
    return {
        "id": row.id,
        "item_id_a": row.item_id_a,
        "item_id_b": row.item_id_b,
        "relation_type": row.relation_type,
        "score": float(row.score),
        "dismissed": bool(row.dismissed),
        "created_at": row.created_at,
    }


def _owned_relations(owner_id: int):
    """Relations whose two endpoints both belong to this owner."""
    owned_ids = _owned_item_ids(owner_id)
    return select(ItemRelationRecord).where(
        ItemRelationRecord.item_id_a.in_(owned_ids),
        ItemRelationRecord.item_id_b.in_(owned_ids),
    )


def list_relations_from_db(
    include_dismissed: bool = False,
) -> list[dict]:
    owner_id = require_owner_id()
    with SessionLocal() as session:
        statement = _owned_relations(owner_id).order_by(
            ItemRelationRecord.id.asc()
        )
        if not include_dismissed:
            statement = statement.where(ItemRelationRecord.dismissed == 0)
        rows = session.scalars(statement).all()
        return [_relation_to_dict(row) for row in rows]


def dismiss_relation_in_db(relation_id: int) -> Optional[dict]:
    owner_id = require_owner_id()
    with SessionLocal() as session:
        row = session.scalars(
            _owned_relations(owner_id).where(
                ItemRelationRecord.id == relation_id
            )
        ).first()
        if row is None:
            return None
        row.dismissed = 1
        session.commit()
        return _relation_to_dict(row)


def get_organization_dashboard() -> dict:
    owner_id = require_owner_id()
    with SessionLocal() as session:
        ensure_default_topics(session, owner_user_id=owner_id)
        session.commit()
        topics = list_topics_from_db()
        owned_topic_ids = _owned_topic_ids(session, owner_id)
        insights = {
            insight.item_id: _insight_to_dict(insight, owned_topic_ids)
            for insight in session.scalars(_owned_insights(owner_id)).all()
        }
        items = [
            _item_to_dict(item)
            for item in session.scalars(
                select(InboxItemRecord)
                .where(InboxItemRecord.owner_user_id == owner_id)
                .order_by(InboxItemRecord.id.desc())
            ).all()
        ]
        high_priority = []
        needs_review = []
        for item in items:
            insight = insights.get(item["id"])
            if insight is None:
                needs_review.append(
                    {
                        **item,
                        "reason": "Not yet organized",
                    }
                )
                continue
            card = {
                **item,
                "effective_title": insight["effective_title"],
                "effective_priority": insight["effective_priority"],
                "effective_topic_id": insight["effective_topic_id"],
                "rationale": insight["rationale"],
                "has_user_overrides": insight["has_user_overrides"],
            }
            if insight["effective_priority"] == "High":
                high_priority.append(card)
            if insight["needs_review"]:
                needs_review.append({**card, "reason": "Marked for review"})

        latest = get_latest_successful_analysis()
        if latest and latest.get("is_stale"):
            for item in items:
                if item["id"] in insights:
                    needs_review.append(
                        {
                            **item,
                            "effective_title": insights[item["id"]][
                                "effective_title"
                            ],
                            "reason": "Analysis stale — re-analyze recommended",
                        }
                    )
                    break

        open_tasks = list_tasks_from_db(TASK_OPEN)
        relations = list_relations_from_db()
        return {
            "topics": topics,
            "high_priority": high_priority[:20],
            "open_tasks": open_tasks[:20],
            "recently_captured": items[:10],
            "needs_review": needs_review[:20],
            "related_items": relations[:20],
            "analysis": latest,
        }


def _commitment_to_dict(row):
    details = json.loads(row.details_json)
    session = object_session(row)
    if session is not None and row.status == "proposed" and details.get("evidence"):
        source = _owned_item(session, row.source_item_id, row.owner_user_id) if row.source_item_id else None
        exchange = session.get(AssistantExchangeRecord, row.exchange_id)
        original = source.raw_text if source else (exchange.user_text if exchange and not exchange.mode.startswith("capture") else "")
        if details["evidence"] not in original:
            from app.harness import outcome
            details["source_changed"] = True
            details["verification"] = outcome("needs_review", "The source changed or was deleted. Dismiss this outdated suggestion and capture it again.")
    return {**{key: getattr(row, key) for key in (
        "id", "exchange_id", "source_item_id", "title", "context", "kind",
        "status", "timing_text", "due_on", "created_at", "updated_at", "target_commitment_id",
    )}, "details": details}


def _valid_assistant_citation(session, citation, owner):
    if citation.get("task_id"):
        if _owned_task(session, citation["task_id"], owner) is None:
            return False
    if citation.get("session_id"):
        work = session.get(WorkSessionRecord, citation["session_id"])
        if work is None or work.owner_user_id != owner:
            return False
    if citation.get("commitment_id"):
        item = session.get(CommitmentRecord, citation["commitment_id"])
        if item is None or item.owner_user_id != owner:
            return False
    source_id = citation.get("item_id")
    return (_owned_item(session, source_id, owner) is not None if source_id else
            bool(citation.get("commitment_id") or citation.get("session_id") or citation.get("task_id")))


def _exchange_to_dict(session, row, owner):
    from app.harness import citation_current, outcome
    # Recheck citation ownership/existence when reading persisted model evidence.
    original_citations = json.loads(row.citations_json)
    citations = [c for c in original_citations
                 if _valid_assistant_citation(session, c, owner) and citation_current(session, c, owner)]
    meta = json.loads(row.meta_json)
    stale = len(citations) != len(original_citations)
    if stale:
        meta.pop("grounding", None)
        meta["verification"] = outcome("needs_review", "Saved evidence changed or was deleted. Ask again for a current answer.")
        meta["stale_evidence"] = True
    reply = "The evidence for this earlier answer changed or was deleted. Please ask again to use your current saved information." if stale else row.reply_text
    if row.mode.startswith('ask') and row.mode != 'ask_commitments':
        from app.retrieval.answer_quality import INTERNAL
        if INTERNAL.search(reply) or (not meta.get('response_quality') and ('\n' in reply or len(reply) > 320)):
            reply = "That earlier answer wasn't checked for relevance; please ask again to search your saved memory."
            citations = []
            meta.pop('grounding', None)
            meta['response_quality'] = {'version': 2, 'status': 'legacy_answer_needs_refresh'}
    category = session.scalar(select(NoteCategoryRecord).where(NoteCategoryRecord.owner_user_id == owner,
        NoteCategoryRecord.item_id == row.source_item_id)) if row.source_item_id else None
    source = _owned_item(session, row.source_item_id, owner) if row.source_item_id else None
    return {
        "id": row.id, "text": source.raw_text if source and row.mode.startswith("capture") else row.user_text,
        "reply": reply,
        "can_manage_note": bool(source and source.item_type == "text"),
        "note_deleted": row.mode.startswith("capture") and source is None,
        "mode": row.mode, "source_item_id": row.source_item_id,
        "created_at": row.created_at, "updated_at": row.updated_at,
        "replied_at": row.replied_at,
        "note_saved_at": source.created_at if source else None,
        "note_updated_at": source.updated_at if source else None, "citations": citations,
        "meta": meta,
        "note_category": category.category if category else None,
    }


def begin_assistant_exchange(text: str, intent: str, request_key: str):
    """Save the original before interpretation; deduplicate retried submissions."""
    from sqlalchemy.exc import IntegrityError

    owner = require_owner_id()
    with SessionLocal() as session:
        query = select(AssistantExchangeRecord).where(
            AssistantExchangeRecord.owner_user_id == owner,
            AssistantExchangeRecord.request_key == request_key,
        )
        existing = session.scalars(query).first()
        if existing:
            if existing.user_text != text or not existing.mode.startswith(intent):
                raise ValueError("This request key already belongs to a different message.")
            return _exchange_to_dict(session, existing, owner), False
        now = utc_now_iso()
        source_id = None
        if intent == "capture":
            item = InboxItemRecord(item_type="text", raw_text=text, processing_status="ready",
                                   owner_user_id=owner, created_at=now)
            session.add(item)
            session.flush()
            source_id = item.id
        row = AssistantExchangeRecord(
            owner_user_id=owner, request_key=request_key, user_text=text,
            reply_text="Saved. Processing was interrupted; your original is safe." if source_id else
                       "This question has not finished. Please ask again.",
            mode=intent + "_pending", source_item_id=source_id, citations_json="[]", created_at=now,
        )
        session.add(row)
        try:
            session.commit()
        except IntegrityError:
            session.rollback()
            existing = session.scalars(query).first()
            if existing is None:
                raise
            if existing.user_text != text or not existing.mode.startswith(intent):
                raise ValueError("This request key already belongs to a different message.")
            return _exchange_to_dict(session, existing, owner), False
        return _exchange_to_dict(session, row, owner), True


def finish_assistant_exchange(exchange_id, reply, mode, proposals=(), citations=(), meta=None):
    from app.harness import outcome, verify_saved, citation_current
    owner = require_owner_id()
    with SessionLocal() as session:
        _lock_owner_write(session, owner)
        row = session.scalars(select(AssistantExchangeRecord).where(
            AssistantExchangeRecord.id == exchange_id,
            AssistantExchangeRecord.owner_user_id == owner,
        )).first()
        if row is None:
            return None
        if not row.mode.endswith("_pending"):
            return _exchange_to_dict(session, row, owner)
        row.reply_text, row.mode = reply, mode
        row.replied_at = utc_now_iso()
        row.updated_at = row.replied_at
        metadata = dict(meta or {})
        metadata.setdefault("verification", outcome("failed" if mode.endswith("_failed") else "needs_review" if proposals else "verified",
            "Processing failed; the original capture remains saved." if mode.endswith("_failed") else
            "Proposals saved for your review; no confirmed plan changed." if proposals else "The exchange was saved; no action was executed."))
        current_citations = [c for c in citations if _valid_assistant_citation(session, c, owner)
                             and citation_current(session, c, owner)]
        if mode.startswith('ask') and len(current_citations) != len(citations):
            # Do not drop a deleted source and accidentally publish its obsolete
            # answer as an uncited fact. Check while holding the owner write lock.
            row.reply_text = 'The evidence for this answer changed or was deleted. Please ask again to use your current saved information.'
            metadata['stale_evidence'] = True
            metadata['verification'] = outcome('needs_review', 'Evidence changed during generation; the old answer was withheld.')
        row.meta_json = json.dumps(metadata)
        row.citations_json = json.dumps(current_citations)
        now = utc_now_iso()
        created_rows = []
        existing_proposals = list(session.scalars(select(CommitmentRecord).where(
            CommitmentRecord.owner_user_id == owner, CommitmentRecord.status.in_(["proposed", "open"]))))
        for proposal in proposals:
            proposal = dict(proposal)
            if any(old.title == proposal["title"] and old.due_on == proposal.get("due_on") and
                   old.target_commitment_id == proposal.get("target_commitment_id") for old in existing_proposals):
                continue
            target = proposal.get("target_commitment_id")
            if target:
                candidate = session.get(CommitmentRecord, target)
                if candidate is None or candidate.owner_user_id != owner or candidate.status != "open":
                    raise ValueError("Invalid commitment target")
            proposal["details_json"] = json.dumps(proposal.pop("details", {}))
            suggested = CommitmentRecord(
                owner_user_id=owner, exchange_id=row.id, source_item_id=row.source_item_id,
                status="proposed", created_at=now, updated_at=now, **proposal,
            )
            session.add(suggested)
            created_rows.append(suggested)
            existing_proposals.append(suggested)
        session.commit()
        for suggested in created_rows:
            verify_saved(get_commitment, suggested.id, {"title": suggested.title, "due_on": suggested.due_on,
                                                        "status": "proposed", "exchange_id": row.id})
        return _exchange_to_dict(session, row, owner)


def list_assistant_exchanges():
    owner = require_owner_id()
    with SessionLocal() as session:
        rows = session.scalars(select(AssistantExchangeRecord).where(
            AssistantExchangeRecord.owner_user_id == owner,
            or_(~AssistantExchangeRecord.mode.like("capture%"),
                AssistantExchangeRecord.source_item_id.in_(_owned_item_ids(owner))),
        ).order_by(AssistantExchangeRecord.id.desc()).limit(100)).all()
        return [_exchange_to_dict(session, row, owner) for row in reversed(rows)]


def list_commitments():
    owner = require_owner_id()
    with SessionLocal() as session:
        return [_commitment_to_dict(row) for row in session.scalars(
            select(CommitmentRecord).where(CommitmentRecord.owner_user_id == owner)
            .order_by(CommitmentRecord.id.desc())
        )]


def get_commitment(commitment_id):
    owner = require_owner_id()
    with SessionLocal() as session:
        row = session.scalars(select(CommitmentRecord).where(
            CommitmentRecord.id == commitment_id, CommitmentRecord.owner_user_id == owner,
        )).first()
        return _commitment_to_dict(row) if row else None


def update_commitment(commitment_id, changes):
    owner = require_owner_id()
    with SessionLocal() as session:
        _lock_owner_write(session, owner)
        row = session.scalars(select(CommitmentRecord).where(
            CommitmentRecord.id == commitment_id, CommitmentRecord.owner_user_id == owner,
        )).first()
        if row is None:
            return None
        expected_version = changes.get("expected_version")
        if expected_version and expected_version != row.updated_at:
            raise ValueError("This commitment changed elsewhere. Reopen it before saving.")
        details = json.loads(row.details_json)
        previous = _commitment_to_dict(row)
        if row.status == "proposed":
            if changes["status"] not in {"open", "cancelled", "proposed"}:
                raise ValueError("Review and confirm a suggestion before marking it complete.")
            if changes["status"] == "open":
                exchange = session.get(AssistantExchangeRecord, row.exchange_id)
                source = _owned_item(session, row.source_item_id, owner) if row.source_item_id else None
                original = source.raw_text if source else (exchange.user_text if exchange and not exchange.mode.startswith("capture") else "")
                if details.get("evidence") and details["evidence"] not in original:
                    raise ValueError("The source changed or was deleted. Dismiss this suggestion and capture it again.")
        if row.target_commitment_id and row.status != "proposed":
            raise ValueError("This change suggestion has already been reviewed. Edit the original plan instead.")
        if row.status == "proposed" and changes["status"] == "open" and row.target_commitment_id:
            target = session.get(CommitmentRecord, row.target_commitment_id)
            if target is None or target.owner_user_id != owner or target.status != "open":
                raise ValueError("The original commitment changed. Dismiss this suggestion and try again.")
            # Compare against the reviewed version so another tab cannot silently overwrite it.
            details = json.loads(row.details_json)
            if details.get("target_updated_at") != target.updated_at:
                raise ValueError("The original commitment changed. Dismiss this suggestion and try again.")
            previous = _commitment_to_dict(target)
            for key in ("title", "context", "kind", "due_on"):
                setattr(target, key, changes[key])
            merged = json.loads(target.details_json)
            merged.update({k: details[k] for k in ("actor", "recipient", "dependency", "evidence", "clarification") if k in details})
            if changes.get("dependency") is not None:
                merged["dependency"] = changes["dependency"]
            merged.update({"latest_update_source_id": row.source_item_id,
                           "previous": {k: previous[k] for k in ("title", "context", "kind", "due_on")}})
            _record_commitment_review(merged, previous, "approved_update")
            target.details_json = json.dumps(merged)
            target.updated_at = utc_now_iso()
            row.status = "completed"
            row.updated_at = target.updated_at
            session.commit()
            return _commitment_to_dict(target)
        completed_now = row.status != "completed" and changes["status"] == "completed"
        for key in ("title", "context", "kind", "status", "due_on"):
            setattr(row, key, changes[key])
        if changes.get("dependency") is not None:
            details["dependency"] = changes["dependency"]
        if completed_now:
            details["completed_at"] = utc_now_iso()
        _record_commitment_review(details, previous, "dismissed" if changes["status"] == "cancelled" else "user_approved")
        row.details_json = json.dumps(details)
        row.updated_at = utc_now_iso()
        session.commit()
        return _commitment_to_dict(row)


def delete_unreferenced_stored_file(storage_path):
    """Internal cross-owner reference check protects shared bytes, never returns data."""
    if not storage_path:
        return False
    from app.capture.storage import resolve_storage_path, upload_root
    try:
        target = resolve_storage_path(storage_path)
    except (ValueError, FileNotFoundError):
        return False
    with SessionLocal() as session:
        _lock_owner_write(session, require_owner_id())
        root = upload_root().resolve()
        references = session.scalars(select(InboxItemRecord.storage_path).where(
            InboxItemRecord.storage_path.is_not(None)))
        if any((root / relative).resolve() == target for relative in references):
            return False
        delete_stored_file(storage_path)
        session.commit()
    return True


def _lock_owner_write(session, owner):
    if session.bind.dialect.name == "sqlite":
        session.connection().exec_driver_sql("BEGIN IMMEDIATE")
    else:
        session.scalar(select(UserRecord).where(UserRecord.id == owner).with_for_update())


def _record_commitment_review(details, previous, action):
    """Bounded audit history inside existing details; corrections can be restored by editing."""
    from app.harness import outcome
    history = details.get("review_history", [])[-9:]
    history.append({"at": utc_now_iso(), "action": action,
                    "previous": {k: previous[k] for k in ("title", "context", "kind", "status", "due_on")}})
    details["review_history"] = history
    details["verification"] = outcome("rejected" if action == "dismissed" else "verified",
        "Dismissed by you; no suggested action was applied." if action == "dismissed" else
        "User-approved fields saved. The response separately checks the persisted record.")


@event.listens_for(SessionLocal, "before_flush")
def _invalidate_changed_memory(session, flush_context, instances):
    """Cover both interfaces, not just the Enhanced note editor.

    Content hashes prevent old vectors being used; remove this owner's physical
    cache too so an offline provider cannot leave obsolete vectors behind.
    """
    models = (InboxItemRecord, CommitmentRecord, TaskRecord, WorkSessionRecord)
    owners = {row.owner_user_id for row in list(session.dirty) + list(session.deleted)
              if isinstance(row, models) and row.owner_user_id is not None
              and (row in session.deleted or session.is_modified(row, include_collections=False))}
    if owners:
        session.execute(delete(AssistantEmbeddingRecord).where(AssistantEmbeddingRecord.owner_user_id.in_(owners)))
    for row in list(session.dirty) + list(session.deleted):
        if isinstance(row, InboxItemRecord) and (row in session.deleted or session.is_modified(row, include_collections=False)):
            session.execute(delete(ItemRelationRecord).where(or_(ItemRelationRecord.item_id_a == row.id,
                                                                 ItemRelationRecord.item_id_b == row.id)))
            if row not in session.deleted:
                from sqlalchemy import inspect
                state = inspect(row)
                if state.attrs.raw_text.history.has_changes() or state.attrs.extracted_text.history.has_changes():
                    insight = session.get(ItemInsightRecord, row.id)
                    if insight is not None:
                        insight.needs_review = 1
                        insight.rationale = "Source content changed. Re-analyze to refresh derived information."


def get_assistant_embeddings(model):
    owner = require_owner_id()
    with SessionLocal() as session:
        return {row.fingerprint: json.loads(row.vector_json) for row in session.scalars(
            select(AssistantEmbeddingRecord).where(AssistantEmbeddingRecord.owner_user_id == owner,
                                                   AssistantEmbeddingRecord.model == model))}


def save_assistant_embeddings(model, entries, current_fingerprints):
    owner = require_owner_id()
    with SessionLocal() as session:
        _lock_owner_write(session, owner)
        from app.retrieval.assistant_memory import documents, fingerprint
        # The provider may finish after an edit/deletion. Do not resurrect its
        # obsolete vectors after the edit transaction has invalidated the cache.
        fresh_keys = {fingerprint(doc) for doc in documents()}
        if fresh_keys != current_fingerprints:
            raise ValueError("Saved memory changed during retrieval; retry with current evidence")
        rows = session.scalars(select(AssistantEmbeddingRecord).where(
            AssistantEmbeddingRecord.owner_user_id == owner, AssistantEmbeddingRecord.model == model)).all()
        by_key = {row.fingerprint: row for row in rows}
        for row in rows:
            if row.fingerprint not in current_fingerprints:
                session.delete(row)
        for fingerprint, vector in entries.items():
            row = by_key.get(fingerprint)
            if row is None:
                session.add(AssistantEmbeddingRecord(owner_user_id=owner, fingerprint=fingerprint,
                    model=model, vector_json=json.dumps(vector)))
        session.commit()


def get_email_alert_preferences():
    owner = require_owner_id()
    with SessionLocal() as session:
        row = session.get(EmailAlertPreferenceRecord, owner)
        return {key: getattr(row, key) for key in (
            "address", "timezone_name", "daily_hour", "enabled", "include_titles", "provider"
        )} if row else None


def save_email_alert_preferences(address, timezone_name, daily_hour, include_titles, enabled=True, provider="gmail"):
    owner = require_owner_id()
    with SessionLocal() as session:
        row = session.get(EmailAlertPreferenceRecord, owner)
        if row is None:
            row = EmailAlertPreferenceRecord(owner_user_id=owner)
            session.add(row)
        row.address, row.timezone_name, row.daily_hour = address, timezone_name, daily_hour
        row.include_titles, row.enabled = int(include_titles), int(enabled)
        row.provider = provider
        session.commit()


def list_email_alert_deliveries(local_day=None):
    owner = require_owner_id()
    with SessionLocal() as session:
        query = select(EmailAlertDeliveryRecord).where(EmailAlertDeliveryRecord.owner_user_id == owner)
        if local_day:
            query = query.where(EmailAlertDeliveryRecord.local_day == local_day)
        return [{key: getattr(row, key) for key in ("id", "local_day", "kind", "state", "created_at", "updated_at", "provider", "attempts", "message_id", "error_code", "due_at", "next_attempt_at", "last_attempt_at", "accepted_at", "delivered_at")}
                for row in session.scalars(query.order_by(EmailAlertDeliveryRecord.id.desc()).limit(20))]


def reserve_email_alert(dedupe_key, local_day, kind):
    """Durable attempt budget, including failed/uncertain attempts. Caller serializes sends."""
    from sqlalchemy import func
    owner = require_owner_id()
    with SessionLocal() as session:
        existing = session.scalars(select(EmailAlertDeliveryRecord).where(
            EmailAlertDeliveryRecord.owner_user_id == owner,
            EmailAlertDeliveryRecord.dedupe_key == dedupe_key)).first()
        if existing:
            return None
        used = session.scalar(select(func.count()).select_from(EmailAlertDeliveryRecord).where(
            EmailAlertDeliveryRecord.owner_user_id == owner, EmailAlertDeliveryRecord.local_day == local_day))
        if used >= 3:
            return None
        row = EmailAlertDeliveryRecord(owner_user_id=owner, dedupe_key=dedupe_key,
            local_day=local_day, kind=kind, state="reserved", created_at=utc_now_iso())
        session.add(row)
        session.commit()
        return row.id


def finish_email_alert(delivery_id, state):
    owner = require_owner_id()
    with SessionLocal() as session:
        row = session.get(EmailAlertDeliveryRecord, delivery_id)
        if row is None or row.owner_user_id != owner:
            return False
        row.state = state
        row.updated_at = utc_now_iso()
        if state == "accepted":
            row.accepted_at = row.updated_at
        session.commit()
        return True


def register_password_user(email, display_name, password_hash):
    """Authentication-only creation. Never attach a password to an existing identity."""
    from sqlalchemy.exc import IntegrityError
    with SessionLocal() as session:
        if session.scalar(select(UserRecord.id).where(UserRecord.email == email)) is not None:
            raise ValueError("That address cannot be registered. Sign in or use another address.")
        user = UserRecord(email=email, display_name=display_name or email.split("@", 1)[0],
                          auth_provider="password", created_at=utc_now_iso())
        try:
            session.add(user)
            session.flush()
            session.add(PasswordCredentialRecord(user_id=user.id, password_hash=password_hash, session_version=0))
            ensure_default_topics(session, owner_user_id=user.id)
            session.commit()
        except IntegrityError:
            raise ValueError("That address cannot be registered. Sign in or use another address.") from None
        return _user_to_dict(user)


def password_login_record(email):
    """Authentication-only lookup; never returned by a user-facing API."""
    with SessionLocal() as session:
        user = session.scalar(select(UserRecord).where(UserRecord.email == email))
        row = session.get(PasswordCredentialRecord, user.id) if user else None
        return (_user_to_dict(user), row.password_hash) if row else (None, None)


def password_session_version(user_id):
    with SessionLocal() as session:
        row = session.get(PasswordCredentialRecord, user_id)
        return row.session_version if row else 0


def revoke_password_sessions():
    owner = require_owner_id()
    with SessionLocal() as session:
        row = session.get(PasswordCredentialRecord, owner)
        if row:
            row.session_version += 1
            session.commit()


def _work_dict(row):
    return {key: getattr(row, key) for key in ("id", "commitment_id", "starts_at", "timezone_name",
        "minutes", "first_step", "email_reminder", "state", "created_at", "updated_at")}


def list_work_sessions():
    owner = require_owner_id()
    with SessionLocal() as session:
        rows = session.scalars(select(WorkSessionRecord).where(WorkSessionRecord.owner_user_id == owner)
            .order_by(WorkSessionRecord.starts_at.desc()).limit(200)).all()
        return [_work_dict(row) for row in rows]


def get_work_session(session_id):
    owner = require_owner_id()
    with SessionLocal() as session:
        row = session.scalar(select(WorkSessionRecord).where(WorkSessionRecord.id == session_id,
                                                            WorkSessionRecord.owner_user_id == owner))
        return _work_dict(row) if row else None


def list_work_progress():
    owner = require_owner_id()
    with SessionLocal() as session:
        return [{key: getattr(row, key) for key in ("commitment_id", "stopped_after", "next_step", "resource_url", "updated_at")}
            for row in session.scalars(select(WorkProgressRecord).where(WorkProgressRecord.owner_user_id == owner))]


def get_personal_preferences():
    owner = require_owner_id()
    with SessionLocal() as session:
        row = session.get(PersonalPreferenceRecord, owner)
        return json.loads(row.preferences_json) if row else {}


def save_personal_preferences(preferences):
    owner = require_owner_id()
    with SessionLocal() as session:
        row = session.get(PersonalPreferenceRecord, owner)
        if row is None:
            row = PersonalPreferenceRecord(owner_user_id=owner)
            session.add(row)
        row.preferences_json = json.dumps(preferences)
        session.commit()
        return preferences


def set_note_category(item_id, category):
    owner = require_owner_id()
    with SessionLocal() as session:
        if _owned_item(session, item_id, owner) is None:
            return None
        row = session.scalar(select(NoteCategoryRecord).where(NoteCategoryRecord.item_id == item_id,
            NoteCategoryRecord.owner_user_id == owner))
        if row is None:
            row = NoteCategoryRecord(item_id=item_id, owner_user_id=owner)
            session.add(row)
        row.category = category; row.updated_at = utc_now_iso()
        session.commit()
        return {"item_id": item_id, "category": category, "updated_at": row.updated_at}


def list_category_notes(category=None, search=None, limit=100, offset=0):
    owner = require_owner_id()
    with SessionLocal() as session:
        query = select(InboxItemRecord, NoteCategoryRecord).join(NoteCategoryRecord,
            InboxItemRecord.id == NoteCategoryRecord.item_id).where(InboxItemRecord.owner_user_id == owner,
                NoteCategoryRecord.owner_user_id == owner)
        if category:
            query = query.where(NoteCategoryRecord.category == category)
        if search:
            query = query.where(or_(InboxItemRecord.raw_text.contains(search, autoescape=True),
                InboxItemRecord.title.contains(search, autoescape=True), InboxItemRecord.extracted_text.contains(search, autoescape=True)))
        return [{**_item_to_dict(item), "note_category": note.category} for item, note in session.execute(
            query.order_by(NoteCategoryRecord.updated_at.desc()).offset(offset).limit(limit))]


def forget_personalization():
    owner = require_owner_id()
    from sqlalchemy import delete
    with SessionLocal() as session:
        session.execute(delete(PersonalPreferenceRecord).where(PersonalPreferenceRecord.owner_user_id == owner))
        session.execute(delete(NoteCategoryRecord).where(NoteCategoryRecord.owner_user_id == owner))
        session.commit()


def _work_overlap(starts_at, minutes, other):
    from datetime import timedelta
    start, other_start = datetime.fromisoformat(starts_at), datetime.fromisoformat(other.starts_at)
    return start < other_start + timedelta(minutes=other.minutes) and other_start < start + timedelta(minutes=minutes)


def confirm_work_sessions(blocks):
    owner = require_owner_id()
    with SessionLocal() as session:
        existing = list(session.scalars(select(WorkSessionRecord).where(
            WorkSessionRecord.owner_user_id == owner, WorkSessionRecord.state.in_(["planned", "active"])) ))
        created = []
        for block in blocks:
            item = session.scalar(select(CommitmentRecord).where(CommitmentRecord.id == block["commitment_id"],
                CommitmentRecord.owner_user_id == owner))
            if item is None:
                raise LookupError("Commitment not found.")
            if item.status != "open" or item.kind == "waiting" or json.loads(item.details_json).get("dependency"):
                raise ValueError("A plan is no longer ready to start. Review your commitments.")
            for old in existing:
                parent = session.get(CommitmentRecord, old.commitment_id)
                if parent is None or parent.owner_user_id != owner or parent.status != "open":
                    continue
                if old.commitment_id == item.id or _work_overlap(block["starts_at"], block["minutes"], old):
                    raise ValueError("This overlaps a saved session, or this plan already has a session. Move or skip the existing session first.")
            fields = dict(block)
            resource_url = fields.pop("resource_url", "")
            note = session.scalar(select(WorkProgressRecord).where(WorkProgressRecord.owner_user_id == owner,
                WorkProgressRecord.commitment_id == item.id))
            if resource_url or note is not None:
                if note is None:
                    note = WorkProgressRecord(owner_user_id=owner, commitment_id=item.id, stopped_after="", next_step="")
                    session.add(note)
                note.resource_url = resource_url; note.updated_at = utc_now_iso()
            row = WorkSessionRecord(owner_user_id=owner, state="planned",
                updated_at=utc_now_iso(), **fields)
            # Replanning paused work replaces its old session, not its resume note.
            for paused in session.scalars(select(WorkSessionRecord).where(WorkSessionRecord.owner_user_id == owner,
                    WorkSessionRecord.commitment_id == item.id, WorkSessionRecord.state == "paused")):
                paused.state = "skipped"; paused.updated_at = row.updated_at
            session.add(row); existing.append(row); created.append(row)
        session.commit()
        return [_work_dict(row) for row in created]


def change_work_session(session_id, action, expected_version, progress=None, starts_at=None, minutes=None):
    owner = require_owner_id()
    with SessionLocal() as session:
        row = session.scalar(select(WorkSessionRecord).where(WorkSessionRecord.id == session_id,
            WorkSessionRecord.owner_user_id == owner))
        if row is None:
            raise LookupError("Session not found.")
        item = session.scalar(select(CommitmentRecord).where(CommitmentRecord.id == row.commitment_id,
            CommitmentRecord.owner_user_id == owner))
        if item is None:
            raise LookupError("Commitment not found.")
        if row.updated_at != expected_version or row.state in ("done", "skipped") or item.status != "open":
            raise ValueError("This session changed. Refresh before making another change.")
        if action in ("start", "move") and (item.kind == "waiting" or json.loads(item.details_json).get("dependency")):
            raise ValueError("This plan is blocked. Review it before starting.")
        stamp = utc_now_iso()
        if action == "move":
            for other in session.scalars(select(WorkSessionRecord).where(WorkSessionRecord.owner_user_id == owner,
                    WorkSessionRecord.id != row.id, WorkSessionRecord.state.in_(["planned", "active"]))):
                parent = session.get(CommitmentRecord, other.commitment_id)
                if parent and parent.owner_user_id == owner and parent.status == "open" and _work_overlap(starts_at, minutes, other):
                    raise ValueError("This time overlaps another saved session.")
            row.starts_at, row.minutes, row.state = starts_at, minutes, "planned"
        else:
            row.state = {"start": "active", "pause": "paused", "done": "done", "skip": "skipped"}[action]
        if progress is not None:
            saved = session.scalar(select(WorkProgressRecord).where(WorkProgressRecord.commitment_id == item.id,
                WorkProgressRecord.owner_user_id == owner))
            if saved is None:
                saved = WorkProgressRecord(commitment_id=item.id, owner_user_id=owner)
                session.add(saved)
            for key, value in progress.items():
                setattr(saved, key, value)
            saved.updated_at = stamp
        if action == "done":
            item.status = "completed"; item.updated_at = stamp
            details = json.loads(item.details_json); details["completed_at"] = stamp; item.details_json = json.dumps(details)
            for other in session.scalars(select(WorkSessionRecord).where(WorkSessionRecord.owner_user_id == owner,
                    WorkSessionRecord.commitment_id == item.id, WorkSessionRecord.id != row.id,
                    WorkSessionRecord.state.in_(["planned", "active", "paused"]))):
                other.state = "skipped"; other.updated_at = stamp
        row.updated_at = stamp
        session.commit()
        return _work_dict(row)


@event.listens_for(Session, "before_flush")
def _timestamp_lifecycle(session, flush_context, instances):
    """Only changed persistent records write times. No request/keystroke logging."""
    stamp = utc_now_iso()
    tracked = {InboxItemRecord: "note", TaskRecord: "task", CommitmentRecord: "commitment",
        WorkSessionRecord: "work_session", WorkProgressRecord: "resume_note", TopicRecord: "topic",
        NoteCategoryRecord: "note_category", CalendarActionReceiptRecord: "calendar_receipt"}
    for row in list(session.new) + list(session.dirty) + list(session.deleted):
        if not isinstance(row, Base) or isinstance(row, ActivityEventRecord):
            continue
        new, deleted = row in session.new, row in session.deleted
        state = sa_inspect(row)
        changed = new or deleted or session.is_modified(row, include_collections=False)
        if not changed:
            continue
        if not deleted:
            if new and "created_at" in state.attrs and getattr(row, "created_at", None) is None:
                row.created_at = stamp
            if "updated_at" in state.attrs:
                explicit = state.attrs.updated_at.history.has_changes() and row.updated_at is not None
                if not explicit:
                    row.updated_at = stamp
            # Canonicalize only explicit aware instants. Never turn a date into midnight.
            for attr in state.mapper.column_attrs:
                if attr.key.endswith("_at") and state.attrs[attr.key].history.has_changes():
                    instant = parse_instant(getattr(row, attr.key, None))
                    if instant is not None:
                        setattr(row, attr.key, instant.isoformat())
        kind = tracked.get(type(row))
        owner = getattr(row, "owner_user_id", None)
        if not kind or owner is None or owner != get_current_owner_id():
            continue
        action = "deleted" if deleted else "created" if new else "updated"
        if isinstance(row, InboxItemRecord):
            kind = "note" if row.item_type == "text" else row.item_type + "_capture"
            if not new and not deleted and state.attrs.processing_status.history.has_changes():
                action = "processing_" + row.processing_status
        if not new and not deleted and "status" in state.attrs and state.attrs.status.history.has_changes():
            action = row.status
        if not new and not deleted and isinstance(row, WorkSessionRecord) and state.attrs.state.history.has_changes():
            action = row.state
        entry = ActivityEventRecord(owner_user_id=owner, entity_kind=kind,
            entity_id=getattr(row, "id", getattr(row, "commitment_id", getattr(row, "item_id", None))),
            action=action, occurred_at=stamp)
        session.add(entry)
        if new:
            session.info.setdefault("timestamp_event_ids", []).append((entry, row))


@event.listens_for(Session, "after_flush_postexec")
def _timestamp_event_ids(session, flush_context):
    for entry, row in session.info.pop("timestamp_event_ids", []):
        entry.entity_id = getattr(row, "id", getattr(row, "commitment_id", getattr(row, "item_id", None)))
