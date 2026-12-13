"""Reminders the server sends, so they arrive even when the page is closed (W5).

A small worker inside the app checks for due reminders every half minute. Each reminder is
delivered once per channel (a unique row in `reminder_deliveries` makes a second run a no-op),
retried a few times if a channel fails, and every attempt is logged so the person can see
what happened. "in_app" is always on and needs nothing. "email" is used only when the server
has SMTP settings. The worker never talks to Google or any account.
"""

from __future__ import annotations

import logging
import os
import smtplib
import threading
from app.engineering.telemetry import observed
from datetime import date, datetime, time, timedelta, timezone
from email.message import EmailMessage
from typing import Callable, Optional

from sqlalchemy import select

logger = logging.getLogger(__name__)

MAX_ATTEMPTS = 3
CHANNEL_IN_APP = "in_app"
CHANNEL_EMAIL = "email"


def _tz():
    from app.attention.dates import configured_timezone

    return configured_timezone()


def parse_reminder(value: str) -> Optional[datetime]:
    """When a reminder is due. A date alone means 9:00 that morning in the configured zone."""
    if not value:
        return None
    try:
        if "T" not in value and len(value) <= 10:
            day = date.fromisoformat(value)
            return datetime.combine(day, time(9, 0), tzinfo=_tz()).astimezone(timezone.utc)
        moment = datetime.fromisoformat(value.replace("Z", "+00:00"))
        if moment.tzinfo is None:
            moment = moment.replace(tzinfo=_tz())
        return moment.astimezone(timezone.utc)
    except ValueError:
        return None


def _email_settings() -> Optional[dict]:
    host = os.getenv("LIFE_INBOX_SMTP_HOST", "").strip()
    if not host:
        return None
    return {
        "host": host,
        "port": int(os.getenv("LIFE_INBOX_SMTP_PORT", "587")),
        "user": os.getenv("LIFE_INBOX_SMTP_USER", ""),
        "password": os.getenv("LIFE_INBOX_SMTP_PASSWORD", ""),
        "sender": os.getenv("LIFE_INBOX_SMTP_FROM", "life-inbox@localhost"),
    }


def send_email(to: str, subject: str, body: str) -> None:
    settings = _email_settings()
    if settings is None:
        raise RuntimeError("Email isn't set up on this server.")
    message = EmailMessage()
    message["From"], message["To"], message["Subject"] = settings["sender"], to, subject
    message.set_content(body)
    with smtplib.SMTP(settings["host"], settings["port"], timeout=15) as server:
        server.starttls()
        if settings["user"]:
            server.login(settings["user"], settings["password"])
        server.send_message(message)


def _channels(settings: dict) -> list[str]:
    """In-app always; email only when this person turned it on and the server can send it."""
    return [CHANNEL_IN_APP] + ([CHANNEL_EMAIL] if settings.get("email") and _email_settings() else [])


@observed("reminders.delivery_cycle")
def run_due_reminders(
    now: Optional[datetime] = None,
    *,
    emailer: Callable[[str, str, str], None] = send_email,
) -> dict:
    """Deliver every reminder that is due and not yet delivered. Safe to run as often as you like."""
    from app import database as db

    now = now or datetime.now(timezone.utc)
    from app.notifications import current_settings, quiet_until

    stats = {"delivered": 0, "retrying": 0, "failed": 0, "held": 0}
    with db.SessionLocal() as session:
        rows = session.execute(
            select(db.TaskRecord.id, db.TaskRecord.owner_user_id, db.TaskRecord.text, db.TaskRecord.reminder_at)
            .where(
                db.TaskRecord.reminder_at.is_not(None),
                db.TaskRecord.status == db.TASK_OPEN,
                db.TaskRecord.owner_user_id.is_not(None),
            )
        ).all()
    due = [(tid, owner, text, at) for tid, owner, text, at in rows if (parse_reminder(at) or now + timedelta(days=1)) <= now]
    for task_id, owner_id, text, reminder_at in due:
        token = db._current_owner_id.set(owner_id)  # every query below runs as this owner only
        try:
            settings = current_settings()
            if quiet_until(now.astimezone(_tz()), settings):
                stats["held"] += 1  # quiet hours: held, not dropped; the next check after they end sends it
                continue
            for channel in _channels(settings):
                _deliver(db, owner_id, task_id, text, reminder_at, channel, now, emailer, stats)
        finally:
            db._current_owner_id.reset(token)
    return stats


def _deliver(db, owner_id, task_id, text, reminder_at, channel, now, emailer, stats) -> None:
    stamp = now.isoformat()
    with db.SessionLocal() as session:
        row = session.scalars(
            select(db.ReminderDeliveryRecord).where(
                db.ReminderDeliveryRecord.task_id == task_id,
                db.ReminderDeliveryRecord.reminder_at == reminder_at,
                db.ReminderDeliveryRecord.channel == channel,
            )
        ).first()
        if row is None:
            earlier = session.scalars(
                select(db.ReminderDeliveryRecord).where(
                    db.ReminderDeliveryRecord.task_id == task_id,
                    db.ReminderDeliveryRecord.reminder_at == reminder_at,
                    db.ReminderDeliveryRecord.status == "delivered",
                    db.ReminderDeliveryRecord.delivered_at < stamp,
                )
            ).first()
            if earlier is not None:
                return  # already delivered in an earlier run; a channel added later never re-sends it
            row = db.ReminderDeliveryRecord(
                owner_user_id=owner_id, task_id=task_id, reminder_at=reminder_at, channel=channel,
                status="pending", attempts=0, created_at=stamp,
            )
            session.add(row)
            session.flush()
        if row.status in ("delivered", "failed"):
            return
        if row.next_attempt_at and row.next_attempt_at > stamp:
            return  # waiting out a retry delay
        row.attempts += 1
        try:
            if channel == CHANNEL_EMAIL:
                email = session.get(db.UserRecord, owner_id).email
                emailer(email, f"Reminder: {text}", f"Reminder: {text}\n\nSent by Life Inbox.")
            row.status, row.delivered_at, row.last_error, row.next_attempt_at = "delivered", stamp, None, None
            stats["delivered"] += 1
        except Exception as exc:
            # The raw error can hold server details; it goes to the log, the person sees a plain line.
            logger.warning("Reminder %s via %s failed: %s", task_id, channel, exc)
            row.last_error = "Email couldn't be sent." if channel == CHANNEL_EMAIL else "Couldn't be shown."
            if row.attempts >= MAX_ATTEMPTS:
                row.status, row.next_attempt_at = "failed", None
                stats["failed"] += 1
            else:
                row.status = "retrying"
                row.next_attempt_at = (now + timedelta(minutes=2 ** row.attempts)).isoformat()
                stats["retrying"] += 1
        session.commit()


def reminder_log() -> list[dict]:
    """The current owner's reminders and what happened to each, newest first."""
    from app import database as db

    from app.notifications import current_settings, quiet_until

    owner_id = db.require_owner_id()
    now = datetime.now(timezone.utc)
    held_until = quiet_until(now.astimezone(_tz()), current_settings())
    with db.SessionLocal() as session:
        tasks = session.scalars(
            select(db.TaskRecord).where(db.TaskRecord.owner_user_id == owner_id, db.TaskRecord.reminder_at.is_not(None))
        ).all()
        deliveries = session.scalars(
            select(db.ReminderDeliveryRecord).where(db.ReminderDeliveryRecord.owner_user_id == owner_id)
        ).all()
        by_task: dict[int, list] = {}
        for d in deliveries:
            by_task.setdefault(d.task_id, []).append(d)
        out = []
        for task in tasks:
            mine = [d for d in by_task.get(task.id, []) if d.reminder_at == task.reminder_at]
            due = parse_reminder(task.reminder_at)
            if any(d.status == "delivered" for d in mine):
                status = "delivered"
            elif any(d.status == "retrying" for d in mine):
                status = "retrying"
            elif mine and all(d.status == "failed" for d in mine):
                status = "failed"
            elif task.status != "open":
                status = "cancelled"
            elif due and due <= now and held_until:
                status = "held"
            else:
                status = "scheduled"
            out.append({
                "task_id": task.id,
                "text": task.text,
                "reminder_at": task.reminder_at,
                "due_at": due.isoformat() if due else None,
                "status": status,
                "channels": sorted({d.channel for d in mine if d.status == "delivered"}),
                "email_status": next((d.status for d in mine if d.channel == CHANNEL_EMAIL), None),
                "attempts": max((d.attempts for d in mine), default=0),
                "error": next((d.last_error for d in mine if d.last_error), None),
                "delivered_at": next((d.delivered_at for d in mine if d.delivered_at), None),
                "held_until": held_until if status == "held" else None,
            })
    out.sort(key=lambda r: r["due_at"] or "", reverse=True)
    return out


class ReminderWorker:
    """Checks for due reminders on a timer, in the background of the running app."""

    def __init__(self, interval: float = 30.0):
        self.interval = interval
        self._stop = threading.Event()
        self._thread = threading.Thread(target=self._loop, name="reminder-worker", daemon=True)

    def _loop(self) -> None:
        while not self._stop.wait(self.interval):
            try:
                run_due_reminders()
            except Exception:
                logger.exception("Reminder check failed; trying again next time.")

    def start(self) -> "ReminderWorker":
        if os.getenv("LIFE_INBOX_REMINDER_WORKER", "1").strip().lower() not in {"0", "false", "no"}:
            self._thread.start()
        return self

    def stop(self) -> None:
        self._stop.set()
