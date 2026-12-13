"""Tasks found by Organize wait as proposals until the person adds them (or says no).

Revision ID: 0023_task_proposals
Revises: 0022_route_log
"""

from typing import Optional, Sequence, Union

from alembic import op
import sqlalchemy as sa


revision: str = "0023_task_proposals"
down_revision: Optional[str] = "0022_route_log"
branch_labels: Optional[Union[str, Sequence[str]]] = None
depends_on: Optional[Union[str, Sequence[str]]] = None

# Tables whose rows point at a task and are deleted with it (ON DELETE CASCADE).
_POINTS_AT_TASKS = ("task_source_items", "reminder_deliveries", "calendar_action_receipts")


def _swap_status_check(allowed: str) -> None:
    bind = op.get_bind()
    saved: dict[str, list[dict]] = {}
    counter = None
    if bind.dialect.name == "sqlite":
        # The rebuilt table also starts a fresh AUTOINCREMENT counter, which would hand out the ids of
        # deleted tasks again; remember where it was.
        counter = bind.execute(sa.text("SELECT seq FROM sqlite_sequence WHERE name = 'tasks'")).scalar()
        # SQLite changes a CHECK by rebuilding the table, which drops the old one. With foreign
        # keys on, that drop would cascade-delete every row pointing at a task, so keep them
        # aside and put them back exactly as they were.
        present = set(sa.inspect(bind).get_table_names())
        for table in _POINTS_AT_TASKS:
            if table in present:
                saved[table] = [dict(row) for row in bind.execute(sa.text(f"SELECT * FROM {table}")).mappings()]
    with op.batch_alter_table("tasks") as batch:
        batch.drop_constraint("ck_tasks_status", type_="check")
        batch.create_check_constraint("ck_tasks_status", f"status IN ({allowed})")
    if counter is not None:
        highest = bind.execute(sa.text("SELECT COALESCE(MAX(id), 0) FROM tasks")).scalar()
        bind.execute(sa.text("DELETE FROM sqlite_sequence WHERE name = 'tasks'"))
        bind.execute(sa.text("INSERT INTO sqlite_sequence (name, seq) VALUES ('tasks', :seq)"), {"seq": max(counter, highest)})
    for table, rows in saved.items():
        bind.execute(sa.text(f"DELETE FROM {table}"))
        if rows:
            columns = list(rows[0])
            bind.execute(
                sa.text(f"INSERT INTO {table} ({', '.join(columns)}) VALUES ({', '.join(':' + c for c in columns)})"),
                rows,
            )


def upgrade() -> None:
    _swap_status_check("'open', 'completed', 'dismissed', 'proposed', 'declined'")


def downgrade() -> None:
    op.execute("DELETE FROM task_source_items WHERE task_id IN (SELECT id FROM tasks WHERE status IN ('proposed', 'declined'))")
    op.execute("DELETE FROM tasks WHERE status IN ('proposed', 'declined')")
    _swap_status_check("'open', 'completed', 'dismissed'")
