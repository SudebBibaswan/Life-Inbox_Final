"""Ollama stays local by default; tests never contact a real local model."""

import importlib


def test_ollama_is_default_when_phi3_is_available(monkeypatch):
    import app.llm as llm

    monkeypatch.delenv("LIFE_INBOX_LLM", raising=False)
    monkeypatch.setattr(llm, "ollama_available", lambda: True)
    assert llm.provider() == "ollama"
    assert llm.model_name() == "phi3"


def test_ollama_completion_uses_local_generate_endpoint(monkeypatch):
    import app.llm as llm

    class Response:
        content = b"{}"
        def json(self): return {"response": "local answer", "prompt_eval_count": 3, "eval_count": 2}
        def raise_for_status(self): return None

    monkeypatch.setattr(llm, "provider", lambda: "ollama")
    monkeypatch.setattr("requests.post", lambda *args, **kwargs: Response())
    assert llm.complete("hello") == "local answer"


def test_ollama_failure_uses_configured_gemini_backup(monkeypatch):
    import app.llm as llm

    monkeypatch.setattr(llm, "provider", lambda: "ollama")
    monkeypatch.setattr(llm, "_ollama_generate", lambda *args, **kwargs: (_ for _ in ()).throw(RuntimeError("offline")))
    monkeypatch.setattr(llm, "gemini_key", lambda: "configured-key")
    monkeypatch.setattr(llm, "_gemini_generate", lambda *args, **kwargs: "gemini backup")
    assert llm.complete("hello") == "gemini backup"
