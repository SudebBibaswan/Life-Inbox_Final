"""A Gemini key connected in Settings survives a server restart, stays private to its owner,
is stored encrypted, and can be forgotten. No real Gemini calls are made."""

import importlib
import sqlite3
import sys

import pytest
from fastapi.testclient import TestClient

_MODULES = ("app.main", "app.database", "app.auth", "app.config", "app.llm")
ALICE_KEY = "AIzaTEST-alice-0000000000000000000"
BOB_KEY = "AIzaTEST-bob-11111111111111111111111"


@pytest.fixture()
def app_env(tmp_path, monkeypatch):
    db_path = tmp_path / "gemini.db"
    monkeypatch.setenv("DATABASE_URL", f"sqlite:///{db_path}")
    monkeypatch.setenv("LIFE_INBOX_AUTO_CREATE_TABLES", "1")
    monkeypatch.setenv("LIFE_INBOX_UPLOAD_DIR", str(tmp_path / "uploads"))
    monkeypatch.setenv("LIFE_INBOX_ENV", "local")
    monkeypatch.setenv("LIFE_INBOX_DISABLE_OLLAMA", "1")
    for name in ("OPENAI_API_KEY", "GEMINI_API_KEY", "LIFE_INBOX_LLM"):
        monkeypatch.delenv(name, raising=False)
    for name in _MODULES:
        sys.modules.pop(name, None)
    main = importlib.import_module("app.main")
    llm = importlib.import_module("app.llm")
    database = importlib.import_module("app.database")
    monkeypatch.setattr(llm, "test_gemini_key", lambda key, model=None: None)  # never call Google
    clients = []

    def client_for(email):
        client = TestClient(main.app)
        clients.append(client)
        assert client.post("/api/auth/dev-login", json={"email": email}).status_code == 200
        return client

    yield client_for, llm, db_path
    for client in clients:
        client.close()
    database.engine.dispose()
    for name in _MODULES:
        sys.modules.pop(name, None)


def _forget_memory(llm):
    """What a restart (or another server instance) looks like: nothing in memory."""
    llm._GEMINI_KEYS_BY_OWNER.clear()
    llm._GEMINI_MODELS_BY_OWNER.clear()
    llm._GEMINI_STORED.clear()


def _connect(client, key, model="gemini-test-model"):
    response = client.post("/api/ai/gemini/connect", json={"api_key": key, "model": model})
    assert response.status_code == 200, response.text
    return response.json()


def test_connected_key_survives_a_restart(app_env):
    client_for, llm, _db = app_env
    alice = client_for("alice@example.com")
    assert _connect(alice, ALICE_KEY)["key_persists"] is True

    _forget_memory(llm)
    privacy = alice.get("/api/privacy").json()
    assert privacy["ai_configured"] is True
    assert privacy["ai_provider"] == "gemini" and privacy["ai_provider_source"] == "session"


def test_saved_key_is_used_for_model_calls_after_restart(app_env, monkeypatch):
    client_for, llm, _db = app_env
    alice = client_for("alice@example.com")
    _connect(alice, ALICE_KEY, model="gemini-alice-model")
    _forget_memory(llm)

    import requests

    seen = []

    class Reply:
        ok, status_code = True, 200

        def json(self):
            return {"candidates": [{"content": {"parts": [{"text": "READY"}]}}]}

    monkeypatch.setattr(requests, "post", lambda url, **kw: seen.append((url, kw)) or Reply())
    owner = alice.get("/api/auth/me").json()["id"]
    import app.database as database

    token = database._current_owner_id.set(owner)
    try:
        assert llm.complete("Say READY") == "READY"
    finally:
        database._current_owner_id.reset(token)
    url, kwargs = seen[0]
    assert url.endswith("/models/gemini-alice-model:generateContent")
    assert kwargs["headers"] == {"x-goog-api-key": ALICE_KEY}


def test_one_persons_key_is_never_used_for_another(app_env):
    client_for, llm, _db = app_env
    alice = client_for("alice@example.com")
    bob = client_for("bob@example.com")
    _connect(alice, ALICE_KEY)
    _forget_memory(llm)

    assert bob.get("/api/privacy").json()["ai_configured"] is False
    import app.database as database

    bob_id = bob.get("/api/auth/me").json()["id"]
    token = database._current_owner_id.set(bob_id)
    try:
        assert llm.gemini_key() == ""
    finally:
        database._current_owner_id.reset(token)


def test_key_is_encrypted_at_rest_and_never_returned(app_env):
    client_for, _llm, db_path = app_env
    alice = client_for("alice@example.com")
    body = _connect(alice, ALICE_KEY)
    assert ALICE_KEY not in str(body)
    assert ALICE_KEY not in alice.get("/api/privacy").text

    rows = sqlite3.connect(db_path).execute("select key_ciphertext from user_ai_keys").fetchall()
    assert len(rows) == 1 and ALICE_KEY not in rows[0][0]


def test_forget_key_removes_the_saved_copy(app_env):
    client_for, llm, db_path = app_env
    alice = client_for("alice@example.com")
    _connect(alice, ALICE_KEY)
    assert alice.delete("/api/ai/gemini/connect").status_code == 200

    _forget_memory(llm)
    assert alice.get("/api/privacy").json()["ai_configured"] is False
    assert sqlite3.connect(db_path).execute("select count(*) from user_ai_keys").fetchone()[0] == 0


def test_server_wide_key_still_works_without_a_personal_key(app_env, monkeypatch):
    client_for, _llm, _db = app_env
    monkeypatch.setenv("GEMINI_API_KEY", "AIzaTEST-server-2222222222222222222")
    monkeypatch.setenv("LIFE_INBOX_LLM", "gemini")
    carol = client_for("carol@example.com")
    privacy = carol.get("/api/privacy").json()
    assert privacy["ai_provider"] == "gemini" and privacy["ai_provider_source"] == "environment"


def test_render_style_database_urls_use_the_installed_driver():
    from app.config import normalize_database_url

    assert normalize_database_url("postgres://u:p@h/db") == "postgresql+psycopg://u:p@h/db"
    assert normalize_database_url("postgresql://u:p@h:5432/db") == "postgresql+psycopg://u:p@h:5432/db"
    assert normalize_database_url("sqlite:///x.db") == "sqlite:///x.db"
