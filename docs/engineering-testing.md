# Engineering Console verification

Test environment: existing `.venv-gemini`, Python 3.13.3. The regular `.venv`
cannot start because its Python 3.12 installation is missing. CI targets 3.12;
that interpreter was not available for this verification. Tests use isolated
temporary SQLite databases and mocked providers, not the personal inbox.

## Executed checks

```powershell
.\.venv-gemini\Scripts\python.exe -m pytest -q --tb=short tests/test_engineering_console.py tests/test_llm_gemini.py tests/test_system_design_upgrades.py tests/test_migrations.py -p no:cacheprovider --basetemp=.engineering-verified-core
```

**56 passed**. This includes 31 console tests plus existing Gemini, job/service and
migration tests. Empty-database and legacy upgrade paths reach revision 0032.
Additional checks after the last small edits: 3 targeted aggregation/access/
correlation tests passed; all 8 Gemini tests passed; JavaScript syntax checking
with `node --check app/static/engineering.js` passed; Python compilation and
`git diff --check` passed. The pre-existing `.idea/workspace.xml` edit was preserved.

Console coverage: strong-session/operator authorization, denial of anonymous/dev/
ordinary users, disabled feature, real request status and latency, correlation,
header/query/body privacy, exact percentiles/buckets, time range validation,
72-hour retention and separate audit retention, bounded buffer, broken monitoring
storage with successful note capture, route discovery and validated sample,
mocked Gemini retries/provider usage/pricing, SQL query/transaction failures,
job lifecycle, search observations, safe logs and access auditing, all section
responses and read-only APIs.

## Full repository regression

```powershell
.\.venv-gemini\Scripts\python.exe -m pytest -q --tb=short -p no:cacheprovider --basetemp=.engineering-regression-final
```

**373 passed, 42 failed, 13 errors** (279 seconds). The earlier baseline run was
338 passed, 46 failed, 13 errors. The four migration-head assertions now pass;
31 new console tests pass. Remaining failing/error test identities match the
baseline. This is not a green application-wide test suite.

Existing failures include capture/API expectations, reminder alerts, retrieval,
guardrail fixtures, spelling and isolation fixture setup (`KeyError: 'id'` while
seeding captures). An independent isolation-only run confirmed 4 passed, 1 failed,
13 setup errors. These product issues were left outside the narrowed console scope.

## Remaining verification

Browser visual/manual verification and a deployment-scale overhead/load benchmark
were not performed. Do not interpret passing isolated tests as production load
certification. Use the [setup and dashboard guide](engineering-console.md), then
check the account link, create a disposable note, observe its request, inspect
its trace, pause live updates and change the time window. Verify that an ordinary
second account receives 403 for console APIs. No live paid AI calls were made.
