# OpenAI connection diagnosis

`POST /api/assistant/ai/settings` in `app/assistant.py` performs:

1. Local/same-origin authorization (`local_settings_request`).
2. Pydantic validation (`AssistantAISettings`) and explicit consent.
3. `run_in_threadpool(test_key, key, model)`.
4. `Credentials` construction, `client()` and `OpenAI(...)` initialization.
5. `responses.create(model=selected_model, input="Reply with OK.", store=False,
   max_output_tokens=1024)`, with a 25-second timeout and no automatic retries.
6. Usage accounting and response inspection.
7. Only after acceptance: `remember()`, ownership/data-version validation, an
   expiring in-memory credential record, and an HttpOnly session cookie.

No inbox records are sent in the connection probe. The tested default remains
`gpt-5-mini`; no model is silently substituted. Browser-submitted keys are not
written to `.env` or a database. A failed new probe leaves an earlier valid
credential session unchanged.

## Reproduced application defect

The former probe required nonempty `output_text`. A reasoning-only HTTP 200
response with `status=incomplete` and reason `max_output_tokens` raised
`ValueError("No test response")`. The route then caught every exception and
returned the same HTTP 400, falsely implying a connection/credential failure.

A network-free reproduction with the installed SDK confirmed this sequence.
That accepted response now connects with an explicit warning that the bounded
test produced no complete answer. The app neither retries nor silently increases
the paid probe budget. Other unusable/failed response bodies remain failures.
An API accepting a test does not guarantee every later generation will complete.

## Diagnostics

Failures return `detail` for people and `ai_error` containing the category,
stage, original provider `status_code` (null before a response), code, type,
safe message, exception class, SDK version and a diagnostic ID. Provider HTTP
statuses are preserved; network errors return 502, timeouts 504, unusable provider
responses 502 and unexpected application bugs 500.

Stages distinguish client initialization, request construction/dispatch,
response validation and credential storage. A request-stage internal exception
does not by itself prove that an HTTP request reached OpenAI. Authentication,
quota/billing, throttling, model access, permissions and invalid request parameters
are classified separately. Expected errors log metadata only. Unexpected errors
log traceback frame locations without source lines, locals, raw exception values,
SDK request objects, response bodies or authorization headers. Diagnostic IDs
join the UI response to those sanitized logs.

The previous generic response cannot identify which exception occurred in an
older request: that handler did not retain it. A fresh attempt through the app
is required to diagnose that specific incident. Never paste an API key into a
bug report; share only the displayed error/diagnostic ID.

## Verification

`tests/test_ai_connection_diagnostics.py` uses the real SDK over a mock transport
with fake credentials. No live paid API requests occur. It covers accepted
incomplete responses, success, provider HTTP error classes, network/timeouts,
before/after-request failures, secret redaction, input validation and preserving
an existing working session. The Assistant DOM smoke test exercises structured
quota feedback and retry through the actual form.
