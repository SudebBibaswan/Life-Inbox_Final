import hashlib
import json
import os
import re
import uuid
from contextvars import ContextVar
from datetime import date, datetime, timedelta, timezone
from pathlib import Path
from typing import Optional

_current_owner_id: ContextVar[Optional[int]] = ContextVar(
    "life_inbox_owner_id", default=None
)

from sqlalchemy import (
    CheckConstraint,
    Column,
    Float,
    ForeignKey,
    Index,
    Integer,
    Text,
    UniqueConstraint,
    create_engine,
    delete,
    event,
    func,
    or_,
    select,
    text,
)
from sqlalchemy.engine import Engine
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import declarative_base, object_session, sessionmaker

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
from app.config import normalize_database_url as _normalize_database_url

DATABASE_URL = _normalize_database_url(os.getenv("DATABASE_URL", DEFAULT_DATABASE_URL))
AUTO_CREATE_TABLES = os.getenv(
    "LIFE_INBOX_AUTO_CREATE_TABLES", ""
).strip().lower() in {"1", "true", "yes"}


def _connect_args(database_url: str) -> dict:
    if database_url.startswith("sqlite"):
        return {"check_same_thread": False, "timeout": 15.0}
    return {}


engine = create_engine(DATABASE_URL, connect_args=_connect_args(DATABASE_URL))
SessionLocal = sessionmaker(bind=engine, expire_on_commit=False)
Base = declarative_base()

# Reuse the isolated operational table definition in migrations and test metadata.
# No production create_all: Alembic remains the only schema mechanism.
from app.engineering.telemetry import events as _engineering_events, instrument_database
_engineering_events.to_metadata(Base.metadata)
instrument_database(engine)


@event.listens_for(Engine, "connect")
def _enable_sqlite_foreign_keys(dbapi_connection, connection_record):
    """SQLite only enforces CASCADE when foreign_keys pragma is on."""
    if dbapi_connection.__class__.__module__.startswith("sqlite3"):
        cursor = dbapi_connection.cursor()
        cursor.execute("PRAGMA foreign_keys=ON")
        cursor.execute("PRAGMA busy_timeout=15000")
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
# Tasks Organize found wait as proposals; the person adds them (open) or says no (declined).
# Neither shows in task lists. A declined one stays, so the same task is never proposed again.
TASK_PROPOSED = "proposed"
TASK_DECLINED = "declined"
DEFAULT_OWNER_EMAIL = "local@life-inbox.local"


class DuplicateItemError(Exception):
    """Raised when saving an item that duplicates or conflicts with an existing item owned by the same user."""

    def __init__(
        self,
        message: str,
        existing_item: dict,
        duplicate_type: str = "exact",
        similarity: float = 1.0,
        *,
        assessment_category: Optional[str] = None,
        candidate_items: Optional[list[dict]] = None,
        explanation: Optional[str] = None,
        conflict_details: Optional[dict] = None,
        matching_entities: Optional[list[str]] = None,
    ):
        super().__init__(message)
        self.existing_item = existing_item
        self.duplicate_type = duplicate_type
        self.similarity = similarity
        self.assessment_category = assessment_category or (
            "EXACT_DUPLICATE"
            if duplicate_type == "exact"
            else ("SEMANTIC_DUPLICATE" if duplicate_type == "semantic" else "NEAR_DUPLICATE")
        )
        self.candidate_items = candidate_items or ([existing_item] if existing_item else [])
        self.explanation = explanation or message
        self.conflict_details = conflict_details
        self.matching_entities = matching_entities or []


class DuplicateTaskError(Exception):
    """Raised when creating a task that semantically duplicates an existing active or proposed task."""

    def __init__(
        self,
        message: str,
        matching_task: dict,
        *,
        assessment_category: str = "POSSIBLE_TASK_DUPLICATE",
        similarity: float = 0.85,
        explanation: Optional[str] = None,
    ):
        super().__init__(message)
        self.matching_task = matching_task
        self.assessment_category = assessment_category
        self.similarity = similarity
        self.explanation = explanation or message


def _iso_to_local_date(stamp: Optional[str], tz=None) -> Optional[date]:
    """Parse an ISO date/timestamp string and convert it to a local calendar date in the configured timezone."""
    if not stamp:
        return None
    try:
        val = str(stamp).strip()
        if "T" not in val and len(val) == 10:
            return date.fromisoformat(val)
        if tz is None:
            from app.attention.dates import configured_timezone
            tz = configured_timezone()
        clean = val.replace("Z", "+00:00")
        dt = datetime.fromisoformat(clean)
        if dt.tzinfo is None:
            dt = dt.replace(tzinfo=timezone.utc)
        return dt.astimezone(tz).date()
    except (ValueError, TypeError):
        return None


class UserRecord(Base):
    __tablename__ = "users"
    __table_args__ = (
        UniqueConstraint("email", name="uq_users_email"),
        {"sqlite_autoincrement": True},
    )

    id = Column(Integer, primary_key=True, autoincrement=True)
    email = Column(Text, nullable=False)
    display_name = Column(Text, nullable=False)
    auth_provider = Column(Text, nullable=False)
    created_at = Column(Text, nullable=False)
    password_hash = Column(Text, nullable=True)


class UserAIKeyRecord(Base):
    """A person's own AI provider key (for example Gemini), encrypted at rest. Never returned by the API."""

    __tablename__ = "user_ai_keys"

    owner_user_id = Column(Integer, ForeignKey("users.id", ondelete="CASCADE"), primary_key=True)
    provider = Column(Text, primary_key=True)
    key_ciphertext = Column(Text, nullable=False)
    model = Column(Text, nullable=True)
    updated_at = Column(Text, nullable=False)


class InboxItemRecord(Base):
    __tablename__ = "inbox_items"
    __table_args__ = (
        Index("ix_inbox_items_owner_created", "owner_user_id", "created_at"),
        Index(
            "uq_inbox_items_owner_content_hash",
            "owner_user_id",
            "content_hash",
            unique=True,
            sqlite_where=text("content_hash IS NOT NULL AND allow_duplicate = 0"),
        ),
        {"sqlite_autoincrement": True},
    )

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
    pinned = Column(Integer, nullable=False, default=0, server_default="0")
    is_parked = Column(Integer, nullable=False, default=0, server_default="0")
    parked_at = Column(Text, nullable=True)
    reviewed_at = Column(Text, nullable=True)
    outdated_by_item_id = Column(Integer, nullable=True)
    outdated_at = Column(Text, nullable=True)
    capture_meta = Column(Text, nullable=True)
    content_hash = Column(Text, nullable=True, index=True)
    allow_duplicate = Column(Integer, nullable=False, default=0, server_default="0")
    owner_user_id = Column(Integer, ForeignKey("users.id"), nullable=True)
    created_at = Column(Text, nullable=False)
    updated_at = Column(Text, nullable=True)


class CaptureClassificationRecord(Base):
    """One current derived classification; user corrections are stored separately."""
    __tablename__ = "capture_classifications"
    item_id = Column(Integer, ForeignKey("inbox_items.id", ondelete="CASCADE"), primary_key=True)
    owner_user_id = Column(Integer, ForeignKey("users.id", ondelete="CASCADE"), nullable=False, index=True)
    source_version = Column(Text, nullable=False)
    source_modified_at = Column(Text, nullable=True)
    classification_version = Column(Integer, nullable=False, default=1, server_default="1")
    status = Column(Text, nullable=False)
    result_json = Column(Text, nullable=True)
    result_source_version = Column(Text, nullable=True)
    override_json = Column(Text, nullable=True)
    override_source_version = Column(Text, nullable=True)
    corrected_at = Column(Text, nullable=True)
    provider = Column(Text, nullable=True)
    model = Column(Text, nullable=True)
    classified_at = Column(Text, nullable=True)
    error_code = Column(Text, nullable=True)
    run_token = Column(Text, nullable=True)
    processing_started_at = Column(Float, nullable=True)
    extraction_json = Column(Text, nullable=True)
    extraction_source_version = Column(Text, nullable=True)
    extraction_version = Column(Integer, nullable=True)
    extraction_status = Column(Text, nullable=True)
    extraction_error_code = Column(Text, nullable=True)
    extracted_at = Column(Text, nullable=True)
    extraction_override_json = Column(Text, nullable=True)
    extraction_override_source_version = Column(Text, nullable=True)
    extraction_corrected_at = Column(Text, nullable=True)
    extraction_provider = Column(Text, nullable=True)
    extraction_model = Column(Text, nullable=True)
    extraction_anchor_at = Column(Text, nullable=True)
    extraction_timezone = Column(Text, nullable=True)


class ExtractedMentionRecord(Base):
    """Search index of source mentions, not a global person-identity directory."""
    __tablename__ = "extracted_mentions"
    __table_args__ = (
        UniqueConstraint("item_id", "mention_key", name="uq_extracted_mention_source"),
        Index("ix_extracted_mentions_owner_name", "owner_user_id", "kind", "normalized_name"),
    )
    id = Column(Integer, primary_key=True)
    item_id = Column(Integer, ForeignKey("inbox_items.id", ondelete="CASCADE"), nullable=False, index=True)
    owner_user_id = Column(Integer, ForeignKey("users.id", ondelete="CASCADE"), nullable=False)
    source_version = Column(Text, nullable=False)
    mention_key = Column(Text, nullable=False)
    kind = Column(Text, nullable=False)
    name = Column(Text, nullable=False)
    normalized_name = Column(Text, nullable=False)
    canonical_key = Column(Text, nullable=True)
    evidence = Column(Text, nullable=False)


class EntityNodeRecord(Base):
    """Owner-scoped canonical or unresolved entity node across notes, tasks, topics, and events."""

    __tablename__ = "entity_nodes"
    __table_args__ = (
        Index("ix_entity_nodes_owner_type_name", "owner_user_id", "entity_type", "normalized_name"),
        Index(
            "uq_entity_nodes_owner_canonical",
            "owner_user_id",
            "canonical_key",
            unique=True,
            sqlite_where=text("canonical_key IS NOT NULL"),
        ),
        {"sqlite_autoincrement": True},
    )

    id = Column(Integer, primary_key=True, autoincrement=True)
    owner_user_id = Column(Integer, ForeignKey("users.id", ondelete="CASCADE"), nullable=False, index=True)
    entity_type = Column(Text, nullable=False)
    display_name = Column(Text, nullable=False)
    normalized_name = Column(Text, nullable=False)
    canonical_key = Column(Text, nullable=True)
    topic_id = Column(Integer, ForeignKey("topics.id", ondelete="SET NULL"), nullable=True)
    task_id = Column(Integer, ForeignKey("tasks.id", ondelete="SET NULL"), nullable=True)
    item_id = Column(Integer, ForeignKey("inbox_items.id", ondelete="SET NULL"), nullable=True)
    ambiguity_status = Column(Text, nullable=False, default="resolved", server_default="resolved")
    aliases_json = Column(Text, nullable=True)
    metadata_json = Column(Text, nullable=True)
    created_at = Column(Text, nullable=False)
    updated_at = Column(Text, nullable=False)


class RelationshipRecord(Base):
    """Typed, directional, provenance-grounded semantic relationship scoped to one owner."""

    __tablename__ = "semantic_relationships"
    __table_args__ = (
        UniqueConstraint("owner_user_id", "relation_key", name="uq_sem_rel_owner_key"),
        Index("ix_sem_rel_owner_status", "owner_user_id", "status", "is_stale"),
        Index("ix_sem_rel_owner_source_item", "owner_user_id", "source_item_id"),
        Index("ix_sem_rel_owner_entities", "owner_user_id", "source_entity_id", "target_entity_id"),
        Index("ix_sem_rel_owner_type", "owner_user_id", "relation_type"),
        {"sqlite_autoincrement": True},
    )

    id = Column(Integer, primary_key=True, autoincrement=True)
    owner_user_id = Column(Integer, ForeignKey("users.id", ondelete="CASCADE"), nullable=False, index=True)
    relation_key = Column(Text, nullable=False)
    relation_type = Column(Text, nullable=False)
    source_entity_id = Column(Integer, ForeignKey("entity_nodes.id", ondelete="SET NULL"), nullable=True)
    source_entity_type = Column(Text, nullable=False)
    source_label = Column(Text, nullable=False)
    target_entity_id = Column(Integer, ForeignKey("entity_nodes.id", ondelete="SET NULL"), nullable=True)
    target_entity_type = Column(Text, nullable=False)
    target_label = Column(Text, nullable=False)
    role = Column(Text, nullable=True)
    context_project_entity_id = Column(Integer, ForeignKey("entity_nodes.id", ondelete="SET NULL"), nullable=True)
    source_item_id = Column(Integer, ForeignKey("inbox_items.id", ondelete="SET NULL"), nullable=True)
    source_update_id = Column(Integer, ForeignKey("item_updates.id", ondelete="SET NULL"), nullable=True)
    target_item_id = Column(Integer, ForeignKey("inbox_items.id", ondelete="SET NULL"), nullable=True)
    source_task_id = Column(Integer, ForeignKey("tasks.id", ondelete="SET NULL"), nullable=True)
    target_task_id = Column(Integer, ForeignKey("tasks.id", ondelete="SET NULL"), nullable=True)
    source_version = Column(Text, nullable=True)
    evidence_excerpt = Column(Text, nullable=False, default="", server_default="")
    confidence = Column(Float, nullable=False, default=0.75, server_default="0.75")
    basis = Column(Text, nullable=False, default="explicit", server_default="explicit")
    extraction_method = Column(Text, nullable=False, default="rules", server_default="rules")
    provider = Column(Text, nullable=True)
    model = Column(Text, nullable=True)
    status = Column(Text, nullable=False, default="ACTIVE", server_default="ACTIVE")
    is_stale = Column(Integer, nullable=False, default=0, server_default="0")
    user_corrected = Column(Integer, nullable=False, default=0, server_default="0")
    user_confirmed = Column(Integer, nullable=False, default=0, server_default="0")
    dismissed = Column(Integer, nullable=False, default=0, server_default="0")
    superseded_by_id = Column(Integer, nullable=True)
    resolved_by_item_id = Column(Integer, nullable=True)
    created_at = Column(Text, nullable=False)
    updated_at = Column(Text, nullable=False)


class RelationshipHistoryRecord(Base):
    """Chronological lifecycle transitions for a semantic relationship."""

    __tablename__ = "relationship_history"
    __table_args__ = (
        Index("ix_rel_history_rel_created", "relationship_id", "created_at"),
        {"sqlite_autoincrement": True},
    )

    id = Column(Integer, primary_key=True, autoincrement=True)
    owner_user_id = Column(Integer, ForeignKey("users.id", ondelete="CASCADE"), nullable=False, index=True)
    relationship_id = Column(Integer, ForeignKey("semantic_relationships.id", ondelete="CASCADE"), nullable=False, index=True)
    previous_status = Column(Text, nullable=True)
    new_status = Column(Text, nullable=False)
    reason = Column(Text, nullable=False)
    triggered_by_item_id = Column(Integer, nullable=True)
    triggered_by_update_id = Column(Integer, nullable=True)
    evidence_excerpt = Column(Text, nullable=True)
    created_at = Column(Text, nullable=False)


class ItemVersionRecord(Base):
    """A previous text of a note. Owned through its parent item (no owner column)."""

    __tablename__ = "item_versions"
    __table_args__ = {"sqlite_autoincrement": True}

    id = Column(Integer, primary_key=True, autoincrement=True)
    item_id = Column(Integer, ForeignKey("inbox_items.id"), nullable=False, index=True)
    raw_text = Column(Text, nullable=False)
    created_at = Column(Text, nullable=False)


MAX_ITEM_VERSIONS = 30


class ItemUpdateRecord(Base):
    """Contextual note update, progress development, correction, or conflict resolution attached to an existing note."""

    __tablename__ = "item_updates"
    __table_args__ = {"sqlite_autoincrement": True}

    id = Column(Integer, primary_key=True, autoincrement=True)
    item_id = Column(
        Integer,
        ForeignKey("inbox_items.id", ondelete="CASCADE"),
        nullable=False,
        index=True,
    )
    owner_user_id = Column(
        Integer,
        ForeignKey("users.id", ondelete="CASCADE"),
        nullable=False,
        index=True,
    )
    content = Column(Text, nullable=False)
    update_type = Column(Text, nullable=False, default="update", server_default="update")
    supersedes_update_id = Column(Integer, nullable=True)
    metadata_json = Column(Text, nullable=True)
    created_at = Column(Text, nullable=False)
    updated_at = Column(Text, nullable=True)


class CaptureFingerprintRecord(Base):
    """Normalized structural fingerprints across text, URL, PDF, image, and voice captures."""

    __tablename__ = "capture_fingerprints"
    __table_args__ = (
        Index("ix_capture_fp_owner_canonical", "owner_user_id", "canonical_hash"),
        Index("ix_capture_fp_owner_exact", "owner_user_id", "exact_hash"),
        Index("ix_capture_fp_owner_url", "owner_user_id", "source_url_norm"),
        Index("ix_capture_fp_owner_file", "owner_user_id", "file_sha256"),
    )

    item_id = Column(
        Integer,
        ForeignKey("inbox_items.id", ondelete="CASCADE"),
        primary_key=True,
    )
    owner_user_id = Column(
        Integer,
        ForeignKey("users.id", ondelete="CASCADE"),
        nullable=False,
    )
    item_type = Column(Text, nullable=False)
    exact_hash = Column(Text, nullable=True)
    canonical_hash = Column(Text, nullable=True)
    source_url_norm = Column(Text, nullable=True)
    file_sha256 = Column(Text, nullable=True)
    normalized_preview = Column(Text, nullable=True)
    entity_keys_json = Column(Text, nullable=True)
    date_keys_json = Column(Text, nullable=True)
    quantity_keys_json = Column(Text, nullable=True)
    updated_at = Column(Text, nullable=False)


class CaptureAssessmentRecord(Base):
    """Owner-scoped audit trail of duplicate/update/correction/conflict assessments."""

    __tablename__ = "capture_assessments"
    __table_args__ = (
        Index("ix_capture_assess_owner_created", "owner_user_id", "created_at"),
        Index("ix_capture_assess_target_item", "target_item_id"),
        {"sqlite_autoincrement": True},
    )

    id = Column(Integer, primary_key=True, autoincrement=True)
    owner_user_id = Column(
        Integer,
        ForeignKey("users.id", ondelete="CASCADE"),
        nullable=False,
    )
    source_item_id = Column(
        Integer,
        ForeignKey("inbox_items.id", ondelete="SET NULL"),
        nullable=True,
    )
    target_item_id = Column(
        Integer,
        ForeignKey("inbox_items.id", ondelete="SET NULL"),
        nullable=True,
    )
    target_task_id = Column(
        Integer,
        ForeignKey("tasks.id", ondelete="SET NULL"),
        nullable=True,
    )
    update_id = Column(
        Integer,
        ForeignKey("item_updates.id", ondelete="SET NULL"),
        nullable=True,
    )
    input_hash = Column(Text, nullable=True)
    assessment_category = Column(Text, nullable=False)
    confidence = Column(Float, nullable=False, default=0.0, server_default="0.0")
    similarity_score = Column(Float, nullable=False, default=0.0, server_default="0.0")
    details_json = Column(Text, nullable=True)
    chosen_action = Column(Text, nullable=True)
    created_at = Column(Text, nullable=False)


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
        Index("ix_topics_owner_archived_name", "owner_user_id", "archived", "name"),
        {"sqlite_autoincrement": True},
    )

    id = Column(Integer, primary_key=True, autoincrement=True)
    name = Column(Text, nullable=False)
    description = Column(Text, nullable=True)
    owner_user_id = Column(Integer, ForeignKey("users.id"), nullable=True)
    created_at = Column(Text, nullable=False)
    updated_at = Column(Text, nullable=False)
    archived = Column(Integer, nullable=False, default=0)


class ItemInsightRecord(Base):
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
    source_content_hash = Column(Text, nullable=True)
    prompt_version = Column(Text, nullable=True)
    model_name = Column(Text, nullable=True)


class ItemRelationRecord(Base):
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
            "status IN ('open', 'completed', 'dismissed', 'proposed', 'declined')",
            name="ck_tasks_status",
        ),
        UniqueConstraint("dedup_key"),
        Index("ix_tasks_owner_status_due", "owner_user_id", "status", "due_on"),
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
    timing_anchor = Column(Text, nullable=True)
    timing_timezone = Column(Text, nullable=True)
    snoozed_until = Column(Text, nullable=True)
    reminder_at = Column(Text, nullable=True)
    status = Column(Text, nullable=False)
    dedup_key = Column(Text, nullable=False)
    owner_user_id = Column(Integer, ForeignKey("users.id"), nullable=True)
    created_at = Column(Text, nullable=False)
    updated_at = Column(Text, nullable=False)
    # Calendar scheduling (migration 0039): a task may span days and may have a time of day.
    due_end_on = Column(Text, nullable=True)
    start_time = Column(Text, nullable=True)
    end_time = Column(Text, nullable=True)
    category = Column(Text, nullable=True)
    description = Column(Text, nullable=True)


class FocusSessionRecord(Base):
    __tablename__ = "focus_sessions"
    __table_args__ = (
        CheckConstraint("status IN ('running', 'paused', 'completed', 'cancelled')", name="ck_focus_sessions_status"),
        CheckConstraint("planned_duration_seconds > 0", name="ck_focus_sessions_duration"),
        Index("uq_focus_sessions_one_active_owner", "owner_user_id", unique=True,
              sqlite_where=text("status IN ('running', 'paused')"),
              postgresql_where=text("status IN ('running', 'paused')")),
        {"sqlite_autoincrement": True},
    )
    id = Column(Integer, primary_key=True, autoincrement=True)
    owner_user_id = Column(Integer, ForeignKey("users.id", ondelete="CASCADE"), nullable=False)
    task_id = Column(Integer, ForeignKey("tasks.id", ondelete="SET NULL"), nullable=True)
    planned_duration_seconds = Column(Integer, nullable=False)
    elapsed_seconds = Column(Integer, nullable=False, default=0, server_default="0")
    status = Column(Text, nullable=False)
    segment_started_at = Column(Text, nullable=True)
    created_at = Column(Text, nullable=False)
    completed_at = Column(Text, nullable=True)


class ReminderDeliveryRecord(Base):
    __tablename__ = "reminder_deliveries"
    __table_args__ = (
        UniqueConstraint("task_id", "reminder_at", "channel", name="uq_reminder_delivery_once"),
        {"sqlite_autoincrement": True},
    )

    id = Column(Integer, primary_key=True, autoincrement=True)
    owner_user_id = Column(Integer, ForeignKey("users.id"), nullable=False)
    task_id = Column(Integer, ForeignKey("tasks.id", ondelete="CASCADE"), nullable=False)
    reminder_at = Column(Text, nullable=False)
    channel = Column(Text, nullable=False)
    status = Column(Text, nullable=False)
    attempts = Column(Integer, nullable=False, default=0, server_default="0")
    last_error = Column(Text, nullable=True)
    next_attempt_at = Column(Text, nullable=True)
    delivered_at = Column(Text, nullable=True)
    created_at = Column(Text, nullable=False)


class AiPayloadRecord(Base):
    __tablename__ = "ai_payload_log"
    __table_args__ = {"sqlite_autoincrement": True}

    id = Column(Integer, primary_key=True, autoincrement=True)
    owner_user_id = Column(Integer, ForeignKey("users.id"), nullable=False)
    feature = Column(Text, nullable=False)
    template = Column(Text, nullable=True)
    sent_at = Column(Text, nullable=False)
    chars = Column(Integer, nullable=False)
    items = Column(Integer, nullable=False, default=0)
    redactions = Column(Text, nullable=False)
    preview = Column(Text, nullable=True)


class RouteLogRecord(Base):
    __tablename__ = "route_log"
    __table_args__ = {"sqlite_autoincrement": True}

    id = Column(Integer, primary_key=True, autoincrement=True)
    owner_user_id = Column(Integer, ForeignKey("users.id"), nullable=False)
    route = Column(Text, nullable=False)
    intent = Column(Text, nullable=True)
    ms = Column(Integer, nullable=False)
    tokens = Column(Integer, nullable=False, default=0)
    cost_usd = Column(Text, nullable=False, default="0")
    created_at = Column(Text, nullable=False)


class ChatRecord(Base):
    """One Ask conversation. Its messages belong to it; both are private to their owner."""

    __tablename__ = "chats"
    __table_args__ = {"sqlite_autoincrement": True}

    id = Column(Integer, primary_key=True, autoincrement=True)
    owner_user_id = Column(Integer, ForeignKey("users.id"), nullable=False)
    title = Column(Text, nullable=False, default="")
    created_at = Column(Text, nullable=False)
    updated_at = Column(Text, nullable=False)


class ChatMessageRecord(Base):
    """What was said in a chat: the person's words, or the reply as it was shown (data_json),
    plus what became of a suggestion in it (outcome, such as "Added Call Rahul.")."""

    __tablename__ = "chat_messages"
    __table_args__ = (
        CheckConstraint("role IN ('user', 'assistant')", name="ck_chat_messages_role"),
        {"sqlite_autoincrement": True},
    )

    id = Column(Integer, primary_key=True, autoincrement=True)
    chat_id = Column(Integer, ForeignKey("chats.id", ondelete="CASCADE"), nullable=False)
    role = Column(Text, nullable=False)
    text = Column(Text, nullable=False)
    data_json = Column(Text, nullable=True)
    outcome = Column(Text, nullable=True)
    created_at = Column(Text, nullable=False)


class UserPreferenceRecord(Base):
    __tablename__ = "user_preferences"
    __table_args__ = (
        UniqueConstraint("owner_user_id", "pref_key", name="uq_user_preferences_owner_key"),
        {"sqlite_autoincrement": True},
    )

    id = Column(Integer, primary_key=True, autoincrement=True)
    owner_user_id = Column(Integer, ForeignKey("users.id"), nullable=False)
    pref_key = Column(Text, nullable=False)
    pref_value = Column(Text, nullable=False)
    label = Column(Text, nullable=False)
    source = Column(Text, nullable=False)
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


class IdempotencyRecord(Base):
    __tablename__ = "idempotency_records"
    __table_args__ = (
        UniqueConstraint("owner_user_id", "idempotency_key", name="uq_idempotency_owner_key"),
        {"sqlite_autoincrement": True},
    )

    id = Column(Integer, primary_key=True, autoincrement=True)
    owner_user_id = Column(Integer, ForeignKey("users.id", ondelete="CASCADE"), nullable=False, index=True)
    idempotency_key = Column(Text, nullable=False)
    request_path = Column(Text, nullable=False)
    request_hash = Column(Text, nullable=False)
    response_status = Column(Integer, nullable=False)
    response_body = Column(Text, nullable=False)
    created_at = Column(Text, nullable=False)
    expires_at = Column(Text, nullable=True)


class BackgroundJobRecord(Base):
    __tablename__ = "background_jobs"
    __table_args__ = (
        Index("ix_background_jobs_status_run_at", "status", "run_at"),
        Index("ix_background_jobs_priority_status_run_at", "status", "priority", "run_at"),
        {"sqlite_autoincrement": True},
    )

    id = Column(Integer, primary_key=True, autoincrement=True)
    owner_user_id = Column(Integer, ForeignKey("users.id", ondelete="CASCADE"), nullable=True, index=True)
    job_type = Column(Text, nullable=False, index=True)
    payload_json = Column(Text, nullable=False)
    status = Column(Text, nullable=False, default="pending", server_default="pending", index=True)
    priority = Column(Integer, nullable=False, default=50, server_default="50")
    batch_id = Column(Text, nullable=True, index=True)
    attempts = Column(Integer, nullable=False, default=0, server_default="0")
    max_attempts = Column(Integer, nullable=False, default=3, server_default="3")
    last_error = Column(Text, nullable=True)
    idempotency_key = Column(Text, nullable=True)
    run_at = Column(Text, nullable=False)
    queue_wait_ms = Column(Float, nullable=True)
    locked_at = Column(Text, nullable=True)
    locked_by = Column(Text, nullable=True)
    created_at = Column(Text, nullable=False)
    completed_at = Column(Text, nullable=True)


class AiUsageTelemetryRecord(Base):
    __tablename__ = "ai_usage_telemetry"
    __table_args__ = (
        Index("ix_ai_usage_telemetry_owner_created", "owner_user_id", "created_at"),
        {"sqlite_autoincrement": True},
    )

    id = Column(Integer, primary_key=True, autoincrement=True)
    owner_user_id = Column(Integer, ForeignKey("users.id", ondelete="SET NULL"), nullable=True, index=True)
    request_id = Column(Text, nullable=True, index=True)
    operation = Column(Text, nullable=False)
    feature = Column(Text, nullable=True, index=True)
    decision_route = Column(Text, nullable=True)
    request_type = Column(Text, nullable=True)
    provider = Column(Text, nullable=False)
    model_name = Column(Text, nullable=False)
    prompt_version = Column(Text, nullable=True)
    input_tokens = Column(Integer, nullable=False, default=0, server_default="0")
    output_tokens = Column(Integer, nullable=False, default=0, server_default="0")
    cached_tokens = Column(Integer, nullable=False, default=0, server_default="0")
    total_tokens = Column(Integer, nullable=False, default=0, server_default="0")
    budget_allocated = Column(Integer, nullable=True)
    budget_trimmed = Column(Integer, nullable=False, default=0, server_default="0")
    token_source = Column(Text, nullable=True)
    cache_hit = Column(Integer, nullable=False, default=0, server_default="0")
    queue_wait_ms = Column(Float, nullable=True)
    retry_count = Column(Integer, nullable=False, default=0, server_default="0")
    latency_ms = Column(Float, nullable=False, default=0.0, server_default="0.0")
    estimated_cost_usd = Column(Float, nullable=False, default=0.0, server_default="0.0")
    status = Column(Text, nullable=False, default="success", server_default="success")
    error_code = Column(Text, nullable=True)
    error_message = Column(Text, nullable=True)
    fallback_used = Column(Integer, nullable=False, default=0, server_default="0")
    created_at = Column(Text, nullable=False)


class AiCacheRecord(Base):
    __tablename__ = "ai_cache"
    __table_args__ = (
        UniqueConstraint("owner_user_id", "feature", "cache_key", name="uq_ai_cache_owner_feature_key"),
        Index("ix_ai_cache_lookup", "owner_user_id", "feature", "cache_key", "invalidated_at"),
        {"sqlite_autoincrement": True},
    )

    id = Column(Integer, primary_key=True, autoincrement=True)
    owner_user_id = Column(Integer, ForeignKey("users.id", ondelete="CASCADE"), nullable=False, index=True)
    feature = Column(Text, nullable=False)
    cache_key = Column(Text, nullable=False)
    source_version = Column(Text, nullable=True)
    model_name = Column(Text, nullable=False)
    prompt_version = Column(Text, nullable=False)
    request_type = Column(Text, nullable=True)
    response_json = Column(Text, nullable=False)
    hit_count = Column(Integer, nullable=False, default=0, server_default="0")
    ttl_seconds = Column(Integer, nullable=False, default=86400, server_default="86400")
    expires_at = Column(Text, nullable=True)
    created_at = Column(Text, nullable=False)
    last_hit_at = Column(Text, nullable=True)
    invalidated_at = Column(Text, nullable=True)


class ChatSummaryRecord(Base):
    __tablename__ = "chat_summaries"
    __table_args__ = {"sqlite_autoincrement": True}

    id = Column(Integer, primary_key=True, autoincrement=True)
    chat_id = Column(Integer, ForeignKey("chats.id", ondelete="CASCADE"), nullable=False, unique=True)
    owner_user_id = Column(Integer, ForeignKey("users.id", ondelete="CASCADE"), nullable=False, index=True)
    summarized_up_to_msg_id = Column(Integer, nullable=False, default=0, server_default="0")
    summary_text = Column(Text, nullable=False, default="", server_default="")
    structured_state_json = Column(Text, nullable=False, default="{}", server_default="{}")
    turn_count = Column(Integer, nullable=False, default=0, server_default="0")
    source_version = Column(Text, nullable=True)
    created_at = Column(Text, nullable=False)
    updated_at = Column(Text, nullable=False)


class AiQuotaPolicyRecord(Base):
    __tablename__ = "ai_quota_policies"
    __table_args__ = {"sqlite_autoincrement": True}

    id = Column(Integer, primary_key=True, autoincrement=True)
    owner_user_id = Column(Integer, ForeignKey("users.id", ondelete="CASCADE"), nullable=True, unique=True)
    daily_call_limit = Column(Integer, nullable=True)
    daily_input_token_limit = Column(Integer, nullable=True)
    daily_output_token_limit = Column(Integer, nullable=True)
    monthly_token_limit = Column(Integer, nullable=True)
    monthly_cost_limit_usd = Column(Float, nullable=True)
    per_feature_limits_json = Column(Text, nullable=True)
    enabled = Column(Integer, nullable=False, default=1, server_default="1")
    created_at = Column(Text, nullable=False)
    updated_at = Column(Text, nullable=False)


class AiBatchJobRecord(Base):
    __tablename__ = "ai_batch_jobs"
    __table_args__ = (
        Index("ix_ai_batch_jobs_owner_status", "owner_user_id", "status"),
        {"sqlite_autoincrement": True},
    )

    id = Column(Integer, primary_key=True, autoincrement=True)
    batch_id = Column(Text, nullable=False, unique=True)
    owner_user_id = Column(Integer, ForeignKey("users.id", ondelete="CASCADE"), nullable=False, index=True)
    batch_type = Column(Text, nullable=False)
    status = Column(Text, nullable=False, default="pending", server_default="pending")
    priority = Column(Integer, nullable=False, default=80, server_default="80")
    total_items = Column(Integer, nullable=False, default=0, server_default="0")
    processed_items = Column(Integer, nullable=False, default=0, server_default="0")
    succeeded_items = Column(Integer, nullable=False, default=0, server_default="0")
    skipped_items = Column(Integer, nullable=False, default=0, server_default="0")
    failed_items = Column(Integer, nullable=False, default=0, server_default="0")
    cancel_requested = Column(Integer, nullable=False, default=0, server_default="0")
    options_json = Column(Text, nullable=True)
    cursor_json = Column(Text, nullable=True)
    last_error = Column(Text, nullable=True)
    created_at = Column(Text, nullable=False)
    updated_at = Column(Text, nullable=False)
    completed_at = Column(Text, nullable=True)


class PersonalFactRecord(Base):
    __tablename__ = "personal_facts"
    __table_args__ = (
        Index("ix_personal_facts_owner_key", "owner_user_id", "fact_key"),
        {"sqlite_autoincrement": True},
    )

    id = Column(Integer, primary_key=True, autoincrement=True)
    owner_user_id = Column(Integer, ForeignKey("users.id", ondelete="CASCADE"), nullable=False, index=True)
    source_item_id = Column(Integer, ForeignKey("inbox_items.id", ondelete="CASCADE"), nullable=False, index=True)
    fact_key = Column(Text, nullable=False, index=True)
    fact_value = Column(Text, nullable=False)
    source_excerpt = Column(Text, nullable=True)
    source_version = Column(Integer, nullable=False, default=1, server_default="1")
    confidence = Column(Text, nullable=False, default="medium", server_default="medium")
    verification_status = Column(Text, nullable=False, default="inferred", server_default="inferred")
    extracted_at = Column(Text, nullable=False)
    updated_at = Column(Text, nullable=False)


class ActionApprovalRecord(Base):
    __tablename__ = "action_approvals"
    __table_args__ = {"sqlite_autoincrement": True}

    id = Column(Integer, primary_key=True, autoincrement=True)
    owner_user_id = Column(Integer, ForeignKey("users.id", ondelete="CASCADE"), nullable=False, index=True)
    action_type = Column(Text, nullable=False)
    action_payload = Column(Text, nullable=False)
    approval_token = Column(Text, nullable=False, unique=True)
    status = Column(Text, nullable=False, default="pending", server_default="pending")
    expires_at = Column(Text, nullable=False)
    created_at = Column(Text, nullable=False)
    executed_at = Column(Text, nullable=True)


DEFAULT_TOPIC_NAMES = (
    "Work",
    "Money & Admin",
    "Learning",
    "Shopping & Errands",
    "Health",
    "Food & Cooking",
    "Travel",
    "Ideas",
    "People",
    "Personal / Reference",
)


def set_current_owner_id(owner_user_id: Optional[int]) -> None:
    _current_owner_id.set(owner_user_id)


def get_current_owner_id() -> Optional[int]:
    return _current_owner_id.get()


def _user_to_dict(user: UserRecord) -> dict:
    return {
        "id": user.id,
        "email": user.email,
        "display_name": user.display_name,
        "auth_provider": user.auth_provider,
        "created_at": user.created_at,
    }


def get_user_by_id(user_id: int) -> Optional[dict]:
    with SessionLocal() as session:
        user = session.get(UserRecord, user_id)
        return _user_to_dict(user) if user else None


def set_display_name(user_id: int, name: str) -> Optional[dict]:
    """The name the person goes by in the app (the Ask greeting). Only their own record."""
    with SessionLocal() as session:
        user = session.get(UserRecord, user_id)
        if user is None:
            return None
        user.display_name = name
        session.commit()
        return _user_to_dict(user)


def get_user_by_email(email: str) -> Optional[dict]:
    with SessionLocal() as session:
        user = session.scalar(
            select(UserRecord).where(UserRecord.email == email.strip().lower())
        )
        return _user_to_dict(user) if user else None


def get_password_hash_by_email(email: str) -> Optional[tuple[dict, str]]:
    """Return (user, password_hash) for a password account, else None."""
    with SessionLocal() as session:
        user = session.scalar(
            select(UserRecord).where(UserRecord.email == email.strip().lower())
        )
        if user is None or not user.password_hash:
            return None
        return _user_to_dict(user), user.password_hash


def create_password_user(
    *,
    email: str,
    display_name: str,
    password_hash: str,
) -> Optional[dict]:
    """Create a password account. Returns None if the email is already taken."""
    cleaned = email.strip().lower()
    with SessionLocal() as session:
        if session.scalar(select(UserRecord).where(UserRecord.email == cleaned)):
            return None
        user = UserRecord(
            email=cleaned,
            display_name=display_name.strip() or cleaned.split("@", 1)[0],
            auth_provider="password",
            created_at=datetime.now(timezone.utc).isoformat(),
            password_hash=password_hash,
        )
        session.add(user)
        try:
            session.commit()
        except IntegrityError:
            session.rollback()
            return None
        return _user_to_dict(user)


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
                created_at=datetime.now(timezone.utc).isoformat(),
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


def require_owner_id() -> int:
    """Return the bound owner. Never falls back to Local Owner.

    Only the HTTP middleware decides when Local Owner applies (local mode with
    no session). Everywhere else, a missing owner fails closed.
    """
    owner = get_current_owner_id()
    if owner is None:
        raise OwnerRequiredError("Authentication required.")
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
    now = datetime.now(timezone.utc).isoformat()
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


def schema_problem() -> Optional[str]:
    """Return a plain-language message when the database has not been brought up
    to the latest Alembic revision, or None when it is fine (or cannot be checked).
    Skipped when tables are auto-created for isolated tests."""
    if AUTO_CREATE_TABLES or os.getenv("LIFE_INBOX_AUTO_CREATE_TABLES") in {"1", "true", "yes"}:
        return None
    try:
        from pathlib import Path

        from alembic.config import Config
        from alembic.script import ScriptDirectory
        from sqlalchemy import inspect as sa_inspect
        from sqlalchemy import text as sa_text

        root = Path(__file__).resolve().parent.parent
        head = ScriptDirectory.from_config(Config(str(root / "alembic.ini"))).get_current_head()
        with engine.connect() as connection:
            tables = set(sa_inspect(connection).get_table_names())
            current = None
            if "alembic_version" in tables:
                current = connection.execute(sa_text("SELECT version_num FROM alembic_version")).scalar()
    except Exception:
        return None
    if current == head:
        return None
    return (
        "The database is out of date"
        f" (it is at {current or 'no revision'}, the app expects {head}). "
        "Stop the app, run: python -m alembic upgrade head   then start it again."
    )


def init_db():
    """Prepare the DB connection.

    Alembic owns schema evolution. Table auto-creation is opt-in for isolated
    automated tests via LIFE_INBOX_AUTO_CREATE_TABLES=1.
    """
    if AUTO_CREATE_TABLES or os.getenv("LIFE_INBOX_AUTO_CREATE_TABLES") in {"1", "true", "yes"}:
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
    row = {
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
        "pinned": bool(item.pinned),
        "is_parked": bool(item.is_parked),
        "parked_at": item.parked_at,
        "owner_user_id": item.owner_user_id,
        "content_hash": getattr(item, "content_hash", None),
        "allow_duplicate": getattr(item, "allow_duplicate", 0),
        "created_at": item.created_at,
        "updated_at": item.updated_at,
    }
    if item.outdated_by_item_id:
        row["outdated"] = {"by_item_id": item.outdated_by_item_id, "at": item.outdated_at, "by_text": None}
        session = object_session(item)
        newer = session.get(InboxItemRecord, item.outdated_by_item_id) if session is not None else None
        if newer is not None and newer.owner_user_id == item.owner_user_id:
            text = " ".join((newer.title or newer.raw_text or "").split())
            row["outdated"]["by_text"] = text[:80] + ("…" if len(text) > 80 else "")
    if item.capture_meta:
        try:
            row["capture_meta"] = json.loads(item.capture_meta)
        except ValueError:
            pass
    row["updates"] = []
    session = object_session(item)
    if session is not None and getattr(item, "id", None):
        try:
            update_rows = session.scalars(
                select(ItemUpdateRecord)
                .where(ItemUpdateRecord.item_id == item.id)
                .order_by(ItemUpdateRecord.created_at.asc(), ItemUpdateRecord.id.asc())
            ).all()
            row["updates"] = [_serialize_item_update(u) for u in update_rows]
        except Exception:
            row["updates"] = []
    from app.services.classification import classification_view
    from app.services.extraction import view as extraction_view
    from app.services.relationships import summarize_item_relationships
    understanding = session.get(CaptureClassificationRecord, item.id) if session is not None else None
    row["classification"] = classification_view(session, item, row.get("updates", []), understanding) if understanding is not None else None
    row["extraction"] = extraction_view(session, item, row.get("updates", []), understanding) if understanding is not None else None
    if session is not None and getattr(item, "id", None):
        rel_summary = summarize_item_relationships(session, item.owner_user_id, item.id)
        if rel_summary:
            row["relationships"] = rel_summary
    return row


def _serialize_item_update(update_rec: ItemUpdateRecord) -> dict:
    meta = None
    if getattr(update_rec, "metadata_json", None):
        try:
            meta = json.loads(update_rec.metadata_json)
        except Exception:
            meta = None
    return {
        "id": update_rec.id,
        "item_id": update_rec.item_id,
        "owner_user_id": update_rec.owner_user_id,
        "content": update_rec.content,
        "update_type": update_rec.update_type,
        "supersedes_update_id": getattr(update_rec, "supersedes_update_id", None),
        "metadata": meta,
        "created_at": update_rec.created_at,
        "updated_at": update_rec.updated_at,
    }


def _upsert_capture_fingerprint(
    session,
    item: InboxItemRecord,
    *,
    file_sha256: Optional[str] = None,
) -> None:
    """Populate or refresh capture_fingerprints for duplicate, URL, file, and entity matching."""
    if item is None or getattr(item, "id", None) is None or getattr(item, "owner_user_id", None) is None:
        return
    try:
        from app.services.duplicate import (
            compute_normalized_hash,
            extract_semantic_signals,
            normalize_text_for_hash,
            normalize_url_for_dedup,
        )

        effective_text = (item.extracted_text or item.raw_text or "").strip()
        if item.item_type == IMAGE_ITEM_TYPE and item.raw_text and "[AI description" in item.raw_text:
            effective_text = (item.extracted_text or item.raw_text.split("[AI description")[0]).strip()
        if item.title and item.item_type == URL_ITEM_TYPE and item.title.lower() not in effective_text.lower():
            signal_text = f"{item.title}\n{effective_text}".strip()
        else:
            signal_text = effective_text

        exact_h = compute_normalized_hash(effective_text, exact_only=True) or None
        canon_h = compute_normalized_hash(effective_text, exact_only=False) or None
        canon_norm = normalize_text_for_hash(effective_text)
        url_norm = normalize_url_for_dedup(item.source_url)
        sig = extract_semantic_signals(signal_text) if signal_text else None
        now_iso = item.updated_at or item.created_at or datetime.now(timezone.utc).isoformat()

        fp = session.get(CaptureFingerprintRecord, item.id)
        if fp is None:
            fp = CaptureFingerprintRecord(
                item_id=item.id,
                owner_user_id=item.owner_user_id,
                item_type=item.item_type or TEXT_ITEM_TYPE,
                updated_at=now_iso,
            )
            session.add(fp)
        fp.owner_user_id = item.owner_user_id
        fp.item_type = item.item_type or TEXT_ITEM_TYPE
        fp.exact_hash = exact_h
        fp.canonical_hash = canon_h
        fp.source_url_norm = url_norm
        if file_sha256 is not None:
            fp.file_sha256 = file_sha256
        fp.normalized_preview = canon_norm[:300] if canon_norm else None
        fp.entity_keys_json = json.dumps(sorted(sig.entities) if sig else [], ensure_ascii=False)
        fp.date_keys_json = json.dumps(sorted((sig.iso_dates | sig.weekdays) if sig else set()), ensure_ascii=False)
        fp.quantity_keys_json = json.dumps(
            [f"{val}:{unit}:{ctx}" for val, unit, ctx in (sig.quantities if sig else [])],
            ensure_ascii=False,
        )
        fp.updated_at = now_iso
    except Exception:
        pass


def record_capture_assessment(
    assessment_category: str,
    *,
    confidence: float = 0.0,
    similarity_score: float = 0.0,
    source_item_id: Optional[int] = None,
    target_item_id: Optional[int] = None,
    target_task_id: Optional[int] = None,
    update_id: Optional[int] = None,
    input_hash: Optional[str] = None,
    details: Optional[dict] = None,
    chosen_action: Optional[str] = None,
) -> Optional[dict]:
    """Persist an owner-scoped audit record of a duplicate/update/correction/conflict assessment."""
    owner_id = require_owner_id()
    now_iso = datetime.now(timezone.utc).isoformat()
    with SessionLocal() as session:
        rec = CaptureAssessmentRecord(
            owner_user_id=owner_id,
            source_item_id=source_item_id,
            target_item_id=target_item_id,
            target_task_id=target_task_id,
            update_id=update_id,
            input_hash=input_hash,
            assessment_category=assessment_category,
            confidence=float(confidence or 0.0),
            similarity_score=float(similarity_score or 0.0),
            details_json=json.dumps(details, ensure_ascii=False) if details is not None else None,
            chosen_action=chosen_action,
            created_at=now_iso,
        )
        session.add(rec)
        session.commit()
        session.refresh(rec)
        return {
            "id": rec.id,
            "owner_user_id": rec.owner_user_id,
            "source_item_id": rec.source_item_id,
            "target_item_id": rec.target_item_id,
            "target_task_id": rec.target_task_id,
            "update_id": rec.update_id,
            "assessment_category": rec.assessment_category,
            "confidence": rec.confidence,
            "similarity_score": rec.similarity_score,
            "chosen_action": rec.chosen_action,
            "created_at": rec.created_at,
        }


def list_recent_assessments(limit: int = 20) -> list[dict]:
    """Return recent capture duplicate/update/conflict assessments for the current owner only."""
    owner_id = require_owner_id()
    safe_limit = max(1, min(int(limit), 100))
    with SessionLocal() as session:
        rows = session.scalars(
            select(CaptureAssessmentRecord)
            .where(CaptureAssessmentRecord.owner_user_id == owner_id)
            .order_by(CaptureAssessmentRecord.id.desc())
            .limit(safe_limit)
        ).all()
        out = []
        for r in rows:
            details = None
            if r.details_json:
                try:
                    details = json.loads(r.details_json)
                except Exception:
                    details = None
            out.append(
                {
                    "id": r.id,
                    "source_item_id": r.source_item_id,
                    "target_item_id": r.target_item_id,
                    "target_task_id": r.target_task_id,
                    "update_id": r.update_id,
                    "assessment_category": r.assessment_category,
                    "confidence": r.confidence,
                    "similarity_score": r.similarity_score,
                    "details": details,
                    "chosen_action": r.chosen_action,
                    "created_at": r.created_at,
                }
            )
        return out


def find_item_by_file_sha256(file_sha256: str) -> Optional[dict]:
    """Find an existing item owned by the current user whose uploaded file matches file_sha256."""
    owner_id = require_owner_id()
    digest = (file_sha256 or "").strip().lower()
    if not digest:
        return None
    with SessionLocal() as session:
        fp = session.scalar(
            select(CaptureFingerprintRecord)
            .where(
                CaptureFingerprintRecord.owner_user_id == owner_id,
                CaptureFingerprintRecord.file_sha256 == digest,
            )
            .order_by(CaptureFingerprintRecord.item_id.desc())
        )
        if fp is None:
            return None
        item = _owned_item(session, fp.item_id, owner_id)
        return _item_to_dict(item) if item is not None else None


def find_item_by_normalized_url(url: str) -> Optional[dict]:
    """Find an existing URL item owned by the current user with the same normalized URL."""
    owner_id = require_owner_id()
    from app.services.duplicate import normalize_url_for_dedup

    url_norm = normalize_url_for_dedup(url)
    if not url_norm:
        return None
    with SessionLocal() as session:
        fp = session.scalar(
            select(CaptureFingerprintRecord)
            .where(
                CaptureFingerprintRecord.owner_user_id == owner_id,
                CaptureFingerprintRecord.source_url_norm == url_norm,
            )
            .order_by(CaptureFingerprintRecord.item_id.desc())
        )
        if fp is not None:
            item = _owned_item(session, fp.item_id, owner_id)
            if item is not None:
                return _item_to_dict(item)
        # Fallback if a legacy item wasn't in capture_fingerprints yet
        candidates = session.scalars(
            select(InboxItemRecord)
            .where(
                InboxItemRecord.owner_user_id == owner_id,
                InboxItemRecord.item_type == URL_ITEM_TYPE,
                InboxItemRecord.source_url.is_not(None),
            )
            .order_by(InboxItemRecord.id.desc())
        ).all()
        for item in candidates:
            if normalize_url_for_dedup(item.source_url) == url_norm:
                return _item_to_dict(item)
        return None


def set_item_file_sha256(item_id: int, file_sha256: Optional[str]) -> None:
    """Attach the SHA-256 digest of an uploaded binary to its CaptureFingerprintRecord."""
    owner_id = require_owner_id()
    digest = (file_sha256 or "").strip().lower() or None
    if not digest:
        return
    with SessionLocal() as session:
        item = _owned_item(session, item_id, owner_id)
        if item is None:
            return
        _upsert_capture_fingerprint(session, item, file_sha256=digest)
        session.commit()


def _sync_relationships_safely(session, item) -> None:
    """Keep the user's primary save atomic while syncing semantic relationships."""
    if item is None or getattr(item, "id", None) is None:
        return
    try:
        from app.services.relationships import sync_item_relationships

        with session.begin_nested():
            sync_item_relationships(session, item)
    except Exception:
        pass


def _mark_cancelled_plan(session, new_item: InboxItemRecord) -> None:
    """If this note cancels an older plan, mark that plan outdated (undo with "It's back on")."""
    from app.attention.contradiction import cancels, find_cancelled

    text = new_item.raw_text or ""
    if not cancels(text):
        return
    older = session.scalars(
        select(InboxItemRecord).where(
            InboxItemRecord.owner_user_id == new_item.owner_user_id,
            InboxItemRecord.id != new_item.id,
            InboxItemRecord.created_at <= new_item.created_at,
            InboxItemRecord.outdated_by_item_id.is_(None),
        )
    ).all()
    candidates = [
        {"id": o.id, "text": " ".join(p for p in (o.title, o.raw_text, o.extracted_text) if p)}
        for o in older
        if not cancels(o.raw_text or "")
    ]
    hit = find_cancelled(text, candidates)
    if hit is None:
        return
    target = session.get(InboxItemRecord, hit["id"])
    target.outdated_by_item_id = new_item.id
    target.outdated_at = datetime.now(timezone.utc).isoformat()


def clear_item_outdated(item_id: int) -> Optional[dict]:
    """The person says the plan is back on: their word beats the automatic mark."""
    owner_id = require_owner_id()
    with SessionLocal() as session:
        item = _owned_item(session, item_id, owner_id)
        if item is None:
            return None
        item.outdated_by_item_id = None
        item.outdated_at = None
        session.commit()
        return _item_to_dict(item)


def outdated_item_ids() -> set[int]:
    owner_id = require_owner_id()
    with SessionLocal() as session:
        return set(
            session.scalars(
                select(InboxItemRecord.id).where(
                    InboxItemRecord.owner_user_id == owner_id,
                    InboxItemRecord.outdated_by_item_id.is_not(None),
                )
            ).all()
        )


def set_item_pinned(item_id: int, pinned: bool) -> Optional[dict]:
    """Pin or unpin one of the current owner's items. Pinning is a view choice,
    so it does not touch updated_at."""
    owner_id = require_owner_id()
    with SessionLocal() as session:
        item = _owned_item(session, item_id, owner_id)
        if item is None:
            return None
        item.pinned = 1 if pinned else 0
        session.commit()
        return _item_to_dict(item)


def set_item_parked(item_id: int, parked: bool) -> Optional[dict]:
    owner_id = require_owner_id()
    with SessionLocal() as session:
        item = _owned_item(session, item_id, owner_id)
        if item is None:
            return None
        if parked and not item.is_parked:
            item.is_parked = 1
            item.parked_at = datetime.now(timezone.utc).isoformat()
        elif not parked:
            item.is_parked = 0
            item.parked_at = None
        session.commit()
        return _item_to_dict(item)


def list_parked_items(search: str | None = None, limit: int = 100) -> list[dict]:
    owner_id = require_owner_id()
    with SessionLocal() as session:
        statement = select(InboxItemRecord).where(
            InboxItemRecord.owner_user_id == owner_id,
            InboxItemRecord.is_parked == 1,
        )
        if search and search.strip():
            statement = statement.where(_text_contains(search.strip()))
        rows = session.scalars(statement.order_by(InboxItemRecord.parked_at.desc(), InboxItemRecord.id.desc()).limit(limit)).all()
        result = [_item_to_dict(item) for item in rows]
        for row in result:
            insight = session.get(ItemInsightRecord, row["id"])
            topic_id = insight.user_topic_id if insight and insight.user_topic_id is not None else (insight.topic_id if insight else None)
            topic = session.get(TopicRecord, topic_id) if topic_id else None
            row["topic"] = topic.name if topic and topic.owner_user_id == owner_id and not topic.archived else None
        return result


def parking_overview() -> dict:
    owner_id = require_owner_id()
    with SessionLocal() as session:
        count = session.scalar(select(func.count(InboxItemRecord.id)).where(
            InboxItemRecord.owner_user_id == owner_id, InboxItemRecord.is_parked == 1,
        )) or 0
    return {"count": count, "items": list_parked_items(limit=3)}


def home_dashboard_summary(target_date: Optional[str] = None) -> dict:
    """Return only the small, owner-scoped data needed by Home's secondary widgets."""
    owner_id = require_owner_id()
    from app.attention.dates import configured_timezone

    local_day = None
    start_utc = end_utc = None
    if target_date:
        try:
            local_day = date.fromisoformat(target_date)
        except (ValueError, TypeError):
            local_day = None
    if local_day:
        tz = configured_timezone()
        start_utc = datetime.combine(local_day, datetime.min.time(), tz).astimezone(timezone.utc).isoformat()
        end_utc = datetime.combine(local_day + timedelta(days=1), datetime.min.time(), tz).astimezone(timezone.utc).isoformat()

    with SessionLocal() as session:
        ensure_default_topics(session, owner_user_id=owner_id)
        session.commit()
        item_count = session.scalar(
            select(func.count(InboxItemRecord.id)).where(InboxItemRecord.owner_user_id == owner_id)
        ) or 0
        item_filter = [InboxItemRecord.owner_user_id == owner_id]
        if start_utc and end_utc:
            item_filter.extend((InboxItemRecord.created_at >= start_utc, InboxItemRecord.created_at < end_utc))
        recent_rows = session.execute(
            select(
                InboxItemRecord.id, InboxItemRecord.item_type, InboxItemRecord.title,
                InboxItemRecord.raw_text, InboxItemRecord.created_at,
            ).where(*item_filter).order_by(InboxItemRecord.created_at.desc(), InboxItemRecord.id.desc()).limit(5)
        ).all()
        topics = session.execute(
            select(TopicRecord.id, TopicRecord.name)
            .where(TopicRecord.owner_user_id == owner_id, TopicRecord.archived == 0)
            .order_by(TopicRecord.name.asc()).limit(6)
        ).all()

        def insight_preview(*conditions):
            row = session.execute(
                select(ItemInsightRecord, InboxItemRecord)
                .join(InboxItemRecord, InboxItemRecord.id == ItemInsightRecord.item_id)
                .where(InboxItemRecord.owner_user_id == owner_id, *conditions)
                .order_by(InboxItemRecord.id.desc()).limit(1)
            ).first()
            if row is None:
                return []
            insight, item = row
            return [{
                "id": item.id,
                "effective_title": insight.user_title or insight.concise_title or item.title or item.raw_text,
                "title": item.title,
                "raw_text": item.raw_text,
                "rationale": insight.rationale,
                "reason": "Marked for review" if insight.needs_review else None,
            }]

        high_priority = insight_preview(func.coalesce(ItemInsightRecord.user_priority, ItemInsightRecord.priority) == "High")
        needs_review = insight_preview(ItemInsightRecord.needs_review == 1)
        result = {
            "item_count": int(item_count),
            "recently_captured": [dict(row._mapping) for row in recent_rows],
            "topics": [{"id": row.id, "name": row.name} for row in topics],
            "high_priority": high_priority,
            "needs_review": needs_review,
        }
        if local_day and start_utc and end_utc:
            common = [TaskRecord.owner_user_id == owner_id]
            due = [*common, TaskRecord.due_on == local_day.isoformat()]
            completed_window = [*common, TaskRecord.status == TASK_COMPLETED,
                                TaskRecord.updated_at >= start_utc, TaskRecord.updated_at < end_utc]
            captured_count = session.scalar(select(func.count(InboxItemRecord.id)).where(*item_filter)) or 0
            due_count = session.scalar(select(func.count(TaskRecord.id)).where(*due)) or 0
            pending_count = session.scalar(select(func.count(TaskRecord.id)).where(*due, TaskRecord.status == TASK_OPEN)) or 0
            completed_due_count = session.scalar(select(func.count(TaskRecord.id)).where(*due, TaskRecord.status == TASK_COMPLETED)) or 0
            completed_on_date_count = session.scalar(select(func.count(TaskRecord.id)).where(*completed_window)) or 0
            overdue_count = session.scalar(select(func.count(TaskRecord.id)).where(
                *common, TaskRecord.status == TASK_OPEN, TaskRecord.due_on.is_not(None), TaskRecord.due_on < local_day.isoformat()
            )) or 0
            result["date_focus"] = {
                "formatted_date": local_day.strftime("%A, %B %d, %Y"),
                "tasks_due_count": int(due_count), "tasks_pending_count": int(pending_count),
                "tasks_completed_due_count": int(completed_due_count),
                "tasks_completed_on_date_count": int(completed_on_date_count),
                "overdue_count": int(overdue_count), "captured_count": int(captured_count),
                "captured_on_date": [dict(row._mapping) for row in recent_rows],
            }
        return result


def list_home_tasks() -> list[dict]:
    """Small task projection for Home, with source IDs loaded in one bounded query."""
    owner_id = require_owner_id()
    with SessionLocal() as session:
        tasks = session.scalars(
            select(TaskRecord).where(
                TaskRecord.owner_user_id == owner_id,
            ).order_by(TaskRecord.id.asc())
        ).all()
        if not tasks:
            return []
        task_ids = [task.id for task in tasks]
        source_map: dict[int, list[int]] = {task_id: [] for task_id in task_ids}
        for task_id, item_id in session.execute(
            select(TaskSourceItemRecord.task_id, TaskSourceItemRecord.item_id)
            .where(TaskSourceItemRecord.task_id.in_(task_ids))
            .order_by(TaskSourceItemRecord.task_id, TaskSourceItemRecord.item_id)
        ).all():
            source_map[task_id].append(item_id)
        result = []
        for task in tasks:
            _ensure_task_due_fields(task)
            result.append({
                "id": task.id, "text": task.text, "priority": task.priority,
                "timing_text": task.timing_text, "timing_confirmed": bool(task.timing_confirmed),
                "due_on": task.due_on, "due_confidence": task.due_confidence,
                "snoozed_until": task.snoozed_until, "status": task.status,
                "source_item_ids": source_map[task.id], "created_at": task.created_at,
                "updated_at": task.updated_at,
                "due_end_on": task.due_end_on, "start_time": task.start_time, "end_time": task.end_time,
                "category": task.category, "reminder_at": task.reminder_at,
            })
        return result


def list_home_heads_up_items() -> list[dict]:
    """Fetch only fields used by the deterministic Home heads-up rules."""
    owner_id = require_owner_id()
    with SessionLocal() as session:
        rows = session.execute(
            select(
                InboxItemRecord.id, InboxItemRecord.title, InboxItemRecord.raw_text,
                InboxItemRecord.extracted_text, InboxItemRecord.created_at,
                InboxItemRecord.outdated_by_item_id,
            ).where(InboxItemRecord.owner_user_id == owner_id)
        ).all()
        return [{
            "id": row.id, "title": row.title, "raw_text": row.raw_text,
            "extracted_text": row.extracted_text, "created_at": row.created_at,
            "outdated": bool(row.outdated_by_item_id),
        } for row in rows]


def _focus_dict(session, record: FocusSessionRecord, now: datetime | None = None) -> dict:
    now = now or datetime.now(timezone.utc)
    elapsed = int(record.elapsed_seconds or 0)
    if record.status == "running" and record.segment_started_at:
        started = datetime.fromisoformat(record.segment_started_at.replace("Z", "+00:00"))
        if started.tzinfo is None:
            started = started.replace(tzinfo=timezone.utc)
        elapsed += max(0, int((now - started.astimezone(timezone.utc)).total_seconds()))
    elapsed = min(elapsed, record.planned_duration_seconds)
    task = session.get(TaskRecord, record.task_id) if record.task_id else None
    return {
        "id": record.id, "task_id": record.task_id,
        "task_title": task.text if task and task.owner_user_id == record.owner_user_id else None,
        "task_priority": task.priority if task and task.owner_user_id == record.owner_user_id else None,
        "task_due_on": task.due_on if task and task.owner_user_id == record.owner_user_id else None,
        "planned_duration_seconds": record.planned_duration_seconds,
        "elapsed_seconds": elapsed,
        "remaining_seconds": max(0, record.planned_duration_seconds - elapsed),
        "status": record.status, "segment_started_at": record.segment_started_at,
        "created_at": record.created_at, "completed_at": record.completed_at,
    }


def focus_overview(target_date: Optional[str] = None) -> dict:
    owner_id = require_owner_id()
    now = datetime.now(timezone.utc)
    from app.attention.dates import configured_timezone
    tz = configured_timezone()
    with SessionLocal() as session:
        active = session.scalar(select(FocusSessionRecord).where(
            FocusSessionRecord.owner_user_id == owner_id,
            FocusSessionRecord.status.in_(("running", "paused")),
        ).order_by(FocusSessionRecord.id.desc()))

        target_d = None
        if target_date:
            try:
                target_d = date.fromisoformat(target_date)
            except (ValueError, TypeError):
                target_d = None
        else:
            target_d = datetime.now(tz).date()

        all_completed = session.scalars(select(FocusSessionRecord).where(
            FocusSessionRecord.owner_user_id == owner_id,
            FocusSessionRecord.status == "completed",
        ).order_by(FocusSessionRecord.completed_at.desc())).all()

        if target_d is not None:
            completed = [
                s for s in all_completed
                if s.completed_at and _iso_to_local_date(s.completed_at, tz) == target_d
            ]
        else:
            today_str = now.date().isoformat()
            completed = [
                s for s in all_completed
                if s.completed_at and s.completed_at >= today_str
            ]

        recent = session.scalar(select(FocusSessionRecord).where(
            FocusSessionRecord.owner_user_id == owner_id,
            FocusSessionRecord.status == "completed",
        ).order_by(FocusSessionRecord.completed_at.desc()))
        return {
            "active": _focus_dict(session, active, now) if active else None,
            "focus_seconds_today": sum(min(s.elapsed_seconds, s.planned_duration_seconds) for s in completed),
            "completed_sessions_today": len(completed),
            "recent": _focus_dict(session, recent, now) if recent else None,
            "target_date": target_date or (target_d.isoformat() if target_d else None),
        }


def focus_transition(action: str, *, duration_seconds: int | None = None, task_id: int | None = None, session_id: int | None = None) -> tuple[str, dict | None]:
    owner_id = require_owner_id()
    now = datetime.now(timezone.utc)
    stamp = now.isoformat()
    with SessionLocal() as session:
        record = None
        if session_id is not None:
            record = session.scalar(select(FocusSessionRecord).where(
                FocusSessionRecord.id == session_id,
                FocusSessionRecord.owner_user_id == owner_id,
            ))
            if record is None:
                return "not_found", None
        if action == "start":
            active = session.scalar(select(FocusSessionRecord).where(
                FocusSessionRecord.owner_user_id == owner_id,
                FocusSessionRecord.status.in_(("running", "paused")),
            ).limit(1))
            if active:
                return "active_exists", _focus_dict(session, active, now)
            if task_id is not None:
                task = _owned_task(session, task_id, owner_id)
                if task is None or task.status != "open":
                    return "invalid_task", None
            record = FocusSessionRecord(owner_user_id=owner_id, task_id=task_id,
                planned_duration_seconds=duration_seconds, elapsed_seconds=0,
                status="running", segment_started_at=stamp, created_at=stamp)
            session.add(record)
            session.flush()
        else:
            if record is None:
                return "not_found", None
            if action == "pause" and record.status == "running":
                record.elapsed_seconds = _focus_dict(session, record, now)["elapsed_seconds"]
                record.status, record.segment_started_at = "paused", None
            elif action == "resume" and record.status == "paused":
                record.status, record.segment_started_at = "running", stamp
            elif action == "finish" and record.status in ("running", "paused"):
                record.elapsed_seconds = _focus_dict(session, record, now)["elapsed_seconds"]
                record.status, record.segment_started_at, record.completed_at = "completed", None, stamp
            elif action == "cancel" and record.status in ("running", "paused"):
                record.elapsed_seconds = _focus_dict(session, record, now)["elapsed_seconds"]
                record.status, record.segment_started_at = "cancelled", None
            elif action == "finish" and record.status == "completed":
                return "ok", _focus_dict(session, record, now)
            else:
                return "invalid_state", _focus_dict(session, record, now)
        try:
            session.commit()
        except IntegrityError:
            session.rollback()
            return "active_exists", focus_overview().get("active")
        return "ok", _focus_dict(session, record, now)


def _last_touched(item: InboxItemRecord) -> str:
    return max(
        value
        for value in (item.created_at, item.updated_at, item.reviewed_at)
        if value
    )


def keep_item(item_id: int) -> Optional[dict]:
    """"Yes, still worth keeping": restart the dormant-note timer."""
    owner_id = require_owner_id()
    with SessionLocal() as session:
        item = _owned_item(session, item_id, owner_id)
        if item is None:
            return None
        item.reviewed_at = datetime.now(timezone.utc).isoformat()
        session.commit()
        return _item_to_dict(item)


def list_dormant_items(days: int = 30, limit: int = 20) -> list[dict]:
    """Unpinned, ready items nobody has touched for `days` days (oldest first)."""
    owner_id = require_owner_id()
    cutoff = (datetime.now(timezone.utc) - timedelta(days=days)).isoformat()
    with SessionLocal() as session:
        items = session.scalars(
            select(InboxItemRecord)
            .where(
                InboxItemRecord.owner_user_id == owner_id,
                InboxItemRecord.pinned == 0,
                InboxItemRecord.processing_status == READY_STATUS,
            )
            .order_by(InboxItemRecord.id.asc())
        ).all()
        dormant = [item for item in items if _last_touched(item) <= cutoff]
        dormant.sort(key=_last_touched)
        return [_item_to_dict(item) for item in dormant[:limit]]


def clear_task_reminder(task_id: int) -> Optional[dict]:
    owner_id = require_owner_id()
    with SessionLocal() as session:
        task = _owned_task(session, task_id, owner_id)
        if task is None:
            return None
        task.reminder_at = None
        task.updated_at = datetime.now(timezone.utc).isoformat()
        session.commit()
        return _task_to_dict(session, task)


_SUGGESTION_STOPWORDS = frozenset(
    "about above after again also another because before being between could dinner "
    "does doing down during each from have having here into just like more most much "
    "need other over really should some such than that their them then there these "
    "they this those through today tomorrow under until very want were what when where "
    "which while will with without would your yesterday weekend week month next before "
    "pay call buy book send take make renew check look ideas idea note notes".split()
)


def suggest_topics(limit: int = 5, min_items: int = 3) -> list[dict]:
    """Words that keep coming back across different items but are not a topic yet.
    The person approves each one; nothing is created here."""
    owner_id = require_owner_id()
    existing = " ".join(t["name"].lower() for t in list_topics_from_db(include_archived=True))
    with SessionLocal() as session:
        items = session.scalars(
            select(InboxItemRecord).where(
                InboxItemRecord.owner_user_id == owner_id,
                InboxItemRecord.processing_status == READY_STATUS,
            )
        ).all()
        seen: dict[str, set[int]] = {}
        for item in items:
            blob = " ".join(
                part for part in (item.title, item.raw_text, item.extracted_text) if part
            ).lower()
            for word in set(re.findall(r"[a-z]{5,}", blob)):
                if word in _SUGGESTION_STOPWORDS or word in existing:
                    continue
                seen.setdefault(word, set()).add(item.id)
        ranked = sorted(
            ((word, ids) for word, ids in seen.items() if len(ids) >= min_items),
            key=lambda pair: (-len(pair[1]), pair[0]),
        )
        return [
            {"name": word.capitalize(), "item_count": len(ids), "item_ids": sorted(ids)[:6]}
            for word, ids in ranked[:limit]
        ]


def weekly_summary(days: int = 7) -> dict:
    """What happened in the last `days` days, in numbers and one plain sentence."""
    owner_id = require_owner_id()
    now = datetime.now(timezone.utc)
    cutoff = (now - timedelta(days=days)).isoformat()
    today = now.date().isoformat()
    with SessionLocal() as session:
        items = session.scalars(
            select(InboxItemRecord)
            .where(
                InboxItemRecord.owner_user_id == owner_id,
                InboxItemRecord.created_at >= cutoff,
            )
            .order_by(InboxItemRecord.id.desc())
        ).all()
        tasks = session.scalars(
            select(TaskRecord).where(TaskRecord.owner_user_id == owner_id)
        ).all()
    by_type: dict[str, int] = {}
    for item in items:
        by_type[item.item_type] = by_type.get(item.item_type, 0) + 1
    finished = [t for t in tasks if t.status == "completed" and (t.updated_at or "") >= cutoff]
    open_tasks = [t for t in tasks if t.status == "open"]
    overdue = [t for t in open_tasks if t.due_on and t.due_on[:10] < today]
    parts = [
        f"You saved {len(items)} item{'s' if len(items) != 1 else ''}"
        f" and finished {len(finished)} task{'s' if len(finished) != 1 else ''}."
    ]
    if open_tasks:
        parts.append(
            f"{len(open_tasks)} {'are' if len(open_tasks) != 1 else 'is'} still open"
            + (f", {len(overdue)} overdue." if overdue else ".")
        )
    return {
        "days": days,
        "since": cutoff,
        "saved": len(items),
        "saved_by_type": by_type,
        "finished": len(finished),
        "open": len(open_tasks),
        "overdue": len(overdue),
        "highlights": [
            {"id": i.id, "title": i.title or ((i.raw_text or i.original_filename or "Item").strip().splitlines() or ["Item"])[0][:60]}
            for i in items[:3]
        ],
        "summary": " ".join(parts),
    }


def export_inbox() -> dict:
    """Everything the current owner has, as plain data (files are not included)."""
    return {
        "app": "Life Inbox",
        "exported_at": datetime.now(timezone.utc).isoformat(),
        "items": list_items_from_db(limit=None),
        "tasks": list_tasks_from_db("all"),
        "topics": list_topics_from_db(include_archived=True),
        "note": "Uploaded files (PDFs, images, voice) are not part of this export; their extracted text is.",
    }


def export_markdown(data: dict) -> str:
    lines = ["# Life Inbox export", "", f"Exported {data['exported_at']}", ""]
    lines += ["## Items", ""]
    for item in data["items"]:
        title = item.get("title") or item.get("original_filename") or f"Item {item['id']}"
        pin = " (pinned)" if item.get("pinned") else ""
        lines += [f"### {title}{pin}", "", f"*{item['item_type']} · saved {item['created_at']}*", ""]
        if item.get("source_url"):
            lines += [item["source_url"], ""]
        body = item.get("raw_text") or item.get("extracted_text")
        if body:
            lines += [body, ""]
    lines += ["## Tasks", ""]
    for task in data["tasks"]:
        mark = "x" if task["status"] == "completed" else " "
        due = f" (due {task['due_on'][:10]})" if task.get("due_on") else ""
        lines.append(f"- [{mark}] {task['text']}{due}")
    lines += ["", "## Topics", ""]
    lines += [f"- {t['name']}" for t in data["topics"]]
    lines += ["", data["note"], ""]
    return "\n".join(lines)


def import_text_items(texts: list[str], max_length: int = 2000) -> dict:
    """Add notes from a file the person chose. Exact and normalized duplicates are skipped."""
    owner_id = require_owner_id()
    now = datetime.now(timezone.utc).isoformat()
    result = {"imported": 0, "duplicates": 0, "too_long": 0, "empty": 0}
    with SessionLocal() as session:
        existing_rows = session.execute(
            select(InboxItemRecord.raw_text, InboxItemRecord.content_hash).where(
                InboxItemRecord.owner_user_id == owner_id,
                InboxItemRecord.item_type == TEXT_ITEM_TYPE,
            )
        ).all()
        seen_raw = {r[0] for r in existing_rows if r[0]}
        seen_hashes = {
            (r[1] or compute_normalized_content_hash(r[0]))
            for r in existing_rows
            if r[0] or r[1]
        }
        seen_hashes.discard("")
        for raw in texts:
            text = (raw or "").strip()
            if not text:
                result["empty"] += 1
                continue
            if len(text) > max_length:
                result["too_long"] += 1
                continue
            c_hash = compute_normalized_content_hash(text)
            if text in seen_raw or (c_hash and c_hash in seen_hashes):
                result["duplicates"] += 1
                continue
            item = InboxItemRecord(
                item_type=TEXT_ITEM_TYPE,
                raw_text=text,
                processing_status=READY_STATUS,
                owner_user_id=owner_id,
                content_hash=c_hash or None,
                allow_duplicate=0,
                created_at=now,
            )
            session.add(item)
            session.flush()
            _upsert_capture_fingerprint(session, item)
            _mark_cancelled_plan(session, item)
            _sync_relationships_safely(session, item)
            seen_raw.add(text)
            if c_hash:
                seen_hashes.add(c_hash)
            result["imported"] += 1
        session.commit()
    return result


def item_day_counts(year: int, month: int, tz_offset_minutes: int = 0) -> dict:
    """Items saved per local day of one month. tz_offset_minutes follows JavaScript: UTC minus local time."""
    owner_id = require_owner_id()
    shift = timedelta(minutes=tz_offset_minutes)
    start_local = datetime(year, month, 1)
    end_local = datetime(year + (month == 12), month % 12 + 1, 1)
    start = (start_local + shift).replace(tzinfo=timezone.utc).isoformat()
    end = (end_local + shift).replace(tzinfo=timezone.utc).isoformat()
    with SessionLocal() as session:
        stamps = session.scalars(
            select(InboxItemRecord.created_at).where(
                InboxItemRecord.owner_user_id == owner_id,
                InboxItemRecord.created_at >= start,
                InboxItemRecord.created_at < end,
            )
        ).all()
    counts: dict[str, int] = {}
    for stamp in stamps:
        try:
            moment = datetime.fromisoformat(stamp)
        except (TypeError, ValueError):
            continue
        if moment.tzinfo is None:
            moment = moment.replace(tzinfo=timezone.utc)
        day = (moment.astimezone(timezone.utc).replace(tzinfo=None) - shift).date().isoformat()
        counts[day] = counts.get(day, 0) + 1
    return counts


def compute_normalized_content_hash(text: Optional[str]) -> str:
    if not text:
        return ""
    from app.services.duplicate import compute_normalized_hash

    return compute_normalized_hash(text, exact_only=False)


def add_item_to_db(raw_text: str, allow_duplicate: bool = False) -> dict:
    now = datetime.now(timezone.utc).isoformat()
    owner_id = require_owner_id()
    c_hash = compute_normalized_content_hash(raw_text) or None

    with SessionLocal() as session:
        if not allow_duplicate and c_hash:
            existing = session.scalar(
                select(InboxItemRecord)
                .where(
                    InboxItemRecord.owner_user_id == owner_id,
                    InboxItemRecord.content_hash == c_hash,
                    InboxItemRecord.allow_duplicate == 0,
                )
                .order_by(InboxItemRecord.id.desc())
            )
            if existing is not None:
                raise DuplicateItemError(
                    "This note already exists in your Life Inbox.",
                    _item_to_dict(existing),
                    duplicate_type="exact",
                    similarity=1.0,
                    assessment_category="EXACT_DUPLICATE",
                )

        item = InboxItemRecord(
            item_type=TEXT_ITEM_TYPE,
            raw_text=raw_text,
            processing_status=READY_STATUS,
            owner_user_id=owner_id,
            content_hash=c_hash,
            allow_duplicate=1 if allow_duplicate else 0,
            created_at=now,
        )
        session.add(item)
        try:
            session.flush()
            _upsert_capture_fingerprint(session, item)
            _mark_cancelled_plan(session, item)
            _sync_relationships_safely(session, item)
            session.commit()
        except IntegrityError:
            session.rollback()
            # Concurrency race condition: simultaneous insert occurred
            if c_hash:
                existing = session.scalar(
                    select(InboxItemRecord)
                    .where(
                        InboxItemRecord.owner_user_id == owner_id,
                        InboxItemRecord.content_hash == c_hash,
                        InboxItemRecord.allow_duplicate == 0,
                    )
                    .order_by(InboxItemRecord.id.desc())
                )
                if existing is not None:
                    raise DuplicateItemError(
                        "This note already exists in your Life Inbox.",
                        _item_to_dict(existing),
                        duplicate_type="exact",
                        similarity=1.0,
                        assessment_category="EXACT_DUPLICATE",
                    )
            raise
        return _item_to_dict(item)


def _text_contains(term: str):
    columns = (
        InboxItemRecord.raw_text,
        InboxItemRecord.title,
        InboxItemRecord.extracted_text,
        InboxItemRecord.original_filename,
    )
    update_match = InboxItemRecord.id.in_(
        select(ItemUpdateRecord.item_id).where(ItemUpdateRecord.content.icontains(term, autoescape=True))
    )
    return or_(*[c.icontains(term, autoescape=True) for c in columns], update_match)


def _searchable_text(item) -> str:
    parts = [item.title, item.raw_text, item.extracted_text, item.original_filename]
    session = object_session(item)
    if session is not None and getattr(item, "id", None):
        try:
            update_texts = session.scalars(
                select(ItemUpdateRecord.content).where(ItemUpdateRecord.item_id == item.id)
            ).all()
            parts.extend(update_texts)
        except Exception:
            pass
    return " ".join(part for part in parts if part)


def _ai_key_cipher():
    """Fernet cipher whose key is derived from the server secret, so a database copy alone cannot
    reveal anyone's API key. LIFE_INBOX_KEY_ENCRYPTION_SECRET can override the session secret."""
    import base64
    import hashlib

    from cryptography.fernet import Fernet

    from app.config import load_config

    secret = os.getenv("LIFE_INBOX_KEY_ENCRYPTION_SECRET", "").strip() or load_config(strict=False).session_secret
    derived = hashlib.sha256(b"life-inbox ai provider keys v1|" + secret.encode("utf-8")).digest()
    return Fernet(base64.urlsafe_b64encode(derived))


def save_ai_key(provider: str, api_key: str, model: Optional[str] = None) -> None:
    """Store (or replace) the current owner's key for one provider, encrypted."""
    owner_id = require_owner_id()
    token = _ai_key_cipher().encrypt(api_key.encode("utf-8")).decode("ascii")
    now = datetime.now(timezone.utc).isoformat()
    with SessionLocal() as session:
        row = session.get(UserAIKeyRecord, (owner_id, provider))
        if row is None:
            row = UserAIKeyRecord(owner_user_id=owner_id, provider=provider)
            session.add(row)
        row.key_ciphertext, row.model, row.updated_at = token, model, now
        session.commit()


def set_ai_key_model(provider: str, model: str) -> bool:
    owner_id = require_owner_id()
    with SessionLocal() as session:
        row = session.get(UserAIKeyRecord, (owner_id, provider))
        if row is None:
            return False
        row.model, row.updated_at = model, datetime.now(timezone.utc).isoformat()
        session.commit()
        return True


def load_ai_key(provider: str) -> Optional[tuple[str, Optional[str]]]:
    """(key, model) for the current owner, or None. A key that no longer decrypts (the server
    secret changed) is treated as missing, so the person is simply asked to connect again."""
    owner_id = require_owner_id()
    with SessionLocal() as session:
        row = session.get(UserAIKeyRecord, (owner_id, provider))
        if row is None:
            return None
        token, model = row.key_ciphertext, row.model
    try:
        from cryptography.fernet import InvalidToken

        try:
            return _ai_key_cipher().decrypt(token.encode("ascii")).decode("utf-8"), model
        except InvalidToken:
            import logging

            logging.getLogger(__name__).warning("A stored %s key could not be decrypted; asking the owner to reconnect.", provider)
            return None
    except ModuleNotFoundError:
        return None


def delete_ai_key(provider: str) -> None:
    owner_id = require_owner_id()
    with SessionLocal() as session:
        session.execute(delete(UserAIKeyRecord).where(
            UserAIKeyRecord.owner_user_id == owner_id, UserAIKeyRecord.provider == provider))
        session.commit()


def owner_notes_mention(terms: list[str]) -> bool:
    """True when one of the current owner's saved items mentions any term as a whole word.
    Raises OwnerRequiredError when there is no owner. Used by Ask to look in the notes before
    treating a question as general knowledge."""
    owner_id = require_owner_id()
    terms = [t for t in (terms or []) if t]
    if not terms:
        return False
    columns = (InboxItemRecord.title, InboxItemRecord.raw_text, InboxItemRecord.extracted_text)
    with SessionLocal() as session:
        rows = session.execute(
            select(*columns)
            .where(
                InboxItemRecord.owner_user_id == owner_id,
                or_(*[c.icontains(term, autoescape=True) for c in columns for term in terms]),
            )
            .limit(25)
        ).all()
    patterns = [re.compile(r"(?<![A-Za-z0-9])" + re.escape(term) + r"(?![A-Za-z0-9])", re.I) for term in terms]
    return any(p.search(" ".join(v for v in row if v)) for row in rows for p in patterns)


def list_items_from_db(
    search: Optional[str] = None,
    item_type: Optional[str] = None,
    category: Optional[str] = None,
    priority: Optional[str] = None,
    processing_status: Optional[str] = None,
    limit: Optional[int] = 100,
    offset: int = 0,
    pinned: Optional[bool] = None,
    parked: Optional[bool] = None,
    created_after: Optional[str] = None,
    created_before: Optional[str] = None,
    item_id: Optional[int] = None,
    sort: str = "oldest",
) -> list[dict]:
    owner_id = require_owner_id()
    with SessionLocal() as session:
        statement = select(InboxItemRecord).where(
            InboxItemRecord.owner_user_id == owner_id
        )
        if pinned is not None:
            statement = statement.where(InboxItemRecord.pinned == (1 if pinned else 0))
        if parked is not None:
            statement = statement.where(InboxItemRecord.is_parked == (1 if parked else 0))
        if created_after:
            statement = statement.where(InboxItemRecord.created_at >= created_after)
        if created_before:
            statement = statement.where(InboxItemRecord.created_at < created_before)
        if item_id is not None:
            statement = statement.where(InboxItemRecord.id == item_id)

        if category or priority:
            statement = statement.join(
                ItemInsightRecord,
                ItemInsightRecord.item_id == InboxItemRecord.id,
            )

        search_text = (search or "").strip()
        meaning_search = False
        if search_text:
            from app.retrieval.meaning import exact_phrase

            quoted = exact_phrase(search_text)
            if quoted:
                statement = statement.where(_text_contains(quoted))
            else:
                # Meaning search is decided in Python (whole words, other forms, same-meaning
                # words), so paging is applied after it.
                meaning_search = True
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

        # Pinned items always lead; within each group the chosen date order applies.
        if sort == "newest":
            order = (InboxItemRecord.created_at.desc(), InboxItemRecord.id.desc())
        elif sort == "edited":
            touched = func.coalesce(InboxItemRecord.updated_at, InboxItemRecord.created_at)
            order = (touched.desc(), InboxItemRecord.id.desc())
        else:
            order = (InboxItemRecord.id.asc(),)
        if parked is True:
            statement = statement.order_by(InboxItemRecord.parked_at.desc(), InboxItemRecord.id.desc())
        else:
            statement = statement.order_by(InboxItemRecord.pinned.desc(), *order)
        if meaning_search:
            from app.retrieval.meaning import explain_match, text_matches

            rows = []
            for item in session.scalars(statement).all():
                haystack = _searchable_text(item)
                if text_matches(search_text, haystack):
                    row = _item_to_dict(item)
                    reasons = explain_match(search_text, haystack)
                    if reasons:
                        row["match_reasons"] = reasons
                    rows.append(row)
            rows = rows[offset:]
            return rows if limit is None else rows[:limit]
        statement = statement.offset(offset)
        if limit is not None:
            statement = statement.limit(limit)
        items = session.scalars(statement).all()
        return [_item_to_dict(item) for item in items]


def list_writing_texts_from_db(*, limit: int = 200, chars_per_item: int = 4_000) -> list[str]:
    """Return a bounded, owner-scoped text sample for writing suggestions.

    Settings loads this model on navigation.  Selecting full item records here
    made that navigation read and tokenize an entire inbox (including large PDF
    extractions).  The recent sample keeps suggestions personal without letting
    a large library stall the request.
    """
    owner_id = require_owner_id()
    safe_limit = max(1, min(int(limit), 500))
    safe_chars = max(1, min(int(chars_per_item), 20_000))
    text_value = func.substr(
        # Text captures keep an empty extracted_text; treat it as absent so the
        # original note is still useful for suggestions.
        func.coalesce(func.nullif(InboxItemRecord.extracted_text, ""), InboxItemRecord.raw_text, ""),
        1,
        safe_chars,
    )
    with SessionLocal() as session:
        rows = session.scalars(
            select(text_value)
            .where(InboxItemRecord.owner_user_id == owner_id)
            .order_by(InboxItemRecord.created_at.desc(), InboxItemRecord.id.desc())
            .limit(safe_limit)
        ).all()
    return [str(row or "") for row in rows]


def count_items_from_db(item_type: Optional[str] = None) -> int:
    """Count the current owner's Library records without loading their contents."""
    owner_id = require_owner_id()
    with SessionLocal() as session:
        statement = select(func.count(InboxItemRecord.id)).where(
            InboxItemRecord.owner_user_id == owner_id
        )
        if item_type:
            statement = statement.where(InboxItemRecord.item_type == item_type)
        return int(session.scalar(statement) or 0)


def task_counts_from_db() -> dict[str, int]:
    """Return owner-scoped durable task counts without loading task contents.

    Proposals are intentionally separate from Tasks: they need user confirmation
    before becoming an action in the person's task list.
    """
    owner_id = require_owner_id()
    with SessionLocal() as session:
        rows = session.execute(
            select(TaskRecord.status, func.count(TaskRecord.id))
            .where(TaskRecord.owner_user_id == owner_id)
            .group_by(TaskRecord.status)
        ).all()
    by_status = {str(status): int(count) for status, count in rows}
    return {
        "open": by_status.get(TASK_OPEN, 0),
        "completed": by_status.get(TASK_COMPLETED, 0),
        "dismissed": by_status.get(TASK_DISMISSED, 0),
        "proposed": by_status.get(TASK_PROPOSED, 0),
        "total": sum(by_status.get(status, 0) for status in (TASK_OPEN, TASK_COMPLETED, TASK_DISMISSED)),
    }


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


def update_item_in_db(item_id: int, raw_text: str, *, allow_duplicate: bool = False) -> Optional[dict]:
    owner_id = require_owner_id()
    new_hash = compute_normalized_content_hash(raw_text) or None
    with SessionLocal() as session:
        item = _owned_item(session, item_id, owner_id)
        if item is None or item.item_type != TEXT_ITEM_TYPE:
            return None

        if not allow_duplicate and new_hash:
            conflict = session.scalar(
                select(InboxItemRecord)
                .where(
                    InboxItemRecord.owner_user_id == owner_id,
                    InboxItemRecord.content_hash == new_hash,
                    InboxItemRecord.id != item.id,
                    InboxItemRecord.allow_duplicate == 0,
                )
                .order_by(InboxItemRecord.id.desc())
            )
            if conflict is not None:
                raise DuplicateItemError(
                    "Another note with this exact content already exists in your Life Inbox.",
                    _item_to_dict(conflict),
                    duplicate_type="exact",
                    similarity=1.0,
                    assessment_category="EXACT_DUPLICATE",
                )

        _snapshot_item_text(session, item, raw_text)
        if (item.raw_text or "") != raw_text:
            item.ai_description = None  # a summary of the old words would now be out of date
        item.raw_text = raw_text
        item.content_hash = new_hash
        if allow_duplicate:
            item.allow_duplicate = 1
        item.updated_at = datetime.now(timezone.utc).isoformat()
        _upsert_capture_fingerprint(session, item)
        _mark_cancelled_plan(session, item)
        _sync_relationships_safely(session, item)
        try:
            session.commit()
        except IntegrityError:
            session.rollback()
            if new_hash:
                conflict = session.scalar(
                    select(InboxItemRecord)
                    .where(
                        InboxItemRecord.owner_user_id == owner_id,
                        InboxItemRecord.content_hash == new_hash,
                        InboxItemRecord.id != item_id,
                        InboxItemRecord.allow_duplicate == 0,
                    )
                    .order_by(InboxItemRecord.id.desc())
                )
                if conflict is not None:
                    raise DuplicateItemError(
                        "Another note with this exact content already exists in your Life Inbox.",
                        _item_to_dict(conflict),
                        duplicate_type="exact",
                        similarity=1.0,
                        assessment_category="EXACT_DUPLICATE",
                    )
            raise
        return _item_to_dict(item)


def set_item_summary(item_id: int, summary: Optional[str]) -> Optional[dict]:
    """Keep (or clear) the automatic summary of a non-image item. It is derived text, kept apart
    from what the person saved, and it is not an edit, so updated_at stays as it was."""
    owner_id = require_owner_id()
    with SessionLocal() as session:
        item = _owned_item(session, item_id, owner_id)
        if item is None or item.item_type == IMAGE_ITEM_TYPE:
            return None
        item.ai_description = summary
        session.commit()
        return _item_to_dict(item)


def _snapshot_item_text(session, item: "InboxItemRecord", new_text: str) -> None:
    """Keep the text being replaced, so an edit can always be undone later."""
    if (item.raw_text or "") == (new_text or "") or not (item.raw_text or "").strip():
        return
    session.add(
        ItemVersionRecord(
            item_id=item.id,
            raw_text=item.raw_text,
            created_at=datetime.now(timezone.utc).isoformat(),
        )
    )
    session.flush()
    old = session.scalars(
        select(ItemVersionRecord.id)
        .where(ItemVersionRecord.item_id == item.id)
        .order_by(ItemVersionRecord.id.desc())
        .offset(MAX_ITEM_VERSIONS)
    ).all()
    for version_id in old:
        session.delete(session.get(ItemVersionRecord, version_id))


# Typed notes and voice transcripts keep the text they replace.
HISTORY_ITEM_TYPES = {TEXT_ITEM_TYPE, "voice"}


def list_item_versions(item_id: int) -> Optional[list[dict]]:
    owner_id = require_owner_id()
    with SessionLocal() as session:
        item = _owned_item(session, item_id, owner_id)
        if item is None or item.item_type not in HISTORY_ITEM_TYPES:
            return None
        rows = session.scalars(
            select(ItemVersionRecord)
            .where(ItemVersionRecord.item_id == item_id)
            .order_by(ItemVersionRecord.id.desc())
        ).all()
        return [
            {"id": r.id, "raw_text": r.raw_text, "created_at": r.created_at}
            for r in rows
        ]


def restore_item_version(item_id: int, version_id: int) -> Optional[dict]:
    owner_id = require_owner_id()
    with SessionLocal() as session:
        item = _owned_item(session, item_id, owner_id)
        if item is None or item.item_type not in HISTORY_ITEM_TYPES:
            return None
        version = session.get(ItemVersionRecord, version_id)
        if version is None or version.item_id != item_id:
            return None
        _snapshot_item_text(session, item, version.raw_text)
        if (item.raw_text or "") != version.raw_text:
            item.ai_description = None
        item.raw_text = version.raw_text
        if item.item_type == "voice":
            item.extracted_text = version.raw_text
        item.updated_at = datetime.now(timezone.utc).isoformat()
        _sync_relationships_safely(session, item)
        session.commit()
        return _item_to_dict(item)




def add_item_update(
    item_id: int,
    content: str,
    update_type: str = "update",
    *,
    supersedes_update_id: Optional[int] = None,
    metadata: Optional[dict] = None,
) -> Optional[dict]:
    """Append a timestamped contextual update, correction, or conflict resolution to an existing note."""
    owner_id = require_owner_id()
    cleaned = (content or "").strip()
    if not cleaned:
        return None
    with SessionLocal() as session:
        item = _owned_item(session, item_id, owner_id)
        if item is None:
            return None
        safe_supersedes = None
        if supersedes_update_id is not None:
            prev_upd = session.get(ItemUpdateRecord, supersedes_update_id)
            if (
                prev_upd is not None
                and prev_upd.owner_user_id == owner_id
                and prev_upd.item_id == item.id
            ):
                safe_supersedes = prev_upd.id
        norm_type = (update_type or "update").strip().lower() or "update"
        now_iso = datetime.now(timezone.utc).isoformat()
        update_rec = ItemUpdateRecord(
            item_id=item.id,
            owner_user_id=owner_id,
            content=cleaned,
            update_type=norm_type,
            supersedes_update_id=safe_supersedes,
            metadata_json=json.dumps(metadata, ensure_ascii=False) if metadata is not None else None,
            created_at=now_iso,
            updated_at=now_iso,
        )
        session.add(update_rec)
        item.updated_at = now_iso
        if norm_type in {"correction", "conflict_resolution", "status_update"}:
            insight = session.get(ItemInsightRecord, item.id)
            if insight is not None:
                insight.needs_review = 1
                insight.updated_at = now_iso
        session.flush()
        _sync_relationships_safely(session, item)
        session.commit()
        session.refresh(update_rec)
        return _serialize_item_update(update_rec)


def list_item_updates(item_id: int) -> Optional[list[dict]]:
    """List updates for a note in chronological order."""
    owner_id = require_owner_id()
    with SessionLocal() as session:
        item = _owned_item(session, item_id, owner_id)
        if item is None:
            return None
        rows = session.scalars(
            select(ItemUpdateRecord)
            .where(
                ItemUpdateRecord.item_id == item_id,
                ItemUpdateRecord.owner_user_id == owner_id,
            )
            .order_by(ItemUpdateRecord.created_at.asc(), ItemUpdateRecord.id.asc())
        ).all()
        return [_serialize_item_update(r) for r in rows]


def get_item_update(update_id: int) -> Optional[dict]:
    """Get a specific update by id, ensuring owner isolation."""
    owner_id = require_owner_id()
    with SessionLocal() as session:
        update_rec = session.get(ItemUpdateRecord, update_id)
        if update_rec is None or update_rec.owner_user_id != owner_id:
            return None
        return _serialize_item_update(update_rec)


def update_item_update(
    update_id: int,
    content: str,
    update_type: Optional[str] = None,
    *,
    metadata: Optional[dict] = None,
) -> Optional[dict]:
    """Edit the content of an existing update."""
    owner_id = require_owner_id()
    cleaned = (content or "").strip()
    if not cleaned:
        return None
    with SessionLocal() as session:
        update_rec = session.get(ItemUpdateRecord, update_id)
        if update_rec is None or update_rec.owner_user_id != owner_id:
            return None
        now_iso = datetime.now(timezone.utc).isoformat()
        update_rec.content = cleaned
        if update_type is not None:
            update_rec.update_type = update_type
        if metadata is not None:
            update_rec.metadata_json = json.dumps(metadata, ensure_ascii=False)
        update_rec.updated_at = now_iso
        parent_item = session.get(InboxItemRecord, update_rec.item_id)
        if parent_item:
            parent_item.updated_at = now_iso
            session.flush()
            _sync_relationships_safely(session, parent_item)
        session.commit()
        session.refresh(update_rec)
        return _serialize_item_update(update_rec)


def delete_item_update(update_id: int) -> bool:
    """Delete a single update, preserving the parent item."""
    owner_id = require_owner_id()
    with SessionLocal() as session:
        update_rec = session.get(ItemUpdateRecord, update_id)
        if update_rec is None or update_rec.owner_user_id != owner_id:
            return False
        parent_item = session.get(InboxItemRecord, update_rec.item_id)
        if parent_item:
            parent_item.updated_at = datetime.now(timezone.utc).isoformat()
        session.delete(update_rec)
        session.flush()
        if parent_item:
            _sync_relationships_safely(session, parent_item)
        session.commit()
        return True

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


def _remove_item_relations(session, item_id: int) -> None:
    """Links to or from a deleted note go with it, whichever side it was on."""
    for relation in session.scalars(
        select(ItemRelationRecord).where(
            (ItemRelationRecord.item_id_a == item_id)
            | (ItemRelationRecord.item_id_b == item_id)
        )
    ).all():
        session.delete(relation)


def _scrub_item_from_analyses(session, owner_id: int, item_id: int) -> None:
    """Saved dashboards quote notes; a deleted note must not survive inside them."""
    runs = session.scalars(
        select(AnalysisRunRecord).where(
            AnalysisRunRecord.owner_user_id == owner_id,
            AnalysisRunRecord.result_json.is_not(None),
        )
    ).all()
    for run in runs:
        try:
            data = json.loads(run.result_json)
        except (TypeError, ValueError):
            continue
        if not isinstance(data, dict):
            continue
        buckets = []
        for bucket in data.get("buckets") or []:
            notes = [n for n in bucket.get("notes") or [] if n.get("id") != item_id]
            if notes:
                buckets.append({**bucket, "notes": notes})
        if "buckets" in data:
            data["buckets"] = buckets
        todos = []
        for todo in data.get("todos") or []:
            sources = [i for i in todo.get("source_note_ids") or [] if i != item_id]
            if sources or not (todo.get("source_note_ids") or []):
                todos.append({**todo, "source_note_ids": sources})
        if "todos" in data:
            data["todos"] = todos
        view = data.get("priority_view")
        if isinstance(view, dict):
            data["priority_view"] = {
                level: [n for n in (rows or []) if n.get("id") != item_id]
                for level, rows in view.items()
            }
        run.result_json = json.dumps(data, ensure_ascii=False)


def delete_item_from_db(item_id: int) -> bool:
    owner_id = require_owner_id()
    with SessionLocal() as session:
        item = _owned_item(session, item_id, owner_id)
        if item is None:
            return False

        insight = session.get(ItemInsightRecord, item_id)
        if insight is not None:
            session.delete(insight)
        for fact in session.scalars(
            select(PersonalFactRecord).where(PersonalFactRecord.source_item_id == item_id)
        ).all():
            session.delete(fact)
        for version in session.scalars(
            select(ItemVersionRecord).where(ItemVersionRecord.item_id == item_id)
        ).all():
            session.delete(version)
        for upd in session.scalars(
            select(ItemUpdateRecord).where(ItemUpdateRecord.item_id == item_id)
        ).all():
            session.delete(upd)
        _remove_orphan_tasks(session, [item_id])
        _remove_item_relations(session, item_id)
        try:
            from app.services.relationships import invalidate_relationships_for_deleted_item
            invalidate_relationships_for_deleted_item(session, owner_id, item_id)
        except Exception:
            pass
        for marked in session.scalars(
            select(InboxItemRecord).where(InboxItemRecord.outdated_by_item_id == item_id)
        ).all():
            marked.outdated_by_item_id = None  # the note that cancelled it is gone
            marked.outdated_at = None
        _scrub_item_from_analyses(session, owner_id, item_id)
        storage_path = item.storage_path
        session.delete(item)
        session.commit()
        delete_stored_file(storage_path)
        return True


def _item_to_note(item: dict) -> dict:
    return {
        "id": item["id"],
        "text": item["raw_text"],
        "created_at": item["created_at"],
    }


def add_note_to_db(text: str, allow_duplicate: bool = False) -> dict:
    return _item_to_note(add_item_to_db(text, allow_duplicate=allow_duplicate))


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
                "updated_at": item.get("updated_at"),
                "classification": item.get("classification"),
                "extraction": item.get("extraction"),
            }
        )
    return notes


def update_note_in_db(note_id: int, text: str) -> Optional[dict]:
    item = update_item_in_db(note_id, text)
    return _item_to_note(item) if item is not None else None


def delete_note_from_db(note_id: int) -> bool:
    return delete_item_from_db(note_id)


def start_analysis_run() -> int:
    started_at = datetime.now(timezone.utc).isoformat()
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
    now = datetime.now(timezone.utc).isoformat()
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
    completed_at = datetime.now(timezone.utc).isoformat()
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
                content_to_hash = (item.raw_text or item.extracted_text or "") if item else ""
                current_hash = hashlib.sha256(content_to_hash.strip().encode("utf-8")).hexdigest()
                insight.source_content_hash = current_hash
                insight.prompt_version = "organize-v2.1"
                insight.model_name = str(result.get("model_name") or "rule-fallback")
                if item is not None and insight.user_title is None:
                    item.title = analyzed_item["title"]

        person_made = _items_with_capture_tasks(session, owner_id)
        considered = []
        for todo in result["todos"]:
            source_item_ids = sorted(set(todo["source_note_ids"]))
            if not source_item_ids:
                continue
            if person_made & set(source_item_ids):
                continue  # the person already set up the task for this note while saving it
            considered.append(todo)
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

            cross_note_matched = False
            if task is None:
                from app.attention.dates import parse_timing_phrase
                from app.services.duplicate import DuplicateDetectionService

                anchor = _today_iso()
                parsed_timing = parse_timing_phrase(
                    todo.get("when"), reference=date.fromisoformat(anchor)
                )
                t_dup = DuplicateDetectionService.check_task_duplicate_in_session(
                    session,
                    owner_id,
                    todo["task"],
                    due_on=parsed_timing.normalized_iso,
                    threshold=0.72,
                )
                if t_dup.get("is_duplicate") and t_dup.get("matching_task_id"):
                    cand_t = session.get(TaskRecord, t_dup["matching_task_id"])
                    if (
                        cand_t is not None
                        and cand_t.owner_user_id == owner_id
                        and cand_t.status in {TASK_OPEN, TASK_PROPOSED}
                    ):
                        task = cand_t
                        cross_note_matched = True

            if task is None:
                from app.attention.dates import parse_timing_phrase

                anchor = _today_iso()
                parsed_timing = parse_timing_phrase(
                    todo.get("when"), reference=date.fromisoformat(anchor)
                )
                task = TaskRecord(
                    text=todo["task"],
                    priority=todo["priority"],
                    timing_text=todo["when"],
                    ai_timing_text=todo["when"],
                    timing_confirmed=0,
                    due_on=parsed_timing.normalized_iso,
                    due_confidence=parsed_timing.confidence,
                    timing_anchor=anchor,
                    timing_timezone=_timing_timezone_name(),
                    status=TASK_PROPOSED,  # waits on Organize until the person adds it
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
            elif cross_note_matched:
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
            else:
                from app.attention.dates import parse_timing_phrase

                task.text = todo["task"]
                task.priority = todo["priority"]
                phrase_changed = (task.ai_timing_text or "") != (todo["when"] or "")
                task.ai_timing_text = todo["when"]
                if not task.timing_confirmed:
                    task.timing_text = todo["when"]
                    if phrase_changed:
                        task.timing_anchor = _today_iso()
                        task.timing_timezone = _timing_timezone_name()
                    parsed_timing = parse_timing_phrase(
                        todo.get("when"), reference=_anchor_date(task)
                    )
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
        todos = considered
        if todos:
            # Claim "saved" only after reading the tasks back from the database.
            persisted["saved_check"] = verify_tasks_saved(todos)
            run.result_json = json.dumps(persisted, ensure_ascii=False)
            session.commit()
        return {
            **result,
            **({"saved_check": persisted["saved_check"]} if todos else {}),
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
    completed_at = datetime.now(timezone.utc).isoformat()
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
    parsed = parse_timing_phrase(task.timing_text, reference=_anchor_date(task))
    task.due_on = parsed.normalized_iso
    task.due_confidence = parsed.confidence


def _today_iso() -> str:
    from app.attention.dates import today_in_configured_tz

    return today_in_configured_tz().isoformat()


def _anchor_date(task: TaskRecord) -> date:
    """The day the timing phrase was written; "tomorrow" means the day after this, always."""
    for value in (task.timing_anchor, (task.created_at or "")[:10]):
        try:
            return date.fromisoformat(value)
        except (TypeError, ValueError):
            continue
    return date.fromisoformat(_today_iso())


def _timing_timezone_name() -> str:
    from app.attention.dates import configured_timezone

    return configured_timezone().key


def _task_to_dict(session, task: TaskRecord) -> dict:
    _ensure_task_due_fields(task)
    source_item_ids = session.scalars(
        select(TaskSourceItemRecord.item_id)
        .where(TaskSourceItemRecord.task_id == task.id)
        .order_by(TaskSourceItemRecord.item_id.asc())
    ).all()
    from app.services.relationships import get_task_relationship_context

    rel_ctx = get_task_relationship_context(session, task.owner_user_id, task.id, list(source_item_ids))
    result = {
        "id": task.id,
        "text": task.text,
        "priority": task.priority,
        "timing_text": task.timing_text,
        "ai_timing_text": task.ai_timing_text,
        "timing_confirmed": bool(task.timing_confirmed),
        "due_on": task.due_on,
        "due_confidence": task.due_confidence,
        "timing_anchor": (task.timing_anchor or (task.created_at or "")[:10]) or None,
        "timing_timezone": task.timing_timezone,
        "snoozed_until": task.snoozed_until,
        "reminder_at": task.reminder_at,
        "due_end_on": task.due_end_on,
        "start_time": task.start_time,
        "end_time": task.end_time,
        "category": task.category,
        "description": task.description,
        "status": task.status,
        "source_item_ids": list(source_item_ids),
        "sources": _source_labels(session, task.owner_user_id, list(source_item_ids)),
        "created_at": task.created_at,
        "updated_at": task.updated_at,
    }
    if rel_ctx:
        result["relationship_context"] = rel_ctx
    return result


_KIND_FALLBACK = {"text": "Note", "url": "Saved link", "pdf": "PDF", "image": "Image", "voice": "Voice note"}


def _short(text: str, limit: int = 60) -> str:
    if len(text) <= limit:
        return text
    cut = text[:limit].rsplit(" ", 1)[0].rstrip(" ,.;:-")
    return f"{cut}…"


def _source_label(item: "InboxItemRecord") -> str:
    """What a person would call this note: its first line (its title), never an internal number."""
    for value in (item.title, (item.raw_text or "").split("[AI description")[0]):
        lines = [ln.strip() for ln in (value or "").splitlines() if ln.strip()]
        if lines and not lines[0].startswith("["):
            if item.item_type == "text" or value is item.title:
                return _short(lines[0].rstrip("…").rstrip(".").strip() or lines[0])
    name = (item.original_filename or "").rsplit(".", 1)[0].replace("-", " ").replace("_", " ").strip()
    return (name[:1].upper() + name[1:]) if name else _KIND_FALLBACK.get(item.item_type, "Note")


def _source_labels(session, owner_id, item_ids: list[int]) -> list[dict]:
    if not item_ids:
        return []
    rows = session.scalars(
        select(InboxItemRecord).where(
            InboxItemRecord.id.in_(item_ids), InboxItemRecord.owner_user_id == owner_id
        )
    ).all()
    by_id = {r.id: r for r in rows}
    from app.services.classification import classification_view
    sources = []
    for i in item_ids:
        if i in by_id:
            entry = {"id": i, "label": _source_label(by_id[i]), "kind": by_id[i].item_type}
            meaning = classification_view(session, by_id[i])
            if meaning and meaning.get("primary_type"):
                entry["classification"] = meaning
            from app.services.extraction import view as extraction_view
            extracted = extraction_view(session, by_id[i])
            if extracted and extracted.get("data"):
                entry["extraction"] = extracted
            sources.append(entry)
    return sources


def list_tasks_from_db(status_filter: str = TASK_OPEN, due_date: Optional[str] = None) -> list[dict]:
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
        else:
            statement = statement.where(TaskRecord.status.in_(TASK_STATUSES))
        if due_date:
            statement = statement.where(TaskRecord.due_on == due_date)
        tasks = session.scalars(statement).all()
        return [_task_to_dict(session, task) for task in tasks]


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
            task.updated_at = datetime.now(timezone.utc).isoformat()
            try:
                from app.services.relationships import sync_task_relationship_status
                sync_task_relationship_status(session, owner_id, task.id, task_status)
            except Exception:
                pass
            session.commit()
        return _task_to_dict(session, task)


def add_pdf_item_to_db(
    original_filename: str,
    storage_path: str,
    mime_type: str,
    *,
    file_sha256: Optional[str] = None,
    allow_duplicate: bool = False,
) -> dict:
    """Persist uploaded PDF metadata before text extraction."""
    now = datetime.now(timezone.utc).isoformat()
    with SessionLocal() as session:
        item = InboxItemRecord(
            item_type=PDF_ITEM_TYPE,
            original_filename=original_filename,
            storage_path=storage_path,
            mime_type=mime_type,
            processing_status=STATUS_CAPTURED,
            allow_duplicate=1 if allow_duplicate else 0,
            owner_user_id=require_owner_id(),
            created_at=now,
        )
        session.add(item)
        session.flush()
        _upsert_capture_fingerprint(session, item, file_sha256=file_sha256)
        session.commit()
        return _item_to_dict(item)


def complete_pdf_item_processing(
    item_id: int,
    *,
    title: str,
    raw_text: str,
    extracted_text: str,
    mime_type: Optional[str],
    capture_meta: Optional[dict] = None,
    file_sha256: Optional[str] = None,
) -> Optional[dict]:
    owner_id = require_owner_id()
    with SessionLocal() as session:
        item = _owned_item(session, item_id, owner_id)
        if item is None:
            return None
        if capture_meta is not None:
            item.capture_meta = json.dumps(capture_meta, ensure_ascii=False)
        item.title = title
        item.raw_text = raw_text
        item.extracted_text = extracted_text
        item.mime_type = mime_type
        item.processing_status = STATUS_READY
        item.error_message = None
        item.updated_at = datetime.now(timezone.utc).isoformat()
        _upsert_capture_fingerprint(session, item, file_sha256=file_sha256)
        _sync_relationships_safely(session, item)
        session.commit()
        return _item_to_dict(item)


def add_image_item_to_db(
    original_filename: str,
    storage_path: str,
    mime_type: str,
    *,
    file_sha256: Optional[str] = None,
    allow_duplicate: bool = False,
) -> dict:
    """Persist uploaded image metadata before OCR/description."""
    now = datetime.now(timezone.utc).isoformat()
    with SessionLocal() as session:
        item = InboxItemRecord(
            item_type=IMAGE_ITEM_TYPE,
            original_filename=original_filename,
            storage_path=storage_path,
            mime_type=mime_type,
            processing_status=STATUS_CAPTURED,
            allow_duplicate=1 if allow_duplicate else 0,
            owner_user_id=require_owner_id(),
            created_at=now,
        )
        session.add(item)
        session.flush()
        _upsert_capture_fingerprint(session, item, file_sha256=file_sha256)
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
    capture_meta: Optional[dict] = None,
    file_sha256: Optional[str] = None,
) -> Optional[dict]:
    owner_id = require_owner_id()
    with SessionLocal() as session:
        item = _owned_item(session, item_id, owner_id)
        if item is None:
            return None
        if capture_meta is not None:
            item.capture_meta = json.dumps(capture_meta, ensure_ascii=False)
        item.title = title
        item.raw_text = raw_text
        item.extracted_text = extracted_text
        item.ai_description = ai_description
        item.mime_type = mime_type
        item.processing_status = STATUS_READY
        item.error_message = None
        item.updated_at = datetime.now(timezone.utc).isoformat()
        _upsert_capture_fingerprint(session, item, file_sha256=file_sha256)
        _sync_relationships_safely(session, item)
        session.commit()
        return _item_to_dict(item)


def add_voice_item_to_db(
    original_filename: str,
    storage_path: str,
    mime_type: str,
    *,
    file_sha256: Optional[str] = None,
    allow_duplicate: bool = False,
) -> dict:
    """Persist uploaded voice note metadata before transcription."""
    now = datetime.now(timezone.utc).isoformat()
    with SessionLocal() as session:
        item = InboxItemRecord(
            item_type=VOICE_ITEM_TYPE,
            original_filename=original_filename,
            storage_path=storage_path,
            mime_type=mime_type,
            processing_status=STATUS_CAPTURED,
            allow_duplicate=1 if allow_duplicate else 0,
            owner_user_id=require_owner_id(),
            created_at=now,
        )
        session.add(item)
        session.flush()
        _upsert_capture_fingerprint(session, item, file_sha256=file_sha256)
        session.commit()
        return _item_to_dict(item)


def complete_voice_item_processing(
    item_id: int,
    *,
    title: str,
    raw_text: str,
    extracted_text: str,
    mime_type: Optional[str],
    file_sha256: Optional[str] = None,
) -> Optional[dict]:
    owner_id = require_owner_id()
    with SessionLocal() as session:
        item = _owned_item(session, item_id, owner_id)
        if item is None:
            return None
        if (item.extracted_text or "").strip():
            # Re-transcribing: the transcript being replaced stays in history.
            _snapshot_item_text(session, item, raw_text)
        item.title = title
        item.raw_text = raw_text
        item.extracted_text = extracted_text
        item.mime_type = mime_type
        item.processing_status = STATUS_READY
        item.error_message = None
        item.updated_at = datetime.now(timezone.utc).isoformat()
        _upsert_capture_fingerprint(session, item, file_sha256=file_sha256)
        _sync_relationships_safely(session, item)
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
        item.updated_at = datetime.now(timezone.utc).isoformat()
        _upsert_capture_fingerprint(session, item)
        _sync_relationships_safely(session, item)
        session.commit()
        return _item_to_dict(item)


def add_url_item_to_db(url: str, *, allow_duplicate: bool = False) -> dict:
    """Persist URL first (captured), then return the row for processing."""
    now = datetime.now(timezone.utc).isoformat()
    with SessionLocal() as session:
        item = InboxItemRecord(
            item_type=URL_ITEM_TYPE,
            source_url=url,
            processing_status=STATUS_CAPTURED,
            allow_duplicate=1 if allow_duplicate else 0,
            owner_user_id=require_owner_id(),
            created_at=now,
        )
        session.add(item)
        session.flush()
        _upsert_capture_fingerprint(session, item)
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
        item.updated_at = datetime.now(timezone.utc).isoformat()
        _sync_relationships_safely(session, item)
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
        item.updated_at = datetime.now(timezone.utc).isoformat()
        _upsert_capture_fingerprint(session, item)
        _sync_relationships_safely(session, item)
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
        item.updated_at = datetime.now(timezone.utc).isoformat()
        _sync_relationships_safely(session, item)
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
    *,
    said_today: bool = False,
) -> Optional[dict]:
    """Confirm (or change) when a task is due. Confirming the same words keeps the day they
    were written; new words, or words said again today in chat (`said_today`), count from today."""
    from app.attention.dates import parse_timing_phrase

    owner_id = require_owner_id()
    with SessionLocal() as session:
        task = _owned_task(session, task_id, owner_id)
        if task is None:
            return None
        if timing_text is not None and (said_today or timing_text != task.timing_text):
            task.timing_text = timing_text
            task.timing_anchor = _today_iso()
            task.timing_timezone = _timing_timezone_name()
        parsed = parse_timing_phrase(task.timing_text, reference=_anchor_date(task))
        task.due_on = parsed.normalized_iso
        task.due_confidence = "high" if parsed.due_date else parsed.confidence
        task.timing_confirmed = 1
        task.updated_at = datetime.now(timezone.utc).isoformat()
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
        task.updated_at = datetime.now(timezone.utc).isoformat()
        session.commit()
        return _task_to_dict(session, task)


def set_task_reminder_in_db(task_id: int, reminder_iso_date: str) -> Optional[dict]:
    owner_id = require_owner_id()
    with SessionLocal() as session:
        task = _owned_task(session, task_id, owner_id)
        if task is None:
            return None
        task.reminder_at = reminder_iso_date
        task.updated_at = datetime.now(timezone.utc).isoformat()
        session.commit()
        return _task_to_dict(session, task)


def get_attention_board(task_records: Optional[list[dict]] = None) -> dict:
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
        "outdated": [],
        "reference_date": today.isoformat(),
    }
    stale_sources = outdated_item_ids()
    tasks = task_records if task_records is not None else list_tasks_from_db(status_filter=TASK_OPEN)
    for task in tasks:
        if task.get("status") != TASK_OPEN:
            continue
        sources = set(task.get("source_item_ids") or [])
        if sources and sources <= stale_sources:
            # Every note behind this task was cancelled by a newer one: keep it out of Today.
            board["outdated"].append({**task, "attention_bucket": "outdated"})
            continue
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
    # Order that reads like a day: what is next comes first. Timed tasks by clock time, then by priority.
    rank = {"High": 0, "Medium": 1, "Low": 2}
    clock = lambda e: e.get("start_time") or "99:99"
    when = lambda e: e.get("normalized_due_on") or "9999-99-99"
    board["today"].sort(key=lambda e: (clock(e), rank.get(e.get("priority"), 9), e["id"]))
    board["upcoming"].sort(key=lambda e: (when(e), clock(e), rank.get(e.get("priority"), 9), e["id"]))
    board["overdue"].sort(key=lambda e: (when(e), rank.get(e.get("priority"), 9), e["id"]))
    return board


def get_daily_briefing(board: Optional[dict] = None, *, relationships: Optional[dict] = None) -> dict:
    """Return a deterministic, evidence-backed daily briefing for the current owner.

    Task dates and relationship records are facts stored by Life Inbox.  We deliberately
    do not ask a model to produce this summary: that keeps the Home request quick and
    prevents the briefing from making up a commitment or blocker.
    """
    board = board if board is not None else get_attention_board()
    if relationships is None:
        # Kept as a local import so the database module does not create a module-load
        # cycle with the relationship service.
        from app.services.relationships import get_attention_relationships
        relationships = get_attention_relationships()
    relationships = relationships or {}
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
    # The heaviest day in the next two weeks (a multi-day task counts on every day it covers).
    busiest = None
    try:
        start = date.fromisoformat(board["reference_date"])
        horizon = start + timedelta(days=14)
        load: dict[date, int] = {}
        for entry in board["today"] + board["upcoming"]:
            first = date.fromisoformat(entry.get("normalized_due_on") or entry["due_on"])
            last = date.fromisoformat(entry["due_end_on"]) if entry.get("due_end_on") else first
            day = max(first, start)
            while day <= min(last, horizon):
                load[day] = load.get(day, 0) + 1
                day += timedelta(days=1)
        if load:
            top_day, top_count = max(load.items(), key=lambda kv: (kv[1], -kv[0].toordinal()))
            if top_count >= 3:
                busiest = {"date": top_day.isoformat(), "count": top_count, "label": f"{top_day:%a} {top_day.day} {top_day:%b}"}
    except (KeyError, TypeError, ValueError):
        busiest = None
    commitment_records = list(relationships.get("pending_commitments") or [])[:3]
    follow_up_records = list(relationships.get("follow_ups") or [])[:3]
    blocker_records = list(relationships.get("waiting_or_blocked") or [])[:3]
    summary_parts = []
    if board["overdue"]:
        summary_parts.append(f"{len(board['overdue'])} overdue {('task' if len(board['overdue']) == 1 else 'tasks')}")
    if board["today"]:
        summary_parts.append(f"{len(board['today'])} due today")
    if board["upcoming"]:
        summary_parts.append(f"{len(board['upcoming'])} upcoming")
    if blocker_records:
        summary_parts.append(f"{len(blocker_records)} recorded {('blocker' if len(blocker_records) == 1 else 'blockers')}")
    elif follow_up_records:
        summary_parts.append(f"{len(follow_up_records)} pending {('follow-up' if len(follow_up_records) == 1 else 'follow-ups')}")
    elif commitment_records:
        summary_parts.append(f"{len(commitment_records)} pending {('commitment' if len(commitment_records) == 1 else 'commitments')}")
    summary = ", ".join(summary_parts).capitalize() + "." if summary_parts else "No dated open tasks or recorded follow-ups today."
    if busiest:
        summary += f" Busiest day ahead: {busiest['label']} with {busiest['count']} tasks."
    focus_suggestion = suggestions[0] if suggestions else None
    if focus_suggestion:
        focus_suggestion = {
            **focus_suggestion,
            "kind": "deterministic_suggestion",
            "label": "Suggested focus",
            "explanation": f"Start with this task because it is {focus_suggestion['reason']}.",
        }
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
        "focus_suggestion": focus_suggestion,
        "relationships": {
            "pending_commitments": commitment_records,
            "follow_ups": follow_up_records,
            "blockers": blocker_records,
        },
        "busiest_day": busiest,
        "summary": summary,
    }


def save_calendar_receipt(
    *,
    draft_id: str,
    task_id: int,
    provider: str,
    status: str,
    payload: dict,
) -> dict:
    now = datetime.now(timezone.utc).isoformat()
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


def find_calendar_receipt(draft_id: str) -> Optional[dict]:
    """The receipt already saved for this draft, so confirming twice never acts twice."""
    owner_id = require_owner_id()
    with SessionLocal() as session:
        receipt = session.scalars(
            select(CalendarActionReceiptRecord)
            .join(TaskRecord, TaskRecord.id == CalendarActionReceiptRecord.task_id)
            .where(
                CalendarActionReceiptRecord.draft_id == draft_id,
                TaskRecord.owner_user_id == owner_id,
            )
            .order_by(CalendarActionReceiptRecord.id.asc())
            .limit(1)
        ).first()
        if receipt is None:
            return None
        return {
            "id": receipt.id,
            "draft_id": receipt.draft_id,
            "task_id": receipt.task_id,
            "provider": receipt.provider,
            "status": receipt.status,
            "payload": json.loads(receipt.payload_json),
            "created_at": receipt.created_at,
        }


def verify_tasks_saved(todos: list[dict]) -> dict:
    """Read the tasks back from the database; "saved" is only claimed if they are really there."""
    owner_id = require_owner_id()
    wanted = [t["task"] for t in todos]
    with SessionLocal() as session:
        stored = set(
            session.scalars(
                select(TaskRecord.text).where(TaskRecord.owner_user_id == owner_id)
            ).all()
        )
    found = sum(1 for text in wanted if text in stored)
    return {"checked": len(wanted), "found": found, "ok": found == len(wanted)}


def _topic_to_dict(topic: TopicRecord, item_count: int = 0) -> dict:
    return {
        "id": topic.id,
        "name": topic.name,
        "description": topic.description,
        "archived": bool(topic.archived),
        "is_custom": topic.name not in DEFAULT_TOPIC_NAMES,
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
    now = datetime.now(timezone.utc).isoformat()
    owner_id = require_owner_id()
    with SessionLocal() as session:
        ensure_default_topics(session, owner_user_id=owner_id)
        existing = session.scalars(
            select(TopicRecord).where(
                func.lower(TopicRecord.name) == name.lower(),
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
        topic.updated_at = datetime.now(timezone.utc).isoformat()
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
        insight.updated_at = datetime.now(timezone.utc).isoformat()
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
        "extraction_links": {"a": f"/api/items/{row.item_id_a}/extraction", "b": f"/api/items/{row.item_id_b}/extraction"},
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


def get_organization_dashboard(target_date: Optional[str] = None) -> dict:
    owner_id = require_owner_id()
    from app.attention.dates import configured_timezone
    tz = configured_timezone()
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

        dashboard = {
            "topics": topics,
            "item_count": len(items),
            "high_priority": high_priority[:20],
            "open_tasks": open_tasks[:20],
            "recently_captured": items[:10],
            "needs_review": needs_review[:20],
            "related_items": relations[:20],
            "analysis": latest,
        }

        if target_date:
            try:
                target_d = date.fromisoformat(target_date)
            except (ValueError, TypeError):
                target_d = None

            if target_d is not None:
                all_tasks = session.scalars(
                    select(TaskRecord)
                    .where(TaskRecord.owner_user_id == owner_id)
                    .order_by(TaskRecord.id.asc())
                ).all()

                priority_order = {"High": 0, "Medium": 1, "Low": 2}
                tasks_due = []
                tasks_pending_due = []
                tasks_completed_due = []
                tasks_completed_on_date = []
                overdue_tasks = []

                for task in all_tasks:
                    _ensure_task_due_fields(task)
                    td = _task_to_dict(session, task)
                    due_d = None
                    if task.due_on:
                        try:
                            due_d = date.fromisoformat(task.due_on[:10])
                        except (ValueError, TypeError):
                            due_d = None

                    # Check completed on date using actual completion timestamp in configured timezone
                    completed_on_date = False
                    if task.status == TASK_COMPLETED and task.updated_at:
                        comp_d = _iso_to_local_date(task.updated_at, tz)
                        if comp_d == target_d:
                            completed_on_date = True
                            tasks_completed_on_date.append(td)

                    # Check due on target date
                    if due_d == target_d:
                        tasks_due.append(td)
                        if task.status == TASK_OPEN:
                            tasks_pending_due.append(td)
                        elif task.status == TASK_COMPLETED:
                            tasks_completed_due.append(td)

                    # Check overdue from earlier dates (only open tasks where due_date < target_date)
                    if task.status == TASK_OPEN and due_d is not None and due_d < target_d:
                        overdue_tasks.append(td)

                # Sort tasks
                tasks_due.sort(key=lambda t: (
                    0 if t["status"] == TASK_OPEN else 1,
                    priority_order.get(t.get("priority"), 9),
                    t.get("id") or 0
                ))
                overdue_tasks.sort(key=lambda t: (
                    t.get("due_on") or "9999",
                    priority_order.get(t.get("priority"), 9),
                    t.get("id") or 0
                ))

                # Captured on date
                captured_on_date = [
                    item for item in items
                    if _iso_to_local_date(item.get("created_at"), tz) == target_d
                ]

                # Focus session stats for target date
                focus_data = focus_overview(target_date)

                dashboard["date_focus"] = {
                    "date": target_date,
                    "formatted_date": target_d.strftime("%A, %B %d, %Y"),
                    "tasks_due": tasks_due,
                    "tasks_due_count": len(tasks_due),
                    "tasks_pending_count": len(tasks_pending_due),
                    "tasks_completed_due_count": len(tasks_completed_due),
                    "tasks_completed_on_date_count": len(tasks_completed_on_date),
                    "tasks_completed_on_date": tasks_completed_on_date,
                    "overdue_count": len(overdue_tasks),
                    "overdue_tasks": overdue_tasks,
                    "captured_on_date": captured_on_date,
                    "captured_count": len(captured_on_date),
                    "focus_seconds": focus_data.get("focus_seconds_today", 0),
                    "completed_focus_sessions": focus_data.get("completed_sessions_today", 0),
                }

        return dashboard


# ---- Assistant: preferences and tasks made from chat -------------------------------------------

def _pref_to_dict(row: UserPreferenceRecord) -> dict:
    return {
        "key": row.pref_key,
        "value": row.pref_value,
        "label": row.label,
        "source": row.source,
        "updated_at": row.updated_at,
    }


SETTING_KEYS = {"ai_enabled", "notifications", "alerts_read", "writing", "appearance_theme"}


def get_appearance_settings() -> dict:
    """Return the current owner's validated appearance choice."""
    raw = get_preference_value("appearance_theme")
    if raw:
        try:
            value = json.loads(raw)
            theme = value.get("theme")
            mode = value.get("mode")
            if theme in {"classic", "cosmic", "cutie"} and mode in {"dark", "light"}:
                if theme == "cosmic":
                    return {"theme": theme, "mode": "dark"}
                if theme == "cutie":
                    return {"theme": theme, "mode": "light"}
                return {"theme": theme, "mode": mode}
        except (ValueError, AttributeError, TypeError):
            pass
    return {"theme": "classic", "mode": "dark"}


def list_preferences(*, include_settings: bool = False) -> list[dict]:
    """Things the person asked to be remembered. App settings (AI on/off, notifications) are
    stored alongside but are not "about you", so they are left out unless asked for."""
    owner_id = require_owner_id()
    with SessionLocal() as session:
        rows = session.scalars(
            select(UserPreferenceRecord)
            .where(UserPreferenceRecord.owner_user_id == owner_id)
            .order_by(UserPreferenceRecord.id.asc())
        ).all()
        return [_pref_to_dict(r) for r in rows if include_settings or r.pref_key not in SETTING_KEYS]


def set_preference(key: str, value: str, label: str, source: str) -> dict:
    now = datetime.now(timezone.utc).isoformat()
    owner_id = require_owner_id()
    with SessionLocal() as session:
        row = session.scalars(
            select(UserPreferenceRecord).where(
                UserPreferenceRecord.owner_user_id == owner_id,
                UserPreferenceRecord.pref_key == key,
            )
        ).first()
        if row is None:
            row = UserPreferenceRecord(
                owner_user_id=owner_id,
                pref_key=key,
                pref_value=value,
                label=label,
                source=source,
                created_at=now,
                updated_at=now,
            )
            session.add(row)
        else:
            row.pref_value, row.label, row.source, row.updated_at = value, label, source, now
        session.commit()
        return _pref_to_dict(row)


def delete_preference(key: str) -> bool:
    owner_id = require_owner_id()
    with SessionLocal() as session:
        row = session.scalars(
            select(UserPreferenceRecord).where(
                UserPreferenceRecord.owner_user_id == owner_id,
                UserPreferenceRecord.pref_key == key,
            )
        ).first()
        if row is None:
            return False
        session.delete(row)
        session.commit()
        return True


# Saved places deliberately reuse the owner-scoped preference store. They are
# user-authored working context, not an AI-derived record, and need no schema.
SAVED_PLACE_PREFIX = "saved_place:"


def list_saved_places() -> list[dict]:
    owner_id = require_owner_id()
    with SessionLocal() as session:
        rows = session.scalars(
            select(UserPreferenceRecord).where(
                UserPreferenceRecord.owner_user_id == owner_id,
                UserPreferenceRecord.pref_key.like(f"{SAVED_PLACE_PREFIX}%"),
            ).order_by(UserPreferenceRecord.updated_at.desc())
        ).all()
        places = []
        for row in rows:
            try:
                place = json.loads(row.pref_value)
            except (TypeError, json.JSONDecodeError):
                continue
            if isinstance(place, dict) and place.get("id") and place.get("project"):
                places.append({**place, "updated_at": row.updated_at})
        return places


def save_place_in_db(payload: dict) -> dict:
    """Persist a user-confirmed resume point and reject foreign source links."""
    import uuid

    owner_id = require_owner_id()
    place_id = str(payload.get("id") or uuid.uuid4().hex)
    if not re.fullmatch(r"[A-Za-z0-9_-]{1,64}", place_id):
        raise ValueError("Invalid saved place id.")
    item_ids = sorted({int(value) for value in payload.get("item_ids", [])})
    task_ids = sorted({int(value) for value in payload.get("task_ids", [])})
    with SessionLocal() as session:
        if item_ids:
            owned_items = set(session.scalars(select(InboxItemRecord.id).where(
                InboxItemRecord.owner_user_id == owner_id, InboxItemRecord.id.in_(item_ids)
            )).all())
            if owned_items != set(item_ids):
                raise ValueError("A linked item was not found.")
        if task_ids:
            owned_tasks = set(session.scalars(select(TaskRecord.id).where(
                TaskRecord.owner_user_id == owner_id, TaskRecord.id.in_(task_ids)
            )).all())
            if owned_tasks != set(task_ids):
                raise ValueError("A linked task was not found.")
    place = {
        "id": place_id,
        "project": payload["project"].strip(),
        "current_objective": payload.get("current_objective"),
        "last_completed_step": payload.get("last_completed_step"),
        "unfinished_work": payload.get("unfinished_work"),
        "decisions": payload.get("decisions"),
        "blockers": payload.get("blockers"),
        "people": [str(name).strip() for name in payload.get("people", []) if str(name).strip()],
        "next_action": payload.get("next_action"),
        "item_ids": item_ids,
        "task_ids": task_ids,
    }
    saved = set_preference(
        f"{SAVED_PLACE_PREFIX}{place_id}", json.dumps(place, ensure_ascii=False),
        f"Saved place: {place['project']}", "saved_place",
    )
    return {**place, "updated_at": saved["updated_at"]}


def delete_saved_place(place_id: str) -> bool:
    if not re.fullmatch(r"[A-Za-z0-9_-]{1,64}", place_id):
        return False
    return delete_preference(f"{SAVED_PLACE_PREFIX}{place_id}")


def create_task_from_chat(
    *,
    text: str,
    priority: str,
    timing_text: Optional[str],
    source_text: Optional[str],
    idempotency_key: str,
) -> tuple[dict, bool]:
    """Make one task (and keep what the person said as its source note).

    The same idempotency key always returns the first task, so a retry after a timeout
    never makes a second one. Returns (task, created).
    """
    from app.attention.dates import parse_timing_phrase

    owner_id = require_owner_id()
    dedup = f"chat:{owner_id}:{idempotency_key}"
    now = datetime.now(timezone.utc).isoformat()
    with SessionLocal() as session:
        existing = session.scalars(
            select(TaskRecord).where(TaskRecord.dedup_key == dedup)
        ).first()
        if existing is not None:
            if existing.owner_user_id != owner_id:
                raise ValueError("Task not found")
            return _task_to_dict(session, existing), False
        item = None
        if source_text:
            item = InboxItemRecord(
                item_type=TEXT_ITEM_TYPE,
                raw_text=source_text,
                processing_status=READY_STATUS,
                owner_user_id=owner_id,
                created_at=now,
            )
            session.add(item)
            session.flush()
        anchor = _today_iso()
        parsed = parse_timing_phrase(timing_text, reference=date.fromisoformat(anchor))
        task = TaskRecord(
            text=text,
            priority=priority,
            timing_text=timing_text,
            ai_timing_text=None,
            timing_confirmed=1 if timing_text else 0,
            due_on=parsed.normalized_iso,
            due_confidence="high" if parsed.due_date else parsed.confidence,
            timing_anchor=anchor,
            timing_timezone=_timing_timezone_name(),
            status=TASK_OPEN,
            dedup_key=dedup,
            owner_user_id=owner_id,
            created_at=now,
            updated_at=now,
        )
        session.add(task)
        session.flush()
        if item is not None:
            session.add(TaskSourceItemRecord(task_id=task.id, item_id=item.id))
            session.flush()
            _sync_relationships_safely(session, item)
        session.commit()
        return _task_to_dict(session, task), True


def create_task_for_item(
    item_id: int,
    *,
    text: Optional[str],
    priority: str,
    due_on: Optional[str],
    reminder_at: Optional[str],
    warn_on_duplicate: bool = False,
    save_anyway: bool = False,
) -> Optional[dict]:
    """The task the person set up while saving this capture (their date, priority, reminder).

    One per capture: saving the same settings again returns the same task. None when the
    item is not this owner's. Organize leaves notes with such a task alone, so it is never
    made twice."""
    owner_id = require_owner_id()
    dedup = f"capture:{owner_id}:{item_id}"
    now = datetime.now(timezone.utc).isoformat()
    with SessionLocal() as session:
        item = _owned_item(session, item_id, owner_id)
        if item is None:
            return None
        task = session.scalars(select(TaskRecord).where(TaskRecord.dedup_key == dedup)).first()
        effective_text = (text or "").strip()[:200] or _source_label(item)
        if task is None and warn_on_duplicate and not save_anyway:
            from app.services.duplicate import DuplicateDetectionService

            dup_res = DuplicateDetectionService.check_task_duplicate_in_session(
                session,
                owner_id,
                effective_text,
                due_on=due_on,
                exclude_dedup_key=dedup,
            )
            if dup_res.get("is_duplicate") and dup_res.get("matching_task"):
                raise DuplicateTaskError(
                    dup_res.get("explanation") or "A similar open task already exists.",
                    dup_res["matching_task"],
                    assessment_category=dup_res.get("assessment_category") or "POSSIBLE_TASK_DUPLICATE",
                    similarity=float(dup_res.get("similarity") or 0.85),
                    explanation=dup_res.get("explanation"),
                )
        if task is None:
            task = TaskRecord(
                text=effective_text,
                status=TASK_OPEN,
                dedup_key=dedup,
                owner_user_id=owner_id,
                created_at=now,
            )
            session.add(task)
        task.priority = priority
        task.timing_text = due_on
        task.ai_timing_text = None
        task.timing_confirmed = 1 if due_on else 0
        task.due_on = due_on
        task.due_confidence = "high" if due_on else None
        task.timing_anchor = _today_iso()
        task.timing_timezone = _timing_timezone_name()
        task.reminder_at = reminder_at
        task.updated_at = now
        session.flush()
        if session.get(TaskSourceItemRecord, (task.id, item.id)) is None:
            session.add(TaskSourceItemRecord(task_id=task.id, item_id=item.id))
        session.flush()
        _sync_relationships_safely(session, item)
        session.commit()
        return _task_to_dict(session, task)


def list_task_proposals() -> list[dict]:
    """Tasks Organize found, waiting for a yes, grouped by the note they came from."""
    owner_id = require_owner_id()
    with SessionLocal() as session:
        tasks = session.scalars(
            select(TaskRecord)
            .where(TaskRecord.owner_user_id == owner_id, TaskRecord.status == TASK_PROPOSED)
            .order_by(TaskRecord.id.asc())
        ).all()
        groups: dict[tuple, dict] = {}
        for task in tasks:
            data = _task_to_dict(session, task)
            key = tuple(data["source_item_ids"])
            if key not in groups:
                groups[key] = {"item_ids": list(key), "sources": data["sources"], "tasks": []}
            groups[key]["tasks"].append(data)
        return list(groups.values())


def resolve_task_proposals(task_ids: list[int], *, accept: bool) -> list[dict]:
    """Add the chosen proposals as open tasks, or decline them. Only this owner's proposals
    change; anything else in the list (another person's, already decided) is left alone."""
    owner_id = require_owner_id()
    now = datetime.now(timezone.utc).isoformat()
    with SessionLocal() as session:
        tasks = session.scalars(
            select(TaskRecord).where(
                TaskRecord.id.in_(set(task_ids)),
                TaskRecord.owner_user_id == owner_id,
                TaskRecord.status == TASK_PROPOSED,
            )
        ).all()
        for task in tasks:
            task.status = TASK_OPEN if accept else TASK_DECLINED
            task.updated_at = now
        session.commit()
        return [_task_to_dict(session, task) for task in tasks]


def _items_with_capture_tasks(session, owner_id: int) -> set[int]:
    return set(
        session.scalars(
            select(TaskSourceItemRecord.item_id)
            .join(TaskRecord, TaskRecord.id == TaskSourceItemRecord.task_id)
            .where(TaskRecord.owner_user_id == owner_id, TaskRecord.dedup_key.like("capture:%"))
        )
    )


def delete_task_from_db(task_id: int) -> bool:
    """Remove one of this owner's tasks entirely (the copilot's Undo), with its source links and reminder logs."""
    owner_id = require_owner_id()
    with SessionLocal() as session:
        task = _owned_task(session, task_id, owner_id)
        if task is None:
            return False
        for model in (TaskSourceItemRecord, ReminderDeliveryRecord, CalendarActionReceiptRecord):
            for row in session.scalars(select(model).where(model.task_id == task_id)).all():
                session.delete(row)
        session.delete(task)
        session.commit()
        return True


def delete_all_tasks_from_db() -> int:
    """Permanently remove all of the current owner's tasks and task-only records."""
    owner_id = require_owner_id()
    with SessionLocal() as session:
        task_ids = list(
            session.scalars(
                select(TaskRecord.id).where(TaskRecord.owner_user_id == owner_id)
            )
        )
        if not task_ids:
            return 0

        for model in (TaskSourceItemRecord, ReminderDeliveryRecord, CalendarActionReceiptRecord):
            for row in session.scalars(
                select(model).where(model.task_id.in_(task_ids))
            ).all():
                session.delete(row)
        for task_id in task_ids:
            session.delete(session.get(TaskRecord, task_id))
        session.commit()
        return len(task_ids)


def clear_current_owner_data() -> dict:
    """Permanently clear product data for exactly the current owner, not their login."""
    owner_id = require_owner_id()
    with SessionLocal() as session:
        item_count = session.scalar(select(func.count()).select_from(InboxItemRecord).where(
            InboxItemRecord.owner_user_id == owner_id)) or 0
        task_count = session.scalar(select(func.count()).select_from(TaskRecord).where(
            TaskRecord.owner_user_id == owner_id)) or 0
        # Keep the user account. Reverse dependency order removes derived children first.
        for table in reversed(Base.metadata.sorted_tables):
            owner_column = table.c.get("owner_user_id")
            if owner_column is not None:
                session.execute(delete(table).where(owner_column == owner_id))
        session.commit()
    return {"deleted_items": int(item_count), "deleted_tasks": int(task_count)}


def get_task_for_owner(task_id: int) -> Optional[dict]:
    owner_id = require_owner_id()
    with SessionLocal() as session:
        task = _owned_task(session, task_id, owner_id)
        return None if task is None else _task_to_dict(session, task)


def get_preference_value(key: str, default: Optional[str] = None) -> Optional[str]:
    owner_id = require_owner_id()
    with SessionLocal() as session:
        row = session.scalars(
            select(UserPreferenceRecord).where(
                UserPreferenceRecord.owner_user_id == owner_id,
                UserPreferenceRecord.pref_key == key,
            )
        ).first()
        return row.pref_value if row else default


def log_ai_payload(*, feature: str, template: Optional[str], chars: int, items: int, redactions: dict, preview: Optional[str]) -> None:
    owner_id = require_owner_id()
    with SessionLocal() as session:
        session.add(
            AiPayloadRecord(
                owner_user_id=owner_id, feature=feature, template=template,
                sent_at=datetime.now(timezone.utc).isoformat(), chars=chars, items=items,
                redactions=json.dumps(redactions), preview=preview,
            )
        )
        session.flush()
        old = session.scalars(
            select(AiPayloadRecord.id)
            .where(AiPayloadRecord.owner_user_id == owner_id)
            .order_by(AiPayloadRecord.id.desc())
            .offset(20)
        ).all()
        for row_id in old:
            session.delete(session.get(AiPayloadRecord, row_id))
        session.commit()


def list_ai_payloads(limit: int = 5) -> list[dict]:
    owner_id = require_owner_id()
    with SessionLocal() as session:
        rows = session.scalars(
            select(AiPayloadRecord)
            .where(AiPayloadRecord.owner_user_id == owner_id)
            .order_by(AiPayloadRecord.id.desc())
            .limit(limit)
        ).all()
        return [
            {"feature": r.feature, "template": r.template, "sent_at": r.sent_at, "chars": r.chars,
             "items": r.items, "hidden": json.loads(r.redactions), "preview": r.preview}
            for r in rows
        ]


def log_route(*, route: str, intent: Optional[str], ms: int, tokens: int, cost_usd: float) -> None:
    """One row per answered request. Only the current person's own numbers are ever read back."""
    owner_id = require_owner_id()
    with SessionLocal() as session:
        session.add(RouteLogRecord(
            owner_user_id=owner_id, route=route, intent=intent, ms=ms, tokens=tokens,
            cost_usd=f"{cost_usd:.6f}", created_at=datetime.now(timezone.utc).isoformat(),
        ))
        session.flush()
        for row_id in session.scalars(
            select(RouteLogRecord.id).where(RouteLogRecord.owner_user_id == owner_id)
            .order_by(RouteLogRecord.id.desc()).offset(500)
        ).all():
            session.delete(session.get(RouteLogRecord, row_id))
        session.commit()


def route_summary() -> list[dict]:
    owner_id = require_owner_id()
    with SessionLocal() as session:
        rows = session.scalars(select(RouteLogRecord).where(RouteLogRecord.owner_user_id == owner_id)).all()
    out: dict[str, dict] = {}
    for r in rows:
        agg = out.setdefault(r.route, {"route": r.route, "calls": 0, "ms": 0, "tokens": 0, "cost": 0.0})
        agg["calls"] += 1
        agg["ms"] += r.ms
        agg["tokens"] += r.tokens
        agg["cost"] += float(r.cost_usd or 0)
    return [
        {"route": a["route"], "calls": a["calls"], "avg_ms": round(a["ms"] / a["calls"]),
         "avg_tokens": round(a["tokens"] / a["calls"]), "total_cost_usd": round(a["cost"], 6)}
        for a in sorted(out.values(), key=lambda a: a["route"])
    ]


# ---------- Ask conversations (chat history) ----------
CHAT_TITLE_MAX = 80
CHAT_DATA_MAX = 60_000  # a reply as shown, with its sources; anything bigger is kept without them


def _chat_title(text: str) -> str:
    line = " ".join(str(text or "").split())
    return line if len(line) <= CHAT_TITLE_MAX else line[: CHAT_TITLE_MAX - 1].rsplit(" ", 1)[0] + "…"


def _owned_chat(session, chat_id: int, owner_id: int) -> Optional["ChatRecord"]:
    chat = session.get(ChatRecord, chat_id)
    if chat is None or chat.owner_user_id != owner_id:
        return None
    return chat


def _chat_summary(session, chat: "ChatRecord") -> dict:
    last = session.scalars(
        select(ChatMessageRecord).where(ChatMessageRecord.chat_id == chat.id, ChatMessageRecord.role == "assistant")
        .order_by(ChatMessageRecord.id.desc()).limit(1)
    ).first()
    return {"id": chat.id, "title": chat.title or "New chat", "preview": " ".join((last.text if last else "").split())[:120],
            "created_at": chat.created_at, "updated_at": chat.updated_at}


def list_chats(query: Optional[str] = None, limit: int = 100) -> list[dict]:
    """This person's chats, latest first. A search matches the title or anything said in the chat."""
    owner_id = require_owner_id()
    with SessionLocal() as session:
        statement = select(ChatRecord).where(ChatRecord.owner_user_id == owner_id)
        words = (query or "").strip()
        if words:
            like = f"%{words}%"
            said = select(ChatMessageRecord.chat_id).where(ChatMessageRecord.text.ilike(like))
            statement = statement.where(or_(ChatRecord.title.ilike(like), ChatRecord.id.in_(said)))
        chats = session.scalars(statement.order_by(ChatRecord.updated_at.desc(), ChatRecord.id.desc()).limit(limit)).all()
        return [_chat_summary(session, chat) for chat in chats]


def create_chat(title: Optional[str] = None) -> dict:
    owner_id = require_owner_id()
    now = datetime.now(timezone.utc).isoformat()
    with SessionLocal() as session:
        chat = ChatRecord(owner_user_id=owner_id, title=_chat_title(title or ""), created_at=now, updated_at=now)
        session.add(chat)
        session.commit()
        return _chat_summary(session, chat)


def get_chat(chat_id: int) -> Optional[dict]:
    owner_id = require_owner_id()
    with SessionLocal() as session:
        chat = _owned_chat(session, chat_id, owner_id)
        if chat is None:
            return None
        messages = session.scalars(
            select(ChatMessageRecord).where(ChatMessageRecord.chat_id == chat.id).order_by(ChatMessageRecord.id.asc())
        ).all()
        return {
            **_chat_summary(session, chat),
            "messages": [
                {"id": m.id, "role": m.role, "text": m.text, "data": json.loads(m.data_json) if m.data_json else None,
                 "outcome": m.outcome, "created_at": m.created_at}
                for m in messages
            ],
        }


def add_chat_message(chat_id: int, *, role: str, text: str, data: Optional[dict] = None) -> Optional[dict]:
    """Keep one message. The chat takes its title from the first thing the person asked."""
    owner_id = require_owner_id()
    now = datetime.now(timezone.utc).isoformat()
    with SessionLocal() as session:
        chat = _owned_chat(session, chat_id, owner_id)
        if chat is None:
            return None
        data_json = json.dumps(data, ensure_ascii=False) if data is not None else None
        if data_json and len(data_json) > CHAT_DATA_MAX:
            data_json = None  # too big to keep as shown; the words are still kept
        message = ChatMessageRecord(chat_id=chat.id, role=role, text=text, data_json=data_json, created_at=now)
        session.add(message)
        if role == "user" and not chat.title:
            chat.title = _chat_title(text)
        chat.updated_at = now
        session.commit()
        return {"id": message.id, "role": role, "text": text, "created_at": now}


def set_chat_message_outcome(chat_id: int, message_id: int, outcome: str) -> bool:
    owner_id = require_owner_id()
    with SessionLocal() as session:
        chat = _owned_chat(session, chat_id, owner_id)
        message = session.get(ChatMessageRecord, message_id)
        if chat is None or message is None or message.chat_id != chat.id:
            return False
        message.outcome = outcome
        session.commit()
        return True


def rename_chat(chat_id: int, title: str) -> Optional[dict]:
    owner_id = require_owner_id()
    with SessionLocal() as session:
        chat = _owned_chat(session, chat_id, owner_id)
        if chat is None:
            return None
        chat.title = _chat_title(title)
        session.commit()
        return _chat_summary(session, chat)


def delete_chat(chat_id: int) -> bool:
    owner_id = require_owner_id()
    with SessionLocal() as session:
        chat = _owned_chat(session, chat_id, owner_id)
        if chat is None:
            return False
        session.query(ChatMessageRecord).filter(ChatMessageRecord.chat_id == chat.id).delete()
        session.delete(chat)
        session.commit()
        return True


# Classification follows committed canonical content writes, including imports
# and rich-capture extraction. The hook never makes a provider call.
from app.services.classification import install_hooks as _install_classification_hooks
from app.services.ai_cache import install_cache_invalidation_hooks as _install_cache_hooks
import sys as _classification_sys
_install_classification_hooks(SessionLocal, _classification_sys.modules[__name__])
_install_cache_hooks()


# ---------------------------------------------------------------------------
# Calendar: manual create / edit / range reads. These work on the same TaskRecord rows the
# Tasks page lists, always scoped to the current owner.
# ---------------------------------------------------------------------------

CALENDAR_STATUSES = (TASK_OPEN, TASK_COMPLETED)
CALENDAR_MAX_DAYS = 400
_SCHEDULE_FIELDS = ("due_on", "due_end_on", "start_time", "end_time")


def _check_schedule(due_on, due_end_on, start_time, end_time) -> None:
    """The one rulebook for a task's schedule. Raises ValueError with a message a person can read."""
    if not due_on and (due_end_on or start_time or end_time):
        raise ValueError("Pick a day before setting an end day or a time.")
    if end_time and not start_time:
        raise ValueError("Add a start time before an end time.")
    if due_end_on and due_on and due_end_on < due_on:
        raise ValueError("The end day cannot be before the start day.")
    if start_time and end_time and (due_end_on in (None, due_on)) and end_time <= start_time:
        raise ValueError("The end time must be after the start time.")


def create_scheduled_task(*, text, priority, due_on, due_end_on, start_time, end_time, category, description, reminder_at) -> dict:
    _check_schedule(due_on, due_end_on, start_time, end_time)
    owner_id = require_owner_id()
    now = datetime.now(timezone.utc).isoformat()
    with SessionLocal() as session:
        task = TaskRecord(
            text=text,
            priority=priority,
            timing_text=due_on,
            ai_timing_text=None,
            timing_confirmed=1 if due_on else 0,
            due_on=due_on,
            due_confidence="high" if due_on else None,
            timing_anchor=_today_iso(),
            timing_timezone=_timing_timezone_name(),
            reminder_at=reminder_at,
            due_end_on=due_end_on if due_end_on != due_on else None,
            start_time=start_time,
            end_time=end_time,
            category=category,
            description=description,
            status=TASK_OPEN,
            dedup_key=f"manual:{owner_id}:{uuid.uuid4().hex}",
            owner_user_id=owner_id,
            created_at=now,
            updated_at=now,
        )
        session.add(task)
        session.commit()
        return _task_to_dict(session, task)


def update_scheduled_task(task_id: int, changes: dict) -> Optional[dict]:
    """Apply only the fields the caller sent. Returns None when the task is not this owner's."""
    owner_id = require_owner_id()
    with SessionLocal() as session:
        task = _owned_task(session, task_id, owner_id)
        if task is None or task.status not in TASK_STATUSES:
            return None
        merged = {name: getattr(task, name) for name in _SCHEDULE_FIELDS}
        merged.update({name: changes[name] for name in _SCHEDULE_FIELDS if name in changes})
        if "due_on" in changes and not changes["due_on"]:
            merged.update(due_on=None, due_end_on=None, start_time=None, end_time=None)
        elif "due_on" in changes and changes["due_on"] != task.due_on and "due_end_on" not in changes and task.due_end_on and task.due_on:
            # Moving a multi-day task keeps its length.
            span = (date.fromisoformat(task.due_end_on) - date.fromisoformat(task.due_on)).days
            merged["due_end_on"] = (date.fromisoformat(changes["due_on"]) + timedelta(days=span)).isoformat()
        if merged["due_end_on"] == merged["due_on"]:
            merged["due_end_on"] = None
        _check_schedule(**merged)
        for name in _SCHEDULE_FIELDS:
            setattr(task, name, merged[name])
        if "due_on" in changes:
            if merged["due_on"]:
                task.timing_text = merged["due_on"]
                task.due_confidence = "high"
                task.timing_confirmed = 1
                task.timing_anchor = _today_iso()
                task.timing_timezone = _timing_timezone_name()
            else:
                task.timing_text = None
                task.due_confidence = None
                task.timing_confirmed = 0
            task.snoozed_until = None
        for name in ("text", "priority", "category", "description", "reminder_at"):
            if name in changes:
                setattr(task, name, changes[name])
        task.updated_at = datetime.now(timezone.utc).isoformat()
        session.commit()
        return _task_to_dict(session, task)


def list_calendar_tasks(start: str, end: str) -> dict:
    """Open and completed tasks that touch [start, end], plus every category this owner uses."""
    owner_id = require_owner_id()
    with SessionLocal() as session:
        last_day = func.coalesce(TaskRecord.due_end_on, TaskRecord.due_on)
        rows = session.scalars(
            select(TaskRecord)
            .where(
                TaskRecord.owner_user_id == owner_id,
                TaskRecord.status.in_(CALENDAR_STATUSES),
                TaskRecord.due_on.is_not(None),
                TaskRecord.due_on <= end,
                last_day >= start,
            )
            .order_by(TaskRecord.due_on.asc(), TaskRecord.start_time.asc(), TaskRecord.id.asc())
        ).all()
        categories = session.scalars(
            select(TaskRecord.category)
            .where(TaskRecord.owner_user_id == owner_id, TaskRecord.category.is_not(None), TaskRecord.category != "")
            .distinct()
        ).all()
        return {
            "tasks": [_task_to_dict(session, task) for task in rows],
            "categories": sorted(set(categories), key=str.lower),
        }
