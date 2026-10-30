# Deployment guide (private beta foundation)

This milestone adds a **minimum responsible** multi-user beta foundation.
It intentionally stops before paid infra, real Google OAuth consent, or
public production deploy unless an owner explicitly authorizes those steps.

## Environments

| Env | DB | Auth | Notes |
| --- | --- | --- | --- |
| `local` (default) | SQLite | Dev login is passwordless and on unless set to false; anonymous maps to local owner | Temp DBs for agents/tests. The student quick start turns Dev Login off until a team wants separate inboxes. |
| `beta` | PostgreSQL required | Email + password (`LIFE_INBOX_AUTH_MODE=password`); dev login must be off; anonymous API calls get 401 | Signed session cookies |
| `production` | PostgreSQL required | Same as beta | Not enabled in this teaching build |

## Ownership and isolation

Every request is bound to exactly one owner by the HTTP middleware in
`app/main.py`:

- A valid signed session for an existing user binds that user.
- `LIFE_INBOX_ENV=local` with no valid session binds the Local Owner
  (`local@life-inbox.local`). Signing out in local mode returns you to it.
- Any other environment with no valid session returns 401 for every `/api/*`
  route except `/api/health` and `/api/auth/*`. Nothing falls back to Local
  Owner.

`require_owner_id()` in `app/database.py` raises when no owner is bound.
`inbox_items`, `tasks`, `topics` and `analysis_runs` carry `owner_user_id`.
Derived rows are owned through their parents: `item_insights` via `item_id`,
`item_relations` only when both items share an owner, `task_source_items` and
`calendar_action_receipts` via their task. Foreign ids behave as not found
(404). `tests/test_isolation.py` covers both directions for every feature.

## Required environment variables

```bash
LIFE_INBOX_ENV=local|beta|production
DATABASE_URL=sqlite:////tmp/life_inbox.db   # or postgresql+psycopg://...
LIFE_INBOX_UPLOAD_DIR=/data/uploads
LIFE_INBOX_SESSION_SECRET=<32+ random chars>   # required in beta/production
LIFE_INBOX_AUTH_MODE=dev|password|google_stub
LIFE_INBOX_ALLOW_DEV_LOGIN=1|0
LIFE_INBOX_TIMEZONE=UTC
LIFE_INBOX_MAX_UPLOAD_MB=5
LIFE_INBOX_CALENDAR_PROVIDER=mock|google
LIFE_INBOX_GOOGLE_CLIENT_ID=      # optional: turns on "Continue with Google"
LIFE_INBOX_GOOGLE_CLIENT_SECRET=  # optional, keep private
LIFE_INBOX_PUBLIC_URL=            # optional: https://your-domain (used for the Google redirect URI)
```

Optional: `OPENAI_API_KEY` for live organization only (never in automated tests).

## Email + password sign-in

- `POST /api/auth/register` and `POST /api/auth/login` take `email` and `password`
  (10 to 128 characters). Passwords are hashed with scrypt and a per-user salt.
  Hashes are never returned by the API.
- Wrong password and unknown email return the same 401. Registering an email
  that exists returns 409, so the sign-up form can tell someone to sign in.
- Login and registration are limited to 10 attempts per 5 minutes per client
  IP and per email, then 429 with `Retry-After`. The limiter is in memory and
  per process: if you run more than one worker or instance, move it to a shared
  store such as Redis. Behind a reverse proxy, the container starts uvicorn
  with `--proxy-headers`; only put it behind a proxy you control, and restrict
  who can reach port 8000 directly.
- Dev login cannot open a password account.
- Not built yet: password reset, email verification, and revoking a session
  before it expires (cookies last 14 days and are signed, not stored).

## Google sign-in

"Continue with Google" is built but **off until you configure it**. With no
client ID and secret, `/api/auth/google/start` returns 501 and the button shows
a short "not set up" message.

To turn it on:

1. In Google Cloud Console, create an OAuth client of type *Web application*.
2. Add this authorized redirect URI: `<your public URL>/api/auth/google/callback`
   (locally `http://127.0.0.1:8000/api/auth/google/callback`).
3. Export `LIFE_INBOX_GOOGLE_CLIENT_ID` and `LIFE_INBOX_GOOGLE_CLIENT_SECRET`
   (and `LIFE_INBOX_PUBLIC_URL` behind a proxy). Never commit them.

How it behaves:

- Standard authorization-code flow with a random `state` kept in a short-lived
  HttpOnly cookie. A callback whose state does not match is rejected.
- Only a Google-verified email can sign in. The profile is read with the access
  token; nothing else is requested (`openid email profile`).
- A Google sign-in **never merges into an existing password or dev account**
  with the same email: those emails were not verified, so someone else may have
  registered them first. The person is told to use their password instead.
- Tests mock Google. The real redirect and consent screen are untested until
  you add credentials.

## Security headers

Every response carries a Content-Security-Policy, `X-Content-Type-Options`,
`X-Frame-Options: DENY`, `Referrer-Policy` and `Permissions-Policy`. API
responses are `Cache-Control: no-store`. Outside `local`, responses also send
`Strict-Transport-Security`, so serve the app over HTTPS only. The CSP still
allows inline scripts because the page uses inline `onclick` handlers.

## Local run

```bash
export DATABASE_URL="sqlite:////tmp/life_inbox_beta.db"
export LIFE_INBOX_UPLOAD_DIR="/tmp/life_inbox_uploads"
export LIFE_INBOX_SESSION_SECRET="local-dev-secret-at-least-32-chars!!"
unset OPENAI_API_KEY
python3 -m pip install -r requirements.txt
python3 -m alembic upgrade head
python3 -m uvicorn app.main:app --host 127.0.0.1 --port 8000
```

Dev login:

```bash
curl -c cookies.txt -X POST http://127.0.0.1:8000/api/auth/dev-login \
  -H 'Content-Type: application/json' \
  -d '{"email":"you@example.com","display_name":"You"}'
```

## Container / Postgres sketch

`docker-compose.yml` boots Postgres + the app image. It is for private
evaluation only. Before any shared beta:

1. Export `LIFE_INBOX_SESSION_SECRET` and `POSTGRES_PASSWORD` in your shell.
   Compose refuses to start without them, and no secret lives in the file.
2. Keep `LIFE_INBOX_ALLOW_DEV_LOGIN=0` (startup fails in beta/production if it is on)
3. Enable Google sign-in only with your own OAuth client (see Google sign-in)
4. Mount durable upload storage and database volumes
5. Take a backup before migrations

The web container runs as a non-root user, has a health check, and only listens
on `127.0.0.1:8000` from compose. The database port is not published.

The Postgres driver (`psycopg[binary]`) is in `requirements.txt`.

## Migrations / backups / rollback

- Alembic is the only schema owner: `alembic upgrade head`
- Backup SQLite file or Postgres dump **before** upgrading
- Rollback of data-bearing revisions is disabled by design; restore from backup
- Uploads live under `LIFE_INBOX_UPLOAD_DIR` (local filesystem backend)

## Security / readiness checklist

- [ ] Session secret is unique and long
- [ ] Dev login disabled outside local
- [ ] `LIFE_INBOX_AUTH_MODE=password` and a test sign-up/sign-in works over HTTPS
- [ ] Google sign-in is off unless client ID and secret are set (`/api/auth/google/start` → 501), and the redirect URI matches
- [ ] Calendar writes still disabled
- [ ] User A cannot read, change, or infer anything from User B's data (`tests/test_isolation.py`)
- [ ] Anonymous `/api/items` returns 401 in beta
- [ ] Health endpoint reports env + warnings
- [ ] No secrets committed; uploads/DBs gitignored
- [ ] Owner approval before public DNS / paid hosting / live OAuth

## What this milestone does **not** do

- Verifying real Google sign-in end to end (needs your OAuth client)
- Password reset, email verification, server-side session revocation
- Object storage (S3) wiring
- Public internet deployment
- Purchases or paid managed services
