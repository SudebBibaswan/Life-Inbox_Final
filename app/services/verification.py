"""Independent post-commit verification for atomic operations and critical state transitions."""

from __future__ import annotations

import logging
from datetime import datetime, timezone
from typing import Any, Dict, Optional

from sqlalchemy import select
from app.engineering.telemetry import observed

from app.database import (
    InboxItemRecord,
    ItemInsightRecord,
    TaskRecord,
    TaskSourceItemRecord,
)

logger = logging.getLogger(__name__)


def _session():
    from app import database as db
    return db.SessionLocal()


class VerificationError(Exception):
    """Raised when an operation was committed but fails independent post-read verification."""


class VerificationService:
    @staticmethod
    @observed("integrity.verification.task")
    def verify_task(
        task_id: int,
        expected_owner_id: int,
        *,
        expected_status: Optional[str] = None,
        expected_source_item_id: Optional[int] = None,
        expected_due_on: Optional[str] = None,
    ) -> Dict[str, Any]:
        """Perform an independent post-commit read to verify task integrity and ownership."""
        now_iso = datetime.now(timezone.utc).isoformat()
        with _session() as session:
            task = session.get(TaskRecord, task_id)
            if not task:
                raise VerificationError(f"Verification failed: Task {task_id} not found in database.")

            if task.owner_user_id != expected_owner_id:
                raise VerificationError(
                    f"Verification failed: Task {task_id} owner {task.owner_user_id} does not match expected {expected_owner_id}."
                )

            if expected_status is not None and task.status != expected_status:
                raise VerificationError(
                    f"Verification failed: Task {task_id} status '{task.status}' does not match expected '{expected_status}'."
                )

            if expected_due_on is not None and task.due_on != expected_due_on:
                raise VerificationError(
                    f"Verification failed: Task {task_id} due date '{task.due_on}' does not match expected '{expected_due_on}'."
                )

            if expected_source_item_id is not None:
                link = session.get(TaskSourceItemRecord, (task_id, expected_source_item_id))
                if not link:
                    raise VerificationError(
                        f"Verification failed: Task {task_id} is not linked to source item {expected_source_item_id}."
                    )

            return {
                "verified": True,
                "verified_at": now_iso,
                "task_id": task.id,
                "status": task.status,
                "priority": task.priority,
                "due_on": task.due_on,
                "owner_user_id": task.owner_user_id,
            }

    @staticmethod
    @observed("integrity.verification.item")
    def verify_item(
        item_id: int,
        expected_owner_id: int,
        *,
        expected_status: Optional[str] = None,
    ) -> Dict[str, Any]:
        """Perform an independent post-commit read to verify inbox item integrity."""
        now_iso = datetime.now(timezone.utc).isoformat()
        with _session() as session:
            item = session.get(InboxItemRecord, item_id)
            if not item:
                raise VerificationError(f"Verification failed: Item {item_id} not found in database.")

            if item.owner_user_id != expected_owner_id:
                raise VerificationError(
                    f"Verification failed: Item {item_id} owner {item.owner_user_id} does not match expected {expected_owner_id}."
                )

            if expected_status is not None and item.processing_status != expected_status:
                raise VerificationError(
                    f"Verification failed: Item {item_id} status '{item.processing_status}' does not match expected '{expected_status}'."
                )

            return {
                "verified": True,
                "verified_at": now_iso,
                "item_id": item.id,
                "item_type": item.item_type,
                "processing_status": item.processing_status,
                "owner_user_id": item.owner_user_id,
            }

    @staticmethod
    @observed("integrity.verification.deleted")
    def verify_deleted(model_class: Any, record_id: int) -> bool:
        """Verify that a record was genuinely removed and is not present in the database."""
        with _session() as session:
            record = session.get(model_class, record_id)
            if record is not None:
                raise VerificationError(
                    f"Verification failed: {model_class.__name__} {record_id} was expected to be deleted, but still exists."
                )
            return True
