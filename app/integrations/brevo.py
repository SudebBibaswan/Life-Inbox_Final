"""Brevo transport and durable attempts over existing reminder records.

Only the scheduler enumerates opted-in owners. All other operations require the
request-bound owner. No provider exception or response body is logged/stored.
"""
import html
import hashlib
import json
import os
import re
from datetime import datetime, timedelta, timezone
from zoneinfo import ZoneInfo

import requests
from sqlalchemy import select, update
from sqlalchemy.exc import IntegrityError
from app.timestamps import utc_now_iso

ENDPOINT = "https://api.brevo.com/v3/smtp/email"
MAX_ATTEMPTS = 5


class DeliveryError(Exception):
    def __init__(self, code, retryable=False, ambiguous=False, retry_after=0):
        super().__init__(code)
        self.code, self.retryable, self.ambiguous, self.retry_after = code, retryable, ambiguous, retry_after


def configuration_error():
    if not os.getenv("BREVO_API_KEY", "").strip():
        return "BREVO_API_KEY is missing. Set it in the project-root .env (beside README.md) or the server environment, then restart the server and any separate reminder worker."
    if not re.fullmatch(r"[^\s@<>]+@[^\s@<>]+\.[^\s@<>]+", os.getenv("BREVO_SENDER_EMAIL", "").strip()):
        return "Set BREVO_SENDER_EMAIL to a verified Brevo sender."
    return None


def configuration_details():
    from app.environment import ENV_FILE
    return {"env_file_exists": ENV_FILE.is_file(),
            "dotenv_enabled": os.getenv("PYTHON_DOTENV_DISABLED", "").lower() not in {"1", "true", "yes", "t", "y"},
            "api_key_configured": bool(os.getenv("BREVO_API_KEY", "").strip()),
            "sender_configured": bool(os.getenv("BREVO_SENDER_EMAIL", "").strip())}


def verify_configuration():
    """Read-only provider validation; never return account bodies or secrets."""
    problem = configuration_error()
    if problem:
        return {"state": "missing_key" if not os.getenv("BREVO_API_KEY", "").strip() else "missing_sender",
                "message": problem}
    headers = {"api-key": os.environ["BREVO_API_KEY"].strip(), "accept": "application/json"}
    def read(resource):
        try:
            response = requests.get("https://api.brevo.com/v3/" + resource, headers=headers,
                                    timeout=(5, 15), allow_redirects=False)
        except requests.RequestException:
            raise DeliveryError("network_error") from None
        if response.status_code in (401, 403):
            raise DeliveryError("invalid_api_key")
        if response.status_code == 429:
            raise DeliveryError("rate_limited")
        if response.status_code >= 500:
            raise DeliveryError("provider_unavailable")
        if response.status_code != 200:
            raise DeliveryError("provider_error")
        try:
            result = response.json()
            if not isinstance(result, dict):
                raise ValueError()
            return result
        except (ValueError, TypeError):
            raise DeliveryError("provider_response_invalid") from None
    try:
        account = read("account")
        if not isinstance(account.get("relay"), dict) or account["relay"].get("enabled") is not True:
            return {"state": "transactional_disabled", "message": "Enable transactional email in your Brevo account, then verify again."}
        senders = read("senders").get("senders")
        if not isinstance(senders, list):
            raise DeliveryError("provider_response_invalid")
        sender = os.environ["BREVO_SENDER_EMAIL"].strip().lower()
        if not any(isinstance(s, dict) and isinstance(s.get("email"), str) and s["email"].lower() == sender and s.get("active") is True for s in senders):
            return {"state": "sender_unverified", "message": "Register and activate BREVO_SENDER_EMAIL in Brevo, then verify again."}
        return {"state": "valid", "message": "Brevo validated the API key, transactional access and active sender. No email was sent; inbox delivery is not verified."}
    except DeliveryError as error:
        messages = {"invalid_api_key": "Brevo rejected the API key or its permissions. Check the server key and account access.",
                    "network_error": "Could not reach Brevo. Check the server network and try again.",
                    "rate_limited": "Brevo rate limit reached. Try again later.",
                    "provider_unavailable": "Brevo is temporarily unavailable. Try again later.",
                    "provider_error": "Brevo could not validate this configuration.",
                    "provider_response_invalid": "Brevo returned an unexpected validation response. Try again later."}
        return {"state": error.code, "message": messages[error.code]}


def canonical_time(value):
    when = datetime.fromisoformat(value.replace("Z", "+00:00"))
    if when.tzinfo is None:
        raise ValueError("Reminder time needs a timezone offset")
    return when.astimezone(timezone.utc)


def send(recipient, title, text, key):
    if configuration_error():
        raise DeliveryError("configuration", retryable=True)
    if not re.fullmatch(r"[^\s@<>]+@[^\s@<>]+\.[^\s@<>]+", recipient):
        raise DeliveryError("invalid_recipient")
    body = {"sender": {"email": os.environ["BREVO_SENDER_EMAIL"].strip(),
                       "name": os.getenv("BREVO_SENDER_NAME", "Life Inbox")[:100]},
            "to": [{"email": recipient}], "subject": "Life Inbox Reminder: " + title.replace("\n", " ").replace("\r", " ")[:150],
            "textContent": text,
            "htmlContent": "<!doctype html><html><body style='font-family:Arial,sans-serif;color:#243e35'>"
                           "<h2>" + html.escape(title) + "</h2><p style='white-space:pre-wrap'>" + html.escape(text) + "</p></body></html>",
            "headers": {"IdempotencyKey": key}}
    try:
        response = requests.post(ENDPOINT, headers={"api-key": os.environ["BREVO_API_KEY"].strip(),
                                 "accept": "application/json"}, json=body, timeout=(5, 20), allow_redirects=False)
    except requests.ConnectTimeout:
        raise DeliveryError("connect_timeout", retryable=True) from None
    except requests.RequestException:
        # A response timeout/reset may occur after acceptance: never blind-retry.
        raise DeliveryError("acceptance_unknown", ambiguous=True) from None
    if response.status_code == 201:
        try:
            message_id = response.json()["messageId"]
            if not isinstance(message_id, str) or not message_id or len(message_id) > 500:
                raise ValueError()
            return message_id
        except (ValueError, KeyError, TypeError):
            raise DeliveryError("acceptance_unknown", ambiguous=True) from None
    if response.status_code == 429 or response.status_code >= 500:
        try:
            retry_after = min(86400, max(0, int(response.headers.get("Retry-After", "0"))))
        except ValueError:
            retry_after = 0
        raise DeliveryError("rate_limited" if response.status_code == 429 else "provider_unavailable",
                            retryable=True, retry_after=retry_after)
    raise DeliveryError("authentication" if response.status_code in (401, 403) else "provider_rejected")


def enqueue(key, kind, due, payload, now):
    from app import database as db
    owner = db.require_owner_id()
    with db.SessionLocal() as session:
        if db.engine.dialect.name == "sqlite":
            session.connection().exec_driver_sql("BEGIN IMMEDIATE")
        preference = session.get(db.EmailAlertPreferenceRecord, owner)
        if not preference or not preference.enabled or preference.provider != "brevo":
            return
        # Re-check the request generation after acquiring the SQLite write lock.
        if session.get(db.UserRecord, owner).data_version != db._current_data_version.get():
            return
        existing = session.scalar(select(db.EmailAlertDeliveryRecord.id).where(
            db.EmailAlertDeliveryRecord.owner_user_id == owner, db.EmailAlertDeliveryRecord.dedupe_key == key))
        if existing:
            previous = session.get(db.EmailAlertDeliveryRecord, existing)
            if previous.payload_json == json.dumps(payload):
                return  # A scheduler poll is not a modification.
            session.execute(update(db.EmailAlertDeliveryRecord).where(
                db.EmailAlertDeliveryRecord.id == existing, db.EmailAlertDeliveryRecord.state == "pending",
            ).values(payload_json=json.dumps(payload), updated_at=now.isoformat()))
            session.commit()
            return
        session.add(db.EmailAlertDeliveryRecord(owner_user_id=owner, dedupe_key=key, kind=kind,
            state="pending", provider="brevo", created_at=now.isoformat(), updated_at=now.isoformat(),
            local_day=due.date().isoformat(), due_at=due.isoformat(), next_attempt_at=due.isoformat(),
            payload_json=json.dumps(payload)))
        try:
            session.commit()
        except IntegrityError:
            session.rollback()  # Another worker enqueued the same logical reminder.


def sources(prefs):
    from app import database as db
    result = {}
    items = {item["id"]: item for item in db.list_commitments()}
    for block in db.list_work_sessions():
        item = items.get(block["commitment_id"])
        if not block["email_reminder"] or block["state"] != "planned" or not item or item["status"] != "open":
            continue
        if item["kind"] == "waiting" or item["details"].get("dependency"):
            continue
        due = canonical_time(block["starts_at"])
        result[f"brevo:work:{block['id']}:{due.isoformat()}"] = ("work_session", due, {
            "title": item["title"] if prefs["include_titles"] else "Your planned session",
            "details": block["first_step"] if prefs["include_titles"] else "Open Life Inbox to review your session.",
            "timezone": block["timezone_name"]})
    for item in db.list_tasks_from_db("open"):
        if not item["reminder_at"]:
            continue
        try:
            due = canonical_time(item["reminder_at"])
        except ValueError:
            continue  # Legacy date-only reminders remain in-app; no guessed time.
        result[f"brevo:task:{item['id']}:{due.isoformat()}"] = ("task", due, {
            "title": item["text"] if prefs["include_titles"] else "Your saved task",
            "details": "Your saved task reminder is due.", "timezone": prefs["timezone_name"]})
    return result


def process(delivery_id, prefs, now):
    from app import database as db
    owner = db.require_owner_id()
    with db.SessionLocal() as session:
        claimed = session.execute(update(db.EmailAlertDeliveryRecord).where(
            db.EmailAlertDeliveryRecord.id == delivery_id, db.EmailAlertDeliveryRecord.owner_user_id == owner,
            db.EmailAlertDeliveryRecord.provider == "brevo", db.EmailAlertDeliveryRecord.state == "pending",
            db.EmailAlertDeliveryRecord.next_attempt_at <= now.isoformat(),
            db.EmailAlertDeliveryRecord.attempts < MAX_ATTEMPTS,
        ).values(state="processing", attempts=db.EmailAlertDeliveryRecord.attempts + 1,
                 last_attempt_at=utc_now_iso(), updated_at=now.isoformat()))
        session.commit()
        if not claimed.rowcount:
            return
        row = session.get(db.EmailAlertDeliveryRecord, delivery_id)
        payload = json.loads(row.payload_json)
        payload["recipient"] = prefs["address"]
        row.payload_json = json.dumps(payload)
        due = canonical_time(row.due_at).astimezone(ZoneInfo(payload["timezone"]))
        text = payload["title"] + "\n\n" + payload["details"] + "\n\nScheduled: " + due.strftime("%Y-%m-%d %H:%M %Z")
        try:
            send_key = hashlib.sha256(f"{owner}:{row.dedupe_key}:{row.created_at}".encode()).hexdigest()
            message_id = send(prefs["address"], payload["title"], text, send_key)
            row.state, row.message_id, row.error_code = "sent", message_id, None
            row.accepted_at = utc_now_iso()
            row.next_attempt_at = None
        except DeliveryError as error:
            row.error_code = error.code
            row.state = "uncertain" if error.ambiguous else "failed"
            row.next_attempt_at = None
            if error.retryable and row.attempts < MAX_ATTEMPTS:
                row.state = "pending"
                row.next_attempt_at = (now + timedelta(seconds=max(error.retry_after, 60 * 2 ** (row.attempts - 1)))).isoformat()
        except Exception:
            row.state, row.error_code, row.next_attempt_at = "uncertain", "acceptance_unknown", None
        row.updated_at = utc_now_iso()
        session.commit()


def run_owner(now):
    from app import database as db
    owner = db.require_owner_id()
    prefs = db.get_email_alert_preferences()
    if not prefs or not prefs["enabled"] or prefs["provider"] != "brevo":
        return
    current = sources(prefs)
    for key, (kind, due, payload) in current.items():
        enqueue(key, kind, due, payload, now)
    with db.SessionLocal() as session:
        # Never reclaim a stale send automatically: it may have been accepted.
        session.execute(update(db.EmailAlertDeliveryRecord).where(
            db.EmailAlertDeliveryRecord.owner_user_id == owner, db.EmailAlertDeliveryRecord.provider == "brevo",
            db.EmailAlertDeliveryRecord.state == "processing",
            db.EmailAlertDeliveryRecord.updated_at < (now - timedelta(minutes=5)).isoformat(),
        ).values(state="uncertain", error_code="worker_interrupted", next_attempt_at=None, updated_at=now.isoformat()))
        rows = session.scalars(select(db.EmailAlertDeliveryRecord).where(
            db.EmailAlertDeliveryRecord.owner_user_id == owner, db.EmailAlertDeliveryRecord.provider == "brevo",
            db.EmailAlertDeliveryRecord.state == "pending")).all()
        for row in rows:
            if row.kind != "test" and row.dedupe_key not in current:
                row.state, row.next_attempt_at = "cancelled", None
        session.commit()
        due_ids = session.scalars(select(db.EmailAlertDeliveryRecord.id).where(
            db.EmailAlertDeliveryRecord.owner_user_id == owner, db.EmailAlertDeliveryRecord.provider == "brevo",
            db.EmailAlertDeliveryRecord.state == "pending", db.EmailAlertDeliveryRecord.next_attempt_at <= now.isoformat(),
        ).order_by(db.EmailAlertDeliveryRecord.next_attempt_at).limit(20)).all()
    if configuration_error():
        return  # Keep pending work; settings exposes the setup error.
    for delivery_id in due_ids:
        # Refresh preferences and source state immediately before each claim.
        prefs = db.get_email_alert_preferences()
        if not prefs or not prefs["enabled"] or prefs["provider"] != "brevo":
            break
        with db.SessionLocal() as session:
            row = session.get(db.EmailAlertDeliveryRecord, delivery_id)
            if row.kind != "test" and row.dedupe_key not in sources(prefs):
                row.state = "cancelled"; session.commit(); continue
        process(delivery_id, prefs, now)


def run_cycle(now=None):
    from app import database as db
    now = now or datetime.now(timezone.utc)
    original = db.get_current_owner_id()
    # Scheduler-only discovery of explicitly opted-in owners, never global note access.
    with db.SessionLocal() as session:
        owners = session.scalars(select(db.EmailAlertPreferenceRecord.owner_user_id).where(
            db.EmailAlertPreferenceRecord.enabled == 1, db.EmailAlertPreferenceRecord.provider == "brevo")).all()
    try:
        for owner in owners:
            db.set_current_owner_id(owner)
            try:
                run_owner(now)
            except Exception:
                import logging
                logging.getLogger(__name__).error("Brevo owner cycle failed; check database and reminder configuration.")
    finally:
        db.set_current_owner_id(original)


def test_email(request_key):
    from app import database as db
    owner = db.require_owner_id()
    prefs = db.get_email_alert_preferences()
    if not prefs or not prefs["enabled"] or prefs["provider"] != "brevo":
        raise ValueError("Enable Brevo reminders first.")
    if configuration_error():
        raise ValueError(configuration_error())
    now = datetime.now(timezone.utc)
    # Reuse the durable three-test-email-per-day budget and request deduplication.
    try:
        delivery_id = db.reserve_email_alert("brevo:test:" + request_key, now.date().isoformat(), "test")
    except IntegrityError:
        delivery_id = None
    if delivery_id is None:
        return {"state": "skipped", "message": "Already requested, or the daily test limit was reached."}
    with db.SessionLocal() as session:
        row = session.get(db.EmailAlertDeliveryRecord, delivery_id)
        row.provider, row.state = "brevo", "pending"
        row.due_at = row.next_attempt_at = now.isoformat()
        row.payload_json = json.dumps({"title": "Email reminders are connected", "details": "This is the test email you requested.", "timezone": prefs["timezone_name"]})
        session.commit()
    process(delivery_id, prefs, now)
    with db.SessionLocal() as session:
        row = session.get(db.EmailAlertDeliveryRecord, delivery_id)
        return {"state": row.state, "message": "Accepted by Brevo; inbox delivery is not confirmed." if row.state == "sent" else
                "Not confirmed accepted: " + (row.error_code or row.state) + ". Check reminder history."}


if __name__ == "__main__":
    import threading
    stop = threading.Event()
    while not stop.is_set():
        try:
            run_cycle()
        except KeyboardInterrupt:
            break
        except Exception:
            import logging
            logging.getLogger(__name__).error("Brevo worker cycle failed; check migrations and database availability.")
        stop.wait(30)
