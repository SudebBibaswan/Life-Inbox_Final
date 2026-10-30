"""Google sign-in: the OAuth flow with Google itself mocked (no network)."""

import importlib
import sys
from urllib.parse import parse_qs, urlparse

import pytest
import requests
from fastapi.testclient import TestClient


_RELOADED_MODULES = (
    "app.main",
    "app.database",
    "app.auth",
    "app.config",
    "app.integrations.calendar",
    "app.retrieval.ask",
)


class FakeResponse:
    def __init__(self, data, ok=True):
        self._data = data
        self.ok = ok

    def json(self):
        return self._data


@pytest.fixture()
def make_client(tmp_path, monkeypatch):
    monkeypatch.setenv("DATABASE_URL", f"sqlite:///{tmp_path / 'google.db'}")
    monkeypatch.setenv("LIFE_INBOX_AUTO_CREATE_TABLES", "1")
    monkeypatch.setenv("LIFE_INBOX_UPLOAD_DIR", str(tmp_path / "uploads"))
    monkeypatch.setenv("LIFE_INBOX_ENV", "local")
    monkeypatch.delenv("OPENAI_API_KEY", raising=False)
    clients = []
    state = {}

    def build(configured: bool):
        if configured:
            monkeypatch.setenv("LIFE_INBOX_GOOGLE_CLIENT_ID", "test-client-id")
            monkeypatch.setenv("LIFE_INBOX_GOOGLE_CLIENT_SECRET", "test-secret")
        else:
            monkeypatch.delenv("LIFE_INBOX_GOOGLE_CLIENT_ID", raising=False)
            monkeypatch.delenv("LIFE_INBOX_GOOGLE_CLIENT_SECRET", raising=False)
        for name in _RELOADED_MODULES:
            sys.modules.pop(name, None)
        main = importlib.import_module("app.main")
        state["database"] = importlib.import_module("app.database")
        client = TestClient(main.app, follow_redirects=False)
        clients.append(client)
        return client

    yield build
    for client in clients:
        client.close()
    if "database" in state:
        state["database"].engine.dispose()
    for name in _RELOADED_MODULES:
        sys.modules.pop(name, None)


def _fake_google(monkeypatch, profile):
    monkeypatch.setattr(
        requests, "post", lambda *a, **k: FakeResponse({"access_token": "tok"})
    )
    monkeypatch.setattr(requests, "get", lambda *a, **k: FakeResponse(profile))


def _start(client):
    response = client.get("/api/auth/google/start")
    assert response.status_code == 302
    state = parse_qs(urlparse(response.headers["location"]).query)["state"][0]
    return response, state


def test_start_is_unavailable_until_configured(make_client):
    client = make_client(configured=False)
    response = client.get("/api/auth/google/start")
    assert response.status_code == 501
    assert "oauth" in response.json()["detail"].lower()
    assert client.get("/api/health").json()["google_login_enabled"] is False


def test_start_redirects_to_google_with_state_cookie(make_client):
    client = make_client(configured=True)
    assert client.get("/api/health").json()["google_login_enabled"] is True
    response, state = _start(client)
    location = urlparse(response.headers["location"])
    query = parse_qs(location.query)
    assert location.netloc == "accounts.google.com"
    assert query["client_id"] == ["test-client-id"]
    assert query["scope"] == ["openid email profile"]
    assert query["redirect_uri"][0].endswith("/api/auth/google/callback")
    assert "life_inbox_oauth_state" in response.headers["set-cookie"]
    assert "HttpOnly" in response.headers["set-cookie"]
    assert len(state) >= 32


def test_callback_signs_in_and_creates_a_google_user(make_client, monkeypatch):
    client = make_client(configured=True)
    _, state = _start(client)
    _fake_google(
        monkeypatch,
        {"email": "Ada@Example.com", "email_verified": True, "name": "Ada Lovelace"},
    )
    response = client.get(f"/api/auth/google/callback?code=abc&state={state}")
    assert response.status_code == 302
    assert response.headers["location"] == "/"
    me = client.get("/api/auth/me").json()
    assert me["email"] == "ada@example.com"
    assert me["auth_provider"] == "google"
    assert me["display_name"] == "Ada Lovelace"
    # A second sign-in reuses the same user.
    _, state = _start(client)
    client.get(f"/api/auth/google/callback?code=abc&state={state}")
    assert client.get("/api/auth/me").json()["id"] == me["id"]


def test_callback_rejects_a_wrong_or_missing_state(make_client, monkeypatch):
    client = make_client(configured=True)
    _start(client)
    _fake_google(monkeypatch, {"email": "a@example.com", "email_verified": True})
    wrong = client.get("/api/auth/google/callback?code=abc&state=not-the-state")
    assert wrong.headers["location"] == "/?auth_error=google_state"
    client.cookies.clear()
    missing = client.get("/api/auth/google/callback?code=abc&state=anything")
    assert missing.headers["location"] == "/?auth_error=google_state"
    assert client.get("/api/auth/me").json()["email"] == "local@life-inbox.local"


def test_callback_rejects_unverified_email(make_client, monkeypatch):
    client = make_client(configured=True)
    _, state = _start(client)
    _fake_google(monkeypatch, {"email": "a@example.com", "email_verified": False})
    response = client.get(f"/api/auth/google/callback?code=abc&state={state}")
    assert response.headers["location"] == "/?auth_error=google_email"


def test_callback_never_merges_into_a_password_account(make_client, monkeypatch):
    client = make_client(configured=True)
    register = client.post(
        "/api/auth/register",
        json={"email": "taken@example.com", "password": "correct horse battery"},
    )
    assert register.status_code == 200
    client.cookies.clear()
    _, state = _start(client)
    _fake_google(monkeypatch, {"email": "taken@example.com", "email_verified": True})
    response = client.get(f"/api/auth/google/callback?code=abc&state={state}")
    assert response.headers["location"] == "/?auth_error=google_exists"
    assert client.get("/api/auth/me").json()["email"] == "local@life-inbox.local"


def test_callback_handles_denied_and_google_errors(make_client, monkeypatch):
    client = make_client(configured=True)
    denied = client.get("/api/auth/google/callback?error=access_denied")
    assert denied.headers["location"] == "/?auth_error=google_denied"

    _, state = _start(client)

    def boom(*args, **kwargs):
        raise requests.ConnectionError("offline")

    monkeypatch.setattr(requests, "post", boom)
    failed = client.get(f"/api/auth/google/callback?code=abc&state={state}")
    assert failed.headers["location"] == "/?auth_error=google_failed"


def test_callback_is_off_when_not_configured(make_client):
    client = make_client(configured=False)
    response = client.get("/api/auth/google/callback?code=abc&state=x")
    assert response.headers["location"] == "/?auth_error=google_off"
