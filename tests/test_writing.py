"""Help while writing: the next word comes from your own notes only, and the switches are yours."""

import importlib
import sys

import pytest
from fastapi.testclient import TestClient

from app.writing import build_word_model

_MODULES = ("app.main", "app.database", "app.auth", "app.config", "app.assistant", "app.reminders", "app.retrieval.ask")


@pytest.fixture()
def client(tmp_path, monkeypatch):
    monkeypatch.setenv("DATABASE_URL", f"sqlite:///{tmp_path / 'writing.db'}")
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


def test_model_learns_names_and_what_comes_next():
    model = build_word_model([
        "Met Rohan at the gym. Call Papa about the property tax.",
        "Ask Rohan about the book. Call Papa tonight.",
        "milk. Call",
    ])
    words = dict((w.lower(), (w, n)) for w, n in model["words"])
    assert words["rohan"] == ("Rohan", 2)
    assert words["papa"][0] == "Papa"
    assert model["next"]["call"] == [["Papa", 2]]
    # a sentence end breaks the run, and a pair seen once is not suggested
    assert "milk" not in model["next"] and "gym" not in model["next"]
    assert model["fixes"]["teh"] == "the" and "karo" not in model["fixes"]


def test_writing_help_is_per_person(client):
    client.post("/api/auth/dev-login", json={"email": "alice-wr@example.com"})
    client.post("/api/items", json={"raw_text": "Call Papa about the zamindari papers."})
    client.post("/api/items", json={"raw_text": "Please call Papa about the property papers tonight."})
    alice = client.get("/api/writing").json()
    assert alice["suggest"] is True and alice["autocorrect"] is True
    assert ["Papa", 2] in alice["next"]["call"]
    assert client.put("/api/writing", json={"autocorrect": False}).json() == {"suggest": True, "autocorrect": False, "kept": []}
    assert client.get("/api/writing").json()["autocorrect"] is False
    # a word put back after a correction is kept as typed from then on (and can be cleared)
    assert client.put("/api/writing", json={"keep": "Gyaan"}).json()["kept"] == ["gyaan"]
    client.put("/api/writing", json={"keep": "gyaan"})
    after = client.get("/api/writing").json()
    assert after["kept"] == ["gyaan"] and "gyaan" in after["keep"] and "kuch" in after["keep"]
    assert client.put("/api/writing", json={"keep": "two words"}).status_code == 422
    assert client.put("/api/writing", json={"clear_kept": True}).json()["kept"] == []
    assert all(p["key"] != "writing" for p in client.get("/api/preferences").json())

    client.post("/api/auth/dev-login", json={"email": "bob-wr@example.com"})
    bob = client.get("/api/writing").json()
    assert bob["words"] == [] and bob["next"] == {} and bob["autocorrect"] is True and bob["kept"] == []
    assert "zamindari" not in str(bob).lower()


def test_writing_sample_is_bounded_and_uses_recent_items(client):
    """Settings must not read an unbounded inbox just to offer writing help."""
    client.post("/api/auth/dev-login", json={"email": "writing-sample@example.com"})
    for number in range(3):
        response = client.post("/api/items", json={"raw_text": f"recent sample {number} " + "x" * 100})
        assert response.status_code == 200

    model = client.get("/api/writing").json()
    assert "recent" in dict(model["words"])
    assert "x" not in dict(model["words"])


def test_you_set_the_name_ask_greets_you_with(client):
    alice = client.post("/api/auth/dev-login", json={"email": "alice-name@example.com"}).json()
    assert client.put("/api/auth/me", json={"display_name": "  Shashwat   Saxena "}).json()["display_name"] == "Shashwat Saxena"
    assert client.get("/api/auth/me").json()["display_name"] == "Shashwat Saxena"
    assert client.put("/api/auth/me", json={"display_name": "   "}).status_code == 422
    assert client.put("/api/auth/me", json={"display_name": "x" * 61}).status_code == 422

    client.post("/api/auth/dev-login", json={"email": "bob-name@example.com"})
    assert client.get("/api/auth/me").json()["display_name"] != "Shashwat Saxena"
    client.put("/api/auth/me", json={"display_name": "Bob"})
    client.post("/api/auth/dev-login", json={"email": "alice-name@example.com"})
    me = client.get("/api/auth/me").json()
    assert me["id"] == alice["id"] and me["display_name"] == "Shashwat Saxena"
