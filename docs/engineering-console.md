# Engineering Console — essential operational view

The initial scope is intentionally small: Overview, Live Traffic, API Explorer,
Performance, Errors & Logs, Request Traces, Database, Jobs, AI Usage, and safe
configuration. Advanced incident management, job mutation controls, global
consistency scanning and infrastructure profiling are deferred.

## Enable and open

**Local shortcut:** stop the running server, then run
`.\.venv-gemini\Scripts\python.exe -m scripts.run_engineering` from the repository.
Enter the email of your existing password/Google account when prompted, sign in
with that same account in the browser, then open `/engineering`. The helper applies
migrations, enables the console for that selected account and binds only to
127.0.0.1. It saves the selected operator ID in ignored `data/engineering-local.json`
so normal local server restarts retain access; it saves no credentials. Production
ignores this file, and explicit environment variables override it. Delete this
file to revoke local setup, or explicitly set the enabled flag to `0`. Use `--configure-only`
to configure an existing server without starting a competing process. Use your normal Python
environment instead of `.venv-gemini` if available. A plain Uvicorn startup still
requires the explicit environment configuration below.

1. Apply the new schema: `python -m alembic upgrade head`.
2. Use an existing **password or Google account**. Passwordless Dev Login and Local
   Owner are never eligible. Find the account's numeric ID in your existing
   authenticated `GET /api/auth/me` response.
3. Set these in the terminal that starts the server, then restart:

```powershell
$env:LIFE_INBOX_ENGINEERING_CONSOLE_ENABLED="1"
$env:LIFE_INBOX_ENGINEERING_USER_IDS="YOUR_NUMERIC_USER_ID"
```

Comma-separate IDs for multiple operators. Sign in, open the account dropdown,
and choose **Engineering Console**. The URL is `/engineering`. Every console API
enforces the same session and operator grant. Disabled is the default. Revocation
requires removing the ID from the server environment and restarting.

## What the screens mean

| Screen | Evidence and next action |
|---|---|
| Overview | Observed requests, latency percentiles, errors, DB probe and queue snapshot. Select a finding to inspect a trace. |
| Traffic | Real HTTP requests, method/status groups and time buckets. Filter by exact route template, method or status. |
| API Explorer | Runtime FastAPI route inventory, actual OpenAPI contracts and validated schema-derived examples where possible. No requests can be executed here. |
| Performance | Average/p50/p95/p99, slow routes and evidence-based target findings. Compare database/provider timings before inferring cause. |
| Errors & Logs | HTTP failures and warning/error logger metadata. Messages and payloads are excluded; correlate exception class and code location with source. |
| Request Traces | Select a request to inspect correlated database operations and sampled internal spans. Overlapping spans must not be added as exclusive time. |
| Database | Real statement timings, query failures, current lightweight probe and supported pool counters. Transaction events are commit/rollback **requests**, not confirmed durability. |
| Jobs | Current persisted queue counts and recent retry evidence. Only actual queue jobs appear; synchronous capture is not represented as a job. |
| AI | Real provider attempts, models, features, failures, reported tokens and configured cost estimates. Missing token usage or prices remain unavailable. |
| Configuration | Retention, sampling, ingestion drops/failures and current-process values. No credentials or operator list is returned. |

Global controls select 15 minutes through 72 hours or a custom retained range.
Live polls every 10 seconds; pause for historical inspection. Chart timestamps
are UTC, date controls use local time. Empty periods mean no observations, not
zero traffic. No uptime is inferred.

Scrolling an already-loaded page does not necessarily make an HTTP request.
Opening product views, refreshing the inbox, searching and saving generate
observable activity. Collection starts on the next request even when local console
setup is enabled after the server has already started. Check Configuration for
collector writes, drops and ingestion failures if the graphs remain empty.

## Architecture, privacy and retention

An outer ASGI collector correlates requests with generated request/trace IDs.
Database engine hooks and existing service decorators add numeric timings and
operational classifications. Gemini attempts and OpenAI/Claude adapter calls add
actual provider metadata. A bounded 4,096-event buffer feeds a daemon writer in
batches of at most 256. Missing/broken telemetry storage drops events and increments
collector failure counters without failing product requests. No external service
is introduced. The isolated `engineering_events` table is created by migration
0032, never by production `create_all`.

Raw operational records retain at least 72 hours. The writer performs indexed,
bounded cleanup approximately every minute; it deletes only telemetry. Access
audit records have a separate default 30-day policy, although the current UI only
queries the configured operational window. Authorized operators are audited with
a keyed pseudonym. No note/document content, request/query bodies, headers,
cookies, client IPs, SQL text/parameters, raw prompts or exception messages are
stored. System-wide access is intentional and restricted to operators.

The console reads at most 20,000 recent matching events for each snapshot and
reports truncation. Metrics are exact for that collected cohort, not estimates
of unseen traffic. Tables show the newest 100 observations. The events API is
paginated. DB write contention and disk growth still depend on traffic; the
buffer is bounded but retained disk use is not a fixed byte budget. Buffered
events may be lost on abrupt process exit; collector counters reset on restart
and are per worker. A full OpenTelemetry exporter is not included.

## Configuration

| Environment variable | Default / meaning |
|---|---|
| `LIFE_INBOX_ENGINEERING_CONSOLE_ENABLED` | `0` |
| `LIFE_INBOX_ENGINEERING_USER_IDS` | empty; explicit operator permission |
| `LIFE_INBOX_ENGINEERING_RETENTION_HOURS` | `72`, minimum 72 |
| `LIFE_INBOX_ENGINEERING_AUDIT_HOURS` | `720`, minimum operational retention |
| `LIFE_INBOX_ENGINEERING_TRACE_SAMPLE` | `0.25`, sampled internal spans; HTTP metadata collected for all observed requests |
| `LIFE_INBOX_ENGINEERING_LATENCY_TARGET_MS` | `500`, configurable target, not a guarantee |
| `LIFE_INBOX_ENGINEERING_SUCCESS_TARGET` | `0.995`, observed responses below HTTP 400 |
| `LIFE_INBOX_ENGINEERING_PRICING_JSON` | empty; no guessed rates |

Pricing format (values below are illustrative configuration, **not market prices**):

```json
{"version":"operator-reviewed-YYYY-MM-DD","models":{"YOUR_MODEL":{"input_per_million":1.0,"output_per_million":2.0,"cached_input_per_million":0.5}}}
```

Amounts are USD per million tokens. Estimates cover only calls with known usage
and configured model rates, not provider bills. Existing product AIService usage
records predate this console and use estimated tokens; the console deliberately
does not merge them with new provider-reported usage. SDK-internal attempts are
not observable. Voice and vision adapters are documented as a coverage limitation
unless instrumented separately.

## Console API

All require enabled flag + signed password/Google session + operator ID grant.
Errors: 401 absent identity, 403 missing permission, 404 disabled, 422 invalid
filter/range, 503 unavailable telemetry storage. Responses are not cached.

| GET endpoint | Purpose |
|---|---|
| `/api/engineering/catalogue` | All actual route methods and shared OpenAPI schemas, including console APIs |
| `/api/engineering/snapshot/{section}` | Summary, time series, grouped statistics, newest evidence and explicit coverage |
| `/api/engineering/events` | Paginated operational events for investigation |

Snapshot filters: `hours` (default 72), UTC Unix `start`/`end`, `bucket_minutes`
(1/5/15/60), `route`, `method`, `status_code`. Events additionally support `kind`,
`trace_id`, `status`, `component`, `offset` (0–100000) and `limit` (1–200).
`next_offset` is null on the last page. Exact contracts live in FastAPI's generated
OpenAPI and the console API Explorer, avoiding a second handwritten specification.

## Investigation quick guide

- **High latency:** filter the slow route, select its slowest observed request,
  compare SQL and AI durations. Missing spans mean sampling, not instantaneous work.
- **Errors / Gemini outage:** filter status, inspect error classes and affected
  traces, then AI provider attempts/rate-limit flags. Check configuration and
  provider availability outside the console; no raw private prompt inspection.
- **Queue backlog:** inspect current pending/processing/dead-letter counts and
  timestamps. Check worker and provider failures before using existing owner job
  retry routes. Existing queue claiming is not proven atomic across workers.
- **Database bottleneck:** compare statement durations and query failures with
  API latency. Rollbacks after read-only connections close are normal. Lock waits,
  index usage, deadlock statistics and confirmed commit latency are unavailable.
- **Duplicate writes / stale output:** inspect duplicate/idempotency/verification
  spans in request traces. Product fingerprints and source references exist; no
  global continuous consistency scan or universal optimistic lock is claimed.
- **Search failures:** inspect `/api/search` request errors and search service
  spans. Local retrieval has no persistent vector index; no accuracy score is inferred.
- **Resource saturation:** inspect ingestion drops/buffer depth and current process
  thread count. CPU seconds are cumulative, not utilization. Memory/host utilization,
  backups and restore verification require deployment-level tools.

See [architecture inventory](engineering-audit.md) for existing flows and gaps.
