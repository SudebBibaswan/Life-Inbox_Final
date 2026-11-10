"""Idempotency service for safe, repeatable operations without side-effects."""

from __future__ import annotations

import hashlib
import json
from datetime import datetime, timedelta, timezone
from typing import Any, Optional, Tuple

from sqlalchemy import select
from app.engineering.telemetry import observed

from app.database import IdempotencyRecord


def _session():
    from app import database as db
    return db.SessionLocal()


class IdempotencyConflictError(Exception):
    """The idempotency key was previously used with a different request."""


class IdempotencyService:
    @staticmethod
    def hash_request(method: str, path: str, body: Any = None) -> str:
        """Create a deterministic SHA-256 fingerprint for a request."""
        hasher = hashlib.sha256()
        hasher.update(method.upper().strip().encode("utf-8"))
        hasher.update(b"|")
        hasher.update(path.strip().encode("utf-8"))
        hasher.update(b"|")
        if body is not None:
            if isinstance(body, (dict, list)):
                hasher.update(json.dumps(body, sort_keys=True, separators=(",", ":")).encode("utf-8"))
            elif isinstance(body, bytes):
                hasher.update(body)
            else:
                hasher.update(str(body).encode("utf-8"))
        return hasher.hexdigest()

    @classmethod
    @observed("integrity.idempotency.lookup")
    def get_cached_response(
        cls,
        owner_user_id: int,
        key: str,
        path: str,
        request_hash: str,
    ) -> Optional[Tuple[int, Any]]:
        """Return (status_code, body) if an unexpired idempotent record exists.
        
        Raises IdempotencyConflictError if the key was already used for a different request.
        """
        if not key or not owner_user_id:
            return None

        clean_key = str(key).strip()
        now_iso = datetime.now(timezone.utc).isoformat()

        with _session() as session:
            record = session.scalar(
                select(IdempotencyRecord).where(
                    IdempotencyRecord.owner_user_id == owner_user_id,
                    IdempotencyRecord.idempotency_key == clean_key,
                )
            )
            if not record:
                return None

            # Check for expiration
            if record.expires_at and record.expires_at < now_iso:
                session.delete(record)
                session.commit()
                return None

            # Check request integrity
            if record.request_hash != request_hash:
                raise IdempotencyConflictError(
                    f"Idempotency key '{clean_key}' was previously used with a different request payload."
                )

            try:
                body = json.loads(record.response_body)
            except (ValueError, TypeError):
                body = record.response_body

            return record.response_status, body

    @classmethod
    @observed("integrity.idempotency.save")
    def save_response(
        cls,
        owner_user_id: int,
        key: str,
        path: str,
        request_hash: str,
        response_status: int,
        response_data: Any,
        ttl_seconds: int = 86400,
    ) -> None:
        """Store response for an idempotency key with owner-level isolation."""
        if not key or not owner_user_id:
            return

        clean_key = str(key).strip()
        now = datetime.now(timezone.utc)
        now_iso = now.isoformat()
        expires_iso = (now + timedelta(seconds=ttl_seconds)).isoformat() if ttl_seconds > 0 else None

        body_str = (
            json.dumps(response_data, sort_keys=True)
            if isinstance(response_data, (dict, list))
            else str(response_data)
        )

        with _session() as session:
            existing = session.scalar(
                select(IdempotencyRecord).where(
                    IdempotencyRecord.owner_user_id == owner_user_id,
                    IdempotencyRecord.idempotency_key == clean_key,
                )
            )
            if existing:
                existing.response_status = response_status
                existing.response_body = body_str
                existing.expires_at = expires_iso
            else:
                session.add(
                    IdempotencyRecord(
                        owner_user_id=owner_user_id,
                        idempotency_key=clean_key,
                        request_path=path,
                        request_hash=request_hash,
                        response_status=response_status,
                        response_body=body_str,
                        created_at=now_iso,
                        expires_at=expires_iso,
                    )
                )
            session.commit()
