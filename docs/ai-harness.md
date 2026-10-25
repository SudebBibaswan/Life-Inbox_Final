# AI harness in Enhanced Life Inbox

See the [executed reliability audit](harness-audit.md) for the feature-to-code map,
adversarial defects repaired, reproducible test commands and verification limits.

The primary interface remains `/`: Conversation, Today, Memory, Activity and
Apps. The Original Workspace remains `/inbox`, with its existing routes and
contracts. The implemented providers are OpenAI and Gemini; there is no Ollama
adapter. Browser-session credentials and server credentials retain their existing
separate scopes. No new dependency, schema, scheduler or memory store is required.

## Flow and module boundaries

1. Existing owner-scoped services load current records. Enhanced recall in
   `app/retrieval/assistant_memory.py` includes original/extracted captures,
   confirmed commitments, stored Original Workspace tasks and their reminders,
   and approved work sessions. Proposed commitments are not confirmed facts.
2. `app/assistant_ai.py` retains session credentials and structured generation;
   `app/ai_provider.py` retains the Gemini adapter and server-provider selection.
   Both use `app/harness.py` for reusable recovery. Original organization, Ask,
   transcription and Enhanced embeddings use the same recovery utility.
3. Generation is read-only. `check_proposal` independently checks source quotes,
   target availability, literal names/numbers and timing support. The existing
   review form is the authority for approving, correcting or dismissing actions.
4. Existing database services perform writes. `verify_saved` reads the result
   through a fresh owner-scoped service call and compares the approved fields.
   Notes, commitment updates, work sessions, task transitions and reminder changes
   are checked. A model's success statement is never used as write evidence.

Connection probes remain one small request without retries or inbox content.
Existing calendar confirmations remain local mocks or file exports, and existing
email opt-ins remain explicit. A saved reminder/session is not proof of email
delivery, a calendar import or completion of work outside the app.

## Grounding and uncertainty

Enhanced Conversation answers pass a relevance and response-quality harness in
`app/retrieval/answer_quality.py` and `memory_response.py`. Questions are reduced
to topic anchors, explicit actions, named entities and relationships. Search uses
clean capture/record content, excluding synthetic state/date/history labels.
Actions, named entities and family relationships must match; at least two thirds
of remaining topic anchors must match. Numbers alone never qualify a record.
Embeddings rerank eligible candidates (25% of the score) and cannot admit a nearest
unrelated record. This conservative gate is covered by realistic regression tests;
it favors a clear no-match over guessing from weak semantic similarity.

The answer distinguishes no matching record from a matching record with no date,
location or person recorded. Relevant sentences are selected before extracting a
detail, so a quiz date elsewhere in the note cannot become a gaming-plan date.
Confirmed corrections outrank linked historical sources; duplicate provenance and
repeated text are collapsed. Multiple independent saved dates are disclosed rather
than silently resolved by rank. Wishes, tentative plans, past events and negations
retain their meaning. Literal weekday words are quoted as saved, not resolved to
an invented calendar date.

The default answer is one short natural sentence and one source link. A model can
phrase it only if its source ID, requested detail, supported terms, length and
absence of internal fields pass deterministic checks; otherwise the same matching
record supplies a concise local answer. Missing information and no-match outcomes
do not depend on model confidence. There is no raw-excerpt dumping fallback.
Provider failures preserve the short local answer without a verification claim.
Conversation does not render retrieval, recovery or verification diagnostics for
Ask responses; diagnostic metadata remains available through the API and Activity.
Legacy raw dumps are suppressed on read, without modifying their stored audit text.

The backend's explicit `ask` mode remains memory-only. General explanation requests
without personal-memory context get a brief boundary message. This repository has
no general-chat mode; unknown modes are rejected rather than silently treated as
capture or general AI. OpenAI/Gemini settings and Original Workspace Ask are unchanged.
The harness is not a general semantic proof system: cautious lexical/entity checks
can miss unusual paraphrases and decline otherwise valid model wording.

Missing, unsupported or ambiguous model deadlines are not accepted as dates.
Weekdays and informal phrases requiring confirmation stay undated (or retain the
existing confirmed date for an update) with a question asking for an exact date.
The user can explicitly choose the intended date in the existing review form.
The original timing text is retained. Original Workspace date handling is kept.

## Verification, ownership and retries

Outcomes have four states: `verified`, `needs_review`, `rejected`, and `failed`,
with a short reason. API success on Enhanced writes requires a separate persisted
read-back. A read-back mismatch returns an error saying the change may have been
saved and that the user should refresh before retrying.

Original messages retain their unique `(owner_user_id, request_key)` constraint.
Proposal finalization serializes owned writes and checks existing active
proposals. Approved updates compare the target version; the UI also submits an
expected version for ordinary commitment edits. Work-session confirmation keeps
its overlap/duplicate checks: repeat approval is rejected rather than duplicated.
Destructive note deletion keeps explicit confirmation and expected-version
checks. This harness does not introduce model-driven deletion or external writes.

Only read-only generation, transcription and embedding calls can retry, at most
once after a 250 ms backoff. SDK retries are disabled for the real clients. Timeout,
network, temporary unavailability and rate limits can retry; authentication,
permission, known quota/billing failures, invalid requests and malformed output
cannot. Provider-specific error codes are classified without logging original
provider messages. A generic Gemini 429 may not reveal whether it is a rate or
quota restriction; explicit quota messages are classified as quota exhaustion.
The UI names the reduced local behavior; it never describes it as equivalent AI.
Logs contain fixed operation labels, categories, attempts and diagnostic IDs,
not keys, prompt text, notes or provider request objects.

## Current memory and audit history

Content fingerprints and provider-specific embedding model keys remain in the
existing cache. Editing/deleting a capture, task, commitment or session physically
invalidates only that owner's vectors. Returning embeddings are rechecked against
current evidence before they can be saved. The next request uses local search if
rebuilding vectors fails. Current-source reads never use old vectors for changed
content.

New Enhanced citations include an owned record ID and a content version. Before
displaying an old answer, both Conversation and Activity recheck its references.
Changed/deleted evidence suppresses the old answer and asks the user to ask again;
the stored exchange remains an audit record. Older pre-harness citations can be
checked for ownership/deletion but have no historical content version, so edits
cannot be reliably detected for those old answers. Ask again to get new evidence.

Commitment details retain up to ten previous user-reviewed versions. The review
history can load previous wording into the editor, requiring another save.
Captured text notes retain up to ten previous versions in existing exchange
metadata; the note editor can load an earlier version for review. Original
Workspace edits of those captured notes use the same history. Older standalone
notes without a capture exchange do not gain a separate history store. Existing
hard deletion behavior remains permanent; independent plans and historical
messages remain under the documented note-deletion policy.

Memory's collapsed **Connections worth reviewing** compares up to 200 recent
ready captures using local text similarity and narrow assertion/negation checks.
It discloses the checked window and surfaces up to twelve possible duplicates,
related records or contradictions/changes over time, with both dated sources.
It does not infer general contradictions, merge, delete, or resolve facts.

Today's collapsed **Daily review** uses current owned commitments, confirmed task
dates, stored reminders and pending follow-ups. Each entry gives its stored reason
and links to the record/source. Suggested plans are counted separately. Model
priorities and presumed preferences do not control this review.

## Manual verification

Use disposable notes and no live API key for these checks:

1. Save “Call Meera Friday”. Review the proposed action: it has source evidence,
   a needs-review outcome and asks for an exact date. Dismiss it; no open
   commitment should appear. Save another action, choose a date, and confirm it.
2. Ask about a unique saved fact. Open its source link. Edit the source and reopen
   Conversation/Activity: the earlier answer should ask for a refresh. Ask again
   to see current evidence. Repeat with an explicitly confirmed deletion.
3. In the note editor, open **Previous saved versions**, load earlier wording,
   then cancel. Nothing should change until **Save Changes** is submitted.
4. Save “Acme invoice is paid” and “Acme invoice is not paid”. Open Memory →
   **Connections worth reviewing** and inspect both sources. Both notes remain.
5. Open Today → **Daily review**. Confirm each recommendation's reason, and
   verify that a pending suggestion does not appear as confirmed work.
6. Preview and approve a work session. Reload, then repeat approval: no duplicate
   session should be created. Inspect Activity and the saved session state.
7. Open `/inbox`: text/file capture, tasks, search, Ask, topics and attention tools
   retain their existing flows; **Enhanced Life Inbox** returns to `/`.

Automated Python tests use temporary databases and mock all providers. The UI
tests run with the existing jsdom environment; browser acceptance uses an empty
migrated database and separate headless Chrome profile. Live provider behavior and
model access still require the user's own explicit connection test.
