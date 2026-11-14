# Competition demo: dependable intelligence

Life Inbox is a modular monolith: one FastAPI application with clear service
boundaries, one canonical relational database, and a background job queue. The
database is the source of truth; AI proposes structure but never replaces a
person's original capture.

## Evidence to show

1. **Efficiency.** Capture a note containing a commitment, people, a deadline,
   and a dependency. Explain that the decision gate avoids unnecessary model
   calls, structured extraction combines related understanding, relevant context
   is bounded, and source-versioned cache entries prevent repeated work.
2. **Stale AI output.** Save “Start with 10 customers”, run analysis, then edit
   it to “Start with 25 customers”. The prior analysis is marked stale because
   its source fingerprint no longer matches. Reanalyse to produce a result bound
   to the new source version.
3. **Atomic write.** Run
   `tests/test_system_design_upgrades.py::test_database_transactions_atomic_task_creation`.
   It proves a task and its source link commit together; a partial relationship
   is not reported as success.
4. **Truthful action.** Run
   `tests/test_system_design_upgrades.py::test_independent_action_verification`.
   It demonstrates that persisted state is checked before the system claims an
   action succeeded.
5. **Observability.** For an authorized operator, open `/engineering`. Its
   overview, traces, jobs, AI, database, errors and configuration sections use
   real collected data only; they never expose note content, prompts, secrets,
   request bodies, cookies or SQL parameters.

## Core message

> We did not only make Life Inbox intelligent. We made its intelligence
> dependable: retries are bounded, duplicate requests are idempotent, AI output
> is source-versioned, failures preserve original information, and measured
> evidence is available to authorized developers.

## Verification commands

```powershell
& .\.venv\Scripts\python.exe -m pytest tests\test_system_design_upgrades.py -q
& .\.venv\Scripts\python.exe -m pytest tests\test_guardrails_trust.py -q
& .\.venv\Scripts\python.exe -m pytest tests\test_engineering_console.py -q
```

Use deterministic/local test configuration; automated tests never call a paid
AI provider.
