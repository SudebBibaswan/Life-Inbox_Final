"""Duplicate prevention: allow_duplicate column and partial unique index on owner_user_id + content_hash."""

from typing import Optional, Sequence, Union

from alembic import op
import sqlalchemy as sa

revision: str = "0030_duplicate_prevention"
down_revision: Optional[str] = "0029_guardrails_ai_trust"
branch_labels: Optional[str] = None
depends_on: Optional[Union[str, Sequence[str]]] = None


def upgrade() -> None:
    bind = op.get_bind()
    insp = sa.inspect(bind)
    item_cols = {c["name"] for c in insp.get_columns("inbox_items")}

    # 1. Add allow_duplicate column to inbox_items if not present
    if "allow_duplicate" not in item_cols:
        op.add_column(
            "inbox_items",
            sa.Column("allow_duplicate", sa.Integer(), nullable=False, server_default="0"),
        )

    # 2. Backfill content_hash for any existing rows that have text but no hash
    import unicodedata
    import re
    import hashlib

    def _normalize_text(text: Optional[str]) -> str:
        if not text:
            return ""
        norm = unicodedata.normalize("NFKC", text)
        norm = norm.replace("\r\n", "\n").replace("\r", "\n").lower()
        norm = re.sub(r"[^\S\n]+", " ", norm)
        norm = re.sub(r"\s*\n\s*", "\n", norm)
        norm = re.sub(r"\n+", "\n", norm)
        return norm.strip()

    rows = bind.execute(sa.text("SELECT id, raw_text, extracted_text, content_hash FROM inbox_items")).fetchall()
    for row in rows:
        row_id, raw, ext, curr_hash = row[0], row[1], row[2], row[3]
        text = raw or ext or ""
        norm = _normalize_text(text)
        if norm and not curr_hash:
            h = hashlib.sha256(norm.encode("utf-8")).hexdigest()
            bind.execute(
                sa.text("UPDATE inbox_items SET content_hash = :h WHERE id = :id"),
                {"h": h, "id": row_id},
            )

    # 3. Create partial unique index on (owner_user_id, content_hash) WHERE allow_duplicate = 0 AND content_hash IS NOT NULL
    # Raw SQL handles SQLite partial index syntax cleanly
    op.execute(
        "CREATE UNIQUE INDEX IF NOT EXISTS uq_inbox_items_owner_content_hash "
        "ON inbox_items (owner_user_id, content_hash) "
        "WHERE allow_duplicate = 0 AND content_hash IS NOT NULL"
    )


def downgrade() -> None:
    op.execute("DROP INDEX IF EXISTS uq_inbox_items_owner_content_hash")
    bind = op.get_bind()
    insp = sa.inspect(bind)
    item_cols = {c["name"] for c in insp.get_columns("inbox_items")}
    if "allow_duplicate" in item_cols:
        with op.batch_alter_table("inbox_items") as batch_op:
            batch_op.drop_column("allow_duplicate")
