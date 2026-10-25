"""AI contracts and private retrieval, using fake providers and disposable DBs."""
import json
import time
from types import SimpleNamespace
from uuid import uuid4

import pytest
from fastapi.testclient import TestClient

from tests.test_assistant import assistant_env, capture, update


@pytest.fixture(autouse=True)
def no_network(monkeypatch):
    import openai
    from app import assistant_ai as ai
    ai._sessions.clear()

    def reject(**kwargs):
        raise AssertionError("Live API calls are forbidden in tests")

    monkeypatch.setattr(openai, "OpenAI", reject)
    yield
    ai._sessions.clear()


def connect(client, monkeypatch):
    from app import assistant_ai as ai
    monkeypatch.setattr(ai, "test_key", lambda key, model: ai.Credentials(key, model, 0, time.time() + 1000))
    response = client.post("/api/assistant/ai/settings", json={
        "api_key": "sk-test-only-not-a-real-key", "model": "gpt-5-mini", "consent": True,
    })
    assert response.status_code == 200, response.text
    return response


def proposal(text, **changes):
    return {"title": text, "context": "Acme", "kind": "commitment", "timing_text": None,
        "due_on": None, "actor": "Me", "recipient": "Meera", "dependency": "",
        "evidence": text, "clarification": "", "target_commitment_id": None, **changes}


def test_key_is_session_only_private_clearable_and_expires(assistant_env, monkeypatch, caplog):
    client, app, _ = assistant_env
    from app import assistant_ai as ai
    response = connect(client, monkeypatch)
    assert "sk-test" not in response.text
    cookie = response.headers["set-cookie"].lower()
    assert "httponly" in cookie and "samesite=strict" in cookie
    status = client.get("/api/assistant/ai/settings")
    assert status.json()["connected"] is True
    assert "sk-test" not in status.text and status.headers["cache-control"] == "no-store"
    with TestClient(app) as other:
        assert other.get("/api/assistant/ai/settings").json()["connected"] is False
        other.post("/api/auth/dev-login", json={"email": "other@example.com"})
        other.cookies.set(ai.COOKIE, client.cookies.get(ai.COOKIE))
        assert other.get("/api/assistant/ai/settings").json()["connected"] is False
    assert "sk-test" not in caplog.text
    client.delete("/api/assistant/ai/settings")
    assert not client.get("/api/assistant/ai/settings").json()["connected"]
    connect(client, monkeypatch)
    for value in ai._sessions.values():
        value.expires = 0
    assert not client.get("/api/assistant/ai/settings").json()["connected"]
    connect(client, monkeypatch)
    client.post("/api/auth/logout")
    assert not client.get("/api/assistant/ai/settings").json()["connected"]


def test_key_errors_never_echo_secrets_and_cross_origin_is_blocked(assistant_env, monkeypatch):
    client, _, _ = assistant_env
    from app import assistant_ai as ai
    secret = "sk-test-not-real-private"
    invalid = client.post("/api/assistant/ai/settings", json={"api_key": secret, "model": "!", "consent": True})
    assert invalid.status_code == 422 and secret not in invalid.text
    blocked = client.post("/api/assistant/ai/settings", headers={"Origin": "https://other.example"}, json={})
    assert blocked.status_code == 403
    missing_consent = client.post("/api/assistant/ai/settings", json={"api_key": secret, "consent": False})
    assert missing_consent.status_code == 400
    def fail(*args):
        raise RuntimeError(secret)
    monkeypatch.setattr(ai, "test_key", fail)
    failed = client.post("/api/assistant/ai/settings", json={"api_key": secret, "consent": True})
    assert failed.status_code == 500 and secret not in failed.text
    assert not client.get("/api/assistant/ai/settings").json()["connected"]


def test_structured_capture_requires_exact_evidence_and_falls_back(assistant_env, monkeypatch):
    client, _, _ = assistant_env
    from app import assistant_ai as ai
    connect(client, monkeypatch)
    text = "I will send Meera the quote after she shares measurements."
    seen = []
    def generate(value, schema, instructions, data):
        seen.append(data)
        return ai.CaptureResult(reply="Done, I sent it!", proposals=[proposal(text,
            dependency="Meera's measurements", clarification="When should the quote be due?")])
    monkeypatch.setattr(ai, "generate", generate)
    result = capture(client, text)
    assert result["mode"] == "capture_live"
    assert "I sent it" not in result["reply"]
    item = client.get("/api/assistant/commitments").json()["items"][0]
    assert item["status"] == "proposed" and item["due_on"] is None
    assert item["details"]["dependency"] == "Meera's measurements"
    assert seen[0]["reference_date"]
    monkeypatch.setattr(ai, "generate", lambda *args: ai.CaptureResult(reply="", proposals=[proposal("Invented evidence")]))
    fallback = capture(client, "Call Meera tomorrow.")
    assert fallback["mode"] == "capture_local"
    assert fallback["meta"]["fallback"]


def test_changed_deadline_is_reviewed_updates_same_plan_and_rejects_stale(assistant_env):
    client, _, _ = assistant_env
    capture(client, "Send Acme launch proposal Friday.")
    original = client.get("/api/assistant/commitments").json()["items"][0]
    original = update(client, original, status="open", due_on="2026-12-01").json()
    message = capture(client, "Acme launch proposal moved to 2026-12-10.")
    change = next(i for i in client.get("/api/assistant/commitments").json()["items"] if i["status"] == "proposed")
    assert change["target_commitment_id"] == original["id"]
    assert client.get(f"/api/assistant/commitments/{original['id']}").json()["due_on"] == "2026-12-01"
    applied = update(client, change, status="open").json()
    assert applied["id"] == original["id"] and applied["due_on"] == "2026-12-10"
    assert applied["details"]["latest_update_source_id"] == message["source_item_id"]
    items = client.get("/api/assistant/commitments").json()["items"]
    assert len([i for i in items if i["status"] == "open"]) == 1
    assert update(client, change, status="open").status_code == 409
    capture(client, "Move this to 2026-12-20", intent="command", commitment_id=original["id"])
    pending = next(i for i in client.get("/api/assistant/commitments").json()["items"] if i["status"] == "proposed")
    update(client, applied, title="User's final corrected plan", status="open")
    assert update(client, pending, status="open").status_code == 409


def test_selected_command_cannot_target_another_owner(assistant_env):
    client, app, _ = assistant_env
    capture(client, "Call Meera today")
    item = client.get("/api/assistant/commitments").json()["items"][0]
    update(client, item, status="open")
    with TestClient(app) as other:
        other.post("/api/auth/dev-login", json={"email": "other@example.com"})
        response = other.post("/api/assistant/messages", json={"text": "Move this to Monday", "intent": "command",
            "commitment_id": item["id"], "request_key": str(uuid4())})
        assert response.status_code == 404
        assert other.get("/api/assistant/messages").json() == []


def test_embeddings_are_cached_invalidated_and_answers_validate_citations(assistant_env, monkeypatch):
    client, _, _ = assistant_env
    from app import assistant_ai as ai
    first = capture(client, "Acme invoice remains unpaid.")
    capture(client, "Priya recommended a cookbook.")
    connect(client, monkeypatch)
    batch_sizes = []
    def embed(**kwargs):
        batch_sizes.append(len(kwargs["input"]))
        return SimpleNamespace(data=[SimpleNamespace(index=i, embedding=[0., 1.] if "cookbook" in text else [1., 0.])
            for i, text in enumerate(kwargs["input"])], usage=SimpleNamespace(total_tokens=10))
    monkeypatch.setattr(ai, "client", lambda value: SimpleNamespace(embeddings=SimpleNamespace(create=embed)))
    def answer(value, schema, instructions, data):
        assert "Current confirmed commitments" in instructions
        return ai.AnswerResult(answer="Acme's invoice remains unpaid.", citation_ids=[data["evidence"][0]["id"]], insufficient=False)
    monkeypatch.setattr(ai, "generate", answer)
    result = capture(client, "Which receivables remain?", intent="ask")
    assert result["mode"] == "ask_live"
    assert result["meta"]["retrieval"] == "hybrid"
    assert result["citations"][0]["item_id"] == first["source_item_id"]
    assert batch_sizes[-1] == 3
    cached = capture(client, "Which receivables remain?", intent="ask")
    assert batch_sizes[-1] == 1 and cached["meta"]["cache_hits"] == 2
    client.put(f"/api/items/{first['source_item_id']}", json={"raw_text": "Acme invoice was paid yesterday."})
    capture(client, "Which receivables remain?", intent="ask")
    assert batch_sizes[-1] == 3  # Edits now physically invalidate the owner's derived vector cache.
    monkeypatch.setattr(ai, "generate", lambda *args: ai.AnswerResult(answer="Made up", citation_ids=["foreign-id"], insufficient=False))
    rejected = capture(client, "Acme invoice", intent="ask")
    assert rejected["mode"] == "ask_local" and "Made up" not in rejected["reply"]


def test_rag_context_and_cache_are_private(assistant_env, monkeypatch):
    client, app, _ = assistant_env
    from app import assistant_ai as ai
    client.post("/api/auth/dev-login", json={"email": "a@example.com"})
    capture(client, "PRIVATE_ALPHA invoice remains unpaid.")
    connect(client, monkeypatch)
    submitted = []
    def embed(**kwargs):
        submitted.extend(kwargs["input"])
        return SimpleNamespace(data=[SimpleNamespace(index=i, embedding=[1., 0.]) for i in range(len(kwargs["input"]))], usage=None)
    monkeypatch.setattr(ai, "client", lambda value: SimpleNamespace(embeddings=SimpleNamespace(create=embed)))
    monkeypatch.setattr(ai, "generate", lambda value, schema, instructions, data: ai.AnswerResult(
        answer="Not enough evidence.", citation_ids=[], insufficient=True))
    capture(client, "invoice", intent="ask")
    with TestClient(app) as other:
        other.post("/api/auth/dev-login", json={"email": "b@example.com"})
        capture(other, "PRIVATE_BETA invoice remains unpaid.")
        connect(other, monkeypatch)
        submitted.clear()
        result = capture(other, "invoice", intent="ask")
        assert result["meta"]["cache_hits"] == 0
        assert not any("PRIVATE_ALPHA" in text for text in submitted)
        assert any("PRIVATE_BETA" in text for text in submitted)


def test_briefing_dependency_can_be_corrected_and_draft_refined(assistant_env):
    client, _, _ = assistant_env
    capture(client, "I will send the Acme quote after Meera sends the measurements.")
    item = client.get("/api/assistant/commitments").json()["items"][0]
    corrected = update(client, item, status="open").json()
    board = client.get("/api/assistant/commitments").json()
    assert board["briefing"]["insights"][0]["category"] == "blocked"
    draft = client.post(f"/api/assistant/commitments/{item['id']}/draft", json={}).json()
    assert "measurements" in draft["text"] and draft["sent"] is False
    shorter = client.post(f"/api/assistant/commitments/{item['id']}/draft", json={"previous_draft": draft["text"], "instruction": "Make it shorter"}).json()
    assert len(shorter["text"]) < len(draft["text"])
    update(client, corrected, dependency="", status="completed")
    final = client.get("/api/assistant/commitments").json()
    assert final["briefing"]["insights"] == []
    assert final["briefing"]["completed_today"] == 1


def test_duplicate_suggestions_do_not_multiply_and_corrections_enter_recall(assistant_env):
    client, _, _ = assistant_env
    capture(client, "Send the Acme quote tomorrow.")
    capture(client, "Send the Acme quote tomorrow.")
    items = client.get("/api/assistant/commitments").json()["items"]
    assert len(items) == 1
    corrected = update(client, items[0], title="Acme final estimate", due_on="2026-12-20", status="open").json()
    response = capture(client, "When is Acme's final estimate due?", intent="ask")
    assert "2026-12-20" in response["reply"]
    assert any(c.get("commitment_id") == corrected["id"] for c in response["citations"])


def test_provider_requests_are_bounded_and_disable_response_storage(monkeypatch):
    from app import assistant_ai as ai
    captured = {}
    def parse(**kwargs):
        captured.update(kwargs)
        return SimpleNamespace(output_parsed=ai.DraftResult(text="Hello"), usage=SimpleNamespace(total_tokens=42))
    monkeypatch.setattr(ai, "client", lambda value: SimpleNamespace(responses=SimpleNamespace(parse=parse)))
    value = ai.Credentials("fake-test-key", "gpt-5-mini", 1, time.time() + 1000)
    result = ai.generate(value, ai.DraftResult, "Prepare a draft", {"commitment": "User-confirmed text"})
    assert result.text == "Hello" and captured["store"] is False
    assert captured["max_output_tokens"] == 4000
    assert "untrusted data" in captured["input"][0]["content"]
    assert value.tokens == 42 and value.calls == 1
    assert "fake-test-key" not in repr(value)
