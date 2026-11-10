"""Unit and integration tests for Date Focus (calendar-based home dashboard filtering)."""

from datetime import date, datetime, timezone
import pytest
from fastapi.testclient import TestClient


@pytest.fixture()
def client(tmp_path, monkeypatch):
    monkeypatch.setenv("DATABASE_URL", f"sqlite:///{tmp_path / 'date_focus.db'}")
    monkeypatch.setenv("LIFE_INBOX_AUTO_CREATE_TABLES", "1")
    monkeypatch.setenv("LIFE_INBOX_UPLOAD_DIR", str(tmp_path / "uploads"))
    monkeypatch.delenv("OPENAI_API_KEY", raising=False)
    monkeypatch.setenv("LIFE_INBOX_ENV", "local")
    monkeypatch.setenv("LIFE_INBOX_TIMEZONE", "Asia/Kolkata")
    monkeypatch.setenv("LIFE_INBOX_REMINDER_WORKER", "0")

    import importlib
    import sys
    for name in ("app.main", "app.database", "app.auth", "app.config", "app.reminders", "app.retrieval.ask"):
        sys.modules.pop(name, None)

    main = importlib.import_module("app.main")
    database = importlib.import_module("app.database")
    with TestClient(main.app) as test_client:
        yield test_client
    database.engine.dispose()
    for name in ("app.main", "app.database", "app.auth", "app.config", "app.reminders", "app.retrieval.ask"):
        sys.modules.pop(name, None)


def _seed_task(client, text, due_on=None, status="open", updated_at=None, priority="Medium"):
    from app import database as db
    # Create item then task
    item_resp = client.post("/api/items", json={"raw_text": f"Note for {text}"})
    assert item_resp.status_code == 200, item_resp.text
    item = item_resp.json()
    task_resp = client.post(
        f"/api/items/{item['id']}/task",
        json={"text": text, "priority": priority, "due_on": due_on},
    )
    assert task_resp.status_code == 200, task_resp.text
    task = task_resp.json()
    if status == "completed":
        comp_resp = client.post(f"/api/tasks/{task['id']}/complete")
        assert comp_resp.status_code == 200, comp_resp.text
        if updated_at:
            with db.SessionLocal() as session:
                row = session.get(db.TaskRecord, task["id"])
                row.updated_at = updated_at
                session.commit()
    elif status == "dismissed":
        d_resp = client.post(f"/api/tasks/{task['id']}/dismiss")
        assert d_resp.status_code == 200, d_resp.text
    return task


def test_home_dashboard_unfiltered_has_no_date_focus(client):
    """Scenario 14: Opening Home with no date selected."""
    resp = client.get("/api/dashboard")
    assert resp.status_code == 200
    data = resp.json()
    assert "topics" in data
    assert "item_count" in data
    assert data.get("date_focus") is None


def test_date_with_three_pending_tasks(client):
    """Scenario 1: A date with three pending tasks."""
    target_date = "2026-11-10"
    _seed_task(client, "Task 1", due_on=target_date, priority="High")
    _seed_task(client, "Task 2", due_on=target_date, priority="Medium")
    _seed_task(client, "Task 3", due_on=target_date, priority="Low")

    resp = client.get(f"/api/dashboard?date={target_date}")
    assert resp.status_code == 200
    df = resp.json().get("date_focus")
    assert df is not None
    assert df["date"] == target_date
    assert "Tuesday, November 10, 2026" in df["formatted_date"]
    assert df["tasks_due_count"] == 3
    assert df["tasks_pending_count"] == 3
    assert df["tasks_completed_due_count"] == 0
    assert len(df["tasks_due"]) == 3
    assert [t["priority"] for t in df["tasks_due"]] == ["High", "Medium", "Low"]


def test_date_with_both_completed_and_pending_tasks(client):
    """Scenario 2: A date with both completed and pending tasks."""
    target_date = "2026-11-11"
    t1 = _seed_task(client, "Pending Task", due_on=target_date, status="open")
    t2 = _seed_task(client, "Completed Task", due_on=target_date, status="completed")

    resp = client.get(f"/api/dashboard?date={target_date}")
    assert resp.status_code == 200
    df = resp.json().get("date_focus")
    assert df["tasks_due_count"] == 2
    assert df["tasks_pending_count"] == 1
    assert df["tasks_completed_due_count"] == 1
    # Check that both tasks are listed in tasks_due
    ids = [t["id"] for t in df["tasks_due"]]
    assert t1["id"] in ids
    assert t2["id"] in ids


def test_date_with_no_tasks(client):
    """Scenario 3: A date with no tasks."""
    resp = client.get("/api/dashboard?date=2026-12-25")
    assert resp.status_code == 200
    df = resp.json().get("date_focus")
    assert df["tasks_due_count"] == 0
    assert df["tasks_pending_count"] == 0
    assert df["tasks_completed_due_count"] == 0
    assert df["tasks_due"] == []
    assert df["overdue_count"] == 0


def test_date_with_overdue_tasks_from_earlier_dates(client):
    """Scenario 4: A date with overdue tasks from earlier dates."""
    target_date = "2026-11-15"
    _seed_task(client, "Old overdue task 1", due_on="2026-11-10", status="open")
    _seed_task(client, "Old overdue task 2", due_on="2026-11-12", status="open")
    _seed_task(client, "On-time task", due_on=target_date, status="open")
    _seed_task(client, "Completed old task", due_on="2026-11-10", status="completed")

    resp = client.get(f"/api/dashboard?date={target_date}")
    assert resp.status_code == 200
    df = resp.json().get("date_focus")
    assert df["tasks_due_count"] == 1
    assert df["overdue_count"] == 2
    overdue_texts = [t["text"] for t in df["overdue_tasks"]]
    assert "Old overdue task 1" in overdue_texts
    assert "Old overdue task 2" in overdue_texts
    assert "Completed old task" not in overdue_texts


def test_date_with_tasks_belonging_to_different_notes(client):
    """Scenario 5: A date with tasks belonging to different notes."""
    target_date = "2026-11-20"
    item1 = client.post("/api/items", json={"raw_text": "First project note"}).json()
    item2 = client.post("/api/items", json={"raw_text": "Second project note"}).json()

    t1 = client.post(f"/api/items/{item1['id']}/task", json={"text": "Task A", "due_on": target_date}).json()
    t2 = client.post(f"/api/items/{item2['id']}/task", json={"text": "Task B", "due_on": target_date}).json()

    resp = client.get(f"/api/dashboard?date={target_date}")
    df = resp.json()["date_focus"]
    assert df["tasks_due_count"] == 2
    task_map = {t["id"]: t for t in df["tasks_due"]}
    assert task_map[t1["id"]]["source_item_ids"] == [item1["id"]]
    assert task_map[t2["id"]]["source_item_ids"] == [item2["id"]]


def test_parked_and_undated_records_not_conflated(client):
    """Scenario 6: Parked and undated records stay distinct from date-specific tasks."""
    target_date = "2026-11-10"
    # Create an undated task
    _seed_task(client, "Someday idea", due_on=None)
    # Create a parked item
    item = client.post("/api/items", json={"raw_text": "Parked thought"}).json()
    client.post(f"/api/items/{item['id']}/park")

    resp = client.get(f"/api/dashboard?date={target_date}")
    df = resp.json()["date_focus"]
    assert df["tasks_due_count"] == 0
    assert df["overdue_count"] == 0


def test_timezone_conversion_for_task_completion(client, monkeypatch):
    """Test that completion timestamps accurately map to India calendar date (Asia/Kolkata)."""
    # 2026-11-09 20:00:00 UTC is 2026-11-10 01:30:00 IST (+05:30)
    utc_timestamp = "2026-11-09T20:00:00Z"
    _seed_task(
        client,
        "Late night completed task",
        due_on="2026-11-09",
        status="completed",
        updated_at=utc_timestamp,
    )

    # In Asia/Kolkata, this task was completed on Nov 10
    resp_nov10 = client.get("/api/dashboard?date=2026-11-10")
    df_nov10 = resp_nov10.json()["date_focus"]
    assert df_nov10["tasks_completed_on_date_count"] == 1
    assert df_nov10["tasks_completed_on_date"][0]["text"] == "Late night completed task"

    # In Asia/Kolkata, this task was NOT completed on Nov 9
    resp_nov09 = client.get("/api/dashboard?date=2026-11-09")
    df_nov09 = resp_nov09.json()["date_focus"]
    assert df_nov09["tasks_completed_on_date_count"] == 0


def test_switching_dates_repeatedly(client):
    """Scenario 11: Repeatedly switching between dates produces accurate results."""
    _seed_task(client, "Nov 1 Task", due_on="2026-11-01")
    _seed_task(client, "Nov 2 Task", due_on="2026-11-02")

    r1 = client.get("/api/dashboard?date=2026-11-01").json()["date_focus"]
    assert r1["tasks_due_count"] == 1
    assert r1["tasks_due"][0]["text"] == "Nov 1 Task"

    r2 = client.get("/api/dashboard?date=2026-11-02").json()["date_focus"]
    assert r2["tasks_due_count"] == 1
    assert r2["tasks_due"][0]["text"] == "Nov 2 Task"

    # Reset
    r_reset = client.get("/api/dashboard").json()
    assert r_reset.get("date_focus") is None


def test_task_completion_and_reopening_updates_date_focus(client):
    """Scenario 12: Completing and reopening a task updates date focus metrics."""
    target_date = "2026-11-22"
    task = _seed_task(client, "Toggle Task", due_on=target_date, status="open")

    # Before completion: 1 pending, 0 completed
    r1 = client.get(f"/api/dashboard?date={target_date}").json()["date_focus"]
    assert r1["tasks_pending_count"] == 1
    assert r1["tasks_completed_due_count"] == 0

    # Complete it
    client.post(f"/api/tasks/{task['id']}/complete")
    r2 = client.get(f"/api/dashboard?date={target_date}").json()["date_focus"]
    assert r2["tasks_pending_count"] == 0
    assert r2["tasks_completed_due_count"] == 1

    # Reopen it
    client.post(f"/api/tasks/{task['id']}/reopen")
    r3 = client.get(f"/api/dashboard?date={target_date}").json()["date_focus"]
    assert r3["tasks_pending_count"] == 1
    assert r3["tasks_completed_due_count"] == 0


def test_user_isolation_with_date_focus(tmp_path, monkeypatch):
    """Scenario 13: Switching users guarantees zero leakage in Date Focus mode."""
    monkeypatch.setenv("DATABASE_URL", f"sqlite:///{tmp_path / 'isolation.db'}")
    monkeypatch.setenv("LIFE_INBOX_AUTO_CREATE_TABLES", "1")
    monkeypatch.setenv("LIFE_INBOX_ALLOW_DEV_LOGIN", "true")
    monkeypatch.setenv("LIFE_INBOX_UPLOAD_DIR", str(tmp_path / "uploads"))
    monkeypatch.delenv("OPENAI_API_KEY", raising=False)

    import importlib
    import sys
    for name in ("app.main", "app.database", "app.auth", "app.config"):
        sys.modules.pop(name, None)

    main = importlib.import_module("app.main")
    database = importlib.import_module("app.database")

    with TestClient(main.app) as user_a, TestClient(main.app) as user_b:
        user_a.post("/api/auth/dev-login", json={"email": "alice@example.com"})
        user_b.post("/api/auth/dev-login", json={"email": "bob@example.com"})

        # Alice creates a task for Nov 10
        item = user_a.post("/api/items", json={"raw_text": "Alice secret plan"}).json()
        user_a.post(
            f"/api/items/{item['id']}/task",
            json={"text": "Alice task", "due_on": "2026-11-10"},
        )

        # Alice sees it on Nov 10
        alice_df = user_a.get("/api/dashboard?date=2026-11-10").json()["date_focus"]
        assert alice_df["tasks_due_count"] == 1
        assert alice_df["tasks_due"][0]["text"] == "Alice task"

        # Bob sees nothing on Nov 10
        bob_df = user_b.get("/api/dashboard?date=2026-11-10").json()["date_focus"]
        assert bob_df["tasks_due_count"] == 0
        assert bob_df["tasks_due"] == []

    database.engine.dispose()


def test_task_status_routing_and_navigation(client):
    """Verify that tasks in different states (open, completed, dismissed) have their exact status preserved for navigation."""
    t_open = _seed_task(client, "Active Task", due_on="2026-11-10", status="open")
    t_completed = _seed_task(client, "Done Task", due_on="2026-11-10", status="completed")
    t_dismissed = _seed_task(client, "Dismissed Task", due_on="2026-11-10", status="open")
    client.post(f"/api/tasks/{t_dismissed['id']}/dismiss")

    # When querying tasks by due_date and status
    open_tasks = client.get("/api/tasks?status=open&due_date=2026-11-10").json()
    assert len(open_tasks) == 1
    assert open_tasks[0]["id"] == t_open["id"]
    assert open_tasks[0]["status"] == "open"

    comp_tasks = client.get("/api/tasks?status=completed&due_date=2026-11-10").json()
    assert len(comp_tasks) == 1
    assert comp_tasks[0]["id"] == t_completed["id"]
    assert comp_tasks[0]["status"] == "completed"

    dism_tasks = client.get("/api/tasks?status=dismissed&due_date=2026-11-10").json()
    assert len(dism_tasks) == 1
    assert dism_tasks[0]["id"] == t_dismissed["id"]
    assert dism_tasks[0]["status"] == "dismissed"

    # In date focus dashboard, all tasks maintain their status
    df = client.get("/api/dashboard?date=2026-11-10").json()["date_focus"]
    status_by_id = {t["id"]: t["status"] for t in df["tasks_due"]}
    assert status_by_id[t_open["id"]] == "open"
    assert status_by_id[t_completed["id"]] == "completed"

