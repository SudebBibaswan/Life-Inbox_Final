# Entity and Information Extraction (Intelligence 02)

## Audit and implementation

Feature 1 already supplies canonical-source fingerprints, owner-scoped jobs,
bounded retries, strict classification, model selection and user overrides.
Existing capture/date modules extract document text, OCR, transcripts and task
timing. PersonalFactService stores personal predicates with contradiction flags,
not a general entity registry. Topics are the existing project-like container;
item_relations are source-note relations, not verified person identities.

This feature extends the existing `capture_classification` job and its persisted
row. New captures use one combined classification + extraction call. Explicit
extraction retries reuse current classification and make one extraction call for
all entity/fact types. No independent classifier, second queue or external service
was introduced. Original saves remain independent of AI success. Existing notes
are not mass-processed; use **Extract information** on the note.

## Storage and versioning

Migration **0034_information_extraction** adds nullable extraction JSON, source
fingerprint, version, timestamps, provider/model, status, error, anchor/timezone and
separate correction fields to capture_classifications. It also adds one indexed
`extracted_mentions` table. This is a source-mention index for owner-scoped name
lookup, not a competing note/fact store or a person-identity directory. Indexes
cover owner/kind/normalized name and parent item; per-source mention hashes prevent
duplicate inserts. Mention rows are replaced atomically with extraction, cleared
when source changes, and cascade away on deletion. Retries upsert the existing
understanding row. Source fingerprints also invalidate overridden data.

Entity name normalization ignores spacing/punctuation/case, so LifeInbox / Life
Inbox and Masters' Union / Masters Union can share label references for the same
owner. People remain unresolved mentions, including repeated first names. A
unique explicit project-name match may reference an existing user topic; default
category topics are excluded. Other normalized keys mean **same label only**,
not verified real-world identity. No person merge or new relationship detection
is performed. Contradictory extracted statements remain separate.

## Contracts and guardrails

Strict Pydantic outputs cover people, organisations, places, projects/workstreams,
products, events, dates/times, actions, commitments, decisions/reasons, alternatives,
blockers, dependencies, questions, goals, pending responses and quantities. Empty
groups are omitted from persisted output. Every record needs an exact source
quote and finite confidence. Names, people references, projects, deadlines,
quantities and units require literal support in the record's quote. Unknown
fields/types and fabricated evidence are rejected. Explanatory internal reasoning
is not requested or stored. Inferred/low-confidence records are marked uncertain.
Decision certainty and user approval are separate concepts; tentative wording
cannot be promoted to a confirmed decision. Questions remain unresolved.

Dates retain their original expression. Existing DateValidationService normalizes
them against the source timestamp and configured timezone, frozen when queued for
that version. Invalid dates have no resolved date. Ambiguous/medium-confidence
dates are proposals needing confirmation. Bare times never acquire an invented
day. Recurrences and time ranges remain expressions requiring resolution; this
feature does not expand schedules or create reminders.

Explicit timezone suffixes/ISO-time forms that the existing parser cannot fully
resolve remain expressions requiring confirmation rather than silently using the
server timezone. Daylight-saving folds/gaps are also left unconfirmed. Name
evidence permits only spacing/punctuation/case normalization, not invented identities.
For notes containing contextual updates, relative date expressions remain unresolved
unless their source date is clarified; the backend does not silently rebase an old
“tomorrow” against the latest update. Absolute dates and bare clock times retain
their normal validation behavior.

Evidence offsets refer to the **redacted source supplied to AI**, not necessarily
byte offsets in original text. The parent record ID and full source fingerprint
remain the primary provenance reference. Model confidence is not benchmark accuracy.
Schema/evidence validation reduces risk but cannot establish semantic correctness
of every paraphrase; inspect source quotes and correct suggestions when needed.

## APIs and existing workflows

All new routes use existing authentication/owner rules (foreign IDs return 404):

| Route | Purpose |
|---|---|
| GET `/api/items/{id}/extraction` | Current extraction, status, provenance and stale flag; null for unprocessed legacy notes |
| POST `/api/items/{id}/extraction` | Queue/retry; reuse classification and unchanged successful extraction |
| PATCH `/api/items/{id}/extraction` | Evidence-validated correction with current source_version; 409 on stale source, 422 on unsupported correction |
| DELETE `/api/items/{id}/extraction/correction?source_version=...` | Clear only the extraction override and reveal retained AI suggestions |
| GET `/api/entities/mentions?name=...&kind=...` | Indexed owner-scoped lookup; limit 1–100, offset, next_offset |

Canonical Library/dashboard/topic item records, search hits, Ask citations and
task sources expose extraction metadata. Existing relation responses link to
their two sources' extraction endpoints; no relation is inferred or created.
Search can match exact normalized entity labels while returning original source
passages. Organize and Ask receive bounded extracted context, explicitly labelled
as suggestions rather than independent citation evidence. Existing task approval,
topics/tags and calendar/reminder rules are unchanged. No extraction creates tasks.

## UI test matrix

One-command isolated UI: `.\.venv-gemini\Scripts\python.exe -m scripts.run_extraction_sandbox`.
Open **http://localhost:8001**, connect Gemini in Settings, choose the model you
normally use, and follow the matrix below. This uses the actual application and
Alembic-managed `.engineering-extraction-sandbox/sandbox.db`; it never points to
the personal inbox DB. Test data persists between sandbox runs. It binds only to
loopback, disables reminder delivery, and saves no API credentials. Stop with
Ctrl+C. Use localhost as printed to separate browser cookies from the usual
127.0.0.1 app. The normal app also supports the feature after migration 0034.

Use a disposable test account, connect Gemini in Settings → Privacy and AI, enable
AI and the existing job worker. Save a note → Library → open it → expand
**Understood from this note**. New captures combine both features. Older notes have
an **Extract information** button. Inspect source evidence, edit/remove an incorrect
entry, refresh to confirm persistence, edit the source to check staleness, then
retry. The browser uses real backend responses; no frontend fake extraction exists.

| Note | Check |
|---|---|
| Rahul will share the proposal with Ankit. | Two people; action and supported roles; no invented identities |
| I have a meeting at Masters Union in Gurgaon next Tuesday. | Organisation, place, event/date expression; proposed date if ambiguous |
| Finish the Life Inbox intelligence module. | Project/workstream; link only if an existing matching user topic exists |
| Prepare the presentation and send it to Rahul by Friday. | Two actions, recipient, deadline expression; no automatic tasks |
| I promised Kunal I would send the report. | Commitment, person, no invented deadline |
| We decided to use PostgreSQL because it provides better relational data management. | Explicit decision and quoted reason |
| Maybe we should use PostgreSQL instead of SQLite. | Tentative preference/suggestion; alternative, never confirmed decision |
| I cannot finish the proposal until Ankit sends research data. The vendor API is also down. | Blockers, dependency, supported responsibility, waiting status |
| Subscription or one-time pricing? I still need to figure it out. | Unresolved question and alternatives |
| The budget is ₹5 lakh for 2 workshops. | Literal quantities/units with evidence |
| Meet on 2026-11-20 at 5pm. | Date-time with timezone; compare to a bare “at 5pm” which has no implicit day |

Turn AI off: save still succeeds with extraction unavailable. Reconnect/retry and
check recovery. Use a second account to confirm foreign extraction/mentions are
not readable. Existing capture validation may reject impossible dates before save;
do not disable it just to test extraction. Unit tests cover saved invalid sources.

## Files and verification

Main implementation: schemas.py, services/classification.py, services/extraction.py,
database.py, prompts.py, main.py, retrieval/documents.py, retrieval/search.py,
retrieval/ask.py, services/search.py, organizer.py, static/app.js, static/styles.css,
migration 0034 and tests/test_information_extraction.py. Migration assertions include
the mention index. Exact test commands/results and live limitations follow below.

## Executed verification

Interpreter: existing `.venv-gemini` Python 3.13.3 (the regular .venv references a
missing 3.12 interpreter). All pytest provider calls are mocked and use temporary
databases. The main inbox database was migrated, never used for synthetic capture
testing. Browser visual testing and real Gemini semantic-quality verification are
not implied by these automated results.

| Command / check | Actual result |
|---|---|
| `python -m pytest -q --tb=short tests/test_capture_classification.py tests/test_intelligent_capture.py tests/test_llm_gemini.py -p no:cacheprovider --basetemp=.engineering-extraction-before` | 58 passed before implementation |
| `python -m pytest -q --tb=short tests/test_information_extraction.py tests/test_capture_classification.py tests/test_intelligent_capture.py tests/test_llm_gemini.py tests/test_migrations.py -p no:cacheprovider --basetemp=.engineering-extraction-focused` | 101 passed |
| `python -m pytest -q --tb=short tests/test_migrations.py tests/test_information_extraction.py -p no:cacheprovider --basetemp=.engineering-extraction-final-focused` | 43 passed, including empty/legacy upgrades |
| `python -m pytest -q --tb=short tests/test_information_extraction.py tests/test_capture_classification.py -p no:cacheprovider --basetemp=.engineering-extraction-delivery` | 80 passed after temporal guard additions (42 extraction + 38 classification) |
| Final ownership/indexed-search/correction endpoint selection | 3 passed after shared-record read optimization |
| Final temporal/DST selection | 13 passed |
| Final temporal/evidence/decision guard selection | 20 passed |
| `python -m pytest -q --tb=short tests/test_information_extraction.py -p no:cacheprovider --basetemp=.engineering-extraction-final` | 44 passed after final decision guards |
| Final anchor/date/retry/correction selection | 17 passed, including the added mixed-source relative-date test |
| `python -m pytest -q --tb=short -p no:cacheprovider --basetemp=.engineering-extraction-regression` | 455 passed, 44 failed, 13 errors (494 seconds) |
| `node --check app/static/app.js`, Python compilation, `git diff --check` | Passed |
| `python -m alembic upgrade head`, `python -m alembic current` | Applied and verified 0034_information_extraction (head) |

Remaining full-suite failing/error identities match the previous classification
baseline exactly. This is not a green overall application suite: older capture,
guardrail/isolation, spelling and timezone-sensitive product tests remain failing.
New tests cover multi-person mentions, name ambiguity, organisation normalization,
project topic matching, actions/commitments, decision certainty/reasons, alternatives,
blockers/dependencies/waiting, quantities, date/time validation, source anchors,
uncertainty, malformed output, retry/caching, edits/deletion, corrections, source
evidence, and owner isolation. These example tests check supplied model output
through real persistence/worker/API paths, not measured Gemini accuracy.

### Live test status

The actual sandbox Uvicorn app was started on localhost:8001 and migrated from an
empty database. UI HTML, synthetic capture and extraction HTTP routes returned
200. A synthetic note “Rahul will share the proposal with Ankit.” was saved there.
With no provider connected, its actual extraction status correctly returned
`unavailable`, not fabricated entities. The test runner has no environment API key;
UI-connected Gemini keys remain in their server process. Connect Gemini in this
isolated sandbox and run the matrix to verify live semantic outputs. Do not paste
API credentials into conversation or test files. Live Gemini success is still
pending; it is not claimed by the HTTP smoke check.

No new relationship-detection, Catch Me Up, My Decisions, reminders, tasks or external
actions were implemented. Source-linked extraction is available for those future
features to consume through the owner-protected contracts above.
