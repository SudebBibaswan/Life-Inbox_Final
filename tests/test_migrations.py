import sqlite3
from pathlib import Path

import pytest
from alembic import command
from alembic.config import Config
from alembic.script import ScriptDirectory
from sqlalchemy import create_engine, inspect, text
from sqlalchemy.exc import IntegrityError
PROJECT_ROOT = Path(__file__).resolve().parent.parent


def test_intelligence_upgrade_preserves_existing_assistant_data(tmp_path, monkeypatch):
    monkeypatch.delenv("DATABASE_URL", raising=False)
    database_path = tmp_path / "existing_assistant.db"
    config = alembic_config(database_path)
    command.upgrade(config, "0013_assistant")
    with sqlite3.connect(database_path) as connection:
        owner = connection.execute("SELECT id FROM users ORDER BY id LIMIT 1").fetchone()[0]
        connection.execute("INSERT INTO inbox_items (id,item_type,raw_text,processing_status,owner_user_id,created_at) VALUES (1,'text','Send Acme quote','ready',?,'2026-10-17T12:00:00+00:00')", (owner,))
        connection.execute("INSERT INTO assistant_exchanges (id,owner_user_id,request_key,user_text,reply_text,mode,source_item_id,citations_json,created_at) VALUES (1,?,'test-request','Send Acme quote','Saved','capture_local',1,'[]','2026-10-17T12:00:00+00:00')", (owner,))
        connection.execute("INSERT INTO assistant_commitments (id,owner_user_id,exchange_id,source_item_id,title,context,kind,status,due_on,created_at,updated_at) VALUES (1,?,1,1,'Send Acme quote','Acme','commitment','open','2026-12-01','2026-10-17T12:00:00+00:00','2026-10-17T12:00:00+00:00')", (owner,))
    command.upgrade(config, "head")
    with sqlite3.connect(database_path) as connection:
        assert connection.execute("SELECT title,owner_user_id,due_on,details_json,target_commitment_id FROM assistant_commitments").fetchone() == ("Send Acme quote", owner, "2026-12-01", "{}", None)
        assert connection.execute("SELECT user_text,meta_json FROM assistant_exchanges").fetchone() == ("Send Acme quote", "{}")


def alembic_config(database_path: Path) -> Config:
    config = Config(str(PROJECT_ROOT / "alembic.ini"))
    config.set_main_option("script_location", str(PROJECT_ROOT / "migrations"))
    config.set_main_option("sqlalchemy.url", f"sqlite:///{database_path}")
    return config


def test_brevo_upgrade_preserves_existing_gmail_preferences_and_receipts(tmp_path, monkeypatch):
    monkeypatch.delenv("DATABASE_URL", raising=False)
    database_path = tmp_path / "gmail_before_brevo.db"
    config = alembic_config(database_path)
    command.upgrade(config, "0019_activity_history")
    with sqlite3.connect(database_path) as connection:
        owner = connection.execute("SELECT id FROM users ORDER BY id LIMIT 1").fetchone()[0]
        connection.execute("INSERT INTO email_alert_preferences (owner_user_id,address,timezone_name,daily_hour,enabled,include_titles) VALUES (?,'owner@gmail.com','UTC',9,1,0)", (owner,))
        connection.execute("INSERT INTO email_alert_deliveries (owner_user_id,dedupe_key,local_day,kind,state,created_at) VALUES (?,'existing-test','2030-01-02','test','accepted','2030-01-02T12:00:00+00:00')", (owner,))
    command.upgrade(config, "head")
    with sqlite3.connect(database_path) as connection:
        assert connection.execute("SELECT address,enabled,provider FROM email_alert_preferences").fetchone() == ("owner@gmail.com", 1, "gmail")
        assert connection.execute("SELECT state,provider,attempts,payload_json FROM email_alert_deliveries").fetchone() == ("accepted", "gmail", 0, "{}")


def test_upgrade_creates_inbox_items_in_empty_database(tmp_path, monkeypatch):
    monkeypatch.delenv("DATABASE_URL", raising=False)
    database_path = tmp_path / "empty.db"

    command.upgrade(alembic_config(database_path), "head")

    engine = create_engine(f"sqlite:///{database_path}")
    try:
        inspector = inspect(engine)
        assert {
            "alembic_version",
            "analysis_runs",
            "inbox_items",
            "item_insights",
            "item_relations",
            "notes",
            "task_source_items",
            "tasks",
            "topics",
            "calendar_action_receipts",
            "users",
            "assistant_exchanges",
            "assistant_commitments",
            "assistant_embeddings",
            "email_alert_preferences",
            "email_alert_deliveries",
            "password_credentials",
            "work_sessions",
            "work_progress",
        } <= set(inspector.get_table_names())
        columns = {
            column["name"]: column
            for column in inspector.get_columns("inbox_items")
        }
        assert set(columns) == {
            "id",
            "item_type",
            "title",
            "raw_text",
            "source_url",
            "original_filename",
            "mime_type",
            "processing_status",
            "error_message",
            "storage_path",
            "extracted_text",
            "ai_description",
            "owner_user_id",
            "created_at",
            "updated_at",
        }
        assert columns["updated_at"]["nullable"] is True
        assert {
            column["name"]
            for column in inspector.get_columns("analysis_runs")
        } == {
            "id",
            "started_at",
            "completed_at",
            "status",
            "mode",
            "result_json",
            "owner_user_id",
        }
        assert {
            column["name"]
            for column in inspector.get_columns("item_insights")
        } == {
            "item_id",
            "analysis_run_id",
            "created_at",
            "category",
            "concise_title",
            "priority",
            "topic_id",
            "tags_json",
            "rationale",
            "user_title",
            "user_topic_id",
            "user_priority",
            "user_tags_json",
            "needs_review",
            "updated_at",
        }
        assert {
            column["name"]
            for column in inspector.get_columns("tasks")
        } == {
            "id",
            "text",
            "priority",
            "timing_text",
            "ai_timing_text",
            "timing_confirmed",
            "due_on",
            "due_confidence",
            "snoozed_until",
            "reminder_at",
            "status",
            "dedup_key",
            "owner_user_id",
            "created_at",
            "updated_at",
        }
        assert "calendar_action_receipts" in set(inspector.get_table_names())
        assert {
            column["name"] for column in inspector.get_columns("topics")
        } == {
            "id",
            "name",
            "description",
            "owner_user_id",
            "created_at",
            "updated_at",
            "archived",
        }
        assert {
            column["name"]
            for column in inspector.get_columns("task_source_items")
        } == {"task_id", "item_id"}
        with engine.connect() as connection:
            revision = connection.scalar(
                text("SELECT version_num FROM alembic_version")
            )
            topic_count = connection.scalar(text("SELECT COUNT(*) FROM topics"))
        assert revision == ScriptDirectory.from_config(alembic_config(database_path)).get_current_head()
        assert topic_count >= 9
    finally:
        engine.dispose()


def test_upgrade_adopts_legacy_database_without_changing_notes(
    tmp_path, monkeypatch
):
    monkeypatch.delenv("DATABASE_URL", raising=False)
    database_path = tmp_path / "legacy.db"
    existing_notes = [
        (4, "Existing note", "2026-01-01T10:00:00+00:00"),
        (9, "Another existing note", "2026-01-02T10:00:00+00:00"),
    ]

    with sqlite3.connect(database_path) as connection:
        connection.execute(
            """
            CREATE TABLE notes (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                text TEXT NOT NULL,
                created_at TEXT NOT NULL
            )
            """
        )
        connection.executemany(
            "INSERT INTO notes (id, text, created_at) VALUES (?, ?, ?)",
            existing_notes,
        )
        connection.commit()

    command.upgrade(alembic_config(database_path), "head")

    engine = create_engine(f"sqlite:///{database_path}")
    try:
        assert {"inbox_items", "notes"} <= set(
            inspect(engine).get_table_names()
        )
        with engine.connect() as connection:
            migrated_notes = connection.execute(
                text(
                    "SELECT id, text, created_at FROM notes ORDER BY id"
                )
            ).all()
            revision = connection.scalar(
                text("SELECT version_num FROM alembic_version")
            )
            updated_values = connection.execute(
                text("SELECT updated_at FROM notes ORDER BY id")
            ).scalars().all()
            migrated_items = connection.execute(
                text(
                    """
                    SELECT
                        id,
                        item_type,
                        title,
                        raw_text,
                        source_url,
                        original_filename,
                        mime_type,
                        processing_status,
                        created_at,
                        updated_at
                    FROM inbox_items
                    ORDER BY id
                    """
                )
            ).all()
            next_id = connection.execute(
                text(
                    """
                    INSERT INTO inbox_items (
                        item_type,
                        raw_text,
                        processing_status,
                        created_at
                    )
                    VALUES ('text', 'New item', 'ready', '2026-01-03')
                    """
                )
            ).lastrowid
        assert [tuple(note) for note in migrated_notes] == existing_notes
        assert updated_values == [None, None]
        assert [tuple(item) for item in migrated_items] == [
            (
                note_id,
                "text",
                None,
                note_text,
                None,
                None,
                None,
                "ready",
                created_at,
                None,
            )
            for note_id, note_text, created_at in existing_notes
        ]
        assert next_id == 10
        assert revision == ScriptDirectory.from_config(alembic_config(database_path)).get_current_head()
    finally:
        engine.dispose()


def test_upgrade_consolidates_tasks_that_share_a_source(tmp_path, monkeypatch):
    monkeypatch.delenv("DATABASE_URL", raising=False)
    database_path = tmp_path / "duplicate_tasks.db"
    config = alembic_config(database_path)
    command.upgrade(config, "0005_create_tasks")

    engine = create_engine(f"sqlite:///{database_path}")
    with engine.begin() as connection:
        connection.execute(
            text(
                """
                INSERT INTO inbox_items (
                    id, item_type, raw_text, processing_status, created_at
                )
                VALUES (1, 'text', 'Prepare notes', 'ready', '2026-01-01')
                """
            )
        )
        connection.execute(
            text(
                """
                INSERT INTO tasks (
                    id, text, priority, timing_text, status, dedup_key,
                    created_at, updated_at
                )
                VALUES
                    (
                        1, 'Prepare class notes', 'Low', NULL, 'completed',
                        'old-key', '2026-01-01', '2026-01-02'
                    ),
                    (
                        2, 'Prepare notes for class', 'High', NULL, 'open',
                        'new-key', '2026-01-03', '2026-01-04'
                    )
                """
            )
        )
        connection.execute(
            text(
                """
                INSERT INTO task_source_items (task_id, item_id)
                VALUES (1, 1), (2, 1)
                """
            )
        )

    command.upgrade(config, "head")

    try:
        with engine.connect() as connection:
            tasks = connection.execute(
                text(
                    """
                    SELECT id, text, priority, status, created_at, updated_at
                    FROM tasks
                    """
                )
            ).all()
            links = connection.execute(
                text(
                    """
                    SELECT task_id, item_id
                    FROM task_source_items
                    """
                )
            ).all()
            revision = connection.scalar(
                text("SELECT version_num FROM alembic_version")
            )

        assert [tuple(task) for task in tasks] == [
            (
                1,
                "Prepare notes for class",
                "High",
                "completed",
                "2026-01-01",
                "2026-01-04",
            )
        ]
        assert [tuple(link) for link in links] == [(1, 1)]
        assert revision == ScriptDirectory.from_config(alembic_config(database_path)).get_current_head()

        # Milestone 2 drops the one-task-per-source unique index so one
        # inbox item may source multiple durable tasks.
        with engine.begin() as connection:
            connection.execute(
                text(
                    """
                    INSERT INTO tasks (
                        id, text, priority, status, dedup_key,
                        created_at, updated_at, timing_confirmed
                    )
                    VALUES (
                        2, 'Another task', 'Medium', 'open',
                        'another-key', '2026-01-05', '2026-01-05', 0
                    )
                    """
                )
            )
            connection.execute(
                text(
                    """
                    INSERT INTO task_source_items (task_id, item_id)
                    VALUES (2, 1)
                    """
                )
            )
            multi_links = connection.execute(
                text(
                    """
                    SELECT task_id, item_id
                    FROM task_source_items
                    ORDER BY task_id
                    """
                )
            ).all()
        assert [tuple(link) for link in multi_links] == [(1, 1), (2, 1)]
    finally:
        engine.dispose()


def test_topic_uniqueness_is_per_owner_and_keeps_existing_rows(
    tmp_path, monkeypatch
):
    monkeypatch.delenv("DATABASE_URL", raising=False)
    database_path = tmp_path / "topics_unique.db"
    config = alembic_config(database_path)
    command.upgrade(config, "0011_multi_user_ownership")

    engine = create_engine(f"sqlite:///{database_path}")
    with engine.connect() as connection:
        before = connection.execute(
            text(
                """
                SELECT id, name, description, owner_user_id, created_at,
                       updated_at, archived
                FROM topics
                ORDER BY id
                """
            )
        ).all()
        assert any(
            row.name == "Work" and row.owner_user_id == 1 for row in before
        )
        assert len(before) >= 9
    with pytest.raises(IntegrityError):
        with engine.begin() as connection:
            connection.execute(
                text(
                    """
                    INSERT INTO topics (
                        name, description, created_at, updated_at,
                        archived, owner_user_id
                    )
                    VALUES (
                        'Work', NULL, '2026-01-02T00:00:00+00:00',
                        '2026-01-02T00:00:00+00:00', 0, 2
                    )
                    """
                )
            )
    engine.dispose()

    command.upgrade(config, "head")

    engine = create_engine(f"sqlite:///{database_path}")
    try:
        inspector = inspect(engine)
        uniques = inspector.get_unique_constraints("topics")
        assert not any(
            list(constraint["column_names"]) == ["name"]
            for constraint in uniques
        )
        assert any(
            set(constraint["column_names"]) == {"owner_user_id", "name"}
            for constraint in uniques
        )
        create_sql = ""
        with engine.connect() as connection:
            create_sql = connection.scalar(
                text(
                    """
                    SELECT sql FROM sqlite_master
                    WHERE type = 'table' AND name = 'topics'
                    """
                )
            )
            migrated = connection.execute(
                text(
                    """
                    SELECT id, name, description, owner_user_id, created_at,
                           updated_at, archived
                    FROM topics
                    ORDER BY id
                    """
                )
            ).all()
            sequence = connection.scalar(
                text(
                    """
                    SELECT seq FROM sqlite_sequence WHERE name = 'topics'
                    """
                )
            )
            revision = connection.scalar(
                text("SELECT version_num FROM alembic_version")
            )
        assert "AUTOINCREMENT" in create_sql
        assert "uq_topics_name_owner" in create_sql
        assert "UNIQUE (name)" not in create_sql
        assert [tuple(row) for row in migrated] == [tuple(row) for row in before]
        assert sequence >= max(row.id for row in before)
        assert revision == ScriptDirectory.from_config(alembic_config(database_path)).get_current_head()

        with engine.begin() as connection:
            connection.execute(
                text(
                    """
                    INSERT INTO users (
                        email, display_name, auth_provider, created_at
                    )
                    VALUES (
                        'dev@example.com', 'Dev', 'dev',
                        '2026-01-02T00:00:00+00:00'
                    )
                    """
                )
            )
            dev_id = connection.scalar(
                text("SELECT id FROM users WHERE email = 'dev@example.com'")
            )
            connection.execute(
                text(
                    """
                    INSERT INTO topics (
                        name, description, created_at, updated_at,
                        archived, owner_user_id
                    )
                    VALUES (
                        'Work', NULL, '2026-01-02T00:00:00+00:00',
                        '2026-01-02T00:00:00+00:00', 0, :owner
                    )
                    """
                ),
                {"owner": dev_id},
            )
            owners = connection.execute(
                text(
                    """
                    SELECT owner_user_id FROM topics
                    WHERE name = 'Work'
                    ORDER BY owner_user_id
                    """
                )
            ).scalars().all()
        assert owners == [1, dev_id]

        with pytest.raises(IntegrityError):
            with engine.begin() as connection:
                connection.execute(
                    text(
                        """
                        INSERT INTO topics (
                            name, description, created_at, updated_at,
                            archived, owner_user_id
                        )
                        VALUES (
                            'Work', NULL, '2026-01-03T00:00:00+00:00',
                            '2026-01-03T00:00:00+00:00', 0, :owner
                        )
                        """
                    ),
                    {"owner": dev_id},
                )
    finally:
        engine.dispose()
