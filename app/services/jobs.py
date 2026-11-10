"""Durable, database-backed background job queue with bounded exponential retries and failure recovery."""

from __future__ import annotations

import json
import logging
import os
import random
import threading
import time
import uuid
from datetime import datetime, timedelta, timezone
from typing import Any, Callable, Dict, List, Optional

from sqlalchemy import or_, select

from app.database import BackgroundJobRecord
from app.engineering.telemetry import observed

logger = logging.getLogger(__name__)

JOB_STATUS_PENDING = "pending"
JOB_STATUS_PROCESSING = "processing"
JOB_STATUS_COMPLETED = "completed"
JOB_STATUS_FAILED = "failed"
JOB_STATUS_DEAD_LETTER = "dead_letter"

_JOB_HANDLERS: Dict[str, Callable[[dict, int], Any]] = {}


def _session():
    from app import database as db
    return db.SessionLocal()


def register_job_handler(job_type: str, handler: Callable[[dict, int], Any]) -> None:
    """Register a handler function for a job type."""
    _JOB_HANDLERS[job_type] = handler


class JobService:
    @staticmethod
    @observed("jobs.enqueue")
    def enqueue(
        job_type: str,
        payload: dict,
        owner_user_id: Optional[int] = None,
        idempotency_key: Optional[str] = None,
        delay_seconds: int = 0,
        max_attempts: int = 3,
    ) -> dict:
        """Persist a background job to the relational database before processing."""
        now = datetime.now(timezone.utc)
        run_at = (now + timedelta(seconds=max(0, delay_seconds))).isoformat()
        now_iso = now.isoformat()
        payload_str = json.dumps(payload, sort_keys=True)

        with _session() as session:
            # Check idempotency
            if idempotency_key and owner_user_id is not None:
                existing = session.scalar(
                    select(BackgroundJobRecord).where(
                        BackgroundJobRecord.owner_user_id == owner_user_id,
                        BackgroundJobRecord.idempotency_key == idempotency_key,
                    )
                )
                if existing:
                    return {
                        "id": existing.id,
                        "job_type": existing.job_type,
                        "status": existing.status,
                        "attempts": existing.attempts,
                        "run_at": existing.run_at,
                        "reused": True,
                    }

            job = BackgroundJobRecord(
                owner_user_id=owner_user_id,
                job_type=job_type,
                payload_json=payload_str,
                status=JOB_STATUS_PENDING,
                attempts=0,
                max_attempts=max_attempts,
                idempotency_key=idempotency_key,
                run_at=run_at,
                created_at=now_iso,
            )
            session.add(job)
            session.commit()
            return {
                "id": job.id,
                "job_type": job.job_type,
                "status": job.status,
                "attempts": job.attempts,
                "run_at": job.run_at,
                "reused": False,
            }

    @staticmethod
    @observed("jobs.claim")
    def claim_job(worker_id: str, job_types: Optional[List[str]] = None) -> Optional[dict]:
        """Atomically claim the next eligible pending job for processing."""
        now_iso = datetime.now(timezone.utc).isoformat()
        with _session() as session:
            query = select(BackgroundJobRecord).where(
                BackgroundJobRecord.status == JOB_STATUS_PENDING,
                BackgroundJobRecord.run_at <= now_iso,
            )
            if job_types:
                query = query.where(BackgroundJobRecord.job_type.in_(job_types))
            query = query.order_by(BackgroundJobRecord.id.asc()).limit(1)

            job = session.scalar(query)
            if not job:
                return None

            job.status = JOB_STATUS_PROCESSING
            job.locked_at = now_iso
            job.locked_by = worker_id
            job.attempts += 1
            session.commit()

            try:
                payload = json.loads(job.payload_json)
            except Exception:
                payload = {}

            return {
                "id": job.id,
                "owner_user_id": job.owner_user_id,
                "job_type": job.job_type,
                "payload": payload,
                "attempts": job.attempts,
                "max_attempts": job.max_attempts,
            }

    @staticmethod
    @observed("jobs.complete")
    def complete_job(job_id: int) -> None:
        """Mark a job as successfully completed."""
        now_iso = datetime.now(timezone.utc).isoformat()
        with _session() as session:
            job = session.get(BackgroundJobRecord, job_id)
            if job:
                job.status = JOB_STATUS_COMPLETED
                job.completed_at = now_iso
                job.locked_at = None
                job.locked_by = None
                session.commit()

    @staticmethod
    @observed("jobs.fail_or_retry")
    def fail_job(
        job_id: int,
        error_message: str,
        *,
        retryable: bool = True,
        base_backoff: float = 1.0,
        max_backoff: float = 60.0,
    ) -> None:
        """Record job failure with bounded exponential backoff and jitter."""
        now = datetime.now(timezone.utc)
        now_iso = now.isoformat()

        with _session() as session:
            job = session.get(BackgroundJobRecord, job_id)
            if not job:
                return

            job.last_error = str(error_message)[:1000]
            job.locked_at = None
            job.locked_by = None

            if not retryable or job.attempts >= job.max_attempts:
                job.status = JOB_STATUS_DEAD_LETTER
                job.completed_at = now_iso
                logger.warning(
                    "Job %d (%s) exhausted all %d attempts. Moved to dead_letter. Error: %s",
                    job.id,
                    job.job_type,
                    job.attempts,
                    error_message,
                )
            else:
                if base_backoff <= 0.0:
                    delay = 0.0
                    jitter = 0.0
                else:
                    delay = min(max_backoff, base_backoff * (2 ** max(0, job.attempts - 1)))
                    jitter = random.uniform(0.1, 0.4)
                next_run = now + timedelta(seconds=delay + jitter)
                job.status = JOB_STATUS_PENDING
                job.run_at = next_run.isoformat()
                logger.info(
                    "Job %d (%s) attempt %d failed. Retrying at %s. Error: %s",
                    job.id,
                    job.job_type,
                    job.attempts,
                    job.run_at,
                    error_message,
                )
            session.commit()

    @staticmethod
    @observed("jobs.manual_retry")
    def retry_job(job_id: int, owner_user_id: Optional[int] = None) -> Optional[dict]:
        """Manually restart a failed or dead-letter job."""
        now_iso = datetime.now(timezone.utc).isoformat()
        with _session() as session:
            job = session.get(BackgroundJobRecord, job_id)
            if not job:
                return None
            if owner_user_id is not None and job.owner_user_id != owner_user_id:
                return None

            job.status = JOB_STATUS_PENDING
            job.attempts = 0
            job.run_at = now_iso
            job.last_error = None
            job.locked_at = None
            job.locked_by = None
            session.commit()
            return {
                "id": job.id,
                "job_type": job.job_type,
                "status": job.status,
                "attempts": job.attempts,
                "run_at": job.run_at,
            }

    @staticmethod
    @observed("jobs.recovery")
    def recover_stale_jobs(timeout_seconds: int = 300) -> int:
        """Reset jobs that were left in processing state due to unexpected worker restarts."""
        threshold = (datetime.now(timezone.utc) - timedelta(seconds=timeout_seconds)).isoformat()
        with _session() as session:
            stale_jobs = session.scalars(
                select(BackgroundJobRecord).where(
                    BackgroundJobRecord.status == JOB_STATUS_PROCESSING,
                    or_(
                        BackgroundJobRecord.locked_at.is_(None),
                        BackgroundJobRecord.locked_at <= threshold,
                    ),
                )
            ).all()

            count = len(stale_jobs)
            for job in stale_jobs:
                if job.attempts >= job.max_attempts:
                    job.status = JOB_STATUS_DEAD_LETTER
                else:
                    job.status = JOB_STATUS_PENDING
                job.locked_at = None
                job.locked_by = None
            session.commit()
            if count > 0:
                logger.info("Recovered %d stale jobs from crashed workers.", count)
            return count

    @staticmethod
    def list_jobs(
        owner_user_id: Optional[int] = None,
        status: Optional[str] = None,
        limit: int = 50,
    ) -> List[dict]:
        """List background jobs, scoped to an owner."""
        with _session() as session:
            query = select(BackgroundJobRecord)
            if owner_user_id is not None:
                query = query.where(BackgroundJobRecord.owner_user_id == owner_user_id)
            if status:
                query = query.where(BackgroundJobRecord.status == status)
            query = query.order_by(BackgroundJobRecord.id.desc()).limit(limit)

            jobs = session.scalars(query).all()
            return [
                {
                    "id": j.id,
                    "owner_user_id": j.owner_user_id,
                    "job_type": j.job_type,
                    "status": j.status,
                    "attempts": j.attempts,
                    "max_attempts": j.max_attempts,
                    "last_error": j.last_error,
                    "run_at": j.run_at,
                    "created_at": j.created_at,
                    "completed_at": j.completed_at,
                }
                for j in jobs
            ]


class BackgroundJobWorker:
    """Lightweight background thread that polls and processes durable jobs."""

    def __init__(self, poll_interval: float = 2.0):
        self.poll_interval = poll_interval
        self._stop_event = threading.Event()
        self._worker_id = f"worker-{os.getpid()}-{uuid.uuid4().hex[:6]}"
        self._thread = threading.Thread(target=self._loop, name="life-inbox-job-worker", daemon=True)

    def start(self) -> "BackgroundJobWorker":
        if os.getenv("LIFE_INBOX_JOB_WORKER", "1").strip().lower() not in {"0", "false", "no"}:
            JobService.recover_stale_jobs()
            self._thread.start()
            logger.info("Background job worker %s started.", self._worker_id)
        return self

    def stop(self) -> None:
        self._stop_event.set()

    def process_one(self) -> bool:
        """Process a single job. Useful for test runners or manual processing."""
        job = JobService.claim_job(self._worker_id)
        if not job:
            return False

        job_id = job["id"]
        job_type = job["job_type"]
        handler = _JOB_HANDLERS.get(job_type)

        if not handler:
            JobService.fail_job(job_id, f"No handler registered for job type: {job_type}", retryable=False)
            return True

        try:
            handler(job["payload"], job.get("owner_user_id"))
            JobService.complete_job(job_id)
            return True
        except Exception as exc:
            logger.exception("Error processing job %d (%s): %s", job_id, job_type, exc)
            JobService.fail_job(job_id, str(exc), retryable=True)
            return True

    def _loop(self) -> None:
        while not self._stop_event.wait(self.poll_interval):
            try:
                while not self._stop_event.is_set():
                    did_work = self.process_one()
                    if not did_work:
                        break
            except Exception:
                logger.exception("Job worker loop encountered an error; retrying next cycle.")
