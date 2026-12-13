# Engineering Console: architecture inventory (2026-11-10)

## Existing system, inspected before implementation

Life Inbox is a FastAPI modular monolith. Pages are HTML with vanilla JS/CSS,
not a SPA framework. `main.py` owns HTTP entry points, `schemas.py` Pydantic
contracts, `database.py` SQLAlchemy models and persistence. Alembic owns schema
evolution. SQLite is local; deployment config requires PostgreSQL outside local.
There is one relational source of truth, no configured replica or vector database.
Signed HttpOnly sessions resolve users; password (scrypt), Google OAuth and local
passwordless dev accounts exist. Owner context scopes product data. No existing
developer role was found; console access must be a separate operator grant.

| Flow | HTTP entry | Service / persistence | Dependency / processing | Failure points |
|---|---|---|---|---|
| Authentication | `/api/auth/*` | auth.py, users | scrypt or Google OAuth; synchronous | invalid credentials, limiter, OAuth exchange, session |
| Capture text | POST `/api/items`, deprecated `/api/notes` | intelligent_capture, duplicate, idempotency, verification; inbox_items, item_updates | original saved first; analysis can be enqueued | validation, duplicate conflict, DB, verification |
| Retrieve / edit / delete | `/api/items/{item_id}`, `/api/items`, history, restore, updates | database.py; canonical items, versions, derived cleanup | owner-scoped synchronous DB | foreign/missing ID, constraint, extraction |
| Duplicate detection | `/api/items/check-duplicate`, capture | duplicate.py, similarity.py; content hash and text candidates | deterministic exact and Jaccard matching | race between checking and writing, candidate cost |
| Semantic similarity | search, relations, capture | retrieval/meaning.py, similarity.py | local TF-IDF/synonyms; optional OpenAI embeddings | corpus growth, provider fallback |
| Tasks | `/api/tasks/*`, `/api/items/{item_id}/task`, proposals | database.py, verification, task_source_items | synchronous persisted state, confirmations | invalid timing, ownership, duplicate action |
| Reminders | `/api/reminders`, task reminder routes | reminders.py; reminder_deliveries | polling thread; in-app / optional SMTP; bounded retries | SMTP, quiet hours, worker stopped |
| Classification / extraction / Organize | `/api/analyze`, capture analyze | organizer.py, intelligent_capture; analysis_runs, item_insights, tasks, relations | llm.py; Gemini/OpenAI/Claude or deterministic fallback | model validation, transient provider errors, stale source |
| Ask / assistant / Copilot | `/api/ask`, `/api/assistant`, `/api/copilot` | retrieval/ask.py, assistant.py, copilot.py, citations/approvals | grounded passages, optional model; confirmed writes | invalid citations, insufficient evidence, provider, verification |
| Search | `/api/search`, `/api/search/hybrid` | retrieval/search.py, services/search.py; owner passages + task relations | local ranking, optional ephemeral embedding rerank | DB, large corpus, embeddings fallback |
| Documents | item URL/PDF/image/voice + retry routes | capture modules; inbox_items + storage_backend | requests, pypdf, Tesseract, Pillow, Whisper/OpenAI; mostly synchronous | SSRF validation, size, extraction, storage, OCR missing |
| Jobs | `/api/jobs`, analysis background option | services/jobs.py; background_jobs | in-process polling thread; ai_analysis handler, exponential retry, dead-letter | worker crash, provider, non-atomic claim (existing risk) |
| Transactions | persistence helpers | SQLAlchemy SessionLocal / engine | commit/rollback; SQLite FK pragma | constraints, locks, contention |
| Cache | topic suggestions, model connection keys, auth limiter | process-local structures | no shared cache service | restart loss, multi-worker differences |
| Export / import | `/api/export`, `/api/import` | export_inbox / import_text_items | owner-scoped JSON/Markdown and text import | validation, DB, payload size |

Responses use declared Pydantic contracts where present; several existing routes
return untyped dictionaries. The console must expose this documentation gap,
not invent response contracts. API catalogue will be generated from actual routes
and OpenAPI, including endpoints omitted from OpenAPI.

## Existing monitoring and gaps

Request middleware logs method, raw path, elapsed time and exception text and adds
X-Request-ID. `observability.py` provides structured logs and a DB/job health probe.
`ai_usage_telemetry` records estimated tokens/prices only through AIService, while
most real features call llm.complete directly. Gemini usageMetadata is discarded.
`route_log` and `ai_payload_log` are product/owner diagnostics, not complete traffic.
No durable request history, trace tree, retention, secured engineering UI, database
timing instrumentation, configurable console SLOs or complete AI call accounting
were found. Job claim uses select then update; monitoring will not imply atomic
multi-worker execution. Capture processing is not universally a queued job.

## Implementation plan

1. Add an isolated, indexed operational event table using Alembic. A bounded queue
   and background batch writer keep telemetry failure outside product writes.
2. Default off. Grant console permission explicitly to configured user IDs with
   password/Google accounts; anonymous/local/dev identity cannot grant access.
3. Correlate full HTTP lifecycle, sampled internal spans, SQL timings and actual
   provider attempts. Never collect payloads, SQL parameters, headers or raw errors.
4. Extend HTML/CSS/JS with a separate read-only console and protected metadata APIs.
   Discover API contracts from FastAPI, aggregate retained events, explain coverage.
5. Test isolated DBs: permissions, retention, correlation, aggregation, provider
   accounting and monitoring failures. Apply migration to an empty database.

## Baseline environment

The default `.venv` is broken (missing Python312 interpreter). The alternate
`.venv-gemini` runs Python 3.13.3; CI specifies 3.12. The first runnable baseline
test fails in test_alerts.py with missing reminder alert. Full baseline results
are recorded separately during implementation; no user database is used.
