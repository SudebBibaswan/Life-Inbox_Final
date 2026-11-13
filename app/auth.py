"""Session-based auth. Never trusts browser-supplied user IDs."""

from __future__ import annotations

import base64
import hashlib
import hmac
import json
import os
import re
import secrets
import time
from typing import Optional
from urllib.parse import urlencode

import requests
from fastapi import Cookie, HTTPException, Request, Response

from app.config import load_config
from app.engineering.telemetry import observed
from app.database import (
    create_password_user,
    ensure_user,
    get_password_hash_by_email,
    get_user_by_email,
    get_user_by_id,
)


SESSION_COOKIE = "life_inbox_session"
SESSION_TTL_SECONDS = 60 * 60 * 24 * 14


def _signer_key() -> bytes:
    config = load_config(strict=False)
    return hashlib.sha256(config.session_secret.encode("utf-8")).digest()


def create_session_token(user_id: int) -> str:
    payload = {
        "uid": int(user_id),
        "iat": int(time.time()),
        "exp": int(time.time()) + SESSION_TTL_SECONDS,
    }
    body = json.dumps(payload, separators=(",", ":"), sort_keys=True)
    sig = hmac.new(_signer_key(), body.encode("utf-8"), hashlib.sha256).hexdigest()
    return f"{body}.{sig}"


def parse_session_token(token: str) -> Optional[int]:
    try:
        body, sig = token.rsplit(".", 1)
    except ValueError:
        return None
    expected = hmac.new(
        _signer_key(), body.encode("utf-8"), hashlib.sha256
    ).hexdigest()
    if not hmac.compare_digest(expected, sig):
        return None
    try:
        payload = json.loads(body)
    except json.JSONDecodeError:
        return None
    if int(payload.get("exp", 0)) < int(time.time()):
        return None
    return int(payload["uid"])


def set_session_cookie(response: Response, user_id: int) -> None:
    secure = os.getenv("LIFE_INBOX_ENV", "local") in {"beta", "production"}
    response.set_cookie(
        key=SESSION_COOKIE,
        value=create_session_token(user_id),
        httponly=True,
        samesite="lax",
        secure=secure,
        max_age=SESSION_TTL_SECONDS,
        path="/",
    )


def clear_session_cookie(response: Response) -> None:
    response.delete_cookie(SESSION_COOKIE, path="/")


def get_current_user(
    request: Request,
    life_inbox_session: Optional[str] = Cookie(default=None, alias=SESSION_COOKIE),
) -> dict:
    # Never accept X-User-Id / query user_id as identity.
    if "x-user-id" in {k.lower() for k in request.headers.keys()}:
        # Ignore spoof header completely.
        pass

    token = life_inbox_session
    if not token:
        raise HTTPException(status_code=401, detail="Authentication required.")
    user_id = parse_session_token(token)
    if user_id is None:
        raise HTTPException(status_code=401, detail="Invalid or expired session.")
    user = get_user_by_id(user_id)
    if user is None:
        raise HTTPException(status_code=401, detail="Unknown session user.")
    return user


def optional_current_user(
    request: Request,
    life_inbox_session: Optional[str] = Cookie(default=None, alias=SESSION_COOKIE),
) -> Optional[dict]:
    try:
        return get_current_user(request, life_inbox_session)
    except HTTPException:
        return None


MIN_PASSWORD_LENGTH = 10
MAX_PASSWORD_LENGTH = 128
_SCRYPT_N, _SCRYPT_R, _SCRYPT_P = 2**14, 8, 1
_EMAIL_RE = re.compile(r"^[^@\s]+@[^@\s]+\.[^@\s]+$")


def hash_password(password: str) -> str:
    salt = secrets.token_bytes(16)
    digest = hashlib.scrypt(
        password.encode("utf-8"),
        salt=salt,
        n=_SCRYPT_N,
        r=_SCRYPT_R,
        p=_SCRYPT_P,
        dklen=32,
    )
    return "scrypt${}${}${}${}${}".format(
        _SCRYPT_N,
        _SCRYPT_R,
        _SCRYPT_P,
        base64.b64encode(salt).decode("ascii"),
        base64.b64encode(digest).decode("ascii"),
    )


def verify_password(password: str, stored: str) -> bool:
    try:
        scheme, n, r, p, salt_b64, digest_b64 = stored.split("$")
        if scheme != "scrypt":
            return False
        expected = base64.b64decode(digest_b64)
        actual = hashlib.scrypt(
            password.encode("utf-8"),
            salt=base64.b64decode(salt_b64),
            n=int(n),
            r=int(r),
            p=int(p),
            dklen=len(expected),
        )
    except (ValueError, TypeError):
        return False
    return hmac.compare_digest(actual, expected)


# Verified against when an email is unknown, so a missing account and a wrong
# password take about the same time.
_DUMMY_HASH = hash_password("not-a-real-password")


def validate_credentials(email: str, password: str) -> str:
    cleaned = email.strip().lower()
    if len(cleaned) > 200 or not _EMAIL_RE.match(cleaned):
        raise HTTPException(status_code=400, detail="Enter a valid email address.")
    if len(password) < MIN_PASSWORD_LENGTH:
        raise HTTPException(
            status_code=400,
            detail=f"Password must be at least {MIN_PASSWORD_LENGTH} characters.",
        )
    if len(password) > MAX_PASSWORD_LENGTH:
        raise HTTPException(
            status_code=400,
            detail=f"Password must be at most {MAX_PASSWORD_LENGTH} characters.",
        )
    return cleaned


def register_user(email: str, password: str, display_name: Optional[str]) -> dict:
    cleaned = validate_credentials(email, password)
    user = create_password_user(
        email=cleaned,
        display_name=(display_name or "").strip()[:80] or cleaned.split("@", 1)[0],
        password_hash=hash_password(password),
    )
    if user is None:
        raise HTTPException(
            status_code=409,
            detail="An account with this email already exists. Try signing in.",
        )
    return user


@observed("security.password_login")
def login_user(email: str, password: str) -> dict:
    cleaned = email.strip().lower()
    found = get_password_hash_by_email(cleaned)
    if found is None:
        verify_password(password, _DUMMY_HASH)
        raise HTTPException(status_code=401, detail="Invalid email or password.")
    user, stored = found
    if not verify_password(password, stored):
        raise HTTPException(status_code=401, detail="Invalid email or password.")
    return user


class AttemptLimiter:
    """In-memory sliding window. Per process: use a shared store (for example
    Redis) if the app runs on more than one worker or instance."""

    def __init__(self, max_attempts: int = 10, window_seconds: int = 300):
        self.max_attempts = max_attempts
        self.window_seconds = window_seconds
        self._hits: dict[str, list[float]] = {}

    def check(self, key: str) -> None:
        now = time.monotonic()
        recent = [t for t in self._hits.get(key, []) if now - t < self.window_seconds]
        if len(recent) >= self.max_attempts:
            self._hits[key] = recent
            retry = int(self.window_seconds - (now - recent[0])) + 1
            raise HTTPException(
                status_code=429,
                detail="Too many attempts. Try again in a few minutes.",
                headers={"Retry-After": str(retry)},
            )
        recent.append(now)
        self._hits[key] = recent
        if len(self._hits) > 10_000:
            self._hits = {k: v for k, v in self._hits.items() if v and now - v[-1] < self.window_seconds}

    def blocked(self, key: str) -> Optional[int]:
        """Seconds to wait if this key is over the limit, without counting a new attempt."""
        now = time.monotonic()
        recent = [t for t in self._hits.get(key, []) if now - t < self.window_seconds]
        self._hits[key] = recent
        if len(recent) >= self.max_attempts:
            return int(self.window_seconds - (now - recent[0])) + 1
        return None

    def record(self, key: str) -> None:
        self._hits.setdefault(key, []).append(time.monotonic())

    def forget(self, key: str) -> None:
        self._hits.pop(key, None)

    def reset(self) -> None:
        self._hits.clear()


auth_limiter = AttemptLimiter()
# On your own laptop (local mode) only *failed* sign-ins count, with a little more room, and a
# successful sign-in clears them. Deployed servers keep the strict limiter above (every attempt counts).
local_auth_limiter = AttemptLimiter(max_attempts=20, window_seconds=120)


def _auth_keys(request: Request, email: str) -> tuple[str, str]:
    host = request.client.host if request.client else "unknown"
    return f"ip:{host}", f"email:{email.strip().lower()}"


def _local_auth() -> bool:
    return load_config(strict=False).environment == "local"


def enforce_auth_rate_limit(request: Request, email: str) -> None:
    keys = _auth_keys(request, email)
    if not _local_auth():
        for key in keys:
            auth_limiter.check(key)
        return
    for key in keys:
        wait = local_auth_limiter.blocked(key)
        if wait is not None:
            raise HTTPException(
                status_code=429,
                detail=f"Too many failed attempts. Try again in {wait} seconds.",
                headers={"Retry-After": str(wait)},
            )


def note_auth_result(request: Request, email: str, succeeded: bool) -> None:
    """Local mode only: count a failed attempt, or clear this email's failures after a success."""
    if not _local_auth():
        return
    ip_key, email_key = _auth_keys(request, email)
    if succeeded:
        local_auth_limiter.forget(email_key)
    else:
        local_auth_limiter.record(ip_key)
        local_auth_limiter.record(email_key)


# Expensive calls (model, transcription, outbound fetch, large uploads), counted per signed-in
# owner. Only enforced outside local mode, where one person's own laptop is the only user.
cost_limiter = AttemptLimiter(max_attempts=60, window_seconds=600)


def _cost_limits_enabled() -> bool:
    return load_config(strict=False).environment != "local"


def enforce_cost_limit(bucket: str) -> None:
    from app.database import get_current_owner_id

    if not _cost_limits_enabled():
        return
    owner_id = get_current_owner_id()
    if owner_id is None:
        return
    cost_limiter.check(f"{bucket}:{owner_id}")


def dev_login_user(email: str, display_name: Optional[str] = None) -> dict:
    config = load_config(strict=False)
    if not config.allow_dev_login:
        raise HTTPException(status_code=403, detail="Dev login is disabled.")
    cleaned = email.strip().lower()
    if "@" not in cleaned or len(cleaned) < 5:
        raise HTTPException(status_code=400, detail="Valid email required.")
    existing = get_user_by_email(cleaned)
    if existing:
        if existing["auth_provider"] == "password":
            # A passwordless sign-in must never open a password account.
            raise HTTPException(
                status_code=403,
                detail="This email uses a password. Sign in with it instead.",
            )
        return existing
    return ensure_user(
        email=cleaned,
        display_name=display_name or cleaned.split("@", 1)[0],
        auth_provider="dev",
    )


# ---------- Google sign-in (OAuth 2.0 authorization code flow) ----------

GOOGLE_AUTH_URL = "https://accounts.google.com/o/oauth2/v2/auth"
GOOGLE_TOKEN_URL = "https://oauth2.googleapis.com/token"
GOOGLE_USERINFO_URL = "https://openidconnect.googleapis.com/v1/userinfo"
OAUTH_STATE_COOKIE = "life_inbox_oauth_state"
OAUTH_STATE_TTL_SECONDS = 600


class GoogleAuthError(Exception):
    """A sign-in problem the browser can show; `reason` is a short code."""

    def __init__(self, reason: str):
        super().__init__(reason)
        self.reason = reason


def google_enabled() -> bool:
    return load_config(strict=False).google_enabled


def google_redirect_uri(request: Request) -> str:
    base = load_config(strict=False).public_url or str(request.base_url)
    return f"{base.rstrip('/')}/api/auth/google/callback"


def build_google_login_url(request: Request) -> tuple[str, str]:
    """Return (Google consent URL, state). The state is also set as a cookie."""
    config = load_config(strict=False)
    state = secrets.token_urlsafe(32)
    query = urlencode(
        {
            "client_id": config.google_client_id,
            "redirect_uri": google_redirect_uri(request),
            "response_type": "code",
            "scope": "openid email profile",
            "state": state,
            "prompt": "select_account",
        }
    )
    return f"{GOOGLE_AUTH_URL}?{query}", state


def set_oauth_state_cookie(response: Response, state: str) -> None:
    secure = os.getenv("LIFE_INBOX_ENV", "local") in {"beta", "production"}
    response.set_cookie(
        key=OAUTH_STATE_COOKIE,
        value=state,
        httponly=True,
        samesite="lax",
        secure=secure,
        max_age=OAUTH_STATE_TTL_SECONDS,
        path="/",
    )


def clear_oauth_state_cookie(response: Response) -> None:
    response.delete_cookie(OAUTH_STATE_COOKIE, path="/")


def state_matches(request: Request, state: str) -> bool:
    expected = request.cookies.get(OAUTH_STATE_COOKIE) or ""
    return bool(state) and bool(expected) and hmac.compare_digest(expected, state)


def fetch_google_profile(code: str, redirect_uri: str) -> dict:
    """Exchange the one-time code for the signed-in person's Google profile."""
    config = load_config(strict=False)
    try:
        token = requests.post(
            GOOGLE_TOKEN_URL,
            data={
                "code": code,
                "client_id": config.google_client_id,
                "client_secret": config.google_client_secret,
                "redirect_uri": redirect_uri,
                "grant_type": "authorization_code",
            },
            timeout=10,
        )
        if not token.ok:
            raise GoogleAuthError("google_failed")
        access_token = token.json().get("access_token")
        if not access_token:
            raise GoogleAuthError("google_failed")
        profile = requests.get(
            GOOGLE_USERINFO_URL,
            headers={"Authorization": f"Bearer {access_token}"},
            timeout=10,
        )
        if not profile.ok:
            raise GoogleAuthError("google_failed")
        return profile.json()
    except requests.RequestException as exc:
        raise GoogleAuthError("google_failed") from exc


def login_google_user(profile: dict) -> dict:
    email = str(profile.get("email", "")).strip().lower()
    if not email or profile.get("email_verified") is not True:
        raise GoogleAuthError("google_email")
    existing = get_user_by_email(email)
    if existing is not None:
        # Never merge into a password or dev account: that email was never
        # verified there, so someone else may have registered it first.
        if existing["auth_provider"] != "google":
            raise GoogleAuthError("google_exists")
        return existing
    name = str(profile.get("name") or "").strip()[:80] or email.split("@", 1)[0]
    return ensure_user(email=email, display_name=name, auth_provider="google")

