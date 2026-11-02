"""One door to a language model, so no feature cares which one answers.

* OPENAI_API_KEY set: OpenAI (OPENAI_MODEL, default gpt-5-mini). This is the hosted setup.
* LIFE_INBOX_LLM=claude: the Claude Code program on this computer, signed in with its own
  login, using the small Haiku model (LIFE_INBOX_CLAUDE_MODEL). For trying the app locally
  without an API key. It is sent only our prompt: no tools, no project files, no history.
* Neither: no model. Every feature keeps working with its built-in rules.

Whatever is sent has already gone through app.privacy.prepare (private details hidden).
"""

from __future__ import annotations

import json
import os
import shutil
import subprocess
import tempfile
from typing import Optional

CLAUDE_SYSTEM = "You are a precise assistant inside a personal notes app. Follow the instructions exactly. When asked for JSON, reply with JSON only."
_CLAUDE_ENV_DROP = ("CLAUDECODE", "CLAUDE_CODE_ENTRYPOINT")


def provider() -> Optional[str]:
    if os.getenv("OPENAI_API_KEY", "").strip():
        return "openai"
    if os.getenv("LIFE_INBOX_LLM", "").strip().lower() == "claude" and shutil.which("claude"):
        return "claude"
    return None


def available() -> bool:
    """A model can be used right now: one is set up and the person has not switched AI off."""
    from app.privacy import ai_enabled

    return provider() is not None and ai_enabled()


def complete(prompt: str, *, model: Optional[str] = None, timeout: float = 90) -> str:
    """The model's text reply. Raises on any failure, so the caller can fall back to its rules."""
    which = provider()
    if which == "openai":
        from openai import OpenAI

        response = OpenAI().responses.create(model=model or os.getenv("OPENAI_MODEL", "gpt-5-mini"), input=prompt)
        return getattr(response, "output_text", "") or ""
    if which == "claude":
        return _claude(prompt, timeout=timeout)
    raise RuntimeError("No language model is set up")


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
