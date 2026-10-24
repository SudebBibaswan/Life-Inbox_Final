# Brevo reminders

Life Inbox uses FastAPI. Email Reminders opens the Brevo settings directly.
The automatic email worker uses Brevo only. Historical Gmail records and backend
compatibility helpers remain; no Gmail setup form is exposed in the Assistant.
Transport uses `requests`; `python-dotenv` loads server configuration at startup.

## Setup

Register/verify your sender and sending domain in Brevo, and ensure your account
is enabled for transactional email and has sufficient quota. Provider acceptance
does not prove inbox delivery. Follow the official guides:
https://developers.brevo.com/docs/send-a-transactional-email
https://developers.brevo.com/reference/send-transac-email

In PowerShell, in the terminal that starts the server:

```powershell
$env:BREVO_API_KEY="your-private-api-key"
$env:BREVO_SENDER_EMAIL="verified-sender@example.com"
$env:BREVO_SENDER_NAME="Life Inbox"
python -m alembic upgrade head
python -m uvicorn app.main:app --host 127.0.0.1 --port 8000
```

Alternatively, create `.env` in the repository root (copy `.env.example` only if
`.env` does not already exist), then privately fill `BREVO_API_KEY`,
`BREVO_SENDER_EMAIL` and optionally `BREVO_SENDER_NAME`. Startup loads this exact
file before importing configuration, the database or workers, regardless of the
terminal working directory. Nonempty process credentials win. Blank Brevo key,
sender or sender-name variables fall back to nonempty values in this file;
database/auth and other variables keep their existing precedence. Restart the web process and
any standalone worker after changing `.env`. A key added to a terminal affects only
processes started from that terminal. `.env.example` itself is never loaded.
Never commit keys or paste them into the browser, a coding-agent chat, or logs. If hosted,
use the deployment secret manager/environment and the existing private-login
configuration; don't expose the passwordless local owner publicly.

Open **Email reminders → Verify Brevo Configuration**. This reads `/v3/account`
and `/v3/senders` with the server key and reports missing/invalid credentials,
disabled transactional access, inactive sender, and provider/network failures
separately. No email is sent. Key presence alone is not a connection check.
**Enable Brevo reminders** repeats provider verification on the backend before it
saves anything. Invalid keys/senders and provider/network failures leave existing
preferences unchanged. A successful save does not send a message. Enter an authorized
recipient, choose the timezone and content privacy preference, and explicitly
consent before enabling. **Send Test Email** sends through Brevo and reports
acceptance only after HTTP 201 plus a message ID. Failed attempts show a safe
error code. Tests share the existing three-per-day test-attempt budget.

If the modal still reports `missing_key`, the effective server key is actually
empty. Check that the file is named `.env`, not `.env.txt`, and sits beside this
repository's `README.md`. `PYTHON_DOTENV_DISABLED=1` prevents file loading; remove
that variable or configure the process environment directly. The modal reports
file presence and disabled loading without exposing values. Do not paste keys
into the recipient field. Restart every web/worker process after changing the file.
Never start a second web server on a port already occupied by an old process.

The settings response reports whether the embedded worker thread is actually
alive. If it is disabled, run the separate worker command below; the web process
cannot detect workers running in other processes. Missing key/sender configuration
holds pending jobs without consuming send attempts; jobs catch up when restored.

## Schedule a real reminder

Use the existing **Today → Plan my next free window** form. Confirm a plan,
choose a future session time, and tick **Email me at this session time**. The
existing session/commitment records are the source of truth. The configured
recipient receives only the reminder title and explicit first step when the
content-sharing checkbox is enabled; otherwise the message is generic.

Existing tasks with `reminder_at` timestamps also participate. The existing
`POST /api/tasks/{id}/reminder` takes, for example:

```json
{"reminder_at":"2030-01-02T17:30:00+05:30"}
```

Invalid dates or timestamps without an offset are rejected. Existing date-only
reminders remain in-app: no guessed send time is assigned. Brevo does not send
a daily digest for date-only commitments.

## Worker and persistent state

The normal server starts the existing background worker. It checks about every
60 seconds; no browser is required. Keep the host awake and the server running.
All pending, still-eligible reminders are caught up after downtime, regardless
of age. Future reminders aren't sent early. Skip/cancel a session or close a task
to cancel its pending email. Moving its time cancels the old pending job and
creates a new logical reminder. Pausing email settings cancels queued work.

For deployment, supervise a dedicated worker with restart-on-failure:

```powershell
$env:LIFE_INBOX_EMAIL_WORKER_ENABLED="false"
python -m uvicorn app.main:app --host 127.0.0.1 --port 8000
# In another terminal/process with the same database and Brevo environment:
python -m app.integrations.brevo
```

The standalone worker polls every 30 seconds and handles Brevo only. Apply
migrations before starting either process. `LIFE_INBOX_EMAIL_WORKER_ENABLED`
controls only the embedded thread. Use the same database and timezone data in
every process. Atomic database claiming supports multiple Brevo workers.
The embedded worker no longer runs the legacy Gmail digest/session cycle.

Preferences and delivery jobs extend the existing `email_alert_preferences` and
`email_alert_deliveries` tables (migration `0020_brevo_delivery`). There is no
second reminder database. The worker discovers opted-in owners, then scopes
every reminder read/write to that owner. The queue stores a snapshot of explicit
reminder content and the recipient used, not unrelated notes or AI history.

States are `pending`, `processing`, `sent` (provider accepted), `failed`,
`cancelled`, and `uncertain`. A unique owner/source/time key prevents duplicate
jobs. An atomic pending-to-processing transition prevents concurrent sends.
Processing jobs older than five minutes become uncertain, not automatically
resent. Already-started requests cannot be recalled when a user cancels.

## Failures and delivery guarantees

Configuration errors leave work pending and appear in settings. Explicit HTTP
429/5xx responses and connection timeouts get at most five attempts, with delays
of 60, 120, 240, 480 seconds, honoring a larger numeric Retry-After up to one day.
HTTP 4xx errors are terminal until a user corrects the configuration and chooses
**Retry failed email** (only below the five-attempt limit). Delivery history shows
state, attempts, safe error codes, next attempt, and the accepted message ID.

Read timeouts, connection resets, malformed acceptance responses, and interrupted
workers can occur after acceptance. These become **uncertain** and are never
blindly retried. Check Brevo's transaction log before explicitly scheduling a new
reminder. The IdempotencyKey header is additional protection, not an exactly-once
guarantee. Neither API acceptance nor these safeguards prove inbox delivery.
There are no delivery webhooks in this implementation.

Automated tests mock all Brevo HTTP calls. No real email is sent by tests.
