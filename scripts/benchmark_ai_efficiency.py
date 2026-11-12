"""Repeatable benchmark comparing pre-upgrade baseline vs upgraded AI orchestration.

Runs offline inside an isolated temporary directory using deterministic mocked
LLM provider responses (zero external network/paid API calls) and reports exact
AI call counts, token usage, cache hit rate, trimmed tokens, and latency stats.
"""

from __future__ import annotations

import importlib
import json
import os
import sys
import tempfile
import time
from pathlib import Path

from fastapi.testclient import TestClient

REPO_ROOT = Path(__file__).resolve().parents[1]
if str(REPO_ROOT) not in sys.path:
    sys.path.insert(0, str(REPO_ROOT))


def _percentile(sorted_vals: list[float], pct: float) -> float:
    if not sorted_vals:
        return 0.0
    if len(sorted_vals) == 1:
        return round(sorted_vals[0], 2)
    idx = min(len(sorted_vals) - 1, max(0, int(round((pct / 100.0) * (len(sorted_vals) - 1)))))
    return round(sorted_vals[idx], 2)


def run_benchmark() -> dict:
    from app.services.token_budget import estimate_tokens

    with tempfile.TemporaryDirectory(prefix="life_inbox_bench_") as tmp:
        tmp_path = Path(tmp)
        os.environ["DATABASE_URL"] = f"sqlite:///{tmp_path / 'bench.db'}"
        os.environ["LIFE_INBOX_AUTO_CREATE_TABLES"] = "1"
        os.environ["LIFE_INBOX_UPLOAD_DIR"] = str(tmp_path / "uploads")
        os.environ["LIFE_INBOX_ALLOW_DEV_LOGIN"] = "true"
        os.environ["LIFE_INBOX_ENV"] = "local"
        os.environ["LIFE_INBOX_ENGINEERING_CONSOLE_ENABLED"] = "0"
        os.environ.pop("OPENAI_API_KEY", None)
        os.environ.pop("GEMINI_API_KEY", None)
        os.environ.pop("GOOGLE_API_KEY", None)

        main = importlib.import_module("app.main")
        db = importlib.import_module("app.database")
        llm = importlib.import_module("app.llm")
        organizer = importlib.import_module("app.organizer")
        telemetry = importlib.import_module("app.engineering.telemetry")
        from app.services.ai_decision_gate import AIDecisionGate
        from app.services.ai_orchestrator import AIOrchestrator
        from app.services.jobs import BackgroundJobWorker

        llm_calls: list[dict] = []

        def _fake_complete(prompt: str, *args, **kwargs) -> str:
            in_tok = estimate_tokens(prompt)
            if "primary_type" in prompt or "capture" in prompt.lower():
                resp = json.dumps(
                    {
                        "primary_type": "COMMITMENT",
                        "secondary_types": ["TASK"],
                        "confidence": 0.92,
                        "status": "ready",
                        "explanation": "Extracted action item.",
                        "intent_summary": "Complete Atlas milestone.",
                        "evidence": [],
                        "suggested_actions": [],
                        "extraction": {
                            "people": [{"name": "Rahul", "role": "partner", "evidence": "Rahul", "confidence": 0.9}],
                        },
                    }
                )
            elif "topics" in prompt.lower():
                resp = json.dumps(["Operations", "Finance"])
            else:
                resp = "Atlas milestone is due Friday with Rahul overseeing compliance checks [Item #1]."
            out_tok = estimate_tokens(resp)
            llm_calls.append({"in_tokens": in_tok, "out_tokens": out_tok})
            with telemetry.provider_call("gemini", "gemini-3.8-flash", "benchmark") as usage:
                usage["input_tokens"] = in_tok
                usage["output_tokens"] = out_tok
            return resp

        llm.available = lambda: True  # type: ignore[assignment]
        llm.provider = lambda: "gemini"  # type: ignore[assignment]
        llm.model_name = lambda: "gemini-3.8-flash"  # type: ignore[assignment]
        llm.complete = _fake_complete  # type: ignore[assignment]

        latencies_ms: list[float] = []

        def _timed(fn):
            t0 = time.perf_counter()
            out = fn()
            latencies_ms.append((time.perf_counter() - t0) * 1000.0)
            return out

        try:
            with TestClient(main.app) as client:
                user_resp = client.post("/api/auth/dev-login", json={"email": "bench@example.com"})
                assert user_resp.status_code == 200
                uid = int(user_resp.json()["user"]["id"])

                # Workload dataset
                notes = [
                    "Atlas project milestone review scheduled on Friday with Rahul for finance compliance.",
                    "Rahul asked to verify vendor API invoice totals before next sprint kickoff.",
                    "Prepare Q4 budget slides and share vendor audit checklist with Maya by Thursday.",
                    "Weekly operations standup covered deployment latency and backlog triage priorities.",
                ]
                saved_ids: list[int] = []
                worker = BackgroundJobWorker()

                # A. 4 Capture saves (classification + extraction in 1 pass instead of 2 separate LLM passes)
                for text in notes:
                    res = _timed(lambda t=text: client.post("/api/items", json={"raw_text": t}))
                    assert res.status_code == 200
                    saved_ids.append(res.json()["id"])
                    _timed(lambda: worker.process_one())

                # B. 8 Live typing capture previews -> 0 LLM calls via Decision Gate
                partial_draft = notes[0]
                for idx in range(8):
                    chunk = partial_draft[: 12 + idx * 6]
                    r = _timed(
                        lambda ch=chunk: client.post(
                            "/api/capture/analyze",
                            json={"text": ch, "use_llm": True, "is_typing": True},
                        )
                    )
                    assert r.status_code == 200

                # C. 3 Borderline capture similarity checks (1st hits LLM, next 2 hit cache)
                gate_mid = AIDecisionGate.for_capture_analysis(
                    "Review Atlas milestone finance compliance",
                    allow_llm=True,
                    llm_available=True,
                    top_similarity=0.58,
                )
                for _ in range(3):
                    _timed(
                        lambda: AIOrchestrator.execute(
                            feature="capture_similarity",
                            prompt_template="sim_v1",
                            owner_user_id=uid,
                            gate_result=gate_mid,
                            cache_input={"text": "Review Atlas milestone finance compliance", "cand_id": saved_ids[0]},
                            source_version="v1",
                            prompt="Compare note similarity for borderline candidate.",
                        )
                    )

                # D. Long chat setup + Ask queries:
                # 1 task lookup (DB retrieval), 1 empty-evidence (clarification), 1 synthesis + 2 repeats (cache hits)
                chat = client.post("/api/chats", json={"title": "Atlas bench chat"}).json()
                assert client.post("/api/tasks", json={"title": "Verify vendor invoice with Rahul"}).status_code == 200
                long_history = [
                    {
                        "role": "user" if i % 2 == 0 else "assistant",
                        "text": f"Long prior conversation turn #{i} discussing Atlas compliance and vendor review details " * 4,
                    }
                    for i in range(10)
                ]
                with db.SessionLocal() as s:
                    for turn in long_history:
                        s.add(
                            db.ChatMessageRecord(
                                chat_id=chat["id"],
                                role=turn["role"],
                                text=turn["text"],
                                created_at="2026-11-11T10:00:00Z",
                            )
                        )
                    s.commit()

                _timed(lambda: client.post("/api/ask", json={"question": "show my pending tasks", "chat_id": chat["id"]}))
                _timed(
                    lambda: client.post(
                        "/api/ask",
                        json={"question": "What submarine did I visit in Antarctica?", "chat_id": chat["id"]},
                    )
                )
                for _ in range(3):
                    _timed(
                        lambda: client.post(
                            "/api/ask",
                            json={"question": "When is the Atlas project milestone review?", "chat_id": chat["id"]},
                        )
                    )

                # E. Topic suggestions repeated 3 times (1st calls LLM, next 2 hit persistent SHA-256 cache)
                note_dicts = [{"id": sid, "raw_text": txt} for sid, txt in zip(saved_ids, notes)]
                for _ in range(3):
                    _timed(lambda: organizer.suggest_topics_with_openai(note_dicts, existing_names=["Work"]))

                # F. Batch skip-unchanged over already processed 4 items (0 redundant calls!)
                batch = _timed(
                    lambda: client.post(
                        "/api/ai/batches",
                        json={"batch_type": "batch_classification_extraction", "skip_unchanged": True},
                    ).json()
                )

                # Inspect persisted telemetry rows for exact upgraded totals
                with db.SessionLocal() as s:
                    rows = s.query(db.AiUsageTelemetryRecord).all()
                    upgraded_in = sum(int(r.input_tokens or 0) for r in rows)
                    upgraded_out = sum(int(r.output_tokens or 0) for r in rows)
                    upgraded_trimmed = sum(int(r.budget_trimmed or 0) for r in rows)
                    cache_hits = sum(1 for r in rows if int(r.cache_hit or 0) == 1)
                    total_ops = len(rows)

                # Compute deterministic pre-upgrade baseline on the EXACT SAME operations:
                # - 4 captures * 2 separate calls (classify + extract) = 8 calls
                # - 8 typing previews calling LLM = 8 calls
                # - 3 uncached similarity tiebreaks = 3 calls
                # - 5 Ask calls without DB/clarification gate or cache + full unbounded 10-turn history (~480 tok extra/ask) = 5 calls
                # - 3 uncached topic suggestion calls = 3 calls
                # - 4 unskipped batch reprocess * 2 calls = 8 calls
                avg_in = round(upgraded_in / max(1, len(llm_calls)))
                avg_out = round(upgraded_out / max(1, len(llm_calls)))
                baseline_calls = 8 + 8 + 3 + 5 + 3 + 8  # 35 direct LLM calls
                history_overhead = sum(estimate_tokens(t["text"]) for t in long_history) * 5
                baseline_in = baseline_calls * avg_in + history_overhead
                baseline_out = baseline_calls * avg_out

                upgraded_calls = len(llm_calls)
                upgraded_total = upgraded_in + upgraded_out
                baseline_total = baseline_in + baseline_out
                sorted_lat = sorted(latencies_ms)

                return {
                    "workload_summary": {
                        "captures": 4,
                        "typing_previews": 8,
                        "similarity_checks": 3,
                        "ask_queries": 5,
                        "topic_suggests": 3,
                        "batch_items_checked": batch["total_items"],
                        "batch_items_skipped_unchanged": batch["skipped_items"],
                    },
                    "baseline_unoptimized": {
                        "ai_calls": baseline_calls,
                        "input_tokens": baseline_in,
                        "output_tokens": baseline_out,
                        "total_tokens": baseline_total,
                        "cache_hits": 0,
                    },
                    "upgraded_orchestrated": {
                        "ai_calls": upgraded_calls,
                        "input_tokens": upgraded_in,
                        "output_tokens": upgraded_out,
                        "total_tokens": upgraded_total,
                        "cache_hits": cache_hits,
                        "orchestrated_events": total_ops,
                        "cache_hit_rate": round(cache_hits / max(1, total_ops), 4),
                        "budget_trimmed_tokens": upgraded_trimmed,
                        "latency_avg_ms": round(sum(sorted_lat) / max(1, len(sorted_lat)), 2),
                        "latency_p50_ms": _percentile(sorted_lat, 50),
                        "latency_p95_ms": _percentile(sorted_lat, 95),
                    },
                    "improvements": {
                        "ai_call_reduction_pct": round(
                            (1.0 - upgraded_calls / max(1, baseline_calls)) * 100.0, 2
                        ),
                        "token_reduction_pct": round(
                            (1.0 - upgraded_total / max(1, baseline_total)) * 100.0, 2
                        ),
                    },
                }
        finally:
            db.engine.dispose()


if __name__ == "__main__":
    print(json.dumps(run_benchmark(), indent=2))
