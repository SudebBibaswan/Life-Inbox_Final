# Plan, start, and return

Open **Today → Plan my next free window**. The new loop uses confirmed assistant
commitments. Suggestions still need review first; the original workspace's legacy
tasks are separate. With no commitments, capture “Prepare my assignment tomorrow”
in Conversation, then review and confirm the suggestion in Today.

1. Set the date, start time, timezone, minutes available, and energy level. Add
   context if helpful. These fields describe one free window, not your whole day.
2. Review up to three proposed sessions. Edit the first step and duration, add a
   link to your material, deselect work you do not want, and approve.
3. Use **Start this step**. The session stays available across reloads. Open your
   saved material or original thought from the same card.
4. Use **Save where I stopped** to record what you finished and exactly what to do
   next. This pauses the session. The next plan uses your saved next step ahead of
   generated wording. You can also resume the paused session directly.
5. If the time slips, choose **Move / shorten session** or **Skip session**. Neither
   changes the commitment's deadline or marks it complete. Completing the whole
   plan has a separate confirmation. Existing Today completion/reopen remains.

## How suggestions work

Without a key, deterministic rules put dated work first, then use simple editable
steps for writing, presentations and study (or a generic first action). Low energy
defaults to ten-minute starts, steady to 25, high to 40. The app leaves five-minute
gaps, stays inside your available window and never schedules more than three
sessions. It does not estimate how long the whole task will take. Waiting, blocked,
completed, and already-scheduled commitments are excluded.

With a connected AI key, your context and up to ten eligible commitments can be
used to suggest more specific steps. AI does not control session times, invent
tasks, or alter deadlines. Invalid IDs/steps and provider failures fall back to
local suggestions. Local mode does not interpret free-form context. Neither mode
reads your calendar or detects busy time: enter a window you actually have.

Confirmation rechecks ownership, readiness, capacity and overlaps atomically.
Duplicate approvals conflict instead of creating another copy. Session changes
check the version you reviewed, and stale changes are rejected. This local design
serializes session changes within one server process; it is not a distributed
scheduler. Resume notes, links, and approved sessions are owner-scoped SQLite data.
Nothing is stored in browser localStorage beyond the existing display preference.

## Reminders with clear delivery limits

Every approved session appears in-app. No new browser permission is requested.

- **Optional Gmail:** tick the email checkbox for that session before approval.
  Connect Gmail in Apps too. Connecting alone does not opt sessions in. The worker
  checks each minute, sends during 08:00–20:00 in your Gmail settings timezone, and
  only attempts a session within 15 minutes of its approved start. Paused, active,
  skipped, completed and newly blocked work does not trigger a session email.
  Three attempts per owner/day is shared across sessions, the digest and tests.
  Gmail's title/privacy option controls whether title, next step and resource link
  are included; otherwise session emails stay generic. No AI call is made to send.
- **Calendar:** download the alarm file from an approved session and import it.
  It uses the session's actual start and duration, not the task deadline. The file
  includes its title, next step and saved link. Check notification settings in your
  calendar. Exporting performs no account write; subsequent changes do not sync.

The local server must stay awake and online for Gmail. App passwords are forgotten
on sign-out/restart. The emailed localhost link works on the host computer only.
Emails open the app for Start/Move actions; they never mutate data through links.
No SMS, paid messaging integration, automatic calendar write or guaranteed inbox
delivery is added. See [account and reminder setup](accounts-and-reminders.md).

## Verification

`python -m pytest -q --tb=short` covers isolated databases, mock AI/SMTP, owner
isolation, capacity, rollback, conflict/retry, resume persistence, timezones/DST,
calendar content and reminder opt-in/privacy/timing.

`node tests/day_loop_ui_smoke.cjs` and `node tests/assistant_ui_smoke.cjs` exercise
the DOM with mocked APIs, not an actual browser. They need the existing optional
jsdom installation under `.venv/ui-check`. Actual visual/browser QA is still needed.

For a manual check, confirm two commitments, preview a 30-minute low-energy window,
approve, start one, save a next step and link, then refresh. Verify the note remains.
Move that session and check the deadline has not changed. Only test Gmail after
explicitly opting a session in and connecting your own app password in the UI.
