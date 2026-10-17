"""Password accounts for the local app; no paid identity provider."""
import hashlib
import hmac
import os
import threading
import time
from urllib.parse import urlparse

from fastapi import APIRouter, HTTPException, Request, Response

from app.schemas import PasswordAccountRequest

router = APIRouter(prefix="/api/auth", tags=["accounts"])
_attempts = {}
_lock = threading.Lock()
_hash_slots = threading.BoundedSemaphore(2)


def hash_password(password, salt=None):
    salt = salt or os.urandom(16)
    # OWASP's scrypt 32 MiB / p=3 profile. No reversible password storage.
    with _hash_slots:
        derived = hashlib.scrypt(password.encode("utf-8"), salt=salt, n=32768, r=8, p=3,
                                 maxmem=64 * 1024 * 1024, dklen=32)
    return "scrypt$32768$8$3$" + salt.hex() + "$" + derived.hex()


def verify_password(password, stored):
    if not stored:
        hash_password(password, b"dummy-login-salt")
        return False
    try:
        algorithm, n, r, p, salt, expected = stored.split("$")
        if (algorithm, n, r, p) != ("scrypt", "32768", "8", "3"):
            return False
        return hmac.compare_digest(hash_password(password, bytes.fromhex(salt)).rsplit("$", 1)[-1], expected)
    except (ValueError, TypeError):
        return False


def check_origin(request):
    origin = request.headers.get("origin")
    if request.headers.get("sec-fetch-site") == "cross-site" or (origin and urlparse(origin).netloc != request.url.netloc):
        raise HTTPException(403, "Open account settings from this app.")


def rate_limit(request):
    key = request.client.host if request.client else "unknown"
    now = time.monotonic()
    with _lock:
        for address in list(_attempts):
            _attempts[address] = [t for t in _attempts[address] if now - t < 900]
            if not _attempts[address]:
                del _attempts[address]
        if len(_attempts) >= 1000 and key not in _attempts:
            raise HTTPException(429, "Please try again later.")
        entries = _attempts.setdefault(key, [])
        if len(entries) >= 10:
            raise HTTPException(429, "Too many account attempts. Please wait 15 minutes.")
        entries.append(now)


async def account_payload(request):
    check_origin(request)
    rate_limit(request)
    try:
        raw = await request.json()
        if isinstance(raw, dict) and isinstance(raw.get("email"), str):
            raw["email"] = raw["email"].strip().lower()
        return PasswordAccountRequest.model_validate(raw)
    except Exception:
        raise HTTPException(422, "Use a valid email and a password of 12 to 128 characters.") from None


def sign_in_response(request, response, user):
    from app.auth import set_session_cookie
    from app.assistant_ai import forget
    from app.integrations.email_alerts import forget_owner
    forget(request, response)
    forget_owner()
    set_session_cookie(response, user["id"])
    response.headers["Cache-Control"] = "no-store"
    return user


@router.get("/options")
def options():
    from app.config import require_login
    return {"require_login": require_login(), "password_accounts": True,
            "email_verification": False, "password_recovery": False}


@router.post("/register")
async def register(request: Request, response: Response):
    from starlette.concurrency import run_in_threadpool
    from app import database as db
    payload = await account_payload(request)
    digest = await run_in_threadpool(hash_password, payload.password)
    try:
        user = await run_in_threadpool(db.register_password_user, payload.email, payload.display_name.strip(), digest)
    except ValueError as exc:
        raise HTTPException(409, str(exc)) from None
    return sign_in_response(request, response, user)


@router.post("/login")
async def login(request: Request, response: Response):
    from starlette.concurrency import run_in_threadpool
    from app import database as db
    payload = await account_payload(request)
    user, digest = await run_in_threadpool(db.password_login_record, payload.email)
    valid = await run_in_threadpool(verify_password, payload.password, digest)
    if not user or not valid:
        raise HTTPException(401, "Email or password is incorrect.")
    return sign_in_response(request, response, user)
