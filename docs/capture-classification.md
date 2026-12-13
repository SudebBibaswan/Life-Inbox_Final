# Intelligent Capture Classification

Intelligence Feature 02 now extends this same worker with one-call information
extraction (combined prompt v2; classification schema remains v1). See
[Entity and Information Extraction](information-extraction.md) for current
extraction contracts, indexing, UI and verification. Existing classification
results are reused for extraction-only requests.

## Inspected existing behavior

`POST /api/items` saves canonical inbox_items after deterministic duplicate/date
checks. `IntelligentCaptureService` recognizes update/duplicate/task-like routing
intent using rules; it is not a semantic taxonomy classifier. Browser afterCapture
quietly runs Organize, which classifies topics/tags and proposes tasks independently.
`llm.py` already routes to the user's Gemini model (including per-owner in-memory
keys), OpenAI or Claude. `privacy.prepare` redacts outbound text and respects the
owner's AI preference. The durable background_jobs worker has bounded retries.
Rich capture saves originals first and changes processing_status when extraction
finishes. Item history snapshots are bounded; no stable numeric source revision
exists in the ORM, so classification uses a content fingerprint as source_version.

## Small implementation plan

Add one derived classification row per canonical item and one job type in the
existing queue. Schedule after committed content changes; never call a model in
the save transaction or on keystrokes. Use controlled Pydantic categories and a
versioned single-note prompt. Validate evidence against the redacted source.
Return uncertainty/unavailable instead of inventing a fallback classification.
Cache by source fingerprint; atomically claim work and discard obsolete results.
Preserve user corrections separately. Expose metadata through canonical item,
search and citation contracts and existing Organize context. Add a small Library
label with details/correction, without changing task/reminder behavior.

## Implementation and contracts

- Migration `0033_capture_classification` adds `capture_classifications`, with
  item_id primary key and owning user FK. It stores schema/prompt version 1, source
  fingerprint, source timestamp, provider/model, result timestamp, processing
  lease, short error code and separate user correction/version/timestamp. Deleting
  the source cascades to its derived row. Existing notes are not mass-classified.
- SQLAlchemy hooks track only committed original/extracted content changes and
  attached note updates. They queue the `capture_classification` job in the existing
  background_jobs table after saving. A failure to enqueue never rolls back the note.
  No classification requests run on typing or read-only retrieval.
- The worker uses the existing owner-scoped `llm` adapter, including the configured
  Gemini model and per-owner connected key. AI preference and privacy redaction
  apply. Other configured providers retain the adapter's existing behavior. No
  key or model ID is hardcoded. Only one capture (at most 12,000 characters) enters
  the prompt; long inputs are explicitly uncertain. For images, OCR text is used,
  never the inferred image description.
- `CaptureClassificationOutput` in schemas.py validates all 14 controlled types,
  multiple distinct intents, finite confidence, bounded summaries, strict booleans
  and source-quoted evidence. Non-OTHER types require evidence. Invalid/missing
  fields, arbitrary labels or invented evidence become `failed`, not a guessed label.
  The prompt requests a brief user-facing explanation, never chain-of-thought.
- Confidence defaults: >=0.85 ready; 0.60–0.85 uncertain; below 0.60 unresolved
  OTHER with no action/deadline flags. Configure with
  `LIFE_INBOX_CLASSIFICATION_HIGH_CONFIDENCE` and
  `LIFE_INBOX_CLASSIFICATION_MIN_CONFIDENCE`. Model confidence is not accuracy.
- Retries reuse the existing queue's three-attempt backoff for transient failures
  (the provider adapter also retains its own existing bounded retries).
  Unavailable/off AI is explicit; failed parsing needs an explicit retry. A
  compare-and-set claim prevents simultaneous duplicate provider calls, and a
  five-minute lease allows crashed work to recover. A crash after a provider reply
  but before persistence may still repeat a paid call; exactly-once external calls
  are not claimed. Obsolete responses are discarded after source edits.
- User corrections remain separate and outrank subsequent model output. A changed
  source marks prior output/correction stale. Corrections require the current
  source fingerprint; stale submissions receive 409. Classification never modifies
  topics, tags, note text, task state, reminders or calendar actions.

### API additions

All routes use existing session/owner rules, return 404 for a foreign ID, and use
Pydantic response contracts in OpenAPI:

| Route | Behavior |
|---|---|
| GET `/api/items/{id}/classification` | Current metadata, or null for an existing unprocessed note |
| POST `/api/items/{id}/classification` | Queue/retry one note; reuse unchanged successful work; existing expensive-operation limiter applies |
| PATCH `/api/items/{id}/classification` | User correction: `primary_type`, optional `secondary_types`, current `source_version` |

Canonical item responses carry `classification` metadata. Search hits, Ask citations,
task source labels, dashboard item cards and Organize input can access it. Ask
treats it as metadata, not independent factual evidence. Search ranking remains
based on original/extracted passages; no classification-only precision/recall or
new taxonomy search filter is claimed. Topic assignment and task approval behavior
remain in their existing workflows. Older notes can be processed from their Library
details with **Understand capture**.

### UI and operation

Save normally. The original is persisted immediately. **Understanding…** becomes
a small meaning label in Library; successful text capture can also update its saved
status. Open the note and expand the label for explanation, evidence, model
confidence, correction, or explicit retry. The browser polls only queued/processing
captures, at most 40 times; polling does not call AI. A very slow result may need a
Library refresh after the polling window. Existing records remain unclassified until
edited or explicitly processed. AI keys connected in Settings remain process-local
as before; reconnect after restarting the server if needed.

## Manual test matrix (actual application and configured provider)

Use a disposable test account/inbox, not private personal data. Connect Gemini in
Settings → Privacy and AI using your configured model, turn AI on, and keep the
existing job worker enabled. Never paste keys into tests or this document.

| Capture | Expected meaningful label (allow justified uncertainty) |
|---|---|
| I want to learn swimming. | GOAL or ASPIRATION |
| Remind me to call Rahul tomorrow. | TASK, reminder intent; no automatic reminder from classification |
| What if I build an AI tool for doctors? | IDEA |
| We decided to use PostgreSQL. | DECISION |
| I promised Kunal I would send the report. | COMMITMENT, optionally TASK |
| The payment gateway is blocking the launch. | BLOCKER |
| The meeting went well. | OBSERVATION |
| I think the pricing is too high. | THOUGHT |
| PostgreSQL is a relational database. | INFORMATION |
| Swimming. / Rahul. / Maybe launch in March. / This could work. / Need to think about pricing. | Uncertain or unresolved; no forced actionable interpretation |

For each: save → open Library → wait for the meaning label → expand evidence →
refresh and confirm persistence. Edit a source and check the old label becomes stale
until processed. Correct one label, retry, and confirm your correction survives.
Turn AI off: new notes still save and show unavailable classification. Reconnect,
use **Understand capture**, and confirm recovery. A second test user must not read,
retry or correct the first user's IDs. Existing Organize may independently propose
tasks; classification itself must not add them.

## Files changed

Persistence/hooks: database.py; new services/classification.py and migration 0033.
Contracts/prompts: schemas.py, prompts.py. API/worker: main.py. Downstream metadata:
organizer.py, retrieval/documents.py, retrieval/ask.py, services/search.py. UI:
static/app.js and styles.css. The console queue inventory now names the new actual
job type. Verification: test_capture_classification.py, migration assertions in
test_migrations.py (now discover the actual Alembic head), and tests/conftest.py
to isolate product tests from this laptop's saved operator configuration.

## Validation status

Focused command: `.venv-gemini/Scripts/python.exe -m pytest -q --tb=short
tests/test_capture_classification.py
tests/test_assistant.py::test_task_sources_are_named_by_the_notes_first_line_and_stay_private
tests/test_system_design_upgrades.py::test_observability_request_id_and_deep_health
tests/test_intelligent_capture.py
tests/test_llm_gemini.py tests/test_migrations.py -p no:cacheprovider
--basetemp=.engineering-meaning-delivery`: **63 passed**, including 37 new classification
tests and all existing tests in the related capture/Gemini/migration suites plus
the two compatibility checks. Empty and legacy
migrations pass. `node --check app/static/app.js`, Python compilation and
`git diff --check` also pass. Local database upgraded to `0033_capture_classification`.

Final source-version check: the classification-only suite now has **38 passing
tests** (72 seconds), including exact whitespace/update-boundary fingerprints.
The additional task-source API check passed after that integration was added.
Existing console + system-design suites: **45 passed** (91 seconds).

Full repository command: `.venv-gemini/Scripts/python.exe -m pytest -q --tb=short
-p no:cacheprovider --basetemp=.engineering-meaning-regression-final`:
**413 passed, 44 failed, 13 errors** (599 seconds). The failing/error identities
match the earlier baseline plus exactly the two timezone-sensitive tests identified
below. No additional classification regression remains in that comparison. This
is not a green application-wide suite; capture expectations, guardrail/isolation
fixtures, spelling and other earlier product failures remain outside this feature.
Test interpreter: Python 3.13.3 in the existing alternate environment; the normal
.venv points to a missing Python 3.12 installation.

Automated model calls are mocked. The named example tests validate integration and
contracts using supplied model outputs; they do not establish real Gemini accuracy.
Live provider semantic testing, browser visual verification and a load benchmark
have not been performed. Follow the manual matrix for those checks. The broader
repository suite has the earlier product and date-sensitive failures listed above.

Two midnight/timezone-sensitive failures (`test_alerts_respect_the_heads_up_switch`
and `test_something_already_saved_is_found_not_saved_again`) were reproduced in an
untouched `git archive HEAD` copy with the new classification code absent. A
task-source response compatibility regression discovered by the first full run
was fixed: sources without a meaningful classification retain their old shape.
The corresponding existing regression test now passes. Product tests also
explicitly disable the laptop's persistent console setup, while console tests
enable it for their own temporary users.
