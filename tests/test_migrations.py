import sqlite3
from pathlib import Path

import pytest
from alembic import command
from alembic.config import Config
from alembic.script import ScriptDirectory
from sqlalchemy import create_engine, inspect, text
from sqlalchemy.exc import IntegrityError
PROJECT_ROOT = Path(__file__).resolve().parent.parent
HEAD_REVISION = ScriptDirectory.from_config(Config(str(PROJECT_ROOT / "alembic.ini"))).get_current_head()


def alembic_config(database_path: Path) -> Config:
    config = Config(str(PROJECT_ROOT / "alembic.ini"))
    config.set_main_option("script_location", str(PROJECT_ROOT / "migrations"))
    config.set_main_option("sqlalchemy.url", f"sqlite:///{database_path}")
    return config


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
            "focus_sessions",
            "item_updates",
            "engineering_events",
            "capture_classifications",
            "extracted_mentions",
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
            "pinned",
            "is_parked",
            "parked_at",
            "reviewed_at",
            "outdated_by_item_id",
            "outdated_at",
            "capture_meta",
            "owner_user_id",
            "content_hash",
            "allow_duplicate",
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
            "source_content_hash",
            "prompt_version",
            "model_name",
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
            "timing_anchor",
            "timing_timezone",
            "snoozed_until",
            "reminder_at",
            "status",
            "dedup_key",
            "owner_user_id",
            "created_at",
            "updated_at",
            "due_end_on",
            "start_time",
            "end_time",
            "category",
            "description",
        }
        tables = set(inspector.get_table_names())
        assert "calendar_action_receipts" in tables
        assert {"entity_nodes", "semantic_relationships", "relationship_history"} <= tables
        assert {
            "id",
            "owner_user_id",
            "entity_type",
            "display_name",
            "canonical_key",
            "ambiguity_status",
            "topic_id",
        } <= {column["name"] for column in inspector.get_columns("entity_nodes")}
        assert {
            "id",
            "owner_user_id",
            "relation_type",
            "source_label",
            "target_label",
            "status",
            "basis",
            "user_confirmed",
            "dismissed",
            "superseded_by_id",
            "resolved_by_item_id",
        } <= {column["name"] for column in inspector.get_columns("semantic_relationships")}
        assert {
            "id",
            "owner_user_id",
            "relationship_id",
            "previous_status",
            "new_status",
            "reason",
            "triggered_by_item_id",
        } <= {column["name"] for column in inspector.get_columns("relationship_history")}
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
        assert revision == HEAD_REVISION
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
        assert revision == HEAD_REVISION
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
        assert revision == HEAD_REVISION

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
        assert revision == HEAD_REVISION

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


def test_migration_0037_capture_intelligence_tables_and_backfill(
    tmp_path, monkeypatch
):
    monkeypatch.delenv("DATABASE_URL", raising=False)
    database_path = tmp_path / "capture_intel_upgrade.db"
    cfg = alembic_config(database_path)
    command.upgrade(cfg, "0036_relationships")

    engine = create_engine(f"sqlite:///{database_path}")
    try:
        with engine.begin() as connection:
            connection.execute(
                text(
                    """
                    INSERT INTO inbox_items (
                        item_type, title, raw_text, extracted_text, source_url,
                        processing_status, owner_user_id, created_at, updated_at
                    )
                    VALUES (
                        'url', 'Article', 'https://Example.COM/post/?utm_source=x&id=7',
                        'Article body text for backfill', 'https://Example.COM/post/?utm_source=x&id=7',
                        'ready', 1, '2026-01-05T00:00:00+00:00', '2026-01-05T00:00:00+00:00'
                    )
                    """
                )
            )
    finally:
        engine.dispose()

    command.upgrade(cfg, "head")

    engine = create_engine(f"sqlite:///{database_path}")
    try:
        inspector = inspect(engine)
        table_names = set(inspector.get_table_names())
        assert {"capture_fingerprints", "capture_assessments"} <= table_names
        update_cols = {c["name"] for c in inspector.get_columns("item_updates")}
        assert {"supersedes_update_id", "metadata_json"} <= update_cols
        fp_cols = {c["name"] for c in inspector.get_columns("capture_fingerprints")}
        assert {
            "item_id",
            "owner_user_id",
            "item_type",
            "exact_hash",
            "canonical_hash",
            "source_url_norm",
            "file_sha256",
            "normalized_preview",
            "entity_keys_json",
            "date_keys_json",
            "quantity_keys_json",
            "updated_at",
        } <= fp_cols
        assess_cols = {c["name"] for c in inspector.get_columns("capture_assessments")}
        assert {
            "id",
            "owner_user_id",
            "source_item_id",
            "target_item_id",
            "target_task_id",
            "update_id",
            "input_hash",
            "assessment_category",
            "confidence",
            "similarity_score",
            "details_json",
            "chosen_action",
            "created_at",
        } <= assess_cols

        with engine.connect() as connection:
            fp_rows = connection.execute(
                text(
                    "SELECT item_id, owner_user_id, exact_hash, canonical_hash, source_url_norm FROM capture_fingerprints"
                )
            ).all()
            revision = connection.scalar(
                text("SELECT version_num FROM alembic_version")
            )
        assert len(fp_rows) == 1
        assert fp_rows[0].owner_user_id == 1
        assert fp_rows[0].exact_hash
        assert fp_rows[0].canonical_hash
        assert fp_rows[0].source_url_norm == "https://example.com/post?id=7"
        assert revision == HEAD_REVISION
    finally:
        engine.dispose()



def test_migration_0038_ai_orchestration_tables_and_columns(tmp_path):
    from alembic import command
    import sqlalchemy as sa

    # 1. Empty database upgrades cleanly to 0038 head
    empty_db = tmp_path / "empty_0038.db"
    cfg_empty = alembic_config(empty_db)
    command.upgrade(cfg_empty, "head")

    engine = sa.create_engine(f"sqlite:///{empty_db}")
    try:
        inspector = sa.inspect(engine)
        tables = set(inspector.get_table_names())
        assert {"ai_cache", "chat_summaries", "ai_quota_policies", "ai_batch_jobs"} <= tables

        telem_cols = {col["name"] for col in inspector.get_columns("ai_usage_telemetry")}
        assert {
            "feature",
            "decision_route",
            "request_type",
            "cached_tokens",
            "total_tokens",
            "budget_allocated",
            "budget_trimmed",
            "token_source",
            "cache_hit",
            "queue_wait_ms",
            "retry_count",
            "error_code",
            "fallback_used",
        } <= telem_cols

        job_cols = {col["name"] for col in inspector.get_columns("background_jobs")}
        assert {"priority", "batch_id", "queue_wait_ms"} <= job_cols

        cache_indexes = {idx["name"] for idx in inspector.get_indexes("ai_cache")}
        assert {"ix_ai_cache_owner_user_id", "ix_ai_cache_lookup"} <= cache_indexes
    finally:
        engine.dispose()

    # 2. Existing 0037 database upgrades to 0038 preserving rows and downgrades cleanly
    upgrade_db = tmp_path / "upgrade_0038.db"
    cfg_up = alembic_config(upgrade_db)
    command.upgrade(cfg_up, "0037_capture_intelligence")

    eng2 = sa.create_engine(f"sqlite:///{upgrade_db}")
    try:
        with eng2.begin() as conn:
            conn.execute(
                sa.text(
                    "INSERT INTO background_jobs "
                    "(owner_user_id, job_type, payload_json, status, attempts, max_attempts, run_at, created_at) "
                    "VALUES (NULL, 'capture_classify', '{}', 'pending', 0, 3, '2026-01-01T00:00:00Z', '2026-01-01T00:00:00Z')"
                )
            )
    finally:
        eng2.dispose()

    command.upgrade(cfg_up, "head")
    eng3 = sa.create_engine(f"sqlite:///{upgrade_db}")
    try:
        with eng3.connect() as conn:
            row = conn.execute(sa.text("SELECT priority, batch_id FROM background_jobs")).fetchone()
            assert row is not None and row[0] == 50 and row[1] is None
    finally:
        eng3.dispose()

    command.downgrade(cfg_up, "0037_capture_intelligence")
    eng4 = sa.create_engine(f"sqlite:///{upgrade_db}")
    try:
        tables_down = set(sa.inspect(eng4).get_table_names())
        assert not ({"ai_cache", "chat_summaries", "ai_quota_policies", "ai_batch_jobs"} & tables_down)
    finally:
        eng4.dispose()

    command.upgrade(cfg_up, "head")
