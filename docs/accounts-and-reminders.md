# Accounts, free reminders, and Apps

## Run the private-account version

From the repository root, after installing requirements:

```powershell
$env:LIFE_INBOX_REQUIRE_LOGIN="true"
$env:LIFE_INBOX_ALLOW_DEV_LOGIN="false"
.\.venv\Scripts\python.exe -m alembic upgrade head
.\.venv\Scripts\python.exe -m uvicorn app.main:app --host 127.0.0.1 --port 8000
```

Open http://127.0.0.1:8000 and create an account. Passwords need 12–128 characters.
Without `LIFE_INBOX_REQUIRE_LOGIN=true`, the original anonymous Local Owner mode
remains available for compatibility. It does not give anonymous visitors access
to password accounts. New accounts start with a separate inbox; old Local Owner
and Dev Login records are preserved and are not reassigned to a new account.

An existing identity cannot be claimed through registration. Dev Login cannot
access a password account and is disabled when login is required. Passwords are
salted scrypt hashes (32 MiB, r=8, p=3), not plaintext. Sign-out revokes existing
password-account sessions and forgets connected AI/Gmail credentials. Cookies are
HttpOnly; cross-origin changes are rejected. Account attempts are rate-limited
in this local process. See [OWASP's password guidance](https://cheatsheetseries.owasp.org/cheatsheets/Password_Storage_Cheat_Sheet.html).

With no environment session secret, a private random key is generated in memory;
restart signs users out. Set a private `LIFE_INBOX_SESSION_SECRET` in the environment
for sessions that survive restarts. Do not commit it. The process does not load `.env`.

Email verification, password recovery, MFA, and a production identity/security
review are not included. This is working password authentication for the local
application, not a claim of production readiness.

## Free Gmail reminders

Approved work sessions can now request their own email reminder in Today. They
share the three-attempt cap with the digest and tests. Title opt-in also permits
next steps and resource links in session emails. See [the daily loop](daily-loop.md)
for timing, consent, privacy, and calendar export behavior.

This uses an existing **personal Gmail account**, not a paid messaging provider.
The app only emails that same Gmail address, so it cannot send to arbitrary people.
No AI call is needed. SMS was not added: the checked Twilio offering is a limited
[trial](https://www.twilio.com/docs/usage/trials), not an ongoing zero-cost service.

1. Open **Apps → Manage email reminders**, or the envelope in the top bar.
2. Enable 2-Step Verification in your Google account if necessary, then create a
   dedicated [Google app password](https://support.google.com/accounts/answer/185833).
   Some managed/Advanced Protection accounts cannot create app passwords.
3. Enter your Gmail address and the dedicated app password in the app. Never use
   your normal Gmail password, paste credentials into chat, or put them in code.
4. Choose your timezone and daily hour (08:00–19:00). Optionally include task titles;
   the privacy default sends counts only.
5. Confirm permission and connect. This verifies SMTP login but sends no email yet.
6. Choose **Send a test email to myself**. This is an explicit external send. Check
   Inbox and Spam. SMTP acceptance is not proof of delivery.
7. Confirm a plan due today. The scheduler checks every minute. At or after the
   chosen hour, before 20:00 local time, it attempts one daily digest if confirmed
   plans are due today or overdue. Proposed/completed plans do not trigger it.

The computer must be awake, online, and running Uvicorn. The browser can be closed.
There is no always-on hosting, wake-from-sleep service, or delivery when this local
server is stopped. A missed check can run later the same day within the sending
window. This is a daily check-in, not a per-minute alarm.

There is a hard limit of **three sending attempts per owner per local calendar day**,
including tests and failures. A digest is attempted at most once per day. The quota
and duplicate keys are stored in SQLite and survive restart. An uncertain SMTP
outcome is not automatically retried, because Gmail may already have accepted it.
Use the recent-attempt history to inspect `reserved`, `accepted`, or `uncertain`.
No guarantee of exactly-once inbox delivery is made.

Only preferences, email address, and attempt state are saved. The app password stays
in server memory until pause, sign-in/sign-out, or restart. Reconnect after restart.
**Pause & forget app password** stops future sends. You can also revoke the dedicated
app password in Google. Setup is restricted to local mode and loopback connections.
Gmail has its own [sending limits and anti-abuse rules](https://support.google.com/mail/answer/22839).
The app's small cap does not override those limits or guarantee deliverability.

The background worker enumerates connected owner IDs from memory, then binds each
owner before reading their preferences and commitments. It does not query inboxes
globally. This design supports a single local server process; do not run multiple
workers as a production queue replacement.

## Calendar reminders when the laptop is off

Open **Apps → Prepare a calendar reminder** or **Calendar reminder** on a confirmed,
dated plan. Choose a time, timezone, and alarm. Review the preview, download the
`.ics` file, and import it into your calendar. The file contains the plan title and
context, not your entire inbox.

The export includes a standard `VALARM`, but a calendar can ignore/override imported
alarms. Check the imported event, timezone, notification permission, and reminder
settings on your phone. See [Google Calendar import instructions](https://support.google.com/calendar/answer/37118)
and the [iCalendar standard](https://www.rfc-editor.org/rfc/rfc5545.html).

After import, your calendar owns its notifications independently of this local
server. This is **file export, not live sync or OAuth access**. Changes in Life Inbox
do not update imported events. Repeated imports may create duplicates depending on
the calendar. No Google/Apple/Outlook account is automatically modified by this app.

## Verification

```powershell
Remove-Item Env:OPENAI_API_KEY -ErrorAction SilentlyContinue
.\.venv\Scripts\python.exe -m pytest -q --tb=short
node tests/assistant_ui_smoke.cjs
```

SMTP is mocked in tests. Tests cover timing, quiet hours, daily caps, retry/duplicate
suppression, restart/reconnect, paused sends, private accounts, session revocation,
two-user isolation, calendar ownership, text escaping, and alarm output. No real
mail was sent and no paid service was called during automated verification.

Manually verify Gmail delivery after connecting your own account. Verify the calendar
alarm after importing. Desktop/mobile visual review remains a separate manual check.
