# P0 test reliability and real-database tests

Date: 2026-12-13. Work package: RELIABILITY-CI. Nothing was committed, pushed or deployed.

## 1. Timing flake (`tests/test_extend_trial.py`): fixed

`NOW` was read when the module was imported (pytest collection) and compared, with a 60-second tolerance, to
dates the service computes when the test runs. The full suite takes about 3 minutes, so the margin could be exceeded.

- Extending an active trial: now asserts the exact value (current end + 14 days), which does not depend on the clock.
- Restarting an expired trial: the clock is read just before and just after the request and the result must fall
  between those bounds plus 7 days. This is stricter than the old 60-second tolerance.

## 2. Order dependence

`tests/conftest.py` has a new autouse fixture, `_reset_process_state`, that clears in-process rate-limit, lockout,
dedup and cache maps before each test (`services.security`, `core.auth`, `core.plan_guard`,
`services.campaign_service`, `services.whatsapp_service`, `services.ai`). It only touches modules that are already
imported. No assertion was changed for it. New process-wide state should be added to `_PROCESS_STATE`.

A second autouse fixture, `_drop_test_only_routes`, removes the `/__audit_test/*` routes that
`test_system_audit_fixes.py` adds to the shared app. In reverse order they made
`test_route_policy.py::test_every_unauthenticated_route_is_declared` fail.

Order check: the suite was run forward and fully reversed (a 2-line `pytest_collection_modifyitems` plugin that
calls `items.reverse()`). Random ordering and parallel runs were not tried. Results are in the package report.

## 3. Skipped tests

Command: `cd backend` then `python -m pytest tests -q -rs`.

| Test | Why it skips | Justified? | Restorable? |
|---|---|---|---|
| `test_phase6_ai_quality.py::test_ordinary_requests_do_not_hand_off_to_a_human` (the "I need support choosing a size" case) | A `pytest.skip` inside the test: the handoff pattern is broad and matches this ordinary sentence | Only as a record of a known false positive. A skip hides it; `xfail(strict=True)` would report when it gets fixed | Yes, after narrowing the handoff pattern (application change, needs a product decision) |
| `test_phase6_country.py::test_pdf_invoice_names_the_real_method` | `reportlab` is not installed on this machine | Environmental. It is in `requirements.txt` and pinned in `requirements.lock` | Yes: `pip install -r requirements.lock`. It should run in CI |
| `test_system_audit_fixes.py::test_scheduled_run_skips_campaign_already_claimed` | Marked skip: "claim step removed in 506cbaa" | No longer: `routes/growth_routes.py` has `_claim_scheduled_campaign` again | Yes. With the skip marker removed by a temporary plugin it **passed** on 2026-12-13. Remove the decorator (left to the owner of that file) |

A fourth skip, `test_p0_ratelimit_shared.py` (added by another package), is opt-in like the tests below.

## 4. Real-database security tests (`backend/tests/integration/`)

**Status: written, NOT RUN.** No PostgreSQL server or `psycopg` is installed here and the Docker daemon is not
running. They skip cleanly (verified). Treat the SQL in them as unverified until the first real run.

What synthetic mode checks, in a throwaway schema on a local PostgreSQL:
- `anon` and `authenticated` are denied on the tables and view (synthetic `customers` / `messages`, plus the real
  `job_runs.sql` and `whatsapp_consent_and_templates.sql` migrations, each applied twice);
- RLS with no policies still blocks reads and writes if a table grant slips back;
- `service_role` sees all tenants, so the application's `business_id` filter is the tenant boundary;
- `core/tenant.py` helpers, run as real SQL, cannot read, update or delete another business's row;
- unique `customers(phone, business_id)` and `messages.wa_message_id`.

Limits: `customers` and `messages` are a minimal synthetic copy, so this does not prove the live database has those
constraints or RLS. Only staging mode (or the SQL Editor run of `sql/verify_production_readonly.sql`) can.

### Run synthetic mode (PowerShell)

`docker run` downloads the `postgres` image the first time. **The founder must approve that download** and start
Docker Desktop. The password is a throwaway for a local container.

```powershell
docker run --rm -d --name wazibot-it-pg -e POSTGRES_PASSWORD=local-test-only -p 127.0.0.1:55432:5432 postgres:17
python -m venv $env:TEMP\wazibot-it
& $env:TEMP\wazibot-it\Scripts\Activate.ps1
cd backend
pip install -r requirements.lock "psycopg[binary]"
$env:TEST_DATABASE_URL = "postgresql://postgres:local-test-only@127.0.0.1:55432/postgres"
$env:TEST_DATABASE_CONFIRM = "isolated"
python -m pytest tests/integration -v -rs
python -m pytest tests/test_p0_ratelimit_shared.py -v -rs   # creates objects in "public": disposable DB only
docker stop wazibot-it-pg
```

Use the PostgreSQL major version of your Supabase project if it is not 17.

### Run staging mode (read-only)

Runs only `sql/verify_production_readonly.sql` in a read-only session and fails on any `FAIL` row. Output is check
names and object names, no row values. Never use the production project.

```powershell
$env:STAGING_PROJECT_REF   = "<staging project ref>"
$env:STAGING_DATABASE_URL  = "<staging connection string, set by you, never committed>"
$env:TEST_DATABASE_CONFIRM = "isolated"
python -m pytest tests/integration -v -rs -k staging
```

Guards: both modes require `TEST_DATABASE_CONFIRM=isolated`, one explicit host, and no `hostaddr` / `service`;
hosts or users containing `prod`, `wazibothq` or `onrender.com` are refused; synthetic mode accepts only localhost;
staging mode requires the project ref to appear in the host or user. A Supabase hostname does not say whether a
project is production, so choosing the right ref is still on the operator.
