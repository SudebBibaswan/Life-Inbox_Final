# Enhanced Life Inbox reliability audit

## Scope and plan

This checkout is FastAPI/SQLAlchemy, not Flask. Preserve both interfaces, existing
provider settings and schema. All execution uses temporary databases, synthetic
owners and mocked paid/provider transports; never reset the personal database.

1. Map routes, models, UI handlers, providers, retrieval and workers.
2. Run the existing Python and browser-DOM suites before application changes.
3. Reproduce adversarial failures as deterministic regression tests.
4. Apply local fixes, rerun affected tests and the full suite.
5. Exercise normal and failed HTTP/UI flows in a real headless browser backed by
   a freshly migrated disposable database; record console/network failures.
6. Report verified scope, limitations and a repeatable demo.

## Feature-to-code map

| Harness | Entry points and UI | Services / persistence / safeguards |
| --- | --- | --- |
| Grounded personal context | Conversation `ask`; `/api/assistant/messages`; `assistant.js` | `assistant.py` → `retrieval/assistant_memory.py` → `answer_quality.py` / `memory_response.py`; `retrieval/documents.py`; owned items, tasks, commitments and sessions; source versions checked by `harness.citation_current` |
| Thought-to-action | Conversation `capture` / `command`; review form in Conversation/Today | `assistant_intelligence.interpret`, `assistant.propose_commitments`, provider Pydantic contracts; `harness.check_proposal`; `database.begin_assistant_exchange` / `finish_assistant_exchange`; proposed status until explicit PATCH approval |
| Independent verification | Edit/review/save/reminder/session API responses | `harness.verify_saved` / `verify_deleted`; fresh owner-scoped reads, optimistic versions and target/source checks; `note_management.py`, `daily.py`, `main.py` |
| Tools and recovery | AI settings, capture, recall, drafts, writing and planning | `assistant_ai.py`, `ai_provider.py`, `harness.provider_call`; bounded read-only retries; writes use existing services, request keys and unique constraints |
| Memory quality | Memory → Connections worth reviewing; `/api/assistant/memory-quality` | `memory_quality.suggestions`; narrow read-only duplicate/conflict suggestions with dated sources; no automatic merge or deletion |
| Today / utility | Today, daily review, plan preview/confirmation; `day_loop.js` | `memory_quality.daily_review`, `assistant_intelligence.briefing`, `daily.py`, `attention/dates.py`; stored confirmed dates, work sessions and explicit reminders |
| Provider failure / fallback | OpenAI/Gemini settings and status; local-mode notices | `assistant_ai.client` + `ai_provider.GeminiClient`; schema validation and categorized failure metadata; local capture, lexical recall and editable local plans/templates |
| Deletion / invalidation | Memory Remove; Conversation Edit/Delete; Apps reset | `note_management.py`, `personal_data.py`, `database.py` before-flush invalidation; current owner, source versions, reset data generation; validated local SQLite reset; `capture/storage.py` |
| Reminders / external effects | Apps Brevo consent/settings, Today per-session opt-in, Original task reminders | `integrations/brevo.py` durable queue, bounded backoff, uncertain acceptance state; `integrations/email_alerts.py` worker; calendar export and local mock only |
| Original Workspace | `/inbox`, `/api/items`, `/api/tasks`, `/api/search`, `/api/ask`, analysis/calendar | Existing `main.py`, `organizer.py`, `retrieval/search.py` / `ask.py`; separate legacy extractive Ask contract retained |
| Ownership / configuration | Auth middleware, signed sessions, Apps configuration | `auth.py`, `accounts.py`, `config.py`, `environment.py`; owner columns and parent ownership; Alembic revisions through `0021_personal_data_version` |

Conversation has no general-chat mode. Unsupported intents must fail validation;
Ask my memory must not become a general-knowledge chatbot. OpenAI and Gemini are
implemented; Ollama and real OAuth calendar writes are not implemented.

Requirements are mostly unpinned. Audit runtime: Python 3.13.3, FastAPI 0.162.0,
SQLAlchemy 2.1.6, Pydantic 2.14.1, OpenAI 3.37.0, HTTPX 0.28.1 / httpx2 2.16.0,
Uvicorn 0.54.0, Alembic 1.20.1 and pytest 9.1.1. Paid transports are mocked.

Baseline: 351 Python tests passed; all eight existing `*ui*.cjs` scripts passed
(22 named node:test cases plus four scenario-style smoke groups).

## Reproduced defects and repairs

| Defect | Root cause | Repair and regression evidence |
| --- | --- | --- |
| Uncited stale answer when a source was deleted during generation | Finalization discarded invalid citations before the historical-answer stale check could see them | Check existence, ownership and content version while finalizing; withhold the old answer and mark stale evidence. Regression deletes the source inside the fake generation callback. |
| Opposite saved assertions answered as one certain fact | Only multiple dates were compared; ranking picked the first assertion | Reuse Memory's narrow assertion/negation comparison and show a conflict with both sources; no automatic resolution. |
| Excluded location/person returned as a fact | Detail extraction ignored `not in` / `not with` | Ignore negated detail matches and continue to an explicitly positive alternative, or report the missing detail. |
| `Teach me …` misclassified in memory mode | The word `me` alone was treated as personal-memory context | Teaching/explanation intent no longer becomes personal simply because of the recipient pronoun; explicit possessive/saved context still counts. |
| Skipped session described as scheduled | Facet formatter returned a start time before checking record state | Completed, cancelled, dismissed, skipped and paused records are identified as inactive instead of active schedules. |
| Upload boundary escaped into a similarly named sibling directory | String-prefix path validation (`uploads-private` matched `uploads`) | Resolve paths and use path ancestry via `is_relative_to`; regression attempts traversal into a synthetic sibling. |
| Deleting one item erased another owner's shared file | Individual deletion checked item ownership but not remaining file references | Shared internal cleanup checks all remaining references before deleting bytes, used by both interfaces. It returns no other owner's data. |
| Failed proposal verification returned HTTP 200 | Broad suggestion-fallback handler swallowed the post-commit read-back HTTP error | Propagate verification failures and sanitize other finalization errors; preserve the original and tell the user it may already have been saved. |
| Malformed Gemini envelopes looked like internal failures | Nested dictionary access assumed provider envelope types | Validate body/candidates/content/parts before use; malformed responses become non-retryable validation failures. |
| Daily review placed reminders on the wrong local day | It compared timestamp date prefixes without converting offsets | Convert aware timestamps to the configured timezone; preserve date-only reminders; decline ambiguous legacy timestamps. |
| Original Workspace database errors logged private note parameters | `logger.exception` printed SQLAlchemy exception bodies and SQL parameters | Common sanitized logging keeps the operation, exception category and diagnostic ID, without exception text or SQL data. Enhanced persistence errors also cross a sanitized HTTP boundary. |
| Session citation opened the wrong record | Citation rendering selected the parent commitment whenever its ID was present | Session-specific source dialog displays the actual saved start, timezone, duration, status and first step, plus a parent-plan link. DOM and real-browser checks compare it with persisted session data. |

The initial adversarial reproductions failed in 17 parameterized checks across
these 12 defect categories. Assertions were retained. One later full run exposed
a test-isolation issue: in-process Alembic configuration had disabled the logger
being captured. That test now restores the scoped logger and still requires both
sanitized diagnostic output and absence of private parameters. Browser test fixes
added waits for asynchronous Apps controls, isolated repeated CDP variables, and
compared session times with persisted UTC values rather than assuming the browser
timezone. These were test-harness defects, not application failures.

## Coverage and status boundaries

All eight harnesses are implemented and connected to the Enhanced UI. Verification
is bounded to the executed automated cases, synthetic data and mocked external
transports. It is not a claim that every possible model response is correct.

| Harness | Verified evidence |
| --- | --- |
| Personal context / grounding | Old sources; no match; missing details; similar unrelated notes; duplicates; conflicting dates/assertions; negative statements; general-question boundary; fabricated/deleted citations; source edits and in-flight deletion; conservative misspelling/fabrication handling |
| Thought-to-action | Clear action extraction; undated `soon` clarification; suggestions distinct from open commitments; review/approval/dismissal; persisted refresh; duplicate and changed-key submissions; wishes do not become confirmed plans |
| Independent verification | Read-back failure cannot report success; writes/edits/deletes checked by owner-scoped reads; source and target version conflicts; invalid/foreign IDs; false model execution claims ignored |
| Tool execution / recovery | Bounded transient retries, non-retryable auth/quota/model/malformed errors; post-write lost-response browser retry creates one capture; transaction failure preserves state; work-session overlap/retry conflicts |
| Memory quality | Read-only suggestions with provenance; both conflict sources retained; no automatic merge/delete; bounded recent-record window disclosed |
| Today / utility | Confirmed work distinct from suggestions; source/reason links; date, timezone and invalid/DST checks; inactive sessions; reviewed plan persistence; reminder state distinct from email acceptance |
| Provider failure / fallback | OpenAI and Gemini connection/structured-parser paths; quota fallback through the real browser; timeout/network/rate/auth/model/malformed matrix; capture and local edits stay available; provider disconnect works |
| Deletion / invalidation | Individual edit/delete across both interfaces; embeddings and stale answers invalidated; shared uploads preserved; path traversal rejected; clear-activity preserves notes; scoped reset rollback, recovery, identity checks and production refusal |

The 24 requested regression themes map to `test_memory_answers.py` (grounded and
unknown answers, duplicates, modes), `test_harness.py` and
`test_harness_adversarial.py` (validation, failure, retry, stale evidence),
`test_isolation.py`, `test_note_management.py`, `test_personal_data.py`,
`test_daily_loop.py`, `test_brevo.py`, `test_ai_connection_diagnostics.py`,
`test_gemini.py`, `test_retrieval.py` and `test_api.py`. Real DOM checks live in the
eight `*ui*.cjs` scripts; browser acceptance is in `harness_browser.cjs` and
`reset_browser.cjs`.

## Files changed in this audit

* `app/assistant.py`: preserve verification errors and sanitize persistence failures.
* `app/database.py`: final citation/version checks and shared-file reference guard.
* `app/harness.py`, `app/main.py`: private-data-safe error diagnostics.
* `app/ai_provider.py`: validate malformed Gemini response envelopes.
* `app/retrieval/answer_quality.py`: negated details, inactive schedules and mode boundary.
* `app/retrieval/memory_response.py`: disclose narrow assertion conflicts with sources.
* `app/memory_quality.py`: timezone-aware daily reminder review.
* `app/capture/storage.py`: enforce true upload path containment.
* `app/note_management.py`, `app/static/note_management.js`: preserve shared uploads and explain deletion scope.
* `app/static/assistant.js`, `app/templates/assistant.html`: actual session source viewer and asset cache versions.
* `tests/test_harness_adversarial.py`: new deterministic adversarial/security matrix.
* `tests/harness_ui.cjs`: regression for session-specific source rendering.
* `tests/harness_browser.cjs`, `tests/harness_browser_server.py`: reusable isolated browser audit with mocked provider transports.
* `tests/reset_browser.cjs`: reusable disposable reset browser test.
* `docs/harness-audit.md`, `docs/ai-harness.md`: audit map, evidence and boundaries.

No migration, dependency, application route removal, account/data reset, or live
external write was needed. Earlier uncommitted repository work was preserved.

## Reproduce the checks

Final executed results:

| Command / stage | Actual result |
| --- | --- |
| Baseline full Python suite (`--basetemp=.venv-gemini/audit-baseline`) | 351 passed, 0 failed, 0 skipped |
| Initial adversarial reproduction | 9 failed as expected, exposing the first 7 defect categories |
| Additional targeted reproductions | 4 provider/verification, 2 timezone, 1 logging and 1 DOM-source check failed before their repairs |
| Focused memory/action/reminder/deletion regression run (`audit-focused`) | 134 passed, 0 failed, 0 skipped |
| Security/verification focused run (`audit-log-fix`) | 69 passed, 0 failed, 0 skipped |
| Intermediate full run | 385 passed; a subsequent security run had 385 passed / 1 failed because an earlier migration test disabled the captured logger; scoped fixture isolation repaired, assertions retained |
| Final full Python command below (`audit-verified`) | **389 passed, 0 failed, 0 skipped in 159.70 seconds** |
| All eight `*ui*.cjs` scripts below | **All passed**; 22 named node:test cases and four scenario-style smoke groups, including repaired session-source assertions |
| `node tests/harness_browser.cjs` | **Passed**, including actual SDK/adapter parsing with mocked HTTP, both provider quota recoveries, lost-response retry, session source read-back, desktop/mobile; 0 console errors, 0 failed application requests |
| `node tests/reset_browser.cjs` | **Passed**; disposable migrations, typed-confirmation backend reset, account/schema retained, fresh capture succeeds, production refused |
| `git -c core.safecrlf=false diff --check` | Passed |

Final browser evidence (ignored disposable artifacts, no real inbox data):

* `.venv-gemini/harness-audit-1792923373490/result.json`
* `.venv-gemini/harness-audit-1792923373490/today-verified.png`
* `.venv-gemini/harness-audit-1792923373490/memory-conflict.png`
* `.venv-gemini/harness-audit-1792923373490/mobile.png`
* `.venv-gemini/browser-harness-1792923164362/reset-preview.png`

No implemented harness remains failing in this tested scope. Not-tested external
capabilities and semantic limits are listed below; general chat is absent by
design in the existing application, so its optional acceptance case is not applicable.

Run from the repository root. This Windows checkout uses its working
`.venv-gemini` interpreter; the older `.venv` Python executable is unavailable.
Tests disable developer `.env` loading and use temporary SQLite databases.

```powershell
.\.venv-gemini\Scripts\python.exe -m pytest -q --tb=short -p no:cacheprovider --basetemp=.venv-gemini/audit-verified
Get-ChildItem tests -Filter '*ui*.cjs' | ForEach-Object { node $_.FullName; if ($LASTEXITCODE -ne 0) { exit $LASTEXITCODE } }
node tests/harness_browser.cjs
node tests/reset_browser.cjs
```

Use a fresh `--basetemp` suffix for another run. The DOM scripts use the existing
jsdom installation under `.venv/ui-check`; browser scripts use Node 22, Chrome,
and isolated profiles. `AUDIT_PYTHON` and `AUDIT_CHROME` can override executable
paths. Both browser scripts migrate brand-new databases and explicitly identify
their temporary data directory. Paid provider HTTP is mocked by
`harness_browser_server.py`; it refuses ordinary startup without disposable-test
opt-in. The reset browser uses no AI credentials and disables the email worker.
All helper processes are stopped after the walkthrough.

## Limits and next steps

* Live OpenAI/Gemini account access, billing and real model quality were not tested.
  Actual SDK/adapter parsing and UI integration were exercised with synthetic HTTP
  responses. No paid requests were made.
* Real Brevo inbox delivery, OAuth calendar writes and external imports were not
  tested or claimed. Queue acceptance/failure/uncertainty/retry tests mock transport;
  the browser confirms in-app session persistence and reminder setup state only.
* General chat, Ollama and real OAuth calendar writes do not exist here. Unknown
  modes fail validation. Calendar export/local mock behavior is retained.
* Relevance/negation/contradiction checks are conservative heuristics, not a general
  semantic entailment engine. Unfamiliar paraphrases and misspellings can return a
  safe no-match. Conflict comparison handles narrow statements, not arbitrary
  narratives. Expand a labeled evaluation set before loosening thresholds.
* Memory quality compares at most 200 recent captures; new embeddings are bounded
  to 64 passages per ask. Session listing/retrieval is bounded by existing limits.
* Saved drafts and proposed steps remain reviewable suggestions; they do not prove
  a real-world fact or authorize an external send. Hard-deleted items are not an
  undo feature. Historical messages/backups remain under the documented policy.
* Requirements are largely unpinned; preserve this tested environment and add a
  lockfile/CI run before upgrading SDKs. Production infrastructure and hostile
  multi-worker deployment were not penetration-tested by this local audit.

## Verified demo sequence

Use disposable notes in local mode; do not clear a personal inbox for a demo.

1. Ask about an unsaved event: one short no-match answer and no unrelated excerpts.
2. Save `My passport is in the green drawer.` Ask where it is; open its source.
3. Edit the note to `blue cabinet`, ask again, then Remove it with confirmation;
   the next question has no matching memory.
4. Save `Call Meera soon.` Review the undated suggestion, pick a date and confirm.
   Save `Buy groceries tomorrow.` and dismiss its suggestion; it stays unconfirmed.
5. In Today, preview and approve a free-window session without email opt-in.
   Refresh. Ask about the session and open its actual saved source/time.
6. Save opposite Acme invoice statements. Ask its status; inspect both sources in
   the conflict answer and Memory comparison. Both source notes remain.
7. Open Activity and Apps, inspect reminder settings, then visit `/inbox` and use
   its Enhanced Life Inbox return link.
8. For provider error and reset demonstrations, run the browser scripts above;
   they create disposable databases, simulate quota safely and preserve real data.
