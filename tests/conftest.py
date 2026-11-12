"""Product tests must not inherit the laptop's persisted console operator setup."""
import pytest


@pytest.fixture(autouse=True)
def isolated_console_configuration(monkeypatch):
    # Console tests explicitly turn collection on and grant their temporary users.
    monkeypatch.setenv("LIFE_INBOX_ENGINEERING_CONSOLE_ENABLED", "0")
    monkeypatch.setenv("LIFE_INBOX_ENGINEERING_USER_IDS", "")
    monkeypatch.setenv("LIFE_INBOX_DISABLE_OLLAMA", "1")
