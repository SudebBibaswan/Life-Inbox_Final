"""Email + password sign-in, rate limiting, security headers and strict config."""

import importlib
import sys

import pytest
from fastapi.testclient import TestClient


_RELOADED_MODULES = (
    "app.main",
    "app.database",
    "app.auth",
    "app.config",
    "app.integrations.calendar",
    "app.retrieval.ask",
)

PASSWORD = "correct horse battery"


@pytest.fixture()
def env(tmp_path, monkeypatch):
    monkeypatch.setenv("DATABASE_URL", f"sqlite:///{tmp_path / 'auth.db'}")
    monkeypatch.setenv("LIFE_INBOX_AUTO_CREATE_TABLES", "1")
    monkeypatch.setenv("LIFE_INBOX_UPLOAD_DIR", str(tmp_path / "uploads"))
    monkeypatch.setenv("LIFE_INBOX_ENV", "local")
    monkeypatch.delenv("OPENAI_API_KEY", raising=False)
    for name in _RELOADED_MODULES:
        sys.modules.pop(name, None)
    main = importlib.import_module("app.main")
    database = importlib.import_module("app.database")
    clients = []

    def make_client(base_url="http://testserver"):
        client = TestClient(main.app, base_url=base_url)
        clients.append(client)
        return client

    yield make_client
    for client in clients:
        client.close()
    database.engine.dispose()
    for name in _RELOADED_MODULES:
        sys.modules.pop(name, None)


def _register(client, email="ada@example.com", password=PASSWORD, name="Ada"):
    return client.post(
        "/api/auth/register",
        json={"email": email, "password": password, "display_name": name},
    )


def test_register_then_login_and_me(env):
    client = env()
    response = _register(client)
    assert response.status_code == 200, response.text
    user = response.json()
    assert user["email"] == "ada@example.com"
    assert user["auth_provider"] == "password"
    assert "password" not in user and "password_hash" not in user
    assert client.get("/api/auth/me").json()["email"] == "ada@example.com"

    other = env()
    login = other.post(
        "/api/auth/login", json={"email": "ADA@example.com", "password": PASSWORD}
    )
    assert login.status_code == 200, login.text
    assert other.get("/api/auth/me").json()["id"] == user["id"]


def test_password_is_stored_hashed(env):
    client = env()
    _register(client)
    from app import database

    with database.SessionLocal() as session:
        stored = session.scalar(
            database.select(database.UserRecord.password_hash).where(
                database.UserRecord.email == "ada@example.com"
            )
        )
    assert stored.startswith("scrypt$")
    assert PASSWORD not in stored


def test_wrong_password_and_unknown_email_look_identical(env):
    client = env()
    _register(client)
    wrong = client.post(
        "/api/auth/login", json={"email": "ada@example.com", "password": "nope-nope-nope"}
    )
    unknown = client.post(
        "/api/auth/login", json={"email": "ghost@example.com", "password": PASSWORD}
    )
    assert wrong.status_code == unknown.status_code == 401
    assert wrong.json() == unknown.json()


def test_register_validation_and_duplicates(env):
    client = env()
    assert _register(client, password="short").status_code == 400
    assert _register(client, email="not-an-email").status_code == 400
    assert _register(client, password="x" * 200).status_code == 400
    assert _register(client).status_code == 200
    assert _register(client, email="Ada@Example.com").status_code == 409


def test_dev_login_cannot_take_over_a_password_account(env):
    client = env()
    _register(client)
    attacker = env()
    response = attacker.post("/api/auth/dev-login", json={"email": "ada@example.com"})
    assert response.status_code == 403


def test_password_users_are_isolated(env):
    alice, bob = env(), env()
    _register(alice, "alice@example.com")
    _register(bob, "bob@example.com")
    note = alice.post("/api/items", json={"raw_text": "ALICE_SECRET_NOTE"}).json()
    assert bob.get("/api/items").json() == []
    assert bob.get(f"/api/items/{note['id']}").status_code == 404


def test_login_is_rate_limited(env):
    client = env()
    _register(client)
    statuses = [
        client.post(
            "/api/auth/login", json={"email": "ada@example.com", "password": f"bad-guess-{i}"}
        ).status_code
        for i in range(25)
    ]
    assert 429 in statuses
    assert statuses[0] == 401
    limited = client.post(
        "/api/auth/login", json={"email": "ada@example.com", "password": PASSWORD}
    )
    assert limited.status_code == 429
    assert "Retry-After" in limited.headers


def test_security_headers_present(env):
    client = env()
    page = client.get("/")
    assert "frame-ancestors 'none'" in page.headers["Content-Security-Policy"]
    assert page.headers["X-Content-Type-Options"] == "nosniff"
    assert page.headers["X-Frame-Options"] == "DENY"
    assert "Strict-Transport-Security" not in page.headers
    assert client.get("/api/items").headers["Cache-Control"] == "no-store"


def test_beta_mode_requires_password_session(env, monkeypatch):
    monkeypatch.setenv("LIFE_INBOX_ENV", "beta")
    monkeypatch.setenv("LIFE_INBOX_ALLOW_DEV_LOGIN", "0")
    client = env(base_url="https://testserver")
    assert client.get("/api/items").status_code == 401
    assert "Strict-Transport-Security" in client.get("/").headers
    assert _register(client).status_code == 200
    assert client.get("/api/items").status_code == 200
    cookie = client.cookies.jar
    assert any(c.secure for c in cookie)


@pytest.mark.parametrize("dev_login", ["1", ""])
def test_strict_config_rejects_dev_login_in_any_auth_mode(monkeypatch, dev_login):
    from app.config import ConfigError, load_config

    monkeypatch.setenv("LIFE_INBOX_ENV", "beta")
    monkeypatch.setenv("DATABASE_URL", "postgresql+psycopg://u:p@db/x")
    monkeypatch.setenv("LIFE_INBOX_UPLOAD_DIR", "/data/uploads")
    monkeypatch.setenv("LIFE_INBOX_SESSION_SECRET", "s" * 40)
    monkeypatch.setenv("LIFE_INBOX_AUTH_MODE", "password")
    monkeypatch.setenv("LIFE_INBOX_ALLOW_DEV_LOGIN", dev_login)
    if dev_login:
        with pytest.raises(ConfigError, match="Dev login"):
            load_config()
    else:
        # An empty value is not truthy, so dev login is off and config is valid.
        assert load_config().auth_mode == "password"


def test_local_successful_sign_ins_never_lock_you_out(env):
    """On your own laptop only failed attempts count, and a success clears them."""
    client = env()
    assert _register(client).status_code == 200
    for _ in range(30):
        ok = client.post("/api/auth/login", json={"email": "ada@example.com", "password": PASSWORD})
        assert ok.status_code == 200, ok.text
    for i in range(5):
        assert client.post("/api/auth/login", json={"email": "ada@example.com", "password": f"typo-{i}-xxxxx"}).status_code == 401
    assert client.post("/api/auth/login", json={"email": "ada@example.com", "password": PASSWORD}).status_code == 200


def test_local_lockout_says_how_long_to_wait(env):
    client = env()
    _register(client)
    last = None
    for i in range(25):
        last = client.post("/api/auth/login", json={"email": "ada@example.com", "password": f"bad-{i}-xxxxxx"})
        if last.status_code == 429:
            break
    assert last.status_code == 429
    assert "seconds" in last.json()["detail"] and int(last.headers["Retry-After"]) > 0


def test_deployed_servers_keep_counting_every_attempt(env, monkeypatch):
    client = env()
    _register(client)
    import app.auth as auth

    monkeypatch.setattr(auth, "_local_auth", lambda: False)
    auth.auth_limiter.reset()
    statuses = [
        client.post("/api/auth/login", json={"email": "ada@example.com", "password": PASSWORD}).status_code
        for _ in range(12)
    ]
    assert statuses[0] == 200 and 429 in statuses
