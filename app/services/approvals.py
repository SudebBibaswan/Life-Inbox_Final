"""Human Approval Guardrail (Guardrail 6).

Enforces a 3-tier boundary:
Tier 1: Suggestions (safe, read-only proposals)
Tier 2: Internal Writes (standard notes and task updates)
Tier 3: External / Consequential Actions (calendar writes, bulk wipes, destructive ops)

Tier 3 actions require an explicit cryptographically signed approval token.
"""

from __future__ import annotations

import json
import secrets
from datetime import datetime, timedelta, timezone
from typing import Any, Callable, Dict, Optional


def _session():
    import app.database as database
    return database.SessionLocal()


class ActionApprovalService:
    TIER_1_SUGGESTION = "suggestion"
    TIER_2_INTERNAL = "internal_write"
    TIER_3_CONSEQUENTIAL = "consequential_external"

    CONSEQUENTIAL_ACTIONS = {
        "calendar_write",
        "bulk_delete_tasks",
        "wipe_all_data",
        "external_webhook_sync",
    }

    @classmethod
    def is_consequential(cls, action_type: str) -> bool:
        return action_type in cls.CONSEQUENTIAL_ACTIONS

    @classmethod
    def request_approval(
        cls,
        *,
        owner_user_id: int,
        action_type: str,
        action_payload: Dict[str, Any],
        ttl_minutes: int = 15,
    ) -> Dict[str, Any]:
        """Create a pending approval record for a consequential action."""
        import app.database as database

        token = f"appr_{secrets.token_urlsafe(24)}"
        now = datetime.now(timezone.utc)
        expires = now + timedelta(minutes=ttl_minutes)

        with _session() as session:
            record = database.ActionApprovalRecord(
                owner_user_id=owner_user_id,
                action_type=action_type,
                action_payload=json.dumps(action_payload, ensure_ascii=False),
                approval_token=token,
                status="pending",
                expires_at=expires.isoformat(),
                created_at=now.isoformat(),
            )
            session.add(record)
            session.commit()

            return {
                "approval_required": True,
                "approval_token": token,
                "action_type": action_type,
                "expires_at": expires.isoformat(),
                "prompt": f"Confirmation required before executing {action_type}.",
            }

    @classmethod
    def verify_and_consume_approval(
        cls,
        *,
        owner_user_id: int,
        approval_token: str,
        expected_action_type: Optional[str] = None,
    ) -> Dict[str, Any]:
        """Verify an approval token, marking it executed. Raises ValueError if invalid/expired."""
        from sqlalchemy import select
        import app.database as database

        now = datetime.now(timezone.utc).isoformat()

        with _session() as session:
            record = session.scalar(
                select(database.ActionApprovalRecord).where(
                    database.ActionApprovalRecord.approval_token == approval_token,
                    database.ActionApprovalRecord.owner_user_id == owner_user_id,
                )
            )

            if record is None:
                raise ValueError("Invalid or unknown approval token.")

            if record.status != "pending":
                raise ValueError(f"Approval token has already been {record.status}.")

            if record.expires_at < now:
                record.status = "expired"
                session.commit()
                raise ValueError("Approval token has expired.")

            if expected_action_type and record.action_type != expected_action_type:
                raise ValueError(f"Approval token was created for {record.action_type}, not {expected_action_type}.")

            record.status = "executed"
            record.executed_at = now
            session.commit()

            return {
                "verified": True,
                "action_type": record.action_type,
                "payload": json.loads(record.action_payload),
            }
