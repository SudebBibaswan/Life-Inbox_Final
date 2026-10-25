"""Owner-scoped text edits and capture removal, preserving independent plans/history."""
import hashlib
import json
from contextlib import contextmanager
from datetime import datetime, timezone
from app.timestamps import utc_now_iso
from typing import Literal

from fastapi import APIRouter, HTTPException, Response
from pydantic import BaseModel, ConfigDict, Field, field_validator
from sqlalchemy import delete, or_, select

router = APIRouter(prefix="/api/assistant/notes", tags=["assistant notes"])


class NoteEdit(BaseModel):
    model_config = ConfigDict(extra="forbid")
    text: str = Field(min_length=1, max_length=2000)
    title: str | None = Field(default=None, max_length=200)
    category: Literal["work", "study", "personal", "ideas", "admin"] | None = None
    expected_version: str = Field(pattern=r"^[a-f0-9]{64}$")

    @field_validator("text")
    @classmethod
    def nonempty(cls, value):
        if not value.strip():
            raise ValueError("Enter note content.")
        return value


class NoteDelete(BaseModel):
    model_config = ConfigDict(extra="forbid")
    confirm: bool
    expected_version: str = Field(pattern=r"^[a-f0-9]{64}$")


def snapshot(session, item):
    from app import database as db
    category = session.get(db.NoteCategoryRecord, item.id)
    category = category.category if category and category.owner_user_id == item.owner_user_id else None
    result = {**db._item_to_dict(item), "category": category}
    version_fields = [item.id, item.raw_text, item.title, item.updated_at, category]
    if item.item_type != "text":
        version_fields.extend([item.item_type, item.extracted_text, item.source_url,
                               item.storage_path, item.original_filename, item.processing_status])
    result["version"] = hashlib.sha256(json.dumps(version_fields, ensure_ascii=False).encode()).hexdigest()
    return result


def invalidate(session, item, owner):
    from app import database as db
    # Embeddings have content fingerprints, not item FKs. Safely rebuild this
    # owner's derived vectors; another owner's cache is never touched.
    session.execute(delete(db.AssistantEmbeddingRecord).where(db.AssistantEmbeddingRecord.owner_user_id == owner))
    session.execute(delete(db.ItemRelationRecord).where(or_(db.ItemRelationRecord.item_id_a == item.id,
                                                            db.ItemRelationRecord.item_id_b == item.id)))
    insight = session.get(db.ItemInsightRecord, item.id)
    if insight:
        insight.concise_title = item.title or item.raw_text[:100]
        insight.rationale = "Note content changed. Re-analyze to refresh derived information."
        insight.tags_json = "[]"
        insight.needs_review = 1
        insight.updated_at = utc_now_iso()


def record_edit(session, item, owner):
    """Reuse capture metadata for a bounded edit history; no second memory store."""
    from app import database as db
    exchange = session.scalar(select(db.AssistantExchangeRecord).where(
        db.AssistantExchangeRecord.owner_user_id == owner,
        db.AssistantExchangeRecord.source_item_id == item.id).order_by(db.AssistantExchangeRecord.id))
    if exchange:
        meta = json.loads(exchange.meta_json)
        before = snapshot(session, item)
        history = meta.get("note_history", [])[-9:]
        history.append({"at": utc_now_iso(), "text": item.raw_text,
                        "title": item.title, "category": before["category"]})
        meta["note_history"] = history
        exchange.meta_json = json.dumps(meta)


def owned(session, item_id, owner, *, text_only=True):
    from app import database as db
    query = select(db.InboxItemRecord).where(db.InboxItemRecord.id == item_id,
        db.InboxItemRecord.owner_user_id == owner)
    if text_only:
        query = query.where(db.InboxItemRecord.item_type == "text")
    item = session.scalar(query.with_for_update())
    if item is None:
        raise HTTPException(404, "Saved item not found.")
    return item


def begin_write(session):
    from app import database as db
    if db.engine.dialect.name == "sqlite":
        session.connection().exec_driver_sql("BEGIN IMMEDIATE")


@contextmanager
def write_session():
    from app import database as db
    with db.SessionLocal() as session:
        try:
            begin_write(session)
            yield session
        except (HTTPException, db.PersonalDataResetError):
            raise
        except Exception:
            # Never expose SQL parameters or note content in provider/server errors.
            raise HTTPException(500, "Unable to change this note. Please retry; reload if the problem continues.") from None


@router.get("/{item_id}")
def read_note(item_id: int, response: Response):
    from app import database as db
    owner = db.require_owner_id()
    response.headers["Cache-Control"] = "no-store"
    with db.SessionLocal() as session:
        result = snapshot(session, owned(session, item_id, owner, text_only=False))
        exchange = session.scalar(select(db.AssistantExchangeRecord).where(
            db.AssistantExchangeRecord.owner_user_id == owner,
            db.AssistantExchangeRecord.source_item_id == item_id).order_by(db.AssistantExchangeRecord.id))
        result["history"] = json.loads(exchange.meta_json).get("note_history", []) if exchange else []
        return result


@router.put("/{item_id}")
def edit_note(item_id: int, payload: NoteEdit, response: Response):
    from app import database as db
    owner = db.require_owner_id()
    response.headers["Cache-Control"] = "no-store"
    with write_session() as session:
        item = owned(session, item_id, owner)
        if snapshot(session, item)["version"] != payload.expected_version:
            raise HTTPException(409, "This note changed elsewhere. Reopen the editor to load the latest version.")
        record_edit(session, item, owner)
        item.raw_text = payload.text
        if "title" in payload.model_fields_set:
            item.title = payload.title or None
            insight = session.get(db.ItemInsightRecord, item_id)
            if insight:
                insight.user_title = item.title
        item.updated_at = utc_now_iso()
        if "category" in payload.model_fields_set:
            category = session.get(db.NoteCategoryRecord, item_id)
            if payload.category is None:
                if category:
                    session.delete(category)
            else:
                if category is None:
                    category = db.NoteCategoryRecord(item_id=item_id, owner_user_id=owner)
                    session.add(category)
                category.category, category.updated_at = payload.category, item.updated_at
        invalidate(session, item, owner)
        session.flush()
        result = snapshot(session, item)
        session.commit()
        from app.harness import verify_saved
        expected = {"raw_text": payload.text}
        if "title" in payload.model_fields_set:
            expected["title"] = payload.title or None
        result["verification"] = verify_saved(db.get_item_from_db, item_id, expected)
        with db.SessionLocal() as checked_session:
            checked = snapshot(checked_session, owned(checked_session, item_id, owner))
            if checked["version"] != result["version"]:
                raise HTTPException(500, "This note changed during verification. Reopen it to see the saved version.")
        return result


@router.delete("/{item_id}")
def delete_note(item_id: int, payload: NoteDelete):
    from app import database as db
    owner = db.require_owner_id()
    if not payload.confirm:
        raise HTTPException(400, "Confirm permanently deleting this saved item.")
    with write_session() as session:
        item = owned(session, item_id, owner, text_only=False)
        if snapshot(session, item)["version"] != payload.expected_version:
            raise HTTPException(409, "This item changed elsewhere. Review the latest item before deleting it.")
        invalidate(session, item, owner)
        storage_path = item.storage_path
        # Detach provenance; never delete tasks, sessions, reminders or exchanges.
        session.execute(delete(db.TaskSourceItemRecord).where(db.TaskSourceItemRecord.item_id == item_id))
        session.delete(item)  # FK cascades remove category/insight; SET NULL keeps history/plans.
        session.commit()
    try:
        db.delete_unreferenced_stored_file(storage_path)
    except OSError:
        raise HTTPException(500, "Removed from Memory, but the uploaded file could not be erased. Please contact the administrator.") from None
    from app.harness import verify_deleted
    return {"deleted_item_id": item_id, "message": "Saved item removed. Independent plans and historical messages remain.",
            "verification": verify_deleted(db.get_item_from_db, item_id)}
