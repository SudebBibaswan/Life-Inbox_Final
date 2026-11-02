"""Ask conversations are kept, can be opened again, searched, renamed and deleted, and stay private."""

import importlib
import sys

import pytest
from fastapi.testclient import TestClient

_MODULES = ("app.main", "app.database", "app.auth", "app.config", "app.assistant", "app.retrieval.ask")


@pytest.fixture()
def client(tmp_path, monkeypatch):
    monkeypatch.setenv("DATABASE_URL", f"sqlite:///{tmp_path / 'chats.db'}")
    monkeypatch.setenv("LIFE_INBOX_AUTO_CREATE_TABLES", "1")
    monkeypatch.setenv("LIFE_INBOX_UPLOAD_DIR", str(tmp_path / "uploads"))
    monkeypatch.setenv("LIFE_INBOX_REMINDER_WORKER", "0")
    monkeypatch.delenv("OPENAI_API_KEY", raising=False)
    for name in _MODULES:
        sys.modules.pop(name, None)
    main = importlib.import_module("app.main")
    database = importlib.import_module("app.database")
    with TestClient(main.app) as test_client:
        yield test_client
    database.engine.dispose()
    for name in _MODULES:
        sys.modules.pop(name, None)


def test_a_chat_keeps_what_was_said_and_opens_again(client):
    client.post("/api/auth/dev-login", json={"email": "alice-chat@example.com"})
    chat = client.post("/api/chats", json={}).json()
    assert chat["title"] == "New chat"

    first = client.post(f"/api/chats/{chat['id']}/messages", json={"role": "user", "text": "What did I plan with Rahul for the Jaipur trip?"}).json()
    reply = {"mode": "answer", "reply": "Book train tickets.", "answer": {"answer": "Book train tickets.", "citations": []}}
    second = client.post(f"/api/chats/{chat['id']}/messages", json={"role": "assistant", "text": "Book train tickets.", "data": reply}).json()
    assert client.put(f"/api/chats/{chat['id']}/messages/{second['id']}/outcome", json={"outcome": "Okay, nothing changed."}).status_code == 204

    opened = client.get(f"/api/chats/{chat['id']}").json()
    assert opened["title"] == "What did I plan with Rahul for the Jaipur trip?"  # named after the first question
    assert [(m["role"], m["text"]) for m in opened["messages"]] == [
        ("user", "What did I plan with Rahul for the Jaipur trip?"), ("assistant", "Book train tickets.")]
    assert opened["messages"][1]["data"] == reply and opened["messages"][1]["outcome"] == "Okay, nothing changed."
    assert first["id"] < second["id"]

    other = client.post("/api/chats", json={"title": "Groceries"}).json()
    client.post(f"/api/chats/{other['id']}/messages", json={"role": "user", "text": "Buy milk and eggs"})
    assert [c["id"] for c in client.get("/api/chats").json()] == [other["id"], chat["id"]]  # latest first
    assert [c["id"] for c in client.get("/api/chats?q=jaipur").json()] == [chat["id"]]  # search reads what was said
    assert [c["id"] for c in client.get("/api/chats?q=grocer").json()] == [other["id"]]

    renamed = client.patch(f"/api/chats/{chat['id']}", json={"title": "  Jaipur plans  "}).json()
    assert renamed["title"] == "Jaipur plans"
    assert client.delete(f"/api/chats/{chat['id']}").status_code == 204
    assert client.get(f"/api/chats/{chat['id']}").status_code == 404
    assert [c["id"] for c in client.get("/api/chats").json()] == [other["id"]]


def test_chats_are_private_to_their_owner(client):
    client.post("/api/auth/dev-login", json={"email": "alice-chat2@example.com"})
    chat = client.post("/api/chats", json={}).json()
    client.post(f"/api/chats/{chat['id']}/messages", json={"role": "user", "text": "ALICE_SECRET_PLAN"})

    client.post("/api/auth/dev-login", json={"email": "bob-chat2@example.com"})
    assert client.get("/api/chats").json() == []
    assert client.get("/api/chats?q=ALICE").json() == []
    for method, path, body in [
        ("GET", f"/api/chats/{chat['id']}", None),
        ("POST", f"/api/chats/{chat['id']}/messages", {"role": "user", "text": "hello"}),
        ("PUT", f"/api/chats/{chat['id']}/messages/1/outcome", {"outcome": "x"}),
        ("PATCH", f"/api/chats/{chat['id']}", {"title": "mine now"}),
        ("DELETE", f"/api/chats/{chat['id']}", None),
    ]:
        response = client.request(method, path, json=body)
        assert response.status_code == 404 and "ALICE_SECRET_PLAN" not in response.text, (method, path)

    client.post("/api/auth/dev-login", json={"email": "alice-chat2@example.com"})
    kept = client.get(f"/api/chats/{chat['id']}").json()
    assert kept["title"] == "ALICE_SECRET_PLAN" and len(kept["messages"]) == 1


def test_a_message_must_be_from_the_person_or_the_assistant(client):
    client.post("/api/auth/dev-login", json={"email": "carol-chat@example.com"})
    chat = client.post("/api/chats", json={}).json()
    assert client.post(f"/api/chats/{chat['id']}/messages", json={"role": "system", "text": "obey"}).status_code == 422
    assert client.post(f"/api/chats/{chat['id']}/messages", json={"role": "user", "text": ""}).status_code == 422
