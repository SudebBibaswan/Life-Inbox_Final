"""An out-of-date database gets a clear message instead of a bare 500."""

import importlib
import sys
from pathlib import Path

import pytest
from alembic import command
from alembic.config import Config
from fastapi.testclient import TestClient

ROOT = Path(__file__).resolve().parent.parent


def _alembic(db_url: str, monkeypatch, target: str) -> None:
    monkeypatch.setenv("DATABASE_URL", db_url)
    command.upgrade(Config(str(ROOT / "alembic.ini")), target)


def _fresh_app(monkeypatch, db_url: str, tmp_path):
    monkeypatch.setenv("DATABASE_URL", db_url)
    monkeypatch.delenv("LIFE_INBOX_AUTO_CREATE_TABLES", raising=False)
    monkeypatch.setenv("LIFE_INBOX_UPLOAD_DIR", str(tmp_path / "uploads"))
    monkeypatch.setenv("LIFE_INBOX_ENV", "local")
    monkeypatch.delenv("OPENAI_API_KEY", raising=False)
    for name in ("app.main", "app.database", "app.auth", "app.config", "app.integrations.calendar"):
        sys.modules.pop(name, None)
    return importlib.import_module("app.main"), importlib.import_module("app.database")


@pytest.fixture(autouse=True)
def _cleanup():
    yield
    for name in ("app.main", "app.database", "app.auth", "app.config", "app.integrations.calendar"):
        sys.modules.pop(name, None)


def test_outdated_database_explains_how_to_fix_it(tmp_path, monkeypatch):
    url = f"sqlite:///{tmp_path / 'old.db'}"
    _alembic(url, monkeypatch, "0012_topics_per_owner_unique")
    main, database = _fresh_app(monkeypatch, url, tmp_path)

    message = database.schema_problem()
    assert message and "python -m alembic upgrade head" in message

    with TestClient(main.app) as client:
        page = client.get("/")
        assert page.status_code == 503
        assert "python -m alembic upgrade head" in page.text
        api = client.get("/api/items")
        assert api.status_code == 503
        assert "alembic upgrade head" in api.json()["detail"]
    database.engine.dispose()


def test_up_to_date_database_is_left_alone(tmp_path, monkeypatch):
    url = f"sqlite:///{tmp_path / 'new.db'}"
    _alembic(url, monkeypatch, "head")
    main, database = _fresh_app(monkeypatch, url, tmp_path)

    assert database.schema_problem() is None
    with TestClient(main.app) as client:
        assert client.get("/").status_code == 200
        assert client.get("/api/items").status_code == 200
    database.engine.dispose()
