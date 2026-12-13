"""Feature 4: Intelligent Duplicate Detection, Semantic Matching & Contextual Updates tests."""

from __future__ import annotations

import concurrent.futures
import importlib
import json
import sys
from contextlib import contextmanager

import pytest
from fastapi.testclient import TestClient

from tests.image_fixtures import make_png_bytes
from tests.pdf_fixtures import make_text_pdf

_MODULES = (
    "app.main",
    "app.database",
    "app.auth",
    "app.config",
    "app.llm",
    "app.organizer",
    "app.assistant",
    "app.copilot",
    "app.retrieval.ask",
    "app.retrieval.search",
    "app.retrieval.documents",
    "app.services.duplicate",
    "app.services.intelligent_capture",
    "app.services.relationships",
    "app.attention.overview",
)


@contextmanager
def _app_env(tmp_path, monkeypatch, *, dev_login: bool = False):
    monkeypatch.setenv("DATABASE_URL", f"sqlite:///{tmp_path / 'dup_intel.db'}")
    monkeypatch.setenv("LIFE_INBOX_AUTO_CREATE_TABLES", "1")
    monkeypatch.setenv("LIFE_INBOX_UPLOAD_DIR", str(tmp_path / "uploads"))
    monkeypatch.setenv("LIFE_INBOX_ALLOW_DEV_LOGIN", "true" if dev_login else "false")
    monkeypatch.setenv("LIFE_INBOX_ENV", "local")
    monkeypatch.delenv("OPENAI_API_KEY", raising=False)
    monkeypatch.delenv("GEMINI_API_KEY", raising=False)
    monkeypatch.delenv("GOOGLE_API_KEY", raising=False)
    for name in _MODULES:
        sys.modules.pop(name, None)
    main = importlib.import_module("app.main")
    database = importlib.import_module("app.database")
    llm = importlib.import_module("app.llm")
    duplicate = importlib.import_module("app.services.duplicate")
    try:
        with TestClient(main.app) as client:
            yield {
                "client": client,
                "main": main,
                "db": database,
                "llm": llm,
                "duplicate": duplicate,
                "new_client": lambda: TestClient(main.app),
            }
    finally:
        database.engine.dispose()
        for name in _MODULES:
            sys.modules.pop(name, None)


@pytest.fixture()
def env(tmp_path, monkeypatch):
    with _app_env(tmp_path, monkeypatch, dev_login=False) as ctx:
        yield ctx


@pytest.fixture()
def multi_env(tmp_path, monkeypatch):
    with _app_env(tmp_path, monkeypatch, dev_login=True) as ctx:
        alice = ctx["new_client"]()
        bob = ctx["new_client"]()
        assert alice.post("/api/auth/dev-login", json={"email": "alice@example.com"}).status_code == 200
        assert bob.post("/api/auth/dev-login", json={"email": "bob@example.com"}).status_code == 200
        yield {**ctx, "alice": alice, "bob": bob}


def _save_note(client: TestClient, text: str, **params) -> dict:
    resp = client.post("/api/items", params=params or None, json={"raw_text": text})
    assert resp.status_code == 200, resp.text
    return resp.json()


# ---------------------------------------------------------------------------
# Scenarios 1-3: Exact, Near & Semantic Duplicates
# ---------------------------------------------------------------------------

def test_scenario_1_exact_duplicate_normalization_and_save_anyway(env):
    c = env["client"]
    first = _save_note(c, "Call Rahul tomorrow.")

    variants = [
        "  call   rahul   tomorrow ",
        "“Call Rahul tomorrow…”",
        "Call Rahul tomorrow!!",
        "Ｃａｌｌ   Ｒａｈｕｌ   ｔｏｍｏｒｒｏｗ.",
    ]
    for variant in variants:
        ana = c.post("/api/capture/analyze", json={"text": variant})
        assert ana.status_code == 200
        assert ana.json()["assessment_category"] == "EXACT_DUPLICATE"
        assert ana.json()["suggested_parent_id"] == first["id"]

        blocked = c.post("/api/items", params={"warn_on_duplicate": "true"}, json={"raw_text": variant})
        assert blocked.status_code == 409, variant
        body = blocked.json()
        assert body["assessment_category"] == "EXACT_DUPLICATE"
        assert body["matching_item_id"] == first["id"]

    # Default POST also blocks exact normalized duplicates, while save_anyway persists cleanly
    bare = c.post("/api/items", json={"raw_text": "call rahul tomorrow"})
    assert bare.status_code == 409

    forced = _save_note(c, "  Call Rahul tomorrow  ", save_anyway="true")
    assert forced["id"] != first["id"]


def test_scenario_2_near_duplicate_reordered_wording(env):
    c = env["client"]
    first = _save_note(c, "Call Rahul tomorrow regarding the proposal.")

    candidate = "Tomorrow, call Rahul about the proposal."
    ana = c.post("/api/capture/analyze", json={"text": candidate})
    assert ana.status_code == 200
    assert ana.json()["assessment_category"] in {"NEAR_DUPLICATE", "SEMANTIC_DUPLICATE"}
    assert ana.json()["suggested_parent_id"] == first["id"]

    resp = c.post("/api/items", params={"warn_on_duplicate": "true"}, json={"raw_text": candidate})
    assert resp.status_code == 409
    data = resp.json()
    assert data["duplicate_type"] in {"near", "semantic"}
    assert data["matching_item_id"] == first["id"]


def test_scenario_3_semantic_duplicate_paraphrases(env):
    c = env["client"]
    n1 = _save_note(c, "I need to send Rahul the project proposal.")
    ana1 = c.post("/api/capture/analyze", json={"text": "Send the proposal to Rahul."}).json()
    assert ana1["assessment_category"] in {"SEMANTIC_DUPLICATE", "NEAR_DUPLICATE"}
    assert ana1["suggested_parent_id"] == n1["id"]

    warn1 = c.post("/api/items", params={"warn_on_duplicate": "true"}, json={"raw_text": "Send the proposal to Rahul."})
    assert warn1.status_code == 409

    n2 = _save_note(c, "My presentation is scheduled for Friday.")
    ana2 = c.post("/api/capture/analyze", json={"text": "I have to present on Friday."}).json()
    assert ana2["assessment_category"] in {"SEMANTIC_DUPLICATE", "NEAR_DUPLICATE"}
    assert ana2["suggested_parent_id"] == n2["id"]


# ---------------------------------------------------------------------------
# Scenarios 4-6: Negative Distinctions (Never False-Block Distinct Captures)
# ---------------------------------------------------------------------------

def test_scenarios_4_5_6_negative_distinctions_allowed(env):
    c = env["client"]

    # 4. Past event vs future plan
    _save_note(c, "Watched the AI lecture yesterday.")
    future = c.post("/api/items", params={"warn_on_duplicate": "true"}, json={"raw_text": "Watch the AI lecture tomorrow."})
    assert future.status_code == 200, future.text

    # 5. Opposite action direction
    _save_note(c, "Call Rahul tomorrow.")
    inbound = c.post("/api/items", params={"warn_on_duplicate": "true"}, json={"raw_text": "Rahul called me today."})
    assert inbound.status_code == 200, inbound.text

    # 6a. Distinct subjects
    _save_note(c, "Learn Python for data workflows")
    java_note = c.post(
        "/api/items",
        params={"warn_on_duplicate": "true"},
        json={"raw_text": "Learn Java for enterprise backend"},
    )
    assert java_note.status_code == 200, java_note.text

    # 6b. Numbered / stage / question series must remain distinct
    _save_note(c, "Stage 1: Data ingestion pipeline setup")
    s2 = c.post(
        "/api/items",
        params={"warn_on_duplicate": "true"},
        json={"raw_text": "Stage 2: Model training and evaluation"},
    )
    assert s2.status_code == 200, s2.text

    _save_note(c, "Question 1: What is the customer acquisition cost?")
    q2 = c.post(
        "/api/items",
        params={"warn_on_duplicate": "true"},
        json={"raw_text": "Question 2: What is the churn rate?"},
    )
    assert q2.status_code == 200, q2.text


# ---------------------------------------------------------------------------
# Scenarios 7-12: Contextual Updates, Corrections, Conflicts & Ambiguity
# ---------------------------------------------------------------------------

def test_scenario_7_waiting_for_update_resolves_relationship(env):
    c = env["client"]
    orig_text = "Waiting for Ankit to send market data"
    waiting_note = _save_note(c, orig_text)

    rels_before = c.get(f"/api/items/{waiting_note['id']}/relationships").json()["relationships"]
    assert any(r["relation_type"] in {"USER_WAITING_FOR_PERSON", "PERSON_PROMISED_TO_USER"} for r in rels_before)

    follow_up = "Ankit shared the market data"
    ana = c.post("/api/capture/analyze", json={"text": follow_up}).json()
    assert ana["assessment_category"] == "EXISTING_INFORMATION_UPDATE"
    assert ana["decision"] == "EXISTING_NOTE_UPDATE"
    assert ana["suggested_parent_id"] == waiting_note["id"]

    updated = _save_note(c, follow_up, as_update_to=waiting_note["id"], update_type="status_update")
    assert updated["id"] == waiting_note["id"]
    assert updated["raw_text"] == orig_text  # Original text preserved intact
    assert any(u["content"] == follow_up and u["update_type"] == "status_update" for u in updated["updates"])

    rels_after = c.get(f"/api/items/{waiting_note['id']}/relationships").json()["relationships"]
    waiting_after = [r for r in rels_after if r["relation_type"] == "USER_WAITING_FOR_PERSON"]
    assert waiting_after and all(r["status"] == "RESOLVED" for r in waiting_after)


def test_scenarios_8_and_9_continuation_and_schedule_postponement(env):
    c = env["client"]

    # 8. Multi-line plan continuation
    plan_text = "Completed Stage 1 of the product plan\nInitial customer discovery complete."
    plan = _save_note(c, plan_text)
    next_step = "Now starting Stage 2 of the product plan"
    ana_plan = c.post("/api/capture/analyze", json={"text": next_step}).json()
    assert ana_plan["assessment_category"] == "EXISTING_INFORMATION_UPDATE"
    assert ana_plan["suggested_parent_id"] == plan["id"]

    res_plan = _save_note(c, next_step, as_update_to=plan["id"])
    assert res_plan["raw_text"] == plan_text
    assert any(u["content"] == next_step for u in res_plan["updates"])

    search_hits = c.get("/api/search", params={"q": "Stage 2 product plan"}).json()
    assert any("Stage 2" in (h.get("excerpt") or h.get("snippet") or h.get("text") or "") for h in search_hits)

    # 9. Rescheduling / postponement
    sched_text = "Presentation scheduled for Friday"
    sched = _save_note(c, sched_text)
    postponed = "Presentation moved to Monday"
    ana_sched = c.post("/api/capture/analyze", json={"text": postponed}).json()
    assert ana_sched["assessment_category"] in {"EXISTING_INFORMATION_UPDATE", "CONFLICTING_INFORMATION"}
    assert ana_sched["suggested_parent_id"] == sched["id"]

    res_sched = _save_note(c, postponed, as_update_to=sched["id"], update_type="status_update")
    assert res_sched["raw_text"] == sched_text
    assert any(u["content"] == postponed for u in res_sched["updates"])


def test_scenario_10_explicit_correction_preserves_history_and_prioritizes_ask_search(env):
    c = env["client"]
    orig = "Budget limit is 50000 INR for event"
    budget_note = _save_note(c, orig)

    correction = "Actually budget limit is 60000 INR, not 50000 INR"
    ana = c.post("/api/capture/analyze", json={"text": correction}).json()
    assert ana["assessment_category"] == "EXISTING_INFORMATION_CORRECTION"
    assert ana["suggested_parent_id"] == budget_note["id"]

    corrected = _save_note(c, correction, as_correction_to=budget_note["id"], update_type="correction")
    assert corrected["raw_text"] == orig  # Never silently overwritten
    assert any(u["update_type"] == "correction" and u["content"] == correction for u in corrected["updates"])
    dash = c.get("/api/dashboard").json()
    assert any(item["id"] == budget_note["id"] for item in dash.get("needs_review", []))

    # Search ranks correction passage cleanly with note correction label
    results = c.get("/api/search", params={"q": "budget limit event"}).json()
    assert results
    correction_hits = [r for r in results if "correction" in (r.get("source_kind") or "").lower()]
    assert correction_hits
    assert "60000" in (correction_hits[0].get("excerpt") or correction_hits[0].get("snippet") or "")

    # Ask grounds answer using correction update
    ask_res = c.post("/api/ask", json={"question": "What is the budget limit for the event?"}).json()
    assert "60000" in ask_res["answer"] or any("60000" in (cit.get("snippet") or "") for cit in ask_res.get("citations", []))


def test_scenario_11_implicit_conflict_warning_and_resolution(env):
    c = env["client"]
    first = _save_note(c, "Budget is 50000 USD for marketing event")
    second_text = "Budget is 80000 USD for marketing event"

    ana = c.post("/api/capture/analyze", json={"text": second_text}).json()
    assert ana["assessment_category"] == "CONFLICTING_INFORMATION"
    assert ana["suggested_parent_id"] == first["id"]
    assert ana["conflict_details"]

    warn = c.post("/api/items", params={"warn_on_duplicate": "true"}, json={"raw_text": second_text})
    assert warn.status_code == 409
    wdata = warn.json()
    assert wdata["assessment_category"] == "CONFLICTING_INFORMATION"
    assert wdata["conflict_details"]

    # User chooses to record conflict resolution instead of discarding either record
    resolved = _save_note(c, second_text, as_correction_to=first["id"], update_type="conflict_resolution")
    assert resolved["raw_text"] == "Budget is 50000 USD for marketing event"
    assert any(u["update_type"] == "conflict_resolution" and "80000" in u["content"] for u in resolved["updates"])


def test_scenario_12_ambiguous_multi_candidate_intent(env):
    c = env["client"]
    n1 = _save_note(c, "Masters Union financial deck review with Rahul this week")
    n2 = _save_note(c, "Annual tax audit follow-up with Rahul this quarter")

    ana = c.post("/api/capture/analyze", json={"text": "Rahul sent the update today."}).json()
    assert ana["assessment_category"] == "AMBIGUOUS_INTENT"
    assert ana["decision"] == "AMBIGUOUS_INTENT"
    cand_ids = {cand["id"] for cand in (ana.get("candidate_items") or [])}
    assert {n1["id"], n2["id"]} <= cand_ids


# ---------------------------------------------------------------------------
# Scenarios 13-17: Task Deduplication, Negative Task Cases & Certainty
# ---------------------------------------------------------------------------

def test_scenarios_13_to_16_task_duplicates_and_distinctions(env):
    c = env["client"]
    note1 = _save_note(c, "Send project proposal to Rahul by tomorrow")
    note2 = _save_note(c, "Email Rahul the project proposal")

    t1 = c.post(f"/api/items/{note1['id']}/task", json={"priority": "High"})
    assert t1.status_code == 200
    t1_id = t1.json()["id"]

    # 13a. Task duplicate check endpoint & creation warning
    chk = c.post("/api/tasks/check-duplicate", json={"text": "Email Rahul the project proposal"}).json()
    assert chk["assessment_category"] == "POSSIBLE_TASK_DUPLICATE"
    assert chk["matching_task_id"] == t1_id

    dup_task = c.post(
        f"/api/items/{note2['id']}/task",
        params={"warn_on_duplicate": "true"},
        json={"priority": "Medium"},
    )
    assert dup_task.status_code == 409
    assert dup_task.json()["status"] == "task_duplicate_detected"
    assert dup_task.json()["matching_task"]["id"] == t1_id

    # User explicitly saves anyway
    forced_task = c.post(
        f"/api/items/{note2['id']}/task",
        params={"save_anyway": "true"},
        json={"priority": "Medium"},
    )
    assert forced_task.status_code == 200

    # 16a. Different target person is allowed
    other_person = _save_note(c, "Call Ankit regarding the project proposal")
    t_ankit = c.post(
        f"/api/items/{other_person['id']}/task",
        params={"warn_on_duplicate": "true"},
        json={"priority": "Medium"},
    )
    assert t_ankit.status_code == 200

    # 16b. Different due date is allowed
    date_note1 = _save_note(c, "Submit quarterly report")
    assert c.post(
        f"/api/items/{date_note1['id']}/task",
        params={"warn_on_duplicate": "true"},
        json={"priority": "Medium", "due_on": "2099-05-01"},
    ).status_code == 200
    date_note2 = _save_note(c, "Submit quarterly report", save_anyway="true")
    assert c.post(
        f"/api/items/{date_note2['id']}/task",
        params={"warn_on_duplicate": "true"},
        json={"priority": "Medium", "due_on": "2099-05-12"},
    ).status_code == 200

    # 14. Completed historical task does NOT block new task with same wording
    call_note = _save_note(c, "Call Dr Mehta for dental checkup")
    call_task = c.post(f"/api/items/{call_note['id']}/task", json={"priority": "Medium"}).json()
    done_resp = c.post(f"/api/tasks/{call_task['id']}/complete")
    assert done_resp.status_code == 200
    call_again = _save_note(c, "Call Dr Mehta for dental checkup!", save_anyway="true")
    assert c.post(
        f"/api/items/{call_again['id']}/task",
        params={"warn_on_duplicate": "true"},
        json={"priority": "Medium"},
    ).status_code == 200

    # 15. Recurring / monthly periodic tasks remain allowed
    rent_march = _save_note(c, "Pay monthly office rent for March")
    assert c.post(
        f"/api/items/{rent_march['id']}/task",
        params={"warn_on_duplicate": "true"},
        json={"priority": "Medium"},
    ).status_code == 200
    rent_april = _save_note(c, "Pay monthly office rent for April")
    assert c.post(
        f"/api/items/{rent_april['id']}/task",
        params={"warn_on_duplicate": "true"},
        json={"priority": "Medium"},
    ).status_code == 200


def test_cross_note_proposal_dedup_in_analysis_run(env):
    db = env["db"]
    c = env["client"]

    # Create item 1 and convert it into an active open task
    n1 = _save_note(c, "Send project proposal to Rahul")
    assert c.post(f"/api/items/{n1['id']}/task", json={"priority": "High"}).status_code == 200

    # Save semantically matching second note and run completion with duplicate + distinct proposed actions
    n2 = _save_note(c, "Email Rahul the project proposal and prepare demo slides for Q3 review")
    db.set_current_owner_id(1)
    try:
        run_id = db.start_analysis_run()
        assert run_id is not None
        db.complete_analysis_run(
            run_id,
            {
                "mode": "fallback_no_api_call",
                "summary": "Test run",
                "buckets": [
                    {
                        "name": "Work",
                        "notes": [
                            {
                                "id": n2["id"],
                                "title": "Proposal follow-up",
                                "priority": "Medium",
                                "tags": [],
                            }
                        ],
                    }
                ],
                "todos": [
                    {
                        "task": "Email Rahul the project proposal",
                        "priority": "Medium",
                        "when": None,
                        "source_note_ids": [n2["id"]],
                    },
                    {
                        "task": "Prepare demo slides for Q3 review",
                        "priority": "Medium",
                        "when": None,
                        "source_note_ids": [n2["id"]],
                    },
                ],
            },
        )
    finally:
        db.set_current_owner_id(None)
    proposals = c.get("/api/proposals").json()
    proposed_texts = [t["text"] for group in proposals for t in group["tasks"]]
    assert "Prepare demo slides for Q3 review" in proposed_texts
    assert "Email Rahul the project proposal" not in proposed_texts


def test_scenario_17_tentative_to_confirmed_plan_update(env):
    c = env["client"]
    tentative = _save_note(c, "Might visit Delhi next week for partner meetup")
    confirmed = "Confirmed Delhi trip for next week, booked flight tickets"

    ana = c.post("/api/capture/analyze", json={"text": confirmed}).json()
    assert ana["assessment_category"] == "EXISTING_INFORMATION_UPDATE"
    assert ana["suggested_parent_id"] == tentative["id"]

    # Submitting with warn_on_duplicate=true surfaces the contextual update option rather than silently overwriting
    resp = c.post("/api/items", params={"warn_on_duplicate": "true"}, json={"raw_text": confirmed})
    assert resp.status_code == 409
    assert resp.json()["assessment_category"] == "EXISTING_INFORMATION_UPDATE"


# ---------------------------------------------------------------------------
# Scenarios 18-19: URL / File SHA-256 / Bulk Import / Edit & Concurrency
# ---------------------------------------------------------------------------

def test_scenario_18_url_file_sha256_and_bulk_import_dedup(env, monkeypatch):
    c = env["client"]

    monkeypatch.setattr(
        env["main"],
        "fetch_url",
        lambda url: {
            "final_url": url.split("#")[0],
            "status_code": 200,
            "title": "System Architecture Notes",
            "raw_text": "Detailed guide on capture normalization and deduplication.",
            "mime_type": "text/html",
        },
    )

    u1 = c.post(
        "/api/items/url",
        params={"warn_on_duplicate": "true"},
        json={"url": "https://Example.COM/articles/arch/?utm_source=x&id=42#top"},
    )
    assert u1.status_code == 200, u1.text

    # Same URL sans tracking query params & uppercase host -> normalized URL dup
    u2 = c.post(
        "/api/items/url",
        params={"warn_on_duplicate": "true"},
        json={"url": "https://example.com/articles/arch?id=42"},
    )
    assert u2.status_code == 409
    assert u2.json()["matching_item_id"] == u1.json()["id"]

    # save_anyway bypasses
    u2_forced = c.post(
        "/api/items/url",
        params={"save_anyway": "true"},
        json={"url": "https://example.com/articles/arch?id=42"},
    )
    assert u2_forced.status_code == 200

    # Identical PNG bytes -> file SHA-256 duplicate
    png = make_png_bytes()
    img1 = c.post(
        "/api/items/image",
        params={"warn_on_duplicate": "true"},
        files={"file": ("receipt_1.png", png, "image/png")},
    )
    assert img1.status_code == 200, img1.text
    img2 = c.post(
        "/api/items/image",
        params={"warn_on_duplicate": "true"},
        files={"file": ("receipt_copy.png", png, "image/png")},
    )
    assert img2.status_code == 409
    assert img2.json()["matching_item_id"] == img1.json()["id"]

    # Identical PDF bytes -> file SHA-256 duplicate
    pdf = make_text_pdf("Quarterly budget summary document.")
    pdf1 = c.post(
        "/api/items/pdf",
        params={"warn_on_duplicate": "true"},
        files={"file": ("q1.pdf", pdf, "application/pdf")},
    )
    assert pdf1.status_code == 200, pdf1.text
    pdf2 = c.post(
        "/api/items/pdf",
        params={"warn_on_duplicate": "true"},
        files={"file": ("q1_dup.pdf", pdf, "application/pdf")},
    )
    assert pdf2.status_code == 409
    assert pdf2.json()["matching_item_id"] == pdf1.json()["id"]

    # Bulk import deduplicates both existing and intra-batch normalized formatting duplicates
    _save_note(c, "Buy almond milk tomorrow.")
    imp = c.post(
        "/api/import",
        json={
            "texts": [
                "  buy almond milk tomorrow ",
                "Submit quarterly GST return!",
                "submit quarterly gst return",
            ]
        },
    )
    assert imp.status_code == 200, imp.text
    imp_data = imp.json()
    assert imp_data["imported"] == 1
    assert imp_data["duplicates"] == 2


def test_edit_put_item_rejects_duplicate_and_assessment_audit_log(env):
    c = env["client"]
    a = _save_note(c, "Prepare investor briefing deck")
    b = _save_note(c, "Review annual audit checklist")

    collide = c.put(f"/api/items/{b['id']}", json={"raw_text": "prepare investor briefing deck!!"})
    assert collide.status_code == 409

    # Assessment audit log populated by duplicate-guarded POST and contextual updates
    c.post("/api/items", params={"warn_on_duplicate": "true"}, json={"raw_text": "Prepare investor briefing deck"})
    log_resp = c.get("/api/assessments")
    assert log_resp.status_code == 200
    assessments = log_resp.json()["assessments"]
    assert any(
        row["target_item_id"] == a["id"] and row["assessment_category"] == "EXACT_DUPLICATE"
        for row in assessments
    )


def test_concurrent_duplicate_submissions_never_500(env):
    new_client = env["new_client"]
    text = "Concurrent atomic capture idempotency check for board meeting."

    def submit_once(_):
        client = new_client()
        return client.post("/api/items", json={"raw_text": text})

    with concurrent.futures.ThreadPoolExecutor(max_workers=2) as pool:
        responses = list(pool.map(submit_once, range(2)))

    statuses = sorted(r.status_code for r in responses)
    assert all(code in {200, 409} for code in statuses), statuses
    assert 200 in statuses
    items = [item for item in new_client().get("/api/items").json() if "board meeting" in (item.get("raw_text") or "")]
    assert len(items) == 1


# ---------------------------------------------------------------------------
# Scenario 20: Multi-User Tenant Isolation (Dev Login ON)
# ---------------------------------------------------------------------------

def test_scenario_20_multi_user_isolation_across_captures_updates_and_assessments(multi_env, monkeypatch):
    alice = multi_env["alice"]
    bob = multi_env["bob"]

    monkeypatch.setattr(
        multi_env["main"],
        "fetch_url",
        lambda url: {
            "final_url": url,
            "status_code": 200,
            "title": "Private Doc",
            "raw_text": "SECRET_ALPHA_99 architecture doc",
            "mime_type": "text/html",
        },
    )

    alice_note = _save_note(alice, "SECRET_ALPHA_99 call Rahul regarding budget")
    _save_note(alice, "Review SECRET_ALPHA_99 vendor contract")
    alice.post("/api/capture/analyze", json={"text": "SECRET_ALPHA_99 call Rahul regarding budget"})
    alice.post(f"/api/items/{alice_note['id']}/task", json={"priority": "High"})
    alice.post("/api/items/url", json={"url": "https://example.com/private-alpha?id=1"})
    png = make_png_bytes()
    alice.post("/api/items/image", files={"file": ("secret.png", png, "image/png")})

    # Bob submits identical text, URL, image, and task check -> NEVER sees Alice's data or conflicts
    bob_ana = bob.post("/api/capture/analyze", json={"text": "SECRET_ALPHA_99 call Rahul regarding budget"}).json()
    assert bob_ana["assessment_category"] == "NEW_INFORMATION"
    assert bob_ana["suggested_parent_id"] is None

    assert bob.post(
        "/api/items",
        params={"warn_on_duplicate": "true"},
        json={"raw_text": "SECRET_ALPHA_99 call Rahul regarding budget"},
    ).status_code == 200
    assert bob.post(
        "/api/items/url",
        params={"warn_on_duplicate": "true"},
        json={"url": "https://example.com/private-alpha?utm_source=bob&id=1"},
    ).status_code == 200
    assert bob.post(
        "/api/items/image",
        params={"warn_on_duplicate": "true"},
        files={"file": ("bob_copy.png", png, "image/png")},
    ).status_code == 200

    bob_task_chk = bob.post("/api/tasks/check-duplicate", json={"text": "Review SECRET_ALPHA_99 vendor contract"}).json()
    assert bob_task_chk["assessment_category"] == "NEW_INFORMATION"

    # Bob cannot attach an update or correction to Alice's note
    cross_update = bob.post(
        "/api/items",
        params={"as_update_to": alice_note["id"]},
        json={"raw_text": "Injected update"},
    )
    assert cross_update.status_code == 404
    cross_corr = bob.post(
        "/api/items",
        params={"as_correction_to": alice_note["id"]},
        json={"raw_text": "Injected correction"},
    )
    assert cross_corr.status_code == 404

    # Bob's assessments list contains zero records belonging to Alice
    bob_assessments = bob.get("/api/assessments").json()["assessments"]
    assert all(
        "SECRET_ALPHA_99" not in json.dumps(row.get("details") or {})
        for row in bob_assessments
    )
    assert all(
        row.get("target_item_id") != alice_note["id"] and row.get("source_item_id") != alice_note["id"]
        for row in bob_assessments
    )

    alice_refreshed = alice.get(f"/api/items/{alice_note['id']}").json()
    assert alice_refreshed.get("updates") in (None, [])
    assert alice.get(f"/api/items/{alice_note['id']}/updates").json() == []


# ---------------------------------------------------------------------------
# AI-Unavailable Offline Fallback & Mocked Gemini Tie-Breaker
# ---------------------------------------------------------------------------

def test_llm_tiebreaker_mocked_and_never_overrides_distinction_guards(env, monkeypatch):
    c = env["client"]
    llm = env["llm"]

    note = _save_note(c, "Prepare the Q4 compliance filing documents with Meera before Tuesday.")

    # Mock LLM unavailable -> runs deterministically without failure
    monkeypatch.setattr(llm, "available", lambda: False)
    off = c.post("/api/capture/analyze", json={"text": "Need to finalize Meera compliance paperwork before Tuesday."}).json()
    assert off["llm_used"] is False

    # Mock LLM enabled -> grey-zone semantic pair invokes capture_similarity prompt
    prompts_seen = []

    def fake_complete(prompt: str, timeout: int = 25):
        prompts_seen.append(prompt)
        return json.dumps(
            {
                "assessment_category": "SEMANTIC_DUPLICATE",
                "target_item_id": note["id"],
                "confidence": 0.91,
                "reason": "Both refer to preparing Q4 compliance paperwork with Meera.",
                "evidence": ["Meera", "compliance"],
            }
        )

    monkeypatch.setattr(llm, "available", lambda: True)
    monkeypatch.setattr(llm, "complete", fake_complete)

    grey = c.post(
        "/api/capture/analyze",
        json={"text": "Finish putting together the quarterly regulatory dossier with Meera by Tuesday."},
    ).json()
    assert prompts_seen, "Grey-zone candidate should invoke capture_similarity LLM tie-breaker"
    assert grey["llm_used"] is True
    assert grey["assessment_category"] == "SEMANTIC_DUPLICATE"
    assert grey["suggested_parent_id"] == note["id"]

    # Negative deterministic guard: even if LLM is mocked, distinct subjects NEVER collapse into duplicates
    _save_note(c, "Learn Python for data science")
    prompts_seen.clear()
    distinct_res = c.post(
        "/api/capture/analyze",
        json={"text": "Learn Java for Spring microservices"},
    ).json()
    assert distinct_res["assessment_category"] in {"NEW_INFORMATION", "RELATED_BUT_DISTINCT"}
    assert distinct_res["suggested_parent_id"] is None or distinct_res["assessment_category"] == "RELATED_BUT_DISTINCT"

    # Malformed LLM output falls back cleanly without raising 500
    monkeypatch.setattr(llm, "complete", lambda prompt, timeout=25: "not-valid-json")
    safe_res = c.post(
        "/api/capture/analyze",
        json={"text": "Assemble Q4 statutory filing records alongside Meera before Tuesday."},
    )
    assert safe_res.status_code == 200
