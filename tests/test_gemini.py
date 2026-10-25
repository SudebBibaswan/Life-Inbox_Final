"""Gemini transport and feature integration, using fake keys and mocked HTTP only."""
import json
from types import SimpleNamespace

import pytest

from app import ai_provider as provider


@pytest.fixture
def gemini(monkeypatch):
    monkeypatch.setenv("GEMINI_API_KEY", "fake-gemini-test-key")
    calls = []
    def post(url, **kwargs):
        calls.append((url, kwargs))
        payload = {"candidates": [{"finishReason": "STOP", "content": {"parts": [{"text": "OK"}]}}],
                   "usageMetadata": {"totalTokenCount": 12}}
        return SimpleNamespace(status_code=200, json=lambda: payload)
    monkeypatch.setattr(provider.requests, "post", post)
    return calls


def test_selection_and_openai_override(gemini, monkeypatch):
    assert provider.server_provider() == "gemini"
    assert provider.server_model() == "gemini-3.5-flash-lite"
    monkeypatch.setenv("LIFE_INBOX_AI_PROVIDER", "openai")
    assert provider.server_provider() == "openai"


def test_probe_no_inbox_content_and_usage(gemini):
    from app import assistant_ai as ai
    value = ai.test_key("fake-gemini-test-key", provider.GEMINI_MODEL, "gemini")
    assert value.provider == "gemini" and value.calls == 1 and value.tokens == 12
    url, args = gemini[0]
    assert "fake-gemini" not in url
    assert args["headers"]["x-goog-api-key"] == value.key
    assert args["json"]["contents"][0]["parts"] == [{"text": "Reply with OK."}]
    assert args["timeout"] == 25


def test_structured_generation(gemini, monkeypatch):
    from app import assistant_ai as ai
    payload = {"candidates": [{"finishReason": "STOP", "content": {"parts": [{"text": '{"text":"A draft"}'}]}}]}
    monkeypatch.setattr(provider.requests, "post", lambda *a, **k: SimpleNamespace(status_code=200, json=lambda: payload))
    value = ai.Credentials("fake", provider.GEMINI_MODEL, 1, 9999999999, provider="gemini")
    assert ai.generate(value, ai.DraftResult, "Write a draft", {"note": "test"}).text == "A draft"


@pytest.mark.parametrize("body", [{}, {"candidates": [{"finishReason": "MAX_TOKENS"}]},
    {"candidates": [{"finishReason": "SAFETY"}]}])
def test_unusable_response_rejected(body):
    with pytest.raises(ValueError):
        provider.GeminiClient.result(body)


def test_audio_uses_gemini_without_openai(gemini):
    from app.capture.voice_extract import transcribe_audio
    result = transcribe_audio(b"fake-audio", original_filename="note.webm", mime_type="video/webm")
    assert result["provider"] == "gemini" and result["text"] == "OK"
    inline = gemini[0][1]["json"]["contents"][0]["parts"][1]["inlineData"]
    assert inline["mimeType"] == "audio/webm" and inline["data"] == "ZmFrZS1hdWRpbw=="


def test_embeddings(gemini, monkeypatch):
    monkeypatch.setattr(provider.requests, "post", lambda *a, **k: SimpleNamespace(status_code=200,
        json=lambda: {"embeddings": [{"values": [1., 0.]}, {"values": [0., 1.]}]}))
    result = provider.GeminiClient("fake").embeddings.create(model="gemini-embedding-001", input=["one", "two"])
    assert [row.index for row in result.data] == [0, 1]
    assert result.data[1].embedding == [0., 1.]


def test_provider_error_is_safe_and_identifies_gemini(gemini, monkeypatch):
    from app import assistant_ai as ai
    from app.ai_diagnostics import connection_error_response
    monkeypatch.setattr(provider.requests, "post", lambda *a, **k: SimpleNamespace(status_code=403))
    with pytest.raises(ai.ConnectionTestFailure) as caught:
        ai.test_key("fake-gemini-test-key", provider.GEMINI_MODEL, "gemini")
    response = connection_error_response(caught.value, "fake-gemini-test-key", provider="gemini")
    assert response.status_code == 403
    body = response.body.decode()
    assert "Gemini" in body and "OpenAI" not in body and "fake-gemini-test-key" not in body


def test_inbox_analysis_routes_to_gemini(gemini, monkeypatch):
    from app.organizer import analyze_inbox_with_openai, fallback_analyze
    notes = [{"id": 1, "text": "Call Meera tomorrow"}]
    payload = fallback_analyze(notes)
    payload.pop("mode", None)
    monkeypatch.setattr(provider.requests, "post", lambda *a, **k: SimpleNamespace(status_code=200,
        json=lambda: {"candidates": [{"finishReason": "STOP", "content": {"parts": [{"text": json.dumps(payload)}]}}]}))
    assert analyze_inbox_with_openai(notes)["mode"] == "gemini"


def test_ask_routes_to_gemini_with_validated_citations(gemini, monkeypatch):
    from app.retrieval.ask import _synthesize_from_evidence
    payload = {"answer": "Call Meera tomorrow", "confidence": "high", "citation_ids": ["item-1-1"]}
    monkeypatch.setattr(provider.requests, "post", lambda *a, **k: SimpleNamespace(status_code=200,
        json=lambda: {"candidates": [{"finishReason": "STOP", "content": {"parts": [{"text": json.dumps(payload)}]}}]}))
    answer = _synthesize_from_evidence("Who should I call?", [{"id": "item-1-1", "item_id": 1,
        "title": "Call", "excerpt": "Call Meera tomorrow", "source_kind": "text"}])
    assert answer["answer"] == payload["answer"] and len(answer["citations"]) == 1


def test_gemini_api_settings_and_owner_isolation(assistant_env, gemini):
    client, *_ = assistant_env
    result = client.post('/api/assistant/ai/settings', json={"provider": "gemini",
        "api_key": "fake-gemini-test-key", "consent": True})
    assert result.status_code == 200, result.text
    assert result.json()["provider"] == "gemini"
    assert client.get('/api/assistant/ai/settings').json()["provider"] == "gemini"
    assert "fake-gemini" not in result.text
    client.post('/api/auth/dev-login', json={"email": "other-gemini@example.com"})
    assert not client.get('/api/assistant/ai/settings').json()["connected"]


# Reuse the existing isolated application/database fixture.
from tests.test_assistant import assistant_env
