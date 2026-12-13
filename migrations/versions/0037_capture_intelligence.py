"""Add capture_fingerprints, capture_assessments, and item_updates correction metadata."""

from __future__ import annotations

import hashlib
import json
import re
import unicodedata
from datetime import datetime, timezone

from alembic import op
import sqlalchemy as sa


revision = "0037_capture_intelligence"
down_revision = "0036_relationships"
branch_labels = depends_on = None


def _norm_exact(text: str | None) -> str:
    if not text:
        return ""
    norm = unicodedata.normalize("NFKC", text).replace("\r\n", "\n").replace("\r", "\n").lower()
    norm = re.sub(r"[^\S\n]+", " ", norm)
    norm = re.sub(r"\s*\n\s*", "\n", norm)
    norm = re.sub(r"\n+", "\n", norm)
    return norm.strip()


def _norm_canonical(text: str | None) -> str:
    norm = _norm_exact(text)
    if not norm:
        return ""
    norm = norm.translate(str.maketrans({"’": "'", "‘": "'", "“": '"', "”": '"', "—": "-", "–": "-"}))
    norm = re.sub(r"([.!?])\1+", r"\1", norm)
    lines = [re.sub(r"[\s.!?,;:]+$", "", re.sub(r"^[\s.!?,;:]+", "", ln)) for ln in norm.split("\n")]
    return "\n".join(ln for ln in lines if ln).strip()


def _hash(text: str) -> str | None:
    return hashlib.sha256(text.encode("utf-8")).hexdigest() if text else None


def _norm_url(url: str | None) -> str | None:
    raw = (url or "").strip()
    if not raw:
        return None
    try:
        from urllib.parse import parse_qsl, urlencode, urlsplit, urlunsplit

        parts = urlsplit(raw)
        scheme = parts.scheme.lower()
        netloc = parts.netloc.lower()
        path = parts.path.rstrip("/") or "/"
        kept = [
            (k, v)
            for k, v in parse_qsl(parts.query, keep_blank_values=False)
            if not k.lower().startswith("utm_") and k.lower() not in {"fbclid", "gclid", "mc_cid", "mc_eid"}
        ]
        query = urlencode(sorted(kept))
        return urlunsplit((scheme, netloc, path, query, ""))
    except Exception:
        return raw.lower().rstrip("/")


def upgrade():
    op.add_column("item_updates", sa.Column("supersedes_update_id", sa.Integer(), nullable=True))
    op.add_column("item_updates", sa.Column("metadata_json", sa.Text(), nullable=True))

    op.create_table(
        "capture_fingerprints",
        sa.Column("item_id", sa.Integer(), sa.ForeignKey("inbox_items.id", ondelete="CASCADE"), primary_key=True),
        sa.Column("owner_user_id", sa.Integer(), sa.ForeignKey("users.id", ondelete="CASCADE"), nullable=False),
        sa.Column("item_type", sa.Text(), nullable=False),
        sa.Column("exact_hash", sa.Text(), nullable=True),
        sa.Column("canonical_hash", sa.Text(), nullable=True),
        sa.Column("source_url_norm", sa.Text(), nullable=True),
        sa.Column("file_sha256", sa.Text(), nullable=True),
        sa.Column("normalized_preview", sa.Text(), nullable=True),
        sa.Column("entity_keys_json", sa.Text(), nullable=True),
        sa.Column("date_keys_json", sa.Text(), nullable=True),
        sa.Column("quantity_keys_json", sa.Text(), nullable=True),
        sa.Column("updated_at", sa.Text(), nullable=False),
    )
    op.create_index("ix_capture_fp_owner_canonical", "capture_fingerprints", ["owner_user_id", "canonical_hash"])
    op.create_index("ix_capture_fp_owner_exact", "capture_fingerprints", ["owner_user_id", "exact_hash"])
    op.create_index("ix_capture_fp_owner_url", "capture_fingerprints", ["owner_user_id", "source_url_norm"])
    op.create_index("ix_capture_fp_owner_file", "capture_fingerprints", ["owner_user_id", "file_sha256"])

    op.create_table(
        "capture_assessments",
        sa.Column("id", sa.Integer(), primary_key=True, autoincrement=True),
        sa.Column("owner_user_id", sa.Integer(), sa.ForeignKey("users.id", ondelete="CASCADE"), nullable=False),
        sa.Column("source_item_id", sa.Integer(), sa.ForeignKey("inbox_items.id", ondelete="SET NULL"), nullable=True),
        sa.Column("target_item_id", sa.Integer(), sa.ForeignKey("inbox_items.id", ondelete="SET NULL"), nullable=True),
        sa.Column("target_task_id", sa.Integer(), sa.ForeignKey("tasks.id", ondelete="SET NULL"), nullable=True),
        sa.Column("update_id", sa.Integer(), sa.ForeignKey("item_updates.id", ondelete="SET NULL"), nullable=True),
        sa.Column("input_hash", sa.Text(), nullable=True),
        sa.Column("assessment_category", sa.Text(), nullable=False),
        sa.Column("confidence", sa.Float(), nullable=False, server_default="0.0"),
        sa.Column("similarity_score", sa.Float(), nullable=False, server_default="0.0"),
        sa.Column("details_json", sa.Text(), nullable=True),
        sa.Column("chosen_action", sa.Text(), nullable=True),
        sa.Column("created_at", sa.Text(), nullable=False),
        sqlite_autoincrement=True,
    )
    op.create_index("ix_capture_assess_owner_created", "capture_assessments", ["owner_user_id", "created_at"])
    op.create_index("ix_capture_assess_target_item", "capture_assessments", ["target_item_id"])

    conn = op.get_bind()
    now_iso = datetime.now(timezone.utc).isoformat()
    rows = conn.execute(
        sa.text(
            "SELECT id, owner_user_id, item_type, raw_text, extracted_text, source_url, updated_at, created_at "
            "FROM inbox_items WHERE owner_user_id IS NOT NULL"
        )
    ).fetchall()
    for row in rows:
        item_id, owner_id, item_type, raw_text, extracted_text, source_url, updated_at, created_at = row
        effective_text = (extracted_text or raw_text or "").strip()
        if item_type == "image" and raw_text and "[AI description" in raw_text:
            effective_text = (extracted_text or raw_text.split("[AI description")[0]).strip()
        exact_n = _norm_exact(effective_text)
        canon_n = _norm_canonical(effective_text)
        conn.execute(
            sa.text(
                "INSERT OR REPLACE INTO capture_fingerprints "
                "(item_id, owner_user_id, item_type, exact_hash, canonical_hash, source_url_norm, "
                "file_sha256, normalized_preview, entity_keys_json, date_keys_json, quantity_keys_json, updated_at) "
                "VALUES (:item_id, :owner_user_id, :item_type, :exact_hash, :canonical_hash, :source_url_norm, "
                "NULL, :normalized_preview, :empty_json, :empty_json, :empty_json, :updated_at)"
            ),
            {
                "item_id": item_id,
                "owner_user_id": owner_id,
                "item_type": item_type or "text",
                "exact_hash": _hash(exact_n),
                "canonical_hash": _hash(canon_n),
                "source_url_norm": _norm_url(source_url),
                "normalized_preview": canon_n[:300] if canon_n else None,
                "empty_json": json.dumps([]),
                "updated_at": updated_at or created_at or now_iso,
            },
        )


def downgrade():
    op.drop_index("ix_capture_assess_target_item", table_name="capture_assessments")
    op.drop_index("ix_capture_assess_owner_created", table_name="capture_assessments")
    op.drop_table("capture_assessments")
    op.drop_index("ix_capture_fp_owner_file", table_name="capture_fingerprints")
    op.drop_index("ix_capture_fp_owner_url", table_name="capture_fingerprints")
    op.drop_index("ix_capture_fp_owner_exact", table_name="capture_fingerprints")
    op.drop_index("ix_capture_fp_owner_canonical", table_name="capture_fingerprints")
    op.drop_table("capture_fingerprints")
    op.drop_column("item_updates", "metadata_json")
    op.drop_column("item_updates", "supersedes_update_id")
