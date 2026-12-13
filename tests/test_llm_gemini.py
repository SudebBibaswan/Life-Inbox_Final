from app import llm


class FakeResponse:
    ok = True
    status_code = 200

    def json(self):
        return {
            "candidates": [
                {"content": {"parts": [{"text": "READY"}]}}
            ]
        }


class FakeErrorResponse:
    ok = False

    def __init__(self, status_code, message, details=None):
        self.status_code = status_code
        self.message = message
        self.details = details or []

    def json(self):
        return {"error": {"message": self.message, "details": self.details}}


def test_explicit_gemini_selection_beats_openai_environment_key(monkeypatch):
    monkeypatch.setattr(llm, "_current_owner_id", lambda: None)
    monkeypatch.setenv("OPENAI_API_KEY", "openai-test-key")
    monkeypatch.setenv("GEMINI_API_KEY", "gemini-test-key")
    monkeypatch.setenv("LIFE_INBOX_LLM", "gemini")

    assert llm.provider() == "gemini"


def test_gemini_complete_uses_generate_content_and_extracts_text(monkeypatch):
    import requests

    calls = []

    def fake_post(url, **kwargs):
        calls.append((url, kwargs))
        return FakeResponse()

    monkeypatch.setattr(requests, "post", fake_post)
    monkeypatch.setattr(llm, "_current_owner_id", lambda: None)
    monkeypatch.setenv("GEMINI_API_KEY", "gemini-test-key")
    monkeypatch.setenv("GEMINI_MODEL", "gemini-3.8-flash")
    monkeypatch.setenv("LIFE_INBOX_LLM", "gemini")

    assert llm.complete("Say READY") == "READY"
    url, kwargs = calls[0]
    assert url.endswith("/models/gemini-3.8-flash:generateContent")
    assert kwargs["headers"] == {"x-goog-api-key": "gemini-test-key"}
    assert kwargs["json"]["contents"][0]["parts"][0]["text"] == "Say READY"
    assert kwargs["json"]["generationConfig"]["thinkingConfig"]["thinkingLevel"] == "LOW"


def test_gemini_connect_probe_uses_short_low_thinking_request(monkeypatch):
    import requests

    calls = []

    def fake_post(url, **kwargs):
        calls.append((url, kwargs))
        return FakeResponse()

    monkeypatch.setattr(requests, "post", fake_post)
    monkeypatch.setenv("GEMINI_MODEL", "gemini-3.8-flash")

    llm.test_gemini_key("gemini-test-key", model="models/gemini-3.6-flash")

    url, kwargs = calls[0]
    config = kwargs["json"]["generationConfig"]
    assert config["thinkingConfig"]["thinkingLevel"] == "LOW"
    assert config["maxOutputTokens"] == 32
    assert url.endswith("/models/gemini-3.6-flash:generateContent")


def test_gemini_read_timeout_has_actionable_message(monkeypatch):
    import requests
    import pytest

    def timeout(*args, **kwargs):
        raise requests.ReadTimeout()

    monkeypatch.setattr(requests, "post", timeout)

    with pytest.raises(llm.GeminiAPIError) as error:
        llm._gemini_generate("gemini-test-key", "test")

    assert "60 seconds" in error.value.public_message
    assert "Google AI Studio" in error.value.public_message


def test_gemini_503_is_retried_and_reported_as_temporary_service_issue(monkeypatch):
    import requests
    import pytest

    responses = iter([
        FakeErrorResponse(503, "The model is overloaded"),
        FakeResponse(),
    ])
    calls = []

    def fake_post(*args, **kwargs):
        calls.append(1)
        return next(responses)

    monkeypatch.setattr(requests, "post", fake_post)
    monkeypatch.setattr(llm.time, "sleep", lambda _: None)
    monkeypatch.setenv("GEMINI_MODEL", "gemini-3.8-flash")

    assert llm._gemini_generate("gemini-test-key", "test") == "READY"
    assert len(calls) == 2

    monkeypatch.setattr(
        requests, "post",
        lambda *args, **kwargs: FakeErrorResponse(503, "The model is overloaded"),
    )
    with pytest.raises(llm.GeminiAPIError) as error:
        llm._gemini_generate("gemini-test-key", "test")
    assert error.value.status_code == 503
    assert "temporarily overloaded" in error.value.public_message
    assert "not a model setting or quota" in error.value.public_message


def test_gemini_404_explains_project_model_availability(monkeypatch):
    import requests
    import pytest

    monkeypatch.setattr(
        requests, "post",
        lambda *args, **kwargs: FakeErrorResponse(
            404, "models/gemini-3.8-flash is not found for this API version"
        ),
    )
    monkeypatch.setenv("GEMINI_MODEL", "gemini-3.8-flash")

    with pytest.raises(llm.GeminiAPIError) as error:
        llm._gemini_generate("gemini-test-key", "test")

    assert "valid" in error.value.public_message
    assert "project" in error.value.public_message
    assert "not found" not in error.value.public_message


def test_gemini_403_explains_api_access_is_separate_from_ai_pro(monkeypatch):
    import requests
    import pytest

    monkeypatch.setattr(
        requests, "post",
        lambda *args, **kwargs: FakeErrorResponse(403, "permission denied"),
    )
    monkeypatch.setenv("GEMINI_MODEL", "gemini-3.8-flash")

    with pytest.raises(llm.GeminiAPIError) as error:
        llm._gemini_generate("gemini-test-key", "test")

    assert "Google AI Pro subscription" in error.value.public_message
    assert "API project" in error.value.public_message


def test_gemini_400_api_key_invalid_gives_key_specific_instructions(monkeypatch):
    import requests
    import pytest

    monkeypatch.setattr(
        requests, "post",
        lambda *args, **kwargs: FakeErrorResponse(
            400,
            "API key not valid. Please pass a valid API key.",
            [{"reason": "API_KEY_INVALID"}],
        ),
    )
    monkeypatch.setenv("GEMINI_MODEL", "gemini-3.8-flash")

    with pytest.raises(llm.GeminiAPIError) as error:
        llm._gemini_generate("not-a-real-key", "test")

    assert "raw value without quotes" in error.value.public_message
    assert "AI Studio API Keys page" in error.value.public_message
