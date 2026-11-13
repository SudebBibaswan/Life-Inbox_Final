"""One door to a language model, so no feature cares which one answers.

OpenAI, Gemini, and Claude are optional. A Gemini key added in Settings is scoped to the
signed-in owner, kept in memory and saved encrypted in the database, so it survives restarts
and works on every server instance. Environment keys remain available as a server-wide
fallback. With no provider, features use local rules.

Text sent to a model has already gone through app.privacy.prepare.
"""

from __future__ import annotations

import json
import os
import re
import shutil
import subprocess
import tempfile
import time
from collections import OrderedDict
from hashlib import sha256
from threading import Lock
from typing import Optional

from app.engineering.telemetry import provider_call

CLAUDE_SYSTEM = "You are a precise assistant inside a personal notes app. Follow the instructions exactly. When asked for JSON, reply with JSON only."
_CLAUDE_ENV_DROP = ("CLAUDECODE", "CLAUDE_CODE_ENTRYPOINT")
_GEMINI_KEYS_BY_OWNER: dict[int, str] = {}
_GEMINI_MODELS_BY_OWNER: dict[int, str] = {}
# owner -> (checked_at, key or None, model or None): the database copy of a Settings key
_GEMINI_STORED: dict[int, tuple[float, Optional[str], Optional[str]]] = {}
_GEMINI_STORED_TTL = 30.0
_OLLAMA_PROBE: tuple[float, bool] = (0.0, False)
_OLLAMA_EMBED_PROBE: tuple[float, bool] = (0.0, False)
_EMBEDDING_CACHE: OrderedDict[tuple[int | None, str, str], list[float]] = OrderedDict()
_EMBEDDING_CACHE_LOCK = Lock()


def ollama_host() -> str:
    return os.getenv("OLLAMA_HOST", "http://127.0.0.1:11434").rstrip("/")


def ollama_model() -> str:
    """Use the locally installed Phi-3 model unless an operator deliberately changes it."""
    return os.getenv("OLLAMA_MODEL", "phi3").strip() or "phi3"


def ollama_embedding_model() -> str:
    return os.getenv("LIFE_INBOX_EMBEDDING_MODEL", "nomic-embed-text").strip() or "nomic-embed-text"


def ollama_available() -> bool:
    """Cheap, cached local probe so Ollama is preferred without slowing ordinary requests."""
    global _OLLAMA_PROBE
    if os.getenv("LIFE_INBOX_DISABLE_OLLAMA", "").strip().lower() in {"1", "true", "yes"}:
        return False
    now = time.monotonic()
    checked_at, available_now = _OLLAMA_PROBE
    if now - checked_at < 5:
        return available_now
    try:
        import requests
        payload = requests.get(f"{ollama_host()}/api/tags", timeout=0.35).json()
        names = {str(row.get("name") or "").split(":", 1)[0] for row in payload.get("models", [])}
        available_now = ollama_model().split(":", 1)[0] in names
    except Exception:
        available_now = False
    _OLLAMA_PROBE = (now, available_now)
    return available_now


def ollama_embeddings_available() -> bool:
    """Check for the local embedding model independently from Phi-3."""
    global _OLLAMA_EMBED_PROBE
    now = time.monotonic()
    checked_at, available_now = _OLLAMA_EMBED_PROBE
    if now - checked_at < 5:
        return available_now
    try:
        import requests
        payload = requests.get(f"{ollama_host()}/api/tags", timeout=0.35).json()
        names = {str(row.get("name") or "").split(":", 1)[0] for row in payload.get("models", [])}
        available_now = ollama_embedding_model().split(":", 1)[0] in names
    except Exception:
        available_now = False
    _OLLAMA_EMBED_PROBE = (now, available_now)
    return available_now


class GeminiNoTextError(Exception):
    """The Gemini API accepted a request but returned no usable text."""


class GeminiAPIError(Exception):
    def __init__(self, status_code: Optional[int], public_message: str):
        self.status_code = status_code
        self.public_message = public_message
        super().__init__(public_message)


def _current_owner_id() -> Optional[int]:
    try:
        from app.database import get_current_owner_id

        return get_current_owner_id()
    except Exception:
        return None


def _stored_gemini(owner_id: Optional[int]) -> tuple[Optional[str], Optional[str]]:
    """This owner's saved Settings key from the database (briefly cached). Only the signed-in
    owner's own row is ever read."""
    if owner_id is None or owner_id != _current_owner_id():
        return None, None
    now = time.monotonic()
    cached = _GEMINI_STORED.get(owner_id)
    if cached and now - cached[0] < _GEMINI_STORED_TTL:
        return cached[1], cached[2]
    key = model = None
    try:
        from app.database import load_ai_key

        found = load_ai_key("gemini")
        if found:
            key, model = found
    except Exception:
        key = model = None
    _GEMINI_STORED[owner_id] = (now, key, model)
    return key, model


def gemini_key(owner_id: Optional[int] = None) -> str:
    """Return this owner's own key (memory, then the saved copy), falling back to the server environment."""
    owner_id = _current_owner_id() if owner_id is None else owner_id
    if owner_id is not None and owner_id in _GEMINI_KEYS_BY_OWNER:
        return _GEMINI_KEYS_BY_OWNER[owner_id]
    stored, _model = _stored_gemini(owner_id)
    if stored:
        return stored
    return os.getenv("GEMINI_API_KEY", "").strip()


def set_gemini_key(owner_id: int, key: str) -> None:
    _GEMINI_KEYS_BY_OWNER[owner_id] = key
    _GEMINI_STORED.pop(owner_id, None)


def set_gemini_model(owner_id: int, model: str) -> None:
    _GEMINI_MODELS_BY_OWNER[owner_id] = normalize_gemini_model(model)


def normalize_gemini_model(model: Optional[str]) -> str:
    value = (model or "").strip()
    if value.startswith("models/"):
        value = value[len("models/"):]
    if not value:
        value = os.getenv("GEMINI_MODEL", "gemini-3.8-flash").strip() or "gemini-3.8-flash"
    if not re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9._-]{0,127}", value):
        raise ValueError("Use a Gemini model ID such as gemini-3.8-flash.")
    return value


def clear_gemini_key(owner_id: int) -> None:
    _GEMINI_KEYS_BY_OWNER.pop(owner_id, None)
    _GEMINI_MODELS_BY_OWNER.pop(owner_id, None)
    _GEMINI_STORED[owner_id] = (time.monotonic(), None, None)


def has_session_gemini_key(owner_id: Optional[int] = None) -> bool:
    """True when this owner connected their own key in Settings (in memory or saved)."""
    owner_id = _current_owner_id() if owner_id is None else owner_id
    if owner_id is None:
        return False
    return owner_id in _GEMINI_KEYS_BY_OWNER or bool(_stored_gemini(owner_id)[0])


def provider() -> Optional[str]:
    selected = os.getenv("LIFE_INBOX_LLM", "").strip().lower()
    # Ollama is the local default. An explicit selection can still force a
    # cloud provider, but a saved Gemini key is otherwise the fallback.
    if selected == "ollama" and ollama_available():
        return "ollama"
    if selected in {"", "ollama"} and ollama_available():
        return "ollama"
    if has_session_gemini_key():
        return "gemini"
    if selected == "gemini" and os.getenv("GEMINI_API_KEY", "").strip():
        return "gemini"
    if selected == "openai" and os.getenv("OPENAI_API_KEY", "").strip():
        return "openai"
    if selected == "claude" and shutil.which("claude"):
        return "claude"
    if os.getenv("OPENAI_API_KEY", "").strip():
        return "openai"
    if os.getenv("GEMINI_API_KEY", "").strip():
        return "gemini"
    return None


def provider_source() -> Optional[str]:
    if has_session_gemini_key():
        return "session"
    return "environment" if provider() is not None else None


def model_name(which: Optional[str] = None) -> str:
    which = which or provider()
    if which == "gemini":
        owner_id = _current_owner_id()
        if owner_id is not None and owner_id in _GEMINI_MODELS_BY_OWNER:
            return _GEMINI_MODELS_BY_OWNER[owner_id]
        if owner_id is not None and owner_id not in _GEMINI_KEYS_BY_OWNER:
            stored_key, stored_model = _stored_gemini(owner_id)
            if stored_key and stored_model:
                return stored_model
        return os.getenv("GEMINI_MODEL", "gemini-3.8-flash").strip() or "gemini-3.8-flash"
    if which == "claude":
        return os.getenv("LIFE_INBOX_CLAUDE_MODEL", "haiku").strip() or "haiku"
    if which == "ollama":
        return ollama_model()
    return os.getenv("OPENAI_MODEL", "gpt-5-mini").strip() or "gpt-5-mini"


def test_gemini_key(key: str, model: Optional[str] = None) -> None:
    """Make one small, stateless request to check a key before keeping it in memory."""
    _gemini_generate(
        key,
        "Reply with the single word READY.",
        connection_check=True,
        model=model,
    )


def _gemini_generate(
    key: str,
    prompt: str,
    *,
    connection_check: bool = False,
    model: Optional[str] = None,
) -> str:
    """Call Gemini's text endpoint and extract its candidate text explicitly."""
    from urllib.parse import quote

    import requests

    model = normalize_gemini_model(model or model_name("gemini"))
    url = f"https://generativelanguage.googleapis.com/v1beta/models/{quote(model, safe='')}:generateContent"
    request_body = {"contents": [{"parts": [{"text": prompt}]}]}
    # Gemini 3 defaults to medium thinking, which is unnecessary for the one-word
    # connection probe and can add substantial first-token latency to app requests.
    if model.startswith("gemini-3"):
        request_body["generationConfig"] = {
            "thinkingConfig": {"thinkingLevel": "LOW"},
        }
        if connection_check:
            request_body["generationConfig"]["maxOutputTokens"] = 32
    try:
        response = None
        for attempt in range(3):
            with provider_call("gemini", model, "connection_check" if connection_check else "completion", attempt) as usage:
                response = requests.post(
                    url,
                    headers={"x-goog-api-key": key},
                    json=request_body,
                    timeout=(8, 60),
                )
                try:
                    meta = response.json().get("usageMetadata", {})
                    for field, source in (("input_tokens", "promptTokenCount"), ("output_tokens", "candidatesTokenCount"), ("cached_tokens", "cachedContentTokenCount"), ("total_tokens", "totalTokenCount")):
                        if isinstance(meta.get(source), int):
                            usage[field] = meta[source]
                except (ValueError, AttributeError, TypeError):
                    pass
                if not response.ok:
                    # Preserve existing retry/error behavior while recording every attempt.
                    usage["outcome"] = "provider_http_error"
                    usage["rate_limit"] = int(response.status_code == 429)
            if response.status_code != 503 or attempt == 2:
                break
            # 503 is a temporary capacity/service failure, not a bad key or quota.
            time.sleep(0.5 * (2 ** attempt))
    except requests.ConnectTimeout:
        raise GeminiAPIError(
            None,
            "Could not connect to Google's Gemini API. Check internet access, VPN, firewall, or proxy settings, then try again.",
        ) from None
    except requests.ReadTimeout:
        raise GeminiAPIError(
            None,
            "Google's Gemini API connected but did not answer within 60 seconds. Try again; if it repeats, check Google AI Studio API status and project quota.",
        ) from None
    except requests.Timeout:
        raise GeminiAPIError(None, "The Gemini API request timed out. Check your connection and try again.") from None
    except requests.RequestException:
        raise GeminiAPIError(None, "Gemini could not be reached. Check your connection and try again.") from None

    try:
        payload = response.json()
    except ValueError:
        payload = {}
    if not response.ok:
        error = payload.get("error") or {}
        error_status = str(error.get("status", "")).upper()
        error_message = str(error.get("message", "")).lower()
        details = error.get("details") or []
        error_reasons = {
            str(detail.get("reason", "")).upper()
            for detail in details
            if isinstance(detail, dict)
        }
        if response.status_code == 401 or "API_KEY_INVALID" in error_reasons or "api key not valid" in error_message or "invalid api key" in error_message:
            message = (
                "Google says this Gemini API key is invalid. Copy a key from the AI Studio API Keys page "
                "and paste the raw value without quotes. If it still fails, recreate the key and check "
                "that it is enabled for the Gemini API. A Google AI Pro subscription is not an API key."
            )
        elif "API_KEY_SERVICE_BLOCKED" in error_reasons:
            message = (
                "This API key is restricted from calling the Gemini API. In the key's Google Cloud "
                "project, allow the Gemini API (generativelanguage.googleapis.com), or create a new "
                "key in Google AI Studio."
            )
        elif response.status_code == 403:
            message = (
                "Google denied this API project's access to Gemini. Check the API key's project "
                "and Gemini API access in Google AI Studio. A Google AI Pro subscription does "
                "not include Gemini API access or quota."
            )
        elif response.status_code == 429 or error_status == "RESOURCE_EXHAUSTED":
            message = "Gemini API quota is unavailable. Check the API project's quota and billing in Google AI Studio. A Google AI Pro subscription does not include Gemini API quota."
        elif response.status_code == 503 or error_status == "UNAVAILABLE":
            message = (
                "Google's Gemini API is temporarily overloaded or unavailable (503). "
                "The app retried the request twice; this is a Google service-side issue, "
                "not a model setting or quota problem. Wait a little and try again, or "
                "check the Gemini API status page."
            )
        elif response.status_code == 404:
            message = (
                f"Gemini API could not serve {model} for this key/project. The model ID is valid, "
                "but model availability depends on the API project. Check the API key's project "
                "and available models in Google AI Studio."
            )
        elif response.status_code == 400 and "model" in error_message:
            message = (
                f"Gemini model {model} is unavailable for generateContent on this API project. "
                "Choose a model listed for the key's project in Google AI Studio."
            )
        else:
            message = "Gemini rejected the request. Check the model setting and try again."
        raise GeminiAPIError(response.status_code, message)
    if not isinstance(payload, dict):
        raise GeminiNoTextError("Gemini returned an unreadable response. Try again.") from None
    candidates = payload.get("candidates") or []
    if candidates:
        parts = (candidates[0].get("content") or {}).get("parts") or []
        text = "".join(
            part.get("text", "") if isinstance(part.get("text"), str) else ""
            for part in parts if isinstance(part, dict)
        ).strip()
        if text:
            return text
        finish_reason = candidates[0].get("finishReason")
        if finish_reason and finish_reason != "STOP":
            raise GeminiNoTextError(f"Gemini returned no text ({finish_reason}).")
    feedback = payload.get("promptFeedback") or {}
    block_reason = feedback.get("blockReason")
    if block_reason and block_reason != "BLOCK_REASON_UNSPECIFIED":
        raise GeminiNoTextError(f"Gemini blocked the request ({block_reason}).")
    raise GeminiNoTextError(
        f"Google accepted the key, but model {model} returned no text. Check model access in Google AI Studio."
    )


def available() -> bool:
    """A model can be used right now: one is set up and the person has not switched AI off."""
    from app.privacy import ai_enabled

    return provider() is not None and ai_enabled()


def complete(prompt: str, *, model: Optional[str] = None, timeout: float = 90) -> str:
    """The model's text reply. Raises on any failure, so the caller can fall back to its rules."""
    which = provider()
    if which == "openai":
        from openai import OpenAI

        with provider_call("openai", model or model_name("openai")) as usage:
            response = OpenAI().responses.create(
                model=model or model_name("openai"), input=prompt, timeout=timeout
            )
            record_usage(usage, response)
        return getattr(response, "output_text", "") or ""
    if which == "gemini":
        return _gemini_generate(gemini_key(), prompt)
    if which == "claude":
        with provider_call("claude", model_name("claude")):
            return _claude(prompt, timeout=timeout)
    if which == "ollama":
        try:
            return _ollama_generate(prompt, model=model, timeout=timeout)
        except RuntimeError:
            # Keep Gemini as a usable backup when it is configured. The local
            # model remains first choice and no API key is required for it.
            if gemini_key():
                return _gemini_generate(gemini_key(), prompt)
            raise
    raise RuntimeError("No language model is set up")


def _ollama_generate(prompt: str, *, model: Optional[str] = None, timeout: float = 90) -> str:
    """Call Ollama's local, non-streaming generate endpoint without external credentials."""
    import requests

    chosen = model or model_name("ollama")
    try:
        with provider_call("ollama", chosen, "completion") as usage:
            try:
                max_tokens = max(64, min(1024, int(os.getenv("LIFE_INBOX_OLLAMA_MAX_TOKENS", "320"))))
            except ValueError:
                max_tokens = 320
            response = requests.post(
                f"{ollama_host()}/api/generate",
                json={"model": chosen, "prompt": prompt, "stream": False,
                      "options": {"temperature": 0.2, "num_predict": max_tokens}},
                timeout=(2, timeout),
            )
            payload = response.json() if response.content else {}
            if isinstance(payload, dict):
                usage["input_tokens"] = int(payload.get("prompt_eval_count") or 0)
                usage["output_tokens"] = int(payload.get("eval_count") or 0)
                usage["total_tokens"] = usage["input_tokens"] + usage["output_tokens"]
            response.raise_for_status()
    except requests.RequestException as exc:
        raise RuntimeError("Ollama is not available. Start Ollama and ensure the selected model is installed.") from exc
    if not isinstance(payload, dict) or not isinstance(payload.get("response"), str) or not payload["response"].strip():
        raise RuntimeError("Ollama returned no usable text.")
    return payload["response"].strip()


def _embed_uncached(texts: list[str], *, model: Optional[str] = None) -> list[list[float]]:
    """Create local Ollama embeddings when available, otherwise OpenAI embeddings."""
    if not texts or len(texts) > 33:
        raise ValueError("Embedding input must contain between 1 and 33 texts.")
    chosen = model or os.getenv("LIFE_INBOX_EMBEDDING_MODEL", "nomic-embed-text")
    if ollama_embeddings_available() and chosen.split(":", 1)[0] == ollama_embedding_model().split(":", 1)[0]:
        import requests
        try:
            with provider_call("ollama", chosen, "embedding") as usage:
                response = requests.post(
                    f"{ollama_host()}/api/embed",
                    json={"model": chosen, "input": texts},
                    timeout=(2, 30),
                )
                response.raise_for_status()
                payload = response.json()
                vectors = payload.get("embeddings") if isinstance(payload, dict) else None
                usage["input_tokens"] = int(payload.get("prompt_eval_count") or 0) if isinstance(payload, dict) else 0
            if not isinstance(vectors, list) or len(vectors) != len(texts):
                raise RuntimeError("Ollama returned incomplete embeddings.")
            return [[float(value) for value in vector] for vector in vectors]
        except requests.RequestException as exc:
            raise RuntimeError("Local Ollama embeddings are unavailable.") from exc
    if not os.getenv("OPENAI_API_KEY", "").strip():
        raise RuntimeError("No local embedding model or OpenAI embedding key is available.")
    from openai import OpenAI

    chosen = model or os.getenv("LIFE_INBOX_EMBEDDING_MODEL", "text-embedding-3-small")
    with provider_call("openai", chosen, "embedding") as usage:
        response = OpenAI().embeddings.create(model=chosen, input=texts, timeout=30)
        record_usage(usage, response)
    vectors = [
        [float(value) for value in row.embedding]
        for row in sorted(response.data, key=lambda item: item.index)
    ]
    if len(vectors) != len(texts) or any(not vector for vector in vectors):
        raise RuntimeError("OpenAI returned an incomplete embedding response.")
    return vectors


def _embedding_cache_limit() -> int:
    try:
        return max(0, min(4096, int(os.getenv("LIFE_INBOX_EMBEDDING_CACHE_SIZE", "512"))))
    except ValueError:
        return 512


def embed(texts: list[str], *, model: Optional[str] = None) -> list[list[float]]:
    """Embed text with a bounded owner-scoped LRU cache for repeat retrieval.

    Only exact text/model matches reuse a vector.  Changed note passages have a
    different digest, and each owner gets an independent cache namespace.
    """
    if not texts or len(texts) > 33:
        raise ValueError("Embedding input must contain between 1 and 33 texts.")
    limit = _embedding_cache_limit()
    chosen = model or os.getenv("LIFE_INBOX_EMBEDDING_MODEL", "nomic-embed-text")
    if limit == 0:
        return _embed_uncached(texts, model=model)

    owner_id = _current_owner_id()
    keys = [
        (owner_id, chosen, sha256(text.encode("utf-8")).hexdigest())
        for text in texts
    ]
    vectors: list[Optional[list[float]]] = [None] * len(texts)
    missing_indexes: list[int] = []
    with _EMBEDDING_CACHE_LOCK:
        for index, key in enumerate(keys):
            cached = _EMBEDDING_CACHE.get(key)
            if cached is None:
                missing_indexes.append(index)
            else:
                _EMBEDDING_CACHE.move_to_end(key)
                vectors[index] = list(cached)

    if missing_indexes:
        generated = _embed_uncached([texts[index] for index in missing_indexes], model=model)
        if len(generated) != len(missing_indexes):
            raise RuntimeError("Embedding provider returned incomplete cached batch.")
        with _EMBEDDING_CACHE_LOCK:
            for index, vector in zip(missing_indexes, generated):
                stored = [float(value) for value in vector]
                _EMBEDDING_CACHE[keys[index]] = stored
                _EMBEDDING_CACHE.move_to_end(keys[index])
                vectors[index] = list(stored)
            while len(_EMBEDDING_CACHE) > limit:
                _EMBEDDING_CACHE.popitem(last=False)

    return [vector for vector in vectors if vector is not None]


def record_usage(usage: dict, response) -> None:
    """Only numeric provider usage. Missing fields stay unavailable."""
    reported = getattr(response, "usage", None)
    for target, sources in (("input_tokens", ("input_tokens", "prompt_tokens")), ("output_tokens", ("output_tokens", "completion_tokens")), ("total_tokens", ("total_tokens",))):
        for source in sources:
            value = getattr(reported, source, None)
            if isinstance(value, int):
                usage[target] = value
                break


def _claude(prompt: str, *, timeout: float) -> str:
    env = {k: v for k, v in os.environ.items() if k not in _CLAUDE_ENV_DROP}
    command = [
        shutil.which("claude") or "claude", "-p",
        "--model", os.getenv("LIFE_INBOX_CLAUDE_MODEL", "haiku"),
        "--system-prompt", CLAUDE_SYSTEM,
        "--tools", "",
        "--strict-mcp-config", "--mcp-config", '{"mcpServers":{}}',
        "--disable-slash-commands", "--no-session-persistence",
        "--setting-sources", "",
        "--output-format", "json",
    ]
    with tempfile.TemporaryDirectory(prefix="life-inbox-llm-") as empty:  # no CLAUDE.md or project files to read
        done = subprocess.run(command, input=prompt, capture_output=True, text=True, timeout=timeout, cwd=empty, env=env)
    try:
        data = json.loads(done.stdout)
    except ValueError as exc:
        raise RuntimeError(f"Claude gave no answer: {(done.stderr or done.stdout)[:200]}") from exc
    if data.get("is_error"):
        raise RuntimeError(f"Claude failed: {str(data.get('result'))[:200]}")
    return str(data.get("result") or "")
