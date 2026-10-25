"""Free, opt-in Gmail self-reminders for one local server process."""
import os
import re
import smtplib
import ssl
import threading
from dataclasses import dataclass, field
from datetime import datetime, timezone
from email.message import EmailMessage
from urllib.parse import urlparse
from zoneinfo import ZoneInfo

from fastapi import APIRouter, HTTPException, Request, Response

from app.schemas import EmailAlertsSetup, EmailAlertTestRequest
from app.config import environment_name

router = APIRouter(prefix="/api/alerts/email", tags=["email alerts"])
_send_lock = threading.RLock()
_credentials = {}
DAILY_CAP = 3


@dataclass
class GmailCredentials:
    address: str
    password: str = field(repr=False)
    data_version: int = 0


def local_request(request):
    if environment_name() != "local" or not request.client or request.client.host not in {
        "127.0.0.1", "::1", "localhost", "testclient"
    }:
        raise HTTPException(403, "Email setup is for local testing at 127.0.0.1 only.")
    origin = request.headers.get("origin")
    if request.headers.get("sec-fetch-site") == "cross-site" or (origin and urlparse(origin).netloc != request.url.netloc):
        raise HTTPException(403, "Open email settings from this app.")


def smtp_connection(value):
    return smtplib.SMTP_SSL("smtp.gmail.com", 465, timeout=10, context=ssl.create_default_context())


def verify_credentials(value):
    with smtp_connection(value) as smtp:
        smtp.login(value.address, value.password)


def send_email(value, subject, text):
    message = EmailMessage()
    message["From"] = value.address
    message["To"] = value.address  # Self only: never an arbitrary recipient.
    message["Subject"] = subject
    message.set_content(text)
    with smtp_connection(value) as smtp:
        smtp.login(value.address, value.password)
        if smtp.send_message(message):
            raise RuntimeError("Recipient refused")


def forget_owner():
    from app import database as db
    owner = db.get_current_owner_id()
    if owner is None:
        return
    with _send_lock:
        _credentials.pop(owner, None)


def alert_status(now=None):
    from app import database as db
    owner = db.require_owner_id()
    prefs = db.get_email_alert_preferences()
    now = now or datetime.now(timezone.utc)
    local_day = now.astimezone(ZoneInfo(prefs["timezone_name"] if prefs else "UTC")).date().isoformat()
    with _send_lock:
        value = _credentials.get(owner)
        connected = value is not None and value.data_version == db.get_user_by_id(owner)["data_version"]
    provider = (prefs or {}).get("provider", "brevo")
    setup_error = None
    if provider == "brevo":
        from app.integrations.brevo import configuration_error
        setup_error = configuration_error()
        connected = False  # Presence is not provider verification.
    from app.integrations.brevo import configuration_error, configuration_details
    return {"configured": prefs is not None, "connected": connected,
        "provider": provider, "setup_error": configuration_error(),
        "server_configured": configuration_error() is None,
        "configuration": configuration_details(),
        "preferences": prefs, "daily_cap": DAILY_CAP,
        "attempts_today": len(db.list_email_alert_deliveries(local_day)),
        "history": db.list_email_alert_deliveries(), "reminder_kind": "daily_digest_and_opt_in_sessions"}


@router.get("/settings")
def settings(response: Response, request: Request):
    response.headers["Cache-Control"] = "no-store"
    result = alert_status()
    worker = getattr(request.app.state, "email_worker", None)
    result["worker"] = {"embedded_enabled": getattr(request.app.state, "email_worker_enabled", False),
                        "embedded_running": bool(worker and worker.is_alive())}
    return result


@router.post("/verify")
def verify_brevo(response: Response):
    from app import database as db
    from app.integrations.brevo import verify_configuration
    db.require_owner_id()
    response.headers["Cache-Control"] = "no-store"
    return verify_configuration()


@router.post("/settings")
async def configure(request: Request):
    from starlette.concurrency import run_in_threadpool
    from app import database as db
    try:
        raw = await request.json()
        if isinstance(raw, dict) and isinstance(raw.get("address"), str):
            raw["address"] = raw["address"].strip().lower()
        payload = EmailAlertsSetup.model_validate(raw)
        ZoneInfo(payload.timezone_name)
    except Exception:
        raise HTTPException(422, "Enter a valid email address, timezone, reminder hour, provider, and consent.") from None
    if not payload.consent:
        raise HTTPException(400, "Confirm that the app may email reminders to the configured recipient.")
    owner = db.require_owner_id()
    if payload.provider == "brevo":
        from app.integrations.brevo import verify_configuration
        verification = await run_in_threadpool(verify_configuration)
        if verification["state"] != "valid":
            raise HTTPException(409, verification["message"])
        db.save_email_alert_preferences(payload.address, payload.timezone_name, payload.daily_hour,
                                        payload.include_titles, provider="brevo")
        forget_owner()
        result = alert_status()
        result["verification"] = verification
        return result
    local_request(request)
    if not re.fullmatch(r"[a-zA-Z0-9._%+-]+@(gmail|googlemail)\.com", payload.address):
        raise HTTPException(422, "Use a Gmail address for the Gmail provider.")
    password = re.sub(r"\s", "", payload.app_password)
    with _send_lock:
        previous = _credentials.get(owner)
        if not password and previous and previous.address == payload.address:
            password = previous.password
    if not re.fullmatch(r"[A-Za-z0-9]{16}", password):
        raise HTTPException(422, "Use a 16-character Google app password, not your normal password.")
    value = GmailCredentials(payload.address, password, db.get_user_by_id(owner)["data_version"])
    try:
        await run_in_threadpool(verify_credentials, value)
    except Exception:
        raise HTTPException(400, "Gmail connection failed. Check the address, app password, 2-Step Verification and connection. Nothing was sent.") from None
    with _send_lock:
        db.save_email_alert_preferences(payload.address, payload.timezone_name, payload.daily_hour, payload.include_titles)
        _credentials[owner] = value
    return alert_status()


@router.post("/deliveries/{delivery_id}/retry")
def retry_delivery(delivery_id: int, payload: dict):
    from app import database as db
    from sqlalchemy import update
    from app.integrations.brevo import MAX_ATTEMPTS
    owner = db.require_owner_id()
    if payload.get("confirm") is not True:
        raise HTTPException(400, "Confirm retrying this failed email.")
    with db.SessionLocal() as session:
        row = session.get(db.EmailAlertDeliveryRecord, delivery_id)
        if row is None or row.owner_user_id != owner or row.provider != "brevo":
            raise HTTPException(404, "Email attempt not found.")
        if row.state != "failed" or row.attempts >= MAX_ATTEMPTS:
            raise HTTPException(409, "Only a definite failure below the attempt limit can be retried. Uncertain sends need manual provider review.")
        session.execute(update(db.EmailAlertDeliveryRecord).where(
            db.EmailAlertDeliveryRecord.id == delivery_id, db.EmailAlertDeliveryRecord.owner_user_id == owner,
            db.EmailAlertDeliveryRecord.state == "failed",
        ).values(state="pending", next_attempt_at=datetime.now(timezone.utc).isoformat()))
        session.commit()
    return {"state": "pending", "message": "Queued for a safe retry."}


@router.delete("/settings")
def disable(request: Request):
    from app import database as db
    prefs = db.get_email_alert_preferences()
    if not prefs or prefs.get("provider", "gmail") == "gmail":
        local_request(request)
    with _send_lock:
        forget_owner()
        prefs = db.get_email_alert_preferences()
        if prefs:
            db.save_email_alert_preferences(prefs["address"], prefs["timezone_name"], prefs["daily_hour"], prefs["include_titles"], enabled=False, provider=prefs.get("provider", "gmail"))
            if prefs.get("provider") == "brevo":
                from sqlalchemy import update
                with db.SessionLocal() as session:
                    session.execute(update(db.EmailAlertDeliveryRecord).where(
                        db.EmailAlertDeliveryRecord.owner_user_id == db.require_owner_id(),
                        db.EmailAlertDeliveryRecord.provider == "brevo", db.EmailAlertDeliveryRecord.state == "pending",
                    ).values(state="cancelled", next_attempt_at=None))
                    session.commit()
    return alert_status()


def _attempt(value, key, day, kind, subject, text):
    from app import database as db
    delivery_id = db.reserve_email_alert(key, day, kind)
    if delivery_id is None:
        return {"state": "skipped", "message": "Already attempted, or today's three-attempt limit was reached."}
    from app.timestamps import utc_now_iso
    with db.SessionLocal() as session:
        row = session.get(db.EmailAlertDeliveryRecord, delivery_id)
        if row.owner_user_id != db.require_owner_id():
            raise HTTPException(404, "Delivery not found.")
        row.last_attempt_at = utc_now_iso()
        session.commit()
    try:
        send_email(value, subject, text)
        db.finish_email_alert(delivery_id, "accepted")
        return {"state": "accepted", "message": "Accepted by Gmail. Check your inbox and spam folder; delivery isn't guaranteed."}
    except Exception:
        # SMTP failure can happen after acceptance. Avoid automatic duplicate retries.
        db.finish_email_alert(delivery_id, "uncertain")
        return {"state": "uncertain", "message": "Could not confirm acceptance. Check Gmail before trying again; this attempt counts toward the limit."}


@router.post("/test")
def test_email(payload: EmailAlertTestRequest, request: Request):
    from app import database as db
    if not payload.confirm:
        raise HTTPException(400, "Confirm sending this test email to yourself.")
    owner = db.require_owner_id()
    prefs = db.get_email_alert_preferences()
    if prefs and prefs.get("provider") == "brevo":
        from app.integrations.brevo import test_email as brevo_test
        try:
            return brevo_test(payload.request_key)
        except ValueError as error:
            raise HTTPException(409, str(error)) from None
    local_request(request)
    with _send_lock:
        prefs, value = db.get_email_alert_preferences(), _credentials.get(owner)
        if not prefs or not prefs["enabled"] or value is None:
            raise HTTPException(409, "Connect Gmail and enable email reminders first.")
        day = datetime.now(timezone.utc).astimezone(ZoneInfo(prefs["timezone_name"])).date().isoformat()
        return _attempt(value, "test:" + payload.request_key, day, "test", "Life Inbox — email reminders are connected",
            "This is the test email you requested from Life Inbox.\n\nDaily reminders cover confirmed plans due today or overdue. "
            "Your computer must be awake and the local server running. No AI calls or paid SMS service are used.")


def run_cycle(now=None):
    from app import database as db
    if environment_name() != "local":
        return
    now = now or datetime.now(timezone.utc)
    # Only owners who explicitly connected in this process are visited. No global inbox query.
    with _send_lock:
        owners = list(_credentials)
    original_owner = db.get_current_owner_id()
    try:
        for owner in owners:
            db.set_current_owner_id(owner)
            with _send_lock:
                value, prefs = _credentials.get(owner), db.get_email_alert_preferences()
                if not value or not prefs or not prefs["enabled"] or prefs.get("provider", "gmail") != "gmail":
                    continue
                if value.data_version != db.get_user_by_id(owner)["data_version"]:
                    continue
                local = now.astimezone(ZoneInfo(prefs["timezone_name"]))
                if not 8 <= local.hour < 20:
                    continue
                day = local.date().isoformat()
                items = {item["id"]: item for item in db.list_commitments()}
                progress = {p["commitment_id"]: p for p in db.list_work_progress()}
                for block in sorted(db.list_work_sessions(), key=lambda s: s["starts_at"]):
                    item = items.get(block["commitment_id"])
                    start = datetime.fromisoformat(block["starts_at"])
                    elapsed = (now - start).total_seconds()
                    if not block["email_reminder"] or block["state"] != "planned" or not 0 <= elapsed < 900:
                        continue
                    if not item or item["status"] != "open" or item["kind"] == "waiting" or item["details"].get("dependency"):
                        continue
                    text = f"Your approved {block['minutes']}-minute work session is ready.\n\n"
                    if prefs["include_titles"]:
                        note = progress.get(item["id"], {})
                        text += item["title"] + "\nNext step: " + (note.get("next_step") or block["first_step"]) + "\n"
                        if note.get("resource_url"):
                            text += "Resource: " + note["resource_url"] + "\n"
                    text += "\nOn the computer running Life Inbox, open http://127.0.0.1:8000/#today to Start, Move, or Save where you stopped. "
                    text += "That localhost address will not open this app from another device. Nothing has been marked complete."
                    _attempt(value, f"work:{block['id']}:{block['starts_at']}", day, "work_session", "Life Inbox — time for your planned session", text)
                if local.hour < prefs["daily_hour"]:
                    continue
                due = [i for i in items.values() if i["status"] == "open" and i["due_on"] and i["due_on"] <= day]
                if not due:
                    continue
                due.sort(key=lambda i: (i["due_on"], i["id"]))
                text = f"You have {len(due)} confirmed plan(s) due today or overdue.\n\n"
                if prefs["include_titles"]:
                    text += "\n".join(f"• {i['title']} — {i['due_on']}" for i in due[:10]) + "\n\n"
                text += "Open Life Inbox on the computer where it is running to review your plans. "
                text += "You can pause emails in Email reminders. This is your one daily digest, not a live alarm."
                _attempt(value, "digest:" + day, day, "digest", "Life Inbox — a little attention for your day", text)
    finally:
        db.set_current_owner_id(original_owner)


def run_worker(stop):
    while not stop.wait(60):
        # Legacy Gmail records/helpers remain for compatibility; automatic sends
        # use Brevo only. Enabling Brevo requires fresh recipient consent.
        try:
            from app.integrations.brevo import run_cycle as brevo_cycle
            brevo_cycle()
        except Exception:
            import logging
            logging.getLogger(__name__).error("Email worker cycle failed; check database migrations and availability.")
