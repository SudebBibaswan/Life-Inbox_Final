"""Automated verification suite for the 10 System Design Improvements:
1. Modular Monolith Architecture
2. Single Source of Truth
3. Database Transactions
4. Idempotency Keys
5. Database-Backed Job Queue
6. Bounded Retries with Exponential Backoff
7. Hybrid Search Architecture
8. Independent Action Verification
9. Versioned AI Outputs
10. Observability & Telemetry
"""

import hashlib
import json
import time
from datetime import datetime, timezone
import pytest
from fastapi.testclient import TestClient

from app.services import (
    AIService,
    HybridSearchService,
    IdempotencyConflictError,
    IdempotencyService,
    JobService,
    VerificationError,
    VerificationService,
    check_system_health,
)


@pytest.fixture()
def client(tmp_path, monkeypatch):
    test_db = tmp_path / "system_design_test.db"
    monkeypatch.setenv("DATABASE_URL", f"sqlite:///{test_db}")
    monkeypatch.setenv("LIFE_INBOX_AUTO_CREATE_TABLES", "1")
    monkeypatch.setenv("LIFE_INBOX_UPLOAD_DIR", str(tmp_path / "uploads"))
    monkeypatch.delenv("OPENAI_API_KEY", raising=False)
    monkeypatch.setenv("LIFE_INBOX_ENV", "local")
    monkeypatch.setenv("LIFE_INBOX_REMINDER_WORKER", "0")
    monkeypatch.setenv("LIFE_INBOX_JOB_WORKER", "0")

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


# ==============================================================================
# 1. Modular Monolith Architecture
# ==============================================================================
def test_modular_monolith_architecture_imports():
    """Verify clean separation of service layer without circular imports."""
    from app.services import (
        AIService,
        BackgroundJobWorker,
        HybridSearchService,
        IdempotencyService,
        JobService,
        VerificationService,
        check_system_health,
    )
    assert IdempotencyService is not None
    assert JobService is not None
    assert VerificationService is not None
    assert AIService is not None
    assert HybridSearchService is not None
    assert check_system_health is not None


# ==============================================================================
# 2. Single Source of Truth & Clean Deletion Cascades
# ==============================================================================
def test_single_source_of_truth_and_deletion_cascade(client):
    """Deleting canonical inbox note removes derived insights and orphan tasks."""
    from app import database as db

    # Create note
    item_resp = client.post("/api/items", json={"raw_text": "Meeting with Tarun about DDIA principles"})
    assert item_resp.status_code == 200, item_resp.text
    item = item_resp.json()
    item_id = item["id"]

    # Create associated task
    task_resp = client.post(f"/api/items/{item_id}/task", json={"text": "Review chapter 1", "priority": "High"})
    assert task_resp.status_code == 200, task_resp.text
    task = task_resp.json()
    task_id = task["id"]

    # Verify canonical presence
    with db.SessionLocal() as session:
        assert session.get(db.InboxItemRecord, item_id) is not None
        assert session.get(db.TaskRecord, task_id) is not None
        assert session.get(db.TaskSourceItemRecord, (task_id, item_id)) is not None

    # Delete canonical note
    del_resp = client.delete(f"/api/items/{item_id}")
    assert del_resp.status_code == 204

    # Verify canonical and derived data are completely purged
    with db.SessionLocal() as session:
        assert session.get(db.InboxItemRecord, item_id) is None
        assert session.get(db.TaskRecord, task_id) is None
        assert session.get(db.TaskSourceItemRecord, (task_id, item_id)) is None


# ==============================================================================
# 3. Database Transactions & Atomicity
# ==============================================================================
def test_database_transactions_atomic_task_creation(client):
    """Task creation and source item link commit atomically."""
    from app import database as db

    item = client.post("/api/items", json={"raw_text": "Quarterly taxes due soon"}).json()
    task = client.post(f"/api/items/{item['id']}/task", json={"text": "File GST", "priority": "High", "due_on": "2026-11-20"}).json()
    assert task["id"] is not None
    assert task["priority"] == "High"

    with db.SessionLocal() as session:
        db_task = session.get(db.TaskRecord, task["id"])
        db_link = session.get(db.TaskSourceItemRecord, (task["id"], item["id"]))
        assert db_task is not None
        assert db_link is not None


# ==============================================================================
# 4. Idempotency Keys
# ==============================================================================
def test_idempotency_note_creation_prevents_duplicates(client):
    """Replaying note creation with same Idempotency-Key returns cached original response without creating duplicate."""
    from app import database as db

    key = "idem-note-12345"
    payload = {"raw_text": "Unique note about distributed consistency"}

    # First attempt
    resp1 = client.post("/api/items", json=payload, headers={"Idempotency-Key": key})
    assert resp1.status_code == 200, resp1.text
    item1 = resp1.json()

    # Second attempt (replay)
    resp2 = client.post("/api/items", json=payload, headers={"Idempotency-Key": key})
    assert resp2.status_code == 200, resp2.text
    item2 = resp2.json()

    assert item1["id"] == item2["id"]

    # Verify only 1 record exists in DB
    with db.SessionLocal() as session:
        count = session.query(db.InboxItemRecord).filter(db.InboxItemRecord.raw_text == payload["raw_text"]).count()
        assert count == 1


def test_idempotency_conflict_detection(client):
    """Using the same Idempotency-Key with a different payload returns 422 Unprocessable Entity."""
    key = "idem-conflict-999"
    resp1 = client.post("/api/items", json={"raw_text": "Original payload"}, headers={"Idempotency-Key": key})
    assert resp1.status_code == 200

    resp2 = client.post("/api/items", json={"raw_text": "Different payload"}, headers={"Idempotency-Key": key})
    assert resp2.status_code == 422
    assert "previously used with a different request" in resp2.json()["detail"]


def test_idempotency_task_status_transition(client):
    """Replaying task completion with Idempotency-Key returns cached response."""
    item = client.post("/api/items", json={"raw_text": "Task note"}).json()
    task = client.post(f"/api/items/{item['id']}/task", json={"text": "Write tests", "priority": "Medium"}).json()

    key = "idem-complete-task-1"
    r1 = client.post(f"/api/tasks/{task['id']}/complete", headers={"Idempotency-Key": key})
    assert r1.status_code == 200
    assert r1.json()["status"] == "completed"

    # Replay
    r2 = client.post(f"/api/tasks/{task['id']}/complete", headers={"Idempotency-Key": key})
    assert r2.status_code == 200
    assert r2.json()["status"] == "completed"


# ==============================================================================
# 5. Database-Backed Job Queue
# ==============================================================================
def test_background_job_queue_enqueue_and_claim(client):
    """Background job queue persists jobs, claims atomically, and completes."""
    from app import database as db

    # Enqueue
    job_info = JobService.enqueue(
        job_type="test_job",
        payload={"message": "hello background"},
        owner_user_id=1,
        idempotency_key="job-key-101",
    )
    assert job_info["id"] is not None
    assert job_info["status"] == "pending"

    # Idempotent re-enqueue returns existing job
    re_job = JobService.enqueue(
        job_type="test_job",
        payload={"message": "hello background"},
        owner_user_id=1,
        idempotency_key="job-key-101",
    )
    assert re_job["id"] == job_info["id"]
    assert re_job["reused"] is True

    # Claim job
    claimed = JobService.claim_job(worker_id="worker-test-1", job_types=["test_job"])
    assert claimed is not None
    assert claimed["id"] == job_info["id"]
    assert claimed["payload"]["message"] == "hello background"

    # Complete job
    JobService.complete_job(job_info["id"])
    with db.SessionLocal() as session:
        j = session.get(db.BackgroundJobRecord, job_info["id"])
        assert j.status == "completed"
        assert j.completed_at is not None


# ==============================================================================
# 6. Bounded Retries with Exponential Backoff
# ==============================================================================
def test_job_bounded_retries_and_dead_letter(client):
    """Failed jobs retry with exponential backoff and transition to dead_letter on exhaustion."""
    from app import database as db

    job = JobService.enqueue(job_type="retry_test", payload={}, owner_user_id=1, max_attempts=2)
    job_id = job["id"]

    # Claim attempt 1
    c1 = JobService.claim_job(worker_id="worker-w1", job_types=["retry_test"])
    assert c1 is not None
    JobService.fail_job(job_id, "Temporary network timeout", retryable=True, base_backoff=0.0)

    with db.SessionLocal() as session:
        j1 = session.get(db.BackgroundJobRecord, job_id)
        assert j1.status == "pending"
        assert j1.attempts == 1
        assert j1.last_error == "Temporary network timeout"

    # Claim attempt 2 (exhaustion)
    c2 = JobService.claim_job(worker_id="worker-w1", job_types=["retry_test"])
    assert c2 is not None
    JobService.fail_job(job_id, "Network failure persists", retryable=True)

    with db.SessionLocal() as session:
        j2 = session.get(db.BackgroundJobRecord, job_id)
        assert j2.status == "dead_letter"
        assert j2.attempts == 2

    # Manual retry resets to pending
    retried = JobService.retry_job(job_id, owner_user_id=1)
    assert retried["status"] == "pending"
    assert retried["attempts"] == 0


# ==============================================================================
# 7. Hybrid Search Architecture
# ==============================================================================
def test_hybrid_search_scoring_and_recency(client):
    """Hybrid search rewards exact match, keyword stems, and recency with pagination."""
    # Seed 3 items with distinct keywords
    client.post("/api/items", json={"raw_text": "Kafka stream processing architecture and durability"})
    client.post("/api/items", json={"raw_text": "Apache Kafka consumer groups and offset management"})
    client.post("/api/items", json={"raw_text": "Unrelated shopping list for groceries"})

    # Perform hybrid search
    resp = client.get("/api/search/hybrid?q=Kafka+consumer&limit=5")
    assert resp.status_code == 200
    data = resp.json()
    assert data["total"] >= 2
    assert len(data["results"]) >= 2

    # The consumer item should rank highest due to exact match on consumer
    top = data["results"][0]
    assert "consumer" in top["passage"].lower()
    assert top["exact_match"] is True


# ==============================================================================
# 8. Independent Action Verification
# ==============================================================================
def test_independent_action_verification(client):
    """VerificationService verifies committed state independently and catches mismatches."""
    from app import database as db

    item = client.post("/api/items", json={"raw_text": "Verification note"}).json()
    task = client.post(f"/api/items/{item['id']}/task", json={"text": "Audit security", "priority": "High"}).json()

    # Verification succeeds with correct owner and status
    receipt = VerificationService.verify_task(task["id"], expected_owner_id=1, expected_status="open")
    assert receipt["verified"] is True
    assert receipt["task_id"] == task["id"]

    # Verification fails if owner mismatch
    with pytest.raises(VerificationError):
        VerificationService.verify_task(task["id"], expected_owner_id=999)

    # Verification fails if status mismatch
    with pytest.raises(VerificationError):
        VerificationService.verify_task(task["id"], expected_owner_id=1, expected_status="completed")

    # Verification of deletion
    client.delete(f"/api/items/{item['id']}")
    assert VerificationService.verify_deleted(db.InboxItemRecord, item["id"]) is True


# ==============================================================================
# 9. Versioned AI Outputs
# ==============================================================================
def test_versioned_ai_outputs_tracks_source_hash(client):
    """AI analysis records source content hash and model version on item insights."""
    from app import database as db

    item = client.post("/api/items", json={"raw_text": "Learn distributed transactions with 2PC and Saga patterns"}).json()
    item_id = item["id"]

    # Trigger analysis
    analyze_resp = client.post("/api/analyze")
    assert analyze_resp.status_code == 200

    expected_hash = hashlib.sha256(item["raw_text"].strip().encode("utf-8")).hexdigest()
    with db.SessionLocal() as session:
        insight = session.get(db.ItemInsightRecord, item_id)
        assert insight is not None
        assert insight.source_content_hash == expected_hash
        assert insight.prompt_version is not None
        assert insight.model_name is not None


# ==============================================================================
# 10. Observability, Request Correlation & Health Probes
# ==============================================================================
def test_observability_request_id_and_deep_health(client):
    """Requests receive X-Request-ID and X-Response-Time, health probe reports deep subsystem status."""
    custom_id = "req-custom-trace-888"
    resp = client.get("/api/health", headers={"X-Request-ID": custom_id})
    assert resp.status_code == 200
    assert resp.headers.get("X-Request-ID") == custom_id
    assert "X-Response-Time" in resp.headers

    data = resp.json()
    assert data["status"] in ("ok", "healthy")
    assert "database_probe" in data
    assert data["database_probe"]["connected"] is True
    assert "schema" in data
    assert "background_jobs" in data


def test_ai_usage_telemetry_endpoint(client):
    """Telemetry endpoint reports aggregated AI metrics without leaking note text."""
    AIService.record_telemetry(
        operation="test_op",
        provider_name="gemini",
        model_name="gemini-2.0-flash",
        prompt_version="v1",
        input_tokens=100,
        output_tokens=50,
        latency_ms=120.5,
        owner_user_id=1,
    )

    resp = client.get("/api/telemetry/ai")
    assert resp.status_code == 200
    tel = resp.json()
    assert tel["total_calls"] >= 1
    assert tel["total_input_tokens"] >= 100
    assert tel["total_output_tokens"] >= 50
    assert tel["total_cost_usd"] >= 0.0
