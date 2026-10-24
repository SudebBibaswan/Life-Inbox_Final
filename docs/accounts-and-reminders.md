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
for sessions that survive restarts. Do not commit it. Startup loads the project-root
`.env`; existing process variables win. Restart after changing the file.

Email verification, password recovery, MFA, and a production identity/security
review are not included. This is working password authentication for the local
application, not a claim of production readiness.

## Email reminders · Brevo

Email Reminders opens the Brevo interface directly. Configure the server key and
verified sender as described in [Brevo setup](brevo-reminders.md). Gmail setup is
no longer part of the Assistant; old delivery records remain available.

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

Manually verify Brevo acceptance and inbox delivery after configuring your server key and sender. Verify the calendar
alarm after importing. Desktop/mobile visual review remains a separate manual check.
