"""Explicit account selection cannot grant access to passwordless identities."""
import pytest


def test_launcher_grants_only_chosen_strong_account(monkeypatch):
    from scripts.run_engineering import operator_id
    from app import database

    selected = []
    def lookup(email):
        selected.append(email)
        return {"id": 19, "auth_provider": "password"}
    monkeypatch.setattr(database, "get_user_by_email", lookup)
    assert operator_id(" Operator@Example.Test ") == 19
    assert selected == ["operator@example.test"]


@pytest.mark.parametrize("provider", ["dev", "local", "missing"])
def test_launcher_rejects_passwordless_or_missing_accounts(monkeypatch, provider):
    from scripts.run_engineering import operator_id
    from app import database
    monkeypatch.setattr(database, "get_user_by_email", lambda _: None if provider=="missing" else {"id": 2, "auth_provider": provider})
    with pytest.raises(ValueError):
        operator_id("operator@example.test")


def test_local_setup_survives_missing_env_but_explicit_disable_wins(monkeypatch):
    from app.engineering import telemetry
    monkeypatch.delenv("LIFE_INBOX_ENGINEERING_CONSOLE_ENABLED", raising=False)
    monkeypatch.delenv("LIFE_INBOX_ENGINEERING_USER_IDS", raising=False)
    monkeypatch.setattr(telemetry, "local_settings", lambda: {"enabled": True, "user_ids": [19]})
    assert telemetry.enabled() is True
    assert telemetry.operator_grants() == {"19"}
    monkeypatch.setenv("LIFE_INBOX_ENGINEERING_CONSOLE_ENABLED", "0")
    monkeypatch.setenv("LIFE_INBOX_ENGINEERING_USER_IDS", "")
    assert telemetry.enabled() is False
    assert telemetry.operator_grants() == set()


def test_local_setup_never_applies_in_production(monkeypatch):
    from app.engineering import telemetry
    monkeypatch.setenv("LIFE_INBOX_ENV", "production")
    assert telemetry.local_settings() == {}
