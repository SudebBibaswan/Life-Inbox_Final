"""End-to-end tests for Life Inbox AI Efficiency, Cost Optimization & Orchestration."""

from __future__ import annotations

import importlib
import json
import re
import sys
from contextlib import contextmanager

from fastapi.testclient import TestClient
from sqlalchemy import select


@contextmanager
def _orch_env(
    tmp_path,
    monkeypatch,
    *,
    dev_login: bool = True,
    enable_console: bool = False,
    console_user_ids: str = "",
):
    monkeypatch.setenv("DATABASE_URL", f"sqlite:///{tmp_path / 'ai_orch.db'}")
    monkeypatch.setenv("LIFE_INBOX_AUTO_CREATE_TABLES", "1")
    monkeypatch.setenv("LIFE_INBOX_UPLOAD_DIR", str(tmp_path / "uploads"))
    monkeypatch.setenv("LIFE_INBOX_ALLOW_DEV_LOGIN", "true" if dev_login else "false")
    monkeypatch.setenv("LIFE_INBOX_ENV", "local")
    monkeypatch.setenv("LIFE_INBOX_ENGINEERING_CONSOLE_ENABLED", "1" if enable_console else "0")
    monkeypatch.setenv("LIFE_INBOX_ENGINEERING_USER_IDS", console_user_ids)
    monkeypatch.delenv("OPENAI_API_KEY", raising=False)
    monkeypatch.delenv("GEMINI_API_KEY", raising=False)
    monkeypatch.delenv("GOOGLE_API_KEY", raising=False)
    for name in list(sys.modules):
        if name == "app" or name.startswith("app."):
            sys.modules.pop(name, None)

    main = importlib.import_module("app.main")
    database = importlib.import_module("app.database")
    llm = importlib.import_module("app.llm")
    telemetry = importlib.import_module("app.engineering.telemetry")
    try:
        with TestClient(main.app) as client:
            yield {
                "client": client,
                "main": main,
                "db": database,
                "llm": llm,
                "telemetry": telemetry,
                "new_client": lambda: TestClient(main.app),
            }
    finally:
        collector = getattr(telemetry, "_collector", None)
        if collector is not None:
            try:
                collector.flush()
            except Exception:
                pass
            telemetry._collector = None
        database.engine.dispose()
        for name in list(sys.modules):
            if name == "app" or name.startswith("app."):
                sys.modules.pop(name, None)


def _login(client: TestClient, email: str) -> dict:
    resp = client.post("/api/auth/dev-login", json={"email": email})
    assert resp.status_code == 200, resp.text
    return resp.json()


def _enable_mock_llm(llm, monkeypatch, responder):
    calls: list[str] = []
    monkeypatch.setattr(llm, "available", lambda: True)
    monkeypatch.setattr(llm, "provider", lambda: "gemini")
    monkeypatch.setattr(llm, "model_name", lambda: "gemini-3.8-flash")

    def _complete(prompt: str, *args, **kwargs):
        calls.append(prompt)
        return responder(prompt, len(calls))

    monkeypatch.setattr(llm, "complete", _complete)
    return calls


# ---------------------------------------------------------------------------
# 1. Live typing & Capture Analysis gate / cache / invalidation / isolation
# ---------------------------------------------------------------------------


def test_live_typing_capture_analysis_never_calls_llm_and_works_offline(tmp_path, monkeypatch):
    with _orch_env(tmp_path, monkeypatch, dev_login=False) as ctx:
        c = ctx["client"]
        llm = ctx["llm"]
        assert c.post("/api/items", json={"raw_text": "Prepare Q4 compliance audit checklist"}).status_code == 200

        monkeypatch.setattr(llm, "available", lambda: True)
        monkeypatch.setattr(
            llm,
            "complete",
            lambda *a, **k: (_ for _ in ()).throw(AssertionError("LLM must not be called on typing previews")),
        )

        # Even if client sets use_llm=True with is_typing=True, decision gate keeps it deterministic.
        r1 = c.post(
            "/api/capture/analyze",
            json={"text": "Prepare Q4 compliance", "use_llm": True, "is_typing": True},
        )
        assert r1.status_code == 200, r1.text

        # Explicit use_llm=False works cleanly offline too.
        r2 = c.post(
            "/api/capture/analyze",
            json={"text": "Prepare Q4 compliance audit checklist", "use_llm": False, "is_typing": False},
        )
        assert r2.status_code == 200, r2.text
        assert r2.json()["assessment_category"] in {"EXACT_DUPLICATE", "NEAR_DUPLICATE"}


def test_capture_similarity_gate_cache_invalidation_and_owner_isolation(tmp_path, monkeypatch):
    with _orch_env(tmp_path, monkeypatch, dev_login=True) as ctx:
        alice = ctx["new_client"]()
        bob = ctx["new_client"]()
        alice_user = _login(alice, "alice@example.com")
        bob_user = _login(bob, "bob@example.com")
        alice_id = int(alice_user["id"])
        bob_id = int(bob_user["id"])

        calls = _enable_mock_llm(
            ctx["llm"],
            monkeypatch,
            lambda _p, _n: json.dumps(
                {
                    "category": "NEW_INFO_EXISTING_TOPIC",
                    "confidence": 0.78,
                    "reason": "Adds vendor update.",
                }
            ),
        )

        # Borderline score passes AIDecisionGate as ROUTE_LLM_REQUIRED; extreme scores skip LLM.
        from app.services.ai_decision_gate import AIDecisionGate
        from app.services.ai_orchestrator import AIOrchestrator

        gate_low = AIDecisionGate.for_capture_analysis(
            "Quarterly vendor review note", allow_llm=True, llm_available=True, top_similarity=0.25
        )
        gate_mid = AIDecisionGate.for_capture_analysis(
            "Review Q4 compliance audit checklist today", allow_llm=True, llm_available=True, top_similarity=0.58
        )
        assert gate_low.use_llm is False and gate_low.route == "lightweight_semantic"
        assert gate_mid.use_llm is True and gate_mid.route == "llm_required"

        # First orchestrated call invokes LLM once; repeat hits persistent DB cache; Bob stays isolated.
        r1 = AIOrchestrator.execute(
            feature="capture_similarity",
            prompt_template="sim_v1",
            owner_user_id=alice_id,
            gate_result=gate_mid,
            cache_input={"text": "Review Q4 compliance audit checklist today", "cand_id": 1},
            source_version="v1",
            prompt="Compare candidate to note.",
        )
        assert r1.ok and r1.llm_called is True and len(calls) == 1

        r2 = AIOrchestrator.execute(
            feature="capture_similarity",
            prompt_template="sim_v1",
            owner_user_id=alice_id,
            gate_result=gate_mid,
            cache_input={"text": "Review Q4 compliance audit checklist today", "cand_id": 1},
            source_version="v1",
            prompt="Compare candidate to note.",
        )
        assert r2.ok and r2.cache_hit is True and len(calls) == 1

        r_bob = AIOrchestrator.execute(
            feature="capture_similarity",
            prompt_template="sim_v1",
            owner_user_id=bob_id,
            gate_result=gate_mid,
            cache_input={"text": "Review Q4 compliance audit checklist today", "cand_id": 1},
            source_version="v1",
            prompt="Compare candidate to note.",
        )
        assert r_bob.ok and r_bob.cache_hit is False and len(calls) == 2

        # Mutating Alice's inbox atomically invalidates Alice's library-dependent cache, not Bob's.
        assert alice.post("/api/items", json={"raw_text": "New invoice note for Alice"}).status_code == 200
        r3 = AIOrchestrator.execute(
            feature="capture_similarity",
            prompt_template="sim_v1",
            owner_user_id=alice_id,
            gate_result=gate_mid,
            cache_input={"text": "Review Q4 compliance audit checklist today", "cand_id": 1},
            source_version="v1",
            prompt="Compare candidate to note.",
        )
        assert r3.ok and r3.cache_hit is False and len(calls) == 3

        r_bob2 = AIOrchestrator.execute(
            feature="capture_similarity",
            prompt_template="sim_v1",
            owner_user_id=bob_id,
            gate_result=gate_mid,
            cache_input={"text": "Review Q4 compliance audit checklist today", "cand_id": 1},
            source_version="v1",
            prompt="Compare candidate to note.",
        )
        assert r_bob2.ok and r_bob2.cache_hit is True and len(calls) == 3


# ---------------------------------------------------------------------------
# 2. Single-pass classification+extraction & interactive vs batch priority
# ---------------------------------------------------------------------------


def test_single_pass_classification_extraction_and_priority_queue_ordering(tmp_path, monkeypatch):
    with _orch_env(tmp_path, monkeypatch, dev_login=True) as ctx:
        c = ctx["client"]
        user = _login(c, "priority@example.com")
        uid = int(user["id"])

        text = "I promised Priya I would finalize the launch checklist by tomorrow."
        payload = {
            "primary_type": "COMMITMENT",
            "secondary_types": ["TASK"],
            "intent_summary": "Finalize launch checklist.",
            "confidence": 0.94,
            "requires_action": True,
            "requires_follow_up": True,
            "has_deadline": True,
            "reminder_intent": False,
            "explanation": "Commitment to Priya.",
            "evidence": [
                {"text": "I promised Priya", "supports": "COMMITMENT"},
                {"text": "finalize the launch checklist", "supports": "TASK"},
            ],
            "extraction": {
                "people": [{"name": "Priya", "role": "recipient", "evidence": text, "confidence": 0.95}],
                "commitments": [
                    {"description": "finalize the launch checklist", "recipient": "Priya", "evidence": text, "confidence": 0.94}
                ],
                "relationships": [
                    {
                        "relation_type": "USER_PROMISED_TO_PERSON",
                        "source_type": "user",
                        "source_label": "User",
                        "target_type": "person",
                        "target_label": "Priya",
                        "role": "finalize the launch checklist",
                        "evidence": text,
                        "basis": "explicit",
                        "status": "ACTIVE",
                        "confidence": 0.94,
                    }
                ],
            },
        }
        calls = _enable_mock_llm(ctx["llm"], monkeypatch, lambda _p, _n: json.dumps(payload))

        from app.services.jobs import (
            BATCH_PRIORITY,
            INTERACTIVE_PRIORITY,
            BackgroundJobWorker,
            JobService,
            register_job_handler,
        )

        execution_order: list[str] = []
        register_job_handler("test_batch_dummy", lambda pl, owner_id: execution_order.append("batch"))

        # Enqueue low-priority batch job FIRST, then create an interactive capture.
        JobService.enqueue(
            job_type="test_batch_dummy",
            payload={"idx": 1},
            owner_user_id=uid,
            priority=BATCH_PRIORITY,
            batch_id="batch_demo",
        )
        saved = c.post("/api/items", json={"raw_text": text})
        assert saved.status_code == 200, saved.text
        item_id = saved.json()["id"]

        jobs = JobService.list_jobs(owner_user_id=uid)
        cls_jobs = [j for j in jobs if j["job_type"] == "capture_classification"]
        assert cls_jobs and cls_jobs[0]["priority"] == INTERACTIVE_PRIORITY

        worker = BackgroundJobWorker()
        # First claimed job MUST be the interactive classification job (priority 10 < 80)!
        assert worker.process_one() is True
        assert execution_order == []
        assert len(calls) == 1

        # Second claimed job runs the waiting batch job.
        assert worker.process_one() is True
        assert execution_order == ["batch"]

        # Verify single-pass LLM call populated classification, extraction, AND relationships.
        cls_view = c.get(f"/api/items/{item_id}/classification").json()
        ext_view = c.get(f"/api/items/{item_id}/extraction").json()
        rels_view = c.get(f"/api/items/{item_id}/relationships").json()["relationships"]
        assert cls_view["primary_type"] == "COMMITMENT"
        assert any(p["name"] == "Priya" for p in ext_view["data"]["people"])
        assert any(r["target_label"] == "Priya" for r in rels_view)


# ---------------------------------------------------------------------------
# 3. Ask Decision Gate, Caching, Invalidation, & Insufficient Evidence
# ---------------------------------------------------------------------------


def test_ask_decision_gate_routes_cache_invalidation_and_clarification(tmp_path, monkeypatch):
    with _orch_env(tmp_path, monkeypatch, dev_login=True) as ctx:
        c = ctx["client"]
        _login(c, "askuser@example.com")

        # Seed a note AND a linked task cleanly.
        n1 = c.post(
            "/api/items",
            json={"raw_text": "Atlas project kickoff on Tuesday with Rahul covering Q4 budget targets."},
        ).json()
        assert c.post(f"/api/items/{n1['id']}/task", json={"text": "Send Q4 slides to Rahul"}).status_code == 200

        calls = _enable_mock_llm(
            ctx["llm"],
            monkeypatch,
            lambda p, _n: json.dumps(
                {
                    "answer": f"Atlas kickoff happened on Tuesday with Rahul and covered Q4 budget targets [Item #{n1['id']}].",
                    "confidence": "high",
                    "citation_ids": re.findall(r'"citation_id":\s*"([^"]+)"', p)[:1] or [f"item-{n1['id']}-1"],
                }
            ),
        )

        # A. Underspecified pronoun-only without context -> clarification, 0 LLM calls.
        r_pronoun = c.post("/api/ask", json={"question": "what about it?"})
        assert r_pronoun.status_code == 200
        assert len(calls) == 0

        # B. Pure task list query -> database_retrieval, 0 LLM calls.
        r_tasks = c.post("/api/ask", json={"question": "show my pending tasks"})
        assert r_tasks.status_code == 200
        assert len(calls) == 0

        # C. Unrelated topic with zero matching evidence -> clarification, 0 LLM calls.
        r_empty = c.post("/api/ask", json={"question": "What submarine did I inspect in Antarctica?"})
        assert r_empty.status_code == 200
        assert r_empty.json()["confidence"] == "insufficient"
        assert len(calls) == 0

        # D. Grounded synthesis question -> 1 LLM call, then cached hit (0 extra calls).
        r_synth1 = c.post("/api/ask", json={"question": "What happened at the Atlas project kickoff?"})
        assert r_synth1.status_code == 200, r_synth1.text
        d1 = r_synth1.json()
        assert d1["citations"] and d1["citations"][0]["item_id"] == n1["id"]
        assert d1["mode"] == "llm_grounded"
        assert len(calls) == 1

        r_synth2 = c.post("/api/ask", json={"question": "What happened at the Atlas project kickoff?"})
        assert r_synth2.status_code == 200
        d2 = r_synth2.json()
        assert d2["cache_hit"] is True
        assert d2["decision_route"] == "cache_hit"
        assert len(calls) == 1

        # E. Adding a new note atomically invalidates Ask cache -> fresh synthesis on next call.
        assert c.post("/api/items", json={"raw_text": "Atlas kickoff follow-up: finalized Q4 hiring plan."}).status_code == 200
        r_synth3 = c.post("/api/ask", json={"question": "What happened at the Atlas project kickoff?"})
        assert r_synth3.status_code == 200
        assert r_synth3.json()["cache_hit"] is False
        assert len(calls) == 2


# ---------------------------------------------------------------------------
# 4. Token Budget Compaction & Same-Length Organizer Cache Bug Fix
# ---------------------------------------------------------------------------


def test_token_budget_compaction_keeps_system_query_and_top_evidence():
    from app.services.token_budget import FeatureTokenBudget, pack_prompt_context

    budget = FeatureTokenBudget(
        feature="test_pack",
        system=60,
        query=40,
        summary=80,
        history=90,
        context=120,
        output_reserve=100,
    )
    history_turns = [{"role": "user", "text": f"Historical turn {i}: " + ("word " * 18)} for i in range(12)]
    evidence_items = [
        "PRIORITY_EVIDENCE_0: Critical fact for the answer.",
        *[f"TAIL_EVIDENCE_{i}: " + ("filler " * 25) for i in range(1, 10)],
    ]

    packed = pack_prompt_context(
        "test_pack",
        system="Be accurate and concise.",
        query="Summarize the critical fact.",
        summary="Prior summary note.",
        history_turns=history_turns,
        evidence_items=evidence_items,
        budget=budget,
    )
    assert packed.system == "Be accurate and concise."
    assert packed.query == "Summarize the critical fact."
    assert packed.estimated_input_tokens <= budget.max_input_tokens
    assert packed.budget_trimmed > 0
    assert packed.dropped_passages > 0
    assert packed.dropped_history_turns > 0
    assert any("PRIORITY_EVIDENCE_0" in line for line in packed.evidence_lines)
    # Most recent history turn must be retained over older ones.
    assert any("Historical turn 11" in line for line in packed.history_lines)


def test_organizer_topic_suggestion_cache_handles_same_length_edits(tmp_path, monkeypatch):
    with _orch_env(tmp_path, monkeypatch, dev_login=False) as ctx:
        from app import organizer

        calls = _enable_mock_llm(
            ctx["llm"],
            monkeypatch,
            lambda _p, n: json.dumps(
                {
                    "suggestions": [
                        {
                            "name": "Finance" if n == 1 else "Travel",
                            "note_ids": [1, 2, 3, 4],
                        }
                    ]
                }
            ),
        )

        # Exactly same character lengths per note! Old length-based cache would collide here.
        notes_v1 = [
            {"id": i + 1, "text": "Alpha budget checklist review " + str(i)}
            for i in range(4)
        ]
        notes_v2 = [
            {"id": i + 1, "text": "Tokyo flight booking passport " + str(i)}
            for i in range(4)
        ]
        assert sum(len(x["text"]) for x in notes_v1) == sum(len(x["text"]) for x in notes_v2)

        owner_tok = ctx["db"]._current_owner_id.set(1)
        try:
            res1 = organizer.suggest_topics_with_openai(notes_v1, existing_names=["Work"])
            res1_repeat = organizer.suggest_topics_with_openai(notes_v1, existing_names=["Work"])
            res2 = organizer.suggest_topics_with_openai(notes_v2, existing_names=["Work"])
        finally:
            ctx["db"]._current_owner_id.reset(owner_tok)

        assert res1 is not None and [s["name"] for s in res1] == ["Finance"]
        assert res1_repeat is not None and [s["name"] for s in res1_repeat] == ["Finance"]
        assert res2 is not None and [s["name"] for s in res2] == ["Travel"]
        assert len(calls) == 2


# ---------------------------------------------------------------------------
# 5. Bounded Conversation Memory & Incremental Summarisation
# ---------------------------------------------------------------------------


def test_conversation_memory_bounded_incremental_summary_and_guardrail(tmp_path, monkeypatch):
    with _orch_env(tmp_path, monkeypatch, dev_login=True) as ctx:
        c = ctx["client"]
        db = ctx["db"]
        user = _login(c, "mem@example.com")
        uid = int(user["id"])

        created = c.post("/api/chats", json={"title": "Rahul planning"})
        assert created.status_code == 200, created.text
        chat_id = created.json()["id"]

        turns = [
            ("user", "Only Rahul notes please: we decided to launch pilot in Q4."),
            ("assistant", "Found Rahul pilot decision [Item #1]."),
            ("user", "What did Nisha say about compliance last week?"),
            ("assistant", "Nisha asked to finalize SOC2 evidence."),
            ("user", "Good, I finished the vendor checklist yesterday."),
            ("assistant", "Noted the completed vendor checklist."),
            ("user", "Now list remaining blockers."),
            ("assistant", "Only one API key rotation blocker remains."),
        ]
        for role, text in turns:
            with db.SessionLocal() as s:
                msg = db.ChatMessageRecord(
                    chat_id=chat_id,
                    role=role,
                    text=text,
                    data_json=json.dumps({"citations": [{"item_id": 42}]}) if role == "assistant" else None,
                    created_at="2026-11-11T10:00:00Z",
                )
                s.add(msg)
                s.commit()

        from app.services.conversation_memory import ConversationMemoryService

        mem = ConversationMemoryService.build_context(owner_user_id=uid, chat_id=chat_id, recent_limit=4)
        assert mem["total_turns"] == 8
        assert mem["summarized_turns"] == 4
        assert len(mem["recent_turns"]) == 4
        assert "CONVERSATION_MEMORY (continuity only; verify facts against primary evidence):" in mem["summary_text"]
        assert "Rahul" in mem["structured_state"]["active_people"]
        assert mem["structured_state"]["active_filters"].get("person") == "Rahul"

        with db.SessionLocal() as s:
            summary_row = s.scalar(
                select(db.ChatSummaryRecord).where(
                    db.ChatSummaryRecord.chat_id == chat_id,
                    db.ChatSummaryRecord.owner_user_id == uid,
                )
            )
            assert summary_row is not None
            cutoff_1 = summary_row.summarized_up_to_msg_id

        # Append 2 more messages -> incremental update advances cutoff without re-reading earlier ones.
        with db.SessionLocal() as s:
            for role, text in [("user", "Focus on Rahul tasks"), ("assistant", "Checked Rahul tasks.")]:
                s.add(
                    db.ChatMessageRecord(
                        chat_id=chat_id,
                        role=role,
                        text=text,
                        created_at="2026-11-11T10:05:00Z",
                    )
                )
            s.commit()

        mem2 = ConversationMemoryService.build_context(owner_user_id=uid, chat_id=chat_id, recent_limit=4)
        assert mem2["total_turns"] == 10
        assert mem2["summarized_turns"] == 6
        with db.SessionLocal() as s:
            cutoff_2 = s.scalar(
                select(db.ChatSummaryRecord.summarized_up_to_msg_id).where(
                    db.ChatSummaryRecord.chat_id == chat_id
                )
            )
            assert cutoff_2 > cutoff_1


# ---------------------------------------------------------------------------
# 6. Per-User AI Quotas, Graceful Fallback, Cache Bypass & Multi-User Isolation
# ---------------------------------------------------------------------------


def test_per_user_quota_graceful_degradation_and_isolation(tmp_path, monkeypatch):
    with _orch_env(tmp_path, monkeypatch, dev_login=True) as ctx:
        alice = ctx["new_client"]()
        bob = ctx["new_client"]()
        _login(alice, "alice@example.com")
        _login(bob, "bob@example.com")

        alice_note = alice.post(
            "/api/items",
            json={"raw_text": "Roadmap kickoff agreed to ship search upgrades on Friday with Maya."},
        ).json()
        bob_note = bob.post(
            "/api/items",
            json={"raw_text": "Bob sprint plan agreed to deploy billing module on Monday with Dev."},
        ).json()

        def _ask_responder(prompt: str, _n: int) -> str:
            cids = re.findall(r'"citation_id":\s*"([^"]+)"', prompt)[:1]
            if "Roadmap" in prompt or "search upgrades" in prompt:
                return json.dumps(
                    {
                        "answer": "Roadmap kickoff agreed to ship search upgrades on Friday with Maya.",
                        "confidence": "high",
                        "citation_ids": cids or [f"item-{alice_note['id']}-1"],
                    }
                )
            return json.dumps(
                {
                    "answer": "Bob sprint plan deploys the billing module on Monday with Dev.",
                    "confidence": "high",
                    "citation_ids": cids or [f"item-{bob_note['id']}-1"],
                }
            )

        calls = _enable_mock_llm(ctx["llm"], monkeypatch, _ask_responder)

        # Alice configures daily_call_limit=1.
        pol_resp = alice.put("/api/ai/quota/policy", json={"enabled": True, "daily_call_limit": 1})
        assert pol_resp.status_code == 200, pol_resp.text
        assert pol_resp.json()["policy"]["daily_call_limit"] == 1

        # 1st Alice Ask uses her 1 billable call.
        a1 = alice.post("/api/ask", json={"question": "When did the roadmap kickoff agree to ship?"})
        assert a1.status_code == 200, a1.text
        assert a1.json()["mode"] == "llm_grounded"
        assert len(calls) == 1

        q_status = alice.get("/api/ai/quota").json()
        assert q_status["usage"]["daily_calls"] == 1
        assert q_status["remaining"]["daily_calls"] == 0
        assert q_status["allowed"] is False

        # Repeat exact same cached question STILL works via cache even at 0 remaining quota!
        a1_cached = alice.post("/api/ask", json={"question": "When did the roadmap kickoff agree to ship?"})
        assert a1_cached.status_code == 200
        assert a1_cached.json()["cache_hit"] is True
        assert len(calls) == 1

        # New uncached Alice Ask gracefully degrades to extractive local answer instead of failing.
        a2 = alice.post("/api/ask", json={"question": "Who is involved in shipping the search upgrades?"})
        assert a2.status_code == 200
        assert a2.json()["mode"] == "extractive_fallback"
        assert "Maya" in a2.json()["answer"] or "Friday" in a2.json()["answer"]
        assert len(calls) == 1

        # Bob's quota is isolated — Bob still gets full LLM synthesis.
        b1 = bob.post("/api/ask", json={"question": "When will Bob deploy the billing module?"})
        assert b1.status_code == 200
        assert b1.json()["mode"] == "llm_grounded"
        assert len(calls) == 2


# ---------------------------------------------------------------------------
# 7. Background Batch Processing: Skip Unchanged, Progress, Cancel, Resume, Isolation
# ---------------------------------------------------------------------------


def test_batch_processing_skip_unchanged_cancel_resume_and_isolation(tmp_path, monkeypatch):
    with _orch_env(tmp_path, monkeypatch, dev_login=True) as ctx:
        alice = ctx["new_client"]()
        bob = ctx["new_client"]()
        alice_user = _login(alice, "alice@example.com")
        alice_id = int(alice_user["id"])
        _login(bob, "bob@example.com")

        calls = _enable_mock_llm(
            ctx["llm"],
            monkeypatch,
            lambda _p, _n: json.dumps(
                {
                    "primary_type": "OTHER",
                    "secondary_types": [],
                    "intent_summary": "Captured note.",
                    "confidence": 0.88,
                    "requires_action": False,
                    "requires_follow_up": False,
                    "has_deadline": False,
                    "reminder_intent": False,
                    "explanation": "General note.",
                    "evidence": [],
                    "extraction": {},
                }
            ),
        )

        # Save 3 items for Alice; drain classification on item #1 only so it is already up-to-date.
        n1 = alice.post("/api/items", json={"raw_text": "First baseline quarterly tax receipt archived cleanly."}).json()
        from app.services.jobs import BackgroundJobWorker

        worker = BackgroundJobWorker()
        assert worker.process_one() is True
        assert len(calls) == 1

        # Save 2 more distinct items while leaving their queued jobs cancelled so batch handles them cleanly.
        n2 = alice.post("/api/items", json={"raw_text": "Second greenhouse sensor calibration check tomorrow morning."}).json()
        n3 = alice.post("/api/items", json={"raw_text": "Third submarine acoustic telemetry log review scheduled."}).json()
        with ctx["db"].SessionLocal() as s:
            for row in s.query(ctx["db"].BackgroundJobRecord).filter_by(owner_user_id=alice_id, status="pending").all():
                row.status = "cancelled"
            s.commit()

        # Start batch across [n1, n2, n3] with skip_unchanged=True -> n1 MUST be skipped!
        created = alice.post(
            "/api/ai/batches",
            json={
                "batch_type": "batch_classification_extraction",
                "item_ids": [n1["id"], n2["id"], n3["id"]],
                "skip_unchanged": True,
            },
        )
        assert created.status_code == 200, created.text
        batch = created.json()
        batch_id = batch["batch_id"]
        assert batch["total_items"] == 3
        assert batch["skipped_items"] == 1
        assert batch["processed_items"] == 1

        # Bob cannot view, cancel, or resume Alice's batch!
        assert bob.get(f"/api/ai/batches/{batch_id}").status_code == 404
        assert bob.post(f"/api/ai/batches/{batch_id}/cancel").status_code == 404
        assert bob.post(f"/api/ai/batches/{batch_id}/resume").status_code == 404

        # Process 1 batch item (n2), leaving n3 queued, then cancel batch!
        assert worker.process_one() is True
        mid = alice.get(f"/api/ai/batches/{batch_id}").json()
        assert mid["succeeded_items"] == 1
        assert mid["processed_items"] == 2

        cancelled = alice.post(f"/api/ai/batches/{batch_id}/cancel")
        assert cancelled.status_code == 200
        assert cancelled.json()["status"] == "cancelled"

        # Worker must NOT process the cancelled job for n3.
        assert worker.process_one() is False
        assert len(calls) == 2

        # Resume completes ONLY remaining n3 (does not re-run already-completed n2!).
        resumed = alice.post(f"/api/ai/batches/{batch_id}/resume")
        assert resumed.status_code == 200
        assert resumed.json()["status"] == "pending"
        assert worker.process_one() is True
        assert len(calls) == 3

        done = alice.get(f"/api/ai/batches/{batch_id}").json()
        assert done["status"] == "completed"
        assert done["succeeded_items"] == 2
        assert done["skipped_items"] == 1
        assert done["processed_items"] == 3


# ---------------------------------------------------------------------------
# 8. Engineering Console AI & Queue Metrics + Zero PII Leak Check
# ---------------------------------------------------------------------------


def test_engineering_console_ai_and_jobs_observability_no_pii(tmp_path, monkeypatch):
    with _orch_env(
        tmp_path,
        monkeypatch,
        dev_login=False,
        enable_console=True,
        console_user_ids="1,2",
    ) as ctx:
        op = ctx["client"]
        reg = op.post(
            "/api/auth/register",
            json={"email": "operator@example.com", "password": "StrongOperatorPassword123!"},
        )
        assert reg.status_code == 200, reg.text
        user = reg.json()
        uid = int(user["id"])
        monkeypatch.setenv("LIFE_INBOX_ENGINEERING_USER_IDS", str(uid))
        telemetry = ctx["telemetry"]

        sentinel = "PRIVATE_AI_PROMPT_SENTINEL_9911"
        saved = op.post(
            "/api/items",
            json={"raw_text": f"Confidential {sentinel} vendor pricing negotiation with Rahul."},
        )
        assert saved.status_code == 200
        item_id = saved.json()["id"]

        call_num = 0

        def _fake_complete(prompt: str, *args, **kwargs):
            nonlocal call_num
            call_num += 1
            if call_num == 1:
                with telemetry.provider_call("gemini", "gemini-3.8-flash", "ask_synthesis") as usage:
                    usage["input_tokens"] = 180
                    usage["output_tokens"] = 42
                    usage["cached_tokens"] = 30
                cids = re.findall(r'"citation_id":\s*"([^"]+)"', prompt)[:1]
                return json.dumps(
                    {
                        "answer": "Provider-reported grounded summary about Rahul pricing negotiation.",
                        "confidence": "high",
                        "citation_ids": cids or [f"item-{item_id}-1"],
                    }
                )
            return "Estimated-only answer when provider does not populate usage."

        monkeypatch.setattr(ctx["llm"], "available", lambda: True)
        monkeypatch.setattr(ctx["llm"], "provider", lambda: "gemini")
        monkeypatch.setattr(ctx["llm"], "model_name", lambda: "gemini-3.8-flash")
        monkeypatch.setattr(ctx["llm"], "complete", _fake_complete)

        # Call 1: provider-reported usage; Call 2 (repeat): persistent cache hit.
        r1 = op.post("/api/ask", json={"question": "What happened in the Rahul pricing negotiation?"})
        assert r1.status_code == 200
        assert r1.json()["mode"] == "llm_grounded"
        r2 = op.post("/api/ask", json={"question": "What happened in the Rahul pricing negotiation?"})
        assert r2.status_code == 200 and r2.json()["cache_hit"] is True

        # Trigger 1 estimated-token call + 1 quota fallback call.
        from app.services.ai_orchestrator import AIOrchestrator

        AIOrchestrator.execute(
            feature="topic_suggest",
            prompt_template="test_est",
            owner_user_id=uid,
            prompt="Suggest topics safely.",
        )
        op.put("/api/ai/quota/policy", json={"enabled": True, "daily_call_limit": 1})
        op.post("/api/ask", json={"question": "Tell me more details about Rahul negotiation!"})

        if telemetry._collector is not None:
            telemetry._collector.flush()

        snap_ai = op.get("/api/engineering/snapshot/ai?hours=24")
        assert snap_ai.status_code == 200, snap_ai.text
        ai_data = snap_ai.json()["data"]
        usage_stats = ai_data["usage"]

        snap_jobs = op.get("/api/engineering/snapshot/jobs")
        assert snap_jobs.status_code == 200, snap_jobs.text

        serialized = json.dumps({"ai": ai_data, "jobs": snap_jobs.json()["data"]})
        assert sentinel not in serialized
        assert "pricing negotiation" not in serialized.lower()
        assert usage_stats["cache_hit_rate"] > 0
        assert usage_stats["provider_reported_input_tokens"] > 0
        assert usage_stats["provider_reported_output_tokens"] > 0
        assert usage_stats["estimated_input_tokens"] > 0
        assert usage_stats["estimated_output_tokens"] > 0
        assert usage_stats["p50_ms"] >= 0
        assert usage_stats["p95_ms"] >= usage_stats["p50_ms"]
        assert usage_stats["p99_ms"] >= usage_stats["p95_ms"]
        assert usage_stats["quota_exceeded_count"] >= 1
        assert usage_stats["fallback_count"] >= 1
        assert len(usage_stats["top_frequent_features"]) >= 1
        assert len(usage_stats["top_expensive_features"]) >= 1

        # Verify AiUsageTelemetryRecord rows also contain zero PII sentinels.
        with ctx["db"].SessionLocal() as s:
            telem_rows = s.query(ctx["db"].AiUsageTelemetryRecord).all()
            assert telem_rows
            for row in telem_rows:
                assert sentinel not in (row.error_message or "")
                assert sentinel not in (row.feature or "")
