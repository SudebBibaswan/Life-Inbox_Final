# Follow-through assistant: first release

The next iteration adds live AI setup, meaning-based recall, reviewed changes,
dependencies, and a clearer return experience. See
[the current experience and AI guide](assistant-experience.md). The notes below
describe the original slice; live AI now replaces local suggestions when connected
through the assistant's settings, and follow-ups can use saved context.

Life Inbox now opens a conversational workspace at `/`. The original application
remains at `/inbox`, including file/voice capture, task analysis, editing and deletion.

## Product slice

Capture a thought → preserve the original → suggest commitments → review wording
and dates → see confirmed commitments in Today → complete or prepare a follow-up.

The interface has four views:

- Conversation: saved exchanges with source links and reviewable suggestions.
- Today: due/overdue, review, waiting, upcoming, all open, and completed views.
- Memory: searchable original captures, with pagination and source viewing.
- Activity: recent exchanges and each commitment's latest state (not an audit log).

Suggestions use conservative local rules even when an API key is configured.
They detect common action phrases, waiting-for statements, and follow-ups. They
are proposals, never automatic actions. A capture generates at most eight
suggestions; the full original is retained. Complex or compound requests can
require manual wording corrections. Dates have day precision, not time precision.
Suggested dates resolve at capture time and stay fixed until explicitly edited.
All suggestions require review, including unambiguous dates. Unparseable dates
remain unset. Dates use `LIFE_INBOX_TIMEZONE` (default UTC).

Ask searches saved captures using the existing grounded retrieval path. Without
an API key it quotes matching information. With a key it may use the existing
model-backed answer path. Explicit questions such as "What needs attention
today?", "What am I waiting for?", "What is overdue?", and "Show my commitments"
use confirmed commitment records and respect user corrections. This is a bounded
assistant, not a general agent capable of executing arbitrary instructions.

## Boundaries

- Reminders appear in the open app, refreshed once a minute. There is no email,
  SMS, push notification, or background notification delivery.
- Follow-ups are editable templates for copying. Nothing is sent externally.
- No live calendar, messaging, purchasing, booking, or browser automation added.
- Assistant commitments are separate from legacy analysis-generated tasks;
  whole-inbox analysis cannot overwrite reviewed commitments.
- The existing Local Owner / Dev Login behaviour remains. Dev Login is not
  production authentication. Billing and production deployment are not included.
- No automatic access to email, contacts, messages, or a user's devices.
- Conversation shows the latest 100 exchanges. Original captures remain in Memory.
- Removing an original capture removes source links, but does not remove copies
  already saved as conversation text or commitment wording.

## Engineering plan and implementation

1. Keep the existing API and capture behaviour; add the assistant home and a link
   to the original workspace.
2. Add owner-scoped exchanges and commitments through Alembic revision
   `0013_assistant`. Persistence helpers live in `app/database.py`, request
   contracts in `app/schemas.py`, assistant routing/interpretation in
   `app/assistant.py`.
3. Persist original captures and exchanges before interpretation. Store suggestions
   separately. Request keys deduplicate retried submissions per owner.
4. Make confirmation/editing explicit. Preserve confirmed dates and corrected
   text across refreshes. Render user text through DOM text nodes.
5. Test complete journeys, original preservation after failures, retry behaviour,
   source deletion, malformed dates, and two-user isolation. Run existing tests
   and verify migrations from empty and existing databases.

## Run

From the repository root after installing requirements:

```powershell
$env:LIFE_INBOX_ALLOW_DEV_LOGIN="false"
.\.venv\Scripts\python.exe -m alembic upgrade head
.\.venv\Scripts\python.exe -m uvicorn app.main:app --reload --host 127.0.0.1 --port 8000
```

Open http://127.0.0.1:8000. No API key is necessary.

## Manual acceptance check

1. In Conversation save: "Send Meera the proposal tomorrow. Waiting for Acme to
   send assets Friday."
2. Open each suggestion, correct its wording, add context, choose an explicit
   date, and confirm. A suggestion alone must not count as due work.
3. In Today choose Waiting for and All open. Reschedule a commitment to today;
   it should appear in Today & overdue. Refresh and verify the correction stays.
4. Mark it Done; find it in Completed and reopen it.
5. Prepare follow-up, edit the template, and copy it. No message should be sent.
6. Open the source and compare the original wording to your corrected commitment.
7. In Ask my memory ask "Show my commitments"; it should show corrected wording.
   Ask a question about a saved detail; inspect the citation. Ask about something
   absent; verify the assistant does not invent evidence.
8. Search Memory. Visit `/inbox` and check existing capture and analysis features.
9. Test a narrow mobile viewport and keyboard navigation, including modal focus,
   Escape to close, labels, navigation, and errors.
10. With Dev Login enabled, sign into a second browser profile with a different
    email. Verify messages, commitments, memory, sources and drafts remain private.

Automated tests run against temporary SQLite databases, not the local inbox:

```powershell
Remove-Item Env:OPENAI_API_KEY -ErrorAction SilentlyContinue
.\.venv\Scripts\python.exe -m pytest -q --tb=short
node --check app/static/assistant.js
```
