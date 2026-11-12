"""Owner-scoped background batch AI processing with priority, progress, cancel & resume."""

from __future__ import annotations

import json
import uuid
from datetime import datetime, timezone
from typing import Any, Optional

from sqlalchemy import select, update
from sqlalchemy.exc import OperationalError

from app.services.jobs import BATCH_PRIORITY, JobService


BATCH_JOB_TYPE = "ai_batch_item"
VALID_BATCH_TYPES = frozenset(
    {
        "batch_classification_extraction",
        "batch_relationship_sync",
        "batch_note_summaries",
        "stale_reprocess",
    }
)


def _now_iso() -> str:
    return datetime.now(timezone.utc).isoformat()


def _serialize_batch(row) -> dict[str, Any]:
    return {
        "batch_id": row.batch_id,
        "owner_user_id": row.owner_user_id,
        "batch_type": row.batch_type,
        "status": row.status,
        "priority": int(row.priority or BATCH_PRIORITY),
        "total_items": int(row.total_items or 0),
        "processed_items": int(row.processed_items or 0),
        "succeeded_items": int(row.succeeded_items or 0),
        "skipped_items": int(row.skipped_items or 0),
        "failed_items": int(row.failed_items or 0),
        "cancel_requested": bool(row.cancel_requested),
        "options": json.loads(row.options_json) if row.options_json else {},
        "cursor": json.loads(row.cursor_json) if row.cursor_json else {},
        "last_error": row.last_error,
        "created_at": row.created_at,
        "updated_at": row.updated_at,
        "completed_at": row.completed_at,
    }


def _needs_work_for_item(session, db, item, cls_row, *, batch_type: str, owner_user_id: int, skip_unchanged: bool) -> bool:
    if not skip_unchanged:
        return True
    if batch_type in {"batch_classification_extraction", "stale_reprocess"}:
        from app.services.classification import _updates as cls_updates, source as cls_source

        _, expected_ver = cls_source(item, cls_updates(session, item.id))
        if cls_row is None:
            return True
        if cls_row.source_version != expected_ver:
            return True
        if cls_row.status in {"failed", "unavailable", "queued"}:
            return True
        try:
            classification_payload = json.loads(cls_row.result_json) if cls_row.result_json else {}
        except json.JSONDecodeError:
            classification_payload = {}
        if not classification_payload.get("primary_type"):
            return True
        if getattr(cls_row, "extraction_status", None) in {"failed", "unavailable", "queued"}:
            return True
        return False

    if batch_type == "batch_note_summaries":
        if getattr(item, "ai_description", None):
            return False
        text = (getattr(item, "extracted_text", None) or getattr(item, "raw_text", None) or "").strip()
        return len(text) >= 120

    if batch_type == "batch_relationship_sync":
        has_rel = session.scalar(
            select(db.RelationshipRecord.id)
            .where(
                db.RelationshipRecord.owner_user_id == owner_user_id,
                db.RelationshipRecord.source_item_id == item.id,
            )
            .limit(1)
        )
        return has_rel is None

    return True


def handle_batch_item_job(payload: dict[str, Any], owner_user_id: int) -> None:
    """Process one item inside a batch job, respecting cancel, unchanged skip, and quota."""
    import app.database as db

    batch_id = str(payload.get("batch_id") or "")
    batch_type = str(payload.get("batch_type") or "")
    item_id = int(payload.get("item_id") or 0)
    skip_unchanged = bool(payload.get("skip_unchanged", True))
    now_iso = _now_iso()

    if not batch_id or not item_id:
        return

    with db.SessionLocal() as session:
        batch = session.scalar(
            select(db.AiBatchJobRecord).where(
                db.AiBatchJobRecord.batch_id == batch_id,
                db.AiBatchJobRecord.owner_user_id == owner_user_id,
            )
        )
        if batch is None or batch.cancel_requested or batch.status == "cancelled":
            if batch is not None and batch.status != "cancelled":
                batch.status = "cancelled"
                batch.updated_at = now_iso
                batch.completed_at = batch.completed_at or now_iso
                session.commit()
            return

        if batch.status == "pending":
            batch.status = "running"
            batch.updated_at = now_iso
            session.commit()

    # Run per-item handler cleanly using bound owner context.
    prev_owner = db.get_current_owner_id()
    db.set_current_owner_id(owner_user_id)
    outcome = "succeeded"
    error_msg: Optional[str] = None
    try:
        with db.SessionLocal() as session:
            item = session.get(db.InboxItemRecord, item_id)
            if item is None or item.owner_user_id != owner_user_id:
                outcome = "skipped"
            else:
                cls_row = session.get(db.CaptureClassificationRecord, item.id)
                if not _needs_work_for_item(
                    session,
                    db,
                    item,
                    cls_row,
                    batch_type=batch_type,
                    owner_user_id=owner_user_id,
                    skip_unchanged=skip_unchanged,
                ):
                    outcome = "skipped"

        if outcome == "succeeded":
            if batch_type in {"batch_classification_extraction", "stale_reprocess"}:
                from app.services import classification

                with db.SessionLocal() as session:
                    item = session.get(db.InboxItemRecord, item_id)
                    if item is None or item.owner_user_id != owner_user_id:
                        expected_ver = None
                    else:
                        _, expected_ver = classification.source(
                            item, classification._updates(session, item_id)
                        )
                if not expected_ver:
                    outcome = "skipped"
                else:
                    classification.schedule(
                        item_id,
                        owner_user_id,
                        retry=True,
                        extract=True,
                        enqueue=False,
                        force=True,
                    )
                    classification.process(
                        {
                            "item_id": item_id,
                            "source_version": expected_ver,
                            "extract": True,
                            "request_type": "batch",
                        },
                        owner_user_id,
                    )
                    with db.SessionLocal() as session:
                        cls_row = session.get(db.CaptureClassificationRecord, item_id)
                        if cls_row is None or cls_row.status == "unavailable":
                            outcome = "skipped"
                        elif cls_row.status == "failed":
                            raise RuntimeError(f"Batch item classification failed ({cls_row.error_code or 'failed'})")
            elif batch_type == "batch_relationship_sync":
                from app.services.relationships import sync_item_relationships

                with db.SessionLocal() as session:
                    item = session.get(db.InboxItemRecord, item_id)
                    if item is not None and item.owner_user_id == owner_user_id:
                        sync_item_relationships(session, item)
                        session.commit()
                    else:
                        outcome = "skipped"
            elif batch_type == "batch_note_summaries":
                from app.organizer import summarize_text

                item_dict = db.get_item_from_db(item_id)
                if item_dict is None:
                    outcome = "skipped"
                else:
                    body = (item_dict.get("extracted_text") or item_dict.get("raw_text") or "").strip()
                    if not body:
                        outcome = "skipped"
                    else:
                        summary = summarize_text(body, title=item_dict.get("title"))
                        if summary:
                            db.set_item_summary(item_id, summary)
                        else:
                            outcome = "skipped"
    except Exception as exc:
        outcome = "failed"
        error_msg = str(exc)[:240]
    finally:
        db.set_current_owner_id(prev_owner)

    with db.SessionLocal() as session:
        batch = session.scalar(
            select(db.AiBatchJobRecord).where(
                db.AiBatchJobRecord.batch_id == batch_id,
                db.AiBatchJobRecord.owner_user_id == owner_user_id,
            )
        )
        if batch is None:
            return
        now2 = _now_iso()
        batch.processed_items = int(batch.processed_items or 0) + 1
        if outcome == "succeeded":
            batch.succeeded_items = int(batch.succeeded_items or 0) + 1
        elif outcome == "skipped":
            batch.skipped_items = int(batch.skipped_items or 0) + 1
        else:
            batch.failed_items = int(batch.failed_items or 0) + 1
            batch.last_error = error_msg

        try:
            cur = json.loads(batch.cursor_json) if batch.cursor_json else {}
        except json.JSONDecodeError:
            cur = {}
        done_ids = set(cur.get("completed_item_ids") or [])
        failed_ids = set(cur.get("failed_item_ids") or [])
        if outcome in {"succeeded", "skipped"}:
            done_ids.add(item_id)
            failed_ids.discard(item_id)
        else:
            failed_ids.add(item_id)
        cur["last_item_id"] = item_id
        cur["completed_item_ids"] = sorted(done_ids)
        cur["failed_item_ids"] = sorted(failed_ids)
        batch.cursor_json = json.dumps(cur)
        batch.updated_at = now2

        if batch.cancel_requested:
            batch.status = "cancelled"
            batch.completed_at = batch.completed_at or now2
        elif batch.processed_items >= batch.total_items:
            batch.status = "completed" if batch.failed_items == 0 else "completed_with_errors"
            batch.completed_at = now2
        session.commit()


class BatchJobService:
    """Create, inspect, cancel, and safely resume owner-scoped batch AI jobs."""

    @staticmethod
    def create_batch(
        owner_user_id: int,
        *,
        batch_type: str,
        item_ids: Optional[list[int]] = None,
        limit: int = 50,
        skip_unchanged: bool = True,
    ) -> dict[str, Any]:
        import app.database as db

        if batch_type not in VALID_BATCH_TYPES:
            raise ValueError(f"Unsupported batch type: {batch_type}")

        batch_id = f"batch_{uuid.uuid4().hex[:14]}"
        now_iso = _now_iso()
        safe_limit = max(1, min(500, int(limit or 50)))

        with db.SessionLocal() as session:
            stmt = select(db.InboxItemRecord).where(
                db.InboxItemRecord.owner_user_id == owner_user_id
            )
            if item_ids:
                stmt = stmt.where(db.InboxItemRecord.id.in_([int(i) for i in item_ids]))
            items = session.scalars(
                stmt.order_by(db.InboxItemRecord.id.asc()).limit(safe_limit)
            ).all()

            target_ids: list[int] = []
            pre_skipped = 0
            cls_map = {}
            if items:
                cls_rows = session.scalars(
                    select(db.CaptureClassificationRecord).where(
                        db.CaptureClassificationRecord.owner_user_id == owner_user_id,
                        db.CaptureClassificationRecord.item_id.in_([it.id for it in items]),
                    )
                ).all()
                cls_map = {r.item_id: r for r in cls_rows}

            for item in items:
                if _needs_work_for_item(
                    session,
                    db,
                    item,
                    cls_map.get(item.id),
                    batch_type=batch_type,
                    owner_user_id=owner_user_id,
                    skip_unchanged=skip_unchanged,
                ):
                    target_ids.append(int(item.id))
                else:
                    pre_skipped += 1

            total_items = len(items)
            status = "pending" if target_ids else "completed"
            batch_row = db.AiBatchJobRecord(
                batch_id=batch_id,
                owner_user_id=owner_user_id,
                batch_type=batch_type,
                status=status,
                priority=BATCH_PRIORITY,
                total_items=total_items,
                processed_items=pre_skipped,
                succeeded_items=0,
                skipped_items=pre_skipped,
                failed_items=0,
                cancel_requested=0,
                options_json=json.dumps(
                    {
                        "limit": safe_limit,
                        "skip_unchanged": skip_unchanged,
                        "requested_item_ids": item_ids,
                    }
                ),
                cursor_json=json.dumps(
                    {
                        "queued_item_ids": target_ids,
                        "completed_item_ids": [],
                        "failed_item_ids": [],
                    }
                ),
                created_at=now_iso,
                updated_at=now_iso,
                completed_at=now_iso if not target_ids else None,
            )
            session.add(batch_row)
            session.commit()
            session.refresh(batch_row)
            result = _serialize_batch(batch_row)

        for iid in target_ids:
            JobService.enqueue(
                job_type=BATCH_JOB_TYPE,
                payload={
                    "batch_id": batch_id,
                    "batch_type": batch_type,
                    "item_id": iid,
                    "skip_unchanged": skip_unchanged,
                },
                owner_user_id=owner_user_id,
                idempotency_key=f"{batch_id}:item:{iid}",
                max_attempts=2,
                priority=BATCH_PRIORITY,
                batch_id=batch_id,
            )
        return result

    @staticmethod
    def list_batches(owner_user_id: int, limit: int = 25) -> list[dict[str, Any]]:
        import app.database as db

        try:
            with db.SessionLocal() as session:
                rows = session.scalars(
                    select(db.AiBatchJobRecord)
                    .where(db.AiBatchJobRecord.owner_user_id == owner_user_id)
                    .order_by(db.AiBatchJobRecord.id.desc())
                    .limit(max(1, min(100, int(limit))))
                ).all()
                return [_serialize_batch(r) for r in rows]
        except OperationalError:
            return []

    @staticmethod
    def get_batch(batch_id: str, owner_user_id: int) -> Optional[dict[str, Any]]:
        import app.database as db

        with db.SessionLocal() as session:
            row = session.scalar(
                select(db.AiBatchJobRecord).where(
                    db.AiBatchJobRecord.batch_id == batch_id,
                    db.AiBatchJobRecord.owner_user_id == owner_user_id,
                )
            )
            return _serialize_batch(row) if row is not None else None

    @staticmethod
    def cancel_batch(batch_id: str, owner_user_id: int) -> Optional[dict[str, Any]]:
        import app.database as db

        now_iso = _now_iso()
        with db.SessionLocal() as session:
            row = session.scalar(
                select(db.AiBatchJobRecord).where(
                    db.AiBatchJobRecord.batch_id == batch_id,
                    db.AiBatchJobRecord.owner_user_id == owner_user_id,
                )
            )
            if row is None:
                return None
            row.cancel_requested = 1
            row.status = "cancelled"
            row.updated_at = now_iso
            row.completed_at = row.completed_at or now_iso
            session.execute(
                update(db.BackgroundJobRecord)
                .where(
                    db.BackgroundJobRecord.owner_user_id == owner_user_id,
                    db.BackgroundJobRecord.batch_id == batch_id,
                    db.BackgroundJobRecord.status == "pending",
                )
                .values(status="cancelled", last_error="Batch cancelled by user", completed_at=now_iso)
            )
            session.commit()
            session.refresh(row)
            return _serialize_batch(row)

    @staticmethod
    def resume_batch(batch_id: str, owner_user_id: int) -> Optional[dict[str, Any]]:
        import app.database as db

        now_iso = _now_iso()
        with db.SessionLocal() as session:
            row = session.scalar(
                select(db.AiBatchJobRecord).where(
                    db.AiBatchJobRecord.batch_id == batch_id,
                    db.AiBatchJobRecord.owner_user_id == owner_user_id,
                )
            )
            if row is None:
                return None
            cur = json.loads(row.cursor_json) if row.cursor_json else {}
            opts = json.loads(row.options_json) if row.options_json else {}
            queued = list(cur.get("queued_item_ids") or [])
            completed = set(cur.get("completed_item_ids") or [])
            remaining = [iid for iid in queued if iid not in completed]
            if not remaining:
                row.cancel_requested = 0
                row.status = "completed"
                row.completed_at = row.completed_at or now_iso
                row.updated_at = now_iso
                session.commit()
                return _serialize_batch(row)

            row.cancel_requested = 0
            row.status = "pending"
            row.completed_at = None
            row.processed_items = len(completed) + int(row.skipped_items or 0)
            row.failed_items = 0
            row.updated_at = now_iso
            batch_type = row.batch_type
            skip_unchanged = bool(opts.get("skip_unchanged", True))
            session.commit()
            session.refresh(row)
            out = _serialize_batch(row)

        for iid in remaining:
            JobService.enqueue(
                job_type=BATCH_JOB_TYPE,
                payload={
                    "batch_id": batch_id,
                    "batch_type": batch_type,
                    "item_id": iid,
                    "skip_unchanged": skip_unchanged,
                },
                owner_user_id=owner_user_id,
                idempotency_key=f"{batch_id}:resume:{iid}:{len(completed)}",
                max_attempts=2,
                priority=BATCH_PRIORITY,
                batch_id=batch_id,
            )
        return out
