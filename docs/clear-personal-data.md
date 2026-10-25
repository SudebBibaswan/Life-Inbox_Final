# Clear All My Data

Open **Apps → Data management → Clear All My Data** in the Enhanced Assistant.
Review counts, type `DELETE ALL MY DATA` exactly, and choose
**Permanently Delete All My Data**. Cancel and preview make no changes to records.
The Original Workspace layout and routes are unchanged.

This deletes the current owner's personal application data, not the account or
application. It requires an identified local SQLite file, an explicit
`LIFE_INBOX_ENV=local`, a local request, the existing authenticated owner (or the
documented isolated Local Owner), and a signed ten-minute confirmation bound to
that owner, database, and data version. It refuses production, beta, missing or
unknown environments, remote clients and remote databases. Migration
`0021_personal_data_version` is required; apply with `python -m alembic upgrade head`.
No reset is automatically performed by migrations or startup.

## Identify local development before starting

In the project-root `.env` beside `README.md`, set:

```dotenv
LIFE_INBOX_ENV=local
```

Start from that directory with `python -m alembic upgrade head`, then
`python -m uvicorn app.main:app --host 127.0.0.1 --port 8000`.
This is a FastAPI application served by Uvicorn. Package startup loads this
specific `.env` before configuration and database imports, even from another
working directory. Existing process variables take precedence; remove a stale
process setting or explicitly set it to the intended value. Restart after
changing configuration. `PYTHON_DOTENV_DISABLED=1` disables file loading.

Environment names are trimmed and case-normalized. Ordinary local use retains
its existing default, but reset requires an explicit `local` setting. A loopback
URL alone never enables reset. Missing, blank, invalid, beta and production
settings keep reset disabled with a specific diagnostic.

Reset checks the **active SQLAlchemy connection** using SQLite's database list,
matches that file against the configured engine URL, and validates the Life Inbox
schema against the application models. The file must be within this installation's
`data/` directory. A deliberately relocated installation may explicitly set
`LIFE_INBOX_LOCAL_DATA_DIR` to an existing absolute dedicated local data directory;
the active database must be within it. Do not set this to a drive root or the
project root. This option grants reset eligibility only; it never changes
`DATABASE_URL`, moves a database, or creates a replacement database. Relative
database URLs still follow SQLAlchemy's working-directory rules; use an absolute
URL for custom locations. SQLite URI options, memory databases, network paths,
unidentified schemas and files outside the allowed directory are refused.

The preview reports local mode, SQLite, schema identity and permitted location
without showing a private database path. Failed checks name the blocked condition;
no confirmation token or delete control is issued until all checks pass.

## Storage inventory and deletion policy

| Store/model | Reset scope |
| --- | --- |
| `inbox_items` / InboxItemRecord | All owned text, links, PDFs, image/voice captures and extraction fields |
| `assistant_exchanges` / AssistantExchangeRecord | All owned persisted messages, replies, citations and message metadata; there is no separate thread table |
| `assistant_commitments` / CommitmentRecord | All statuses, suggestions, approvals, waiting-for and follow-up items |
| `work_sessions`, `work_progress` | Owned schedules, session email opt-ins and saved progress |
| `tasks`, `task_source_items`, `calendar_action_receipts` | Owned tasks in every status, reminder dates, source links and local calendar receipts |
| `analysis_runs`, `item_insights`, `item_relations` | Owned analyses/summaries, note facts, overrides and derived relations |
| `topics`, `note_categories` | Owned default/user topics and explicit categories |
| `assistant_embeddings` | All owner-scoped embeddings, regardless of model or pagination |
| `activity_history` | Owner's persisted clear-history boundary; source events are removed too |
| `email_alert_preferences`, `email_alert_deliveries` | Recipient/consent settings, pending jobs, sent/failed/uncertain receipts and queued payloads |
| `personal_preferences` | All personalization and category-learning settings |
| Legacy `notes` table | Retained migration copies only when immutable ID/creation time can be linked to the owner's text item; unattributed or other-owner copies are preserved; the dialog counts only eligible owned copies |
| `data/uploads/` or configured local upload root | Only verified owned UUID-named files plus image thumbnails, excluding paths referenced by any other owner; unsafe paths/symlinks cause refusal |
| Process memory | Owner's browser-provided AI credentials, Gmail app password, calendar drafts/mock confirmations and typing-help request history |
| Retrieval | Lexical passage/TF-IDF structures are rebuilt from live owned records; no external vector store or persistent lexical cache exists |
| Browser | Current user's known `lifeInbox` preferences, active messages, selected plans, drafts and timers; a reload refreshes all views and notifies other tabs using the same account |

Account identity, password hashes, sign-in sessions, security rate limits, other
users' rows, shared upload paths, source files, Git, migrations, environment keys
and deployment configuration remain intact. Default empty topic labels may be
recreated by existing dashboard APIs; old user topics and note data do not return.

## Transaction, backup and recovery

The reset first takes a SQLite write transaction and checks for active email
attempts. It waits for a Gmail send's process lock and refuses unresolved
`processing`/`reserved` receipts. An already accepted email cannot be recalled.
Pending jobs and preferences are deleted atomically with source records; worker
claims and enqueue operations respect reset generations.

A private owner-only JSON export and copies of eligible upload bytes are created
under `<database-directory>/reset-backups/<random-id>/`, outside served/upload
directories. This location is shown after success. The backup contains personal
data, is not encrypted, and should be protected and managed by the operator.
Other users' content and account passwords are not included. The default backup
directory is Git-ignored. The application does not expose it through a download
route. Reset deliberately preserves these recovery backups.

If copying fails, nothing is removed. If deletion or DB commit fails, the DB
transaction rolls back and already removed files are restored. A recovery
manifest supports interrupted-process recovery on local app startup: rolled-back
operations restore only eligible owned paths; committed resets never restore
old files. A failed automatic recovery is logged without private content and
requires the operator to restore missing files from the indicated backup. The
clear request reports failure and a recovery location when immediate file
restoration fails. Never treat an HTTP failure as successful completion.

Successful reset increments the account's data version. Old in-flight requests
and commits cannot repopulate cleared records; AI/calendar session context from
the old version is inaccessible even in another worker process. New requests
use the new version normally. Confirmation tokens from the old version cannot
be replayed.

The success message is shown only after the server confirms deletion. The app
reloads My Day, retaining account access. Create a new note or session normally.
If browser storage is unavailable, the result and backup path remain in the
success dialog until navigation.

## Outside the reset's control

Previously sent emails, Brevo/provider logs, external calendar imports, downloaded
files, historical/operator backups, synchronized copies and operating-system
storage recovery are not erased. This is active application data deletion, not
secure physical erasure of SQLite pages or disk sectors. External OAuth services
are not connected by this baseline; locally held integration credentials are
disconnected, while deployment-wide API keys remain in the environment.

No real personal database or upload directory is used in reset tests.
