# P0 production verification checklist (read-only)

Date: 2026-12-13. Work package: P0 DOCS-CI.

Nothing in this file has been run. Every "expected" value is what the **code assumes**, not an observation. Claude has no production access and must not run these. The founder runs them, or explicitly authorizes a named person to.

## How to run this safely

- Run SQL in the Supabase SQL editor (or `psql` with a read-only role). Every query below is a `SELECT` against `pg_catalog` / `information_schema`, or a count. None changes data. Do not paste a query that you did not read.
- Several queries use `pg_get_functiondef`, which prints function bodies. Review the output yourself before sharing it; if a body contains a literal secret, redact it.
- Record answers in a **private** place (a private note, or a file outside the repo). Use the recording format at the end of each item: PASS / FAIL / UNKNOWN, the date, and the **count or name only**. Never record a row of customer data, a phone number, an email, a password hash, or a secret value.
- For environment variables: in the Render dashboard (Environment tab) only look at whether a name is **present** and, where stated, a non-secret setting value. Do not copy secret values anywhere. Do not screenshot the Environment tab.
- When you report back to Claude, paste only the recording lines, not raw query output, unless the item says raw output is safe.

---

## Part A: Database (Supabase, SQL editor)

### A1. Row-level security per table
Why: the backend uses the service role, which bypasses RLS. RLS plus revoked grants is the safety net if the anon or authenticated key is ever used against the API. Repo migrations enable RLS and revoke `anon` / `authenticated` for new tables; older tables are UNVERIFIED.

```sql
SELECT c.relname AS table_name,
       c.relrowsecurity  AS rls_enabled,
       c.relforcerowsecurity AS rls_forced,
       (SELECT count(*) FROM pg_policies p WHERE p.schemaname = n.nspname AND p.tablename = c.relname) AS policy_count
  FROM pg_class c JOIN pg_namespace n ON n.oid = c.relnamespace
 WHERE n.nspname = 'public' AND c.relkind IN ('r','p')
 ORDER BY c.relrowsecurity, c.relname;
```
Expected: `rls_enabled = true` for every table. Policy count 0 is acceptable (deny-all to non-service roles). FAIL: any table with `rls_enabled = false`.
Record: "A1 <date>: N tables, M without RLS: <table names only>".

### A2. Policies and grants to anon / authenticated
Why: a permissive policy, or a leftover grant, would expose tenant data through the public API.
```sql
SELECT schemaname, tablename, policyname, roles, cmd, qual, with_check FROM pg_policies WHERE schemaname = 'public' ORDER BY 2, 3;

SELECT table_name, grantee, string_agg(privilege_type, ', ' ORDER BY privilege_type) AS privileges
  FROM information_schema.role_table_grants
 WHERE table_schema = 'public' AND grantee IN ('anon', 'authenticated')
 GROUP BY 1, 2 ORDER BY 1, 2;
```
Expected: no policies for roles `anon` / `authenticated` on tenant tables; no grants (zero rows) for those roles. Anything returned is a FAIL to investigate. Raw output is safe (names and expressions only).
Record: "A2 <date>: policies=<n>, anon/authenticated grants on <table names>".

### A3. Constraints (primary, unique, check) per table
Why: duplicate-protection (webhook dedupe, upserts) depends on these.
```sql
SELECT conrelid::regclass AS table_name, conname, contype, pg_get_constraintdef(oid) AS definition
  FROM pg_constraint
 WHERE connamespace = 'public'::regnamespace AND contype IN ('p','u','c')
 ORDER BY 1, 3, 2;
```
Expected: see A4 to A8 for the specific ones. Raw output is safe.

### A4. Unique indexes (constraints do not show indexes)
```sql
SELECT tablename, indexname, indexdef FROM pg_indexes
 WHERE schemaname = 'public' AND indexdef ILIKE '%UNIQUE%'
 ORDER BY 1, 2;
```
Then the specific questions:

**A4a. `customers (phone, business_id)`** (code upserts with `on_conflict="phone,business_id"`; without a matching unique constraint or index PostgREST returns 42P10 and the code falls back to select-then-write, which can create duplicates under concurrency):
```sql
SELECT i.indexrelid::regclass AS index_name, pg_get_indexdef(i.indexrelid) AS definition
  FROM pg_index i
 WHERE i.indrelid = 'public.customers'::regclass AND i.indisunique;

SELECT count(*) AS duplicate_groups FROM (
  SELECT 1 FROM public.customers GROUP BY phone, business_id HAVING count(*) > 1) d;
```
Expected: a unique index or constraint covering exactly (phone, business_id) in either column order; `duplicate_groups = 0`. A plain unique on `phone` alone would be a multi-tenant bug (one phone could not be a customer of two businesses): report it.

**A4b. `carts (phone, business_id)` and `user_memory (phone, business_id)`**: same two queries with the table name changed. Note: `routes/business_routes.py` (~2150) states `user_memory` has no such constraint; the other code paths upsert it anyway. If duplicates exist, do **not** delete anything; report the count.

**A4c. `messages.wa_message_id`** (the webhook relies on a unique violation to drop a duplicate delivery):
```sql
SELECT indexname, indexdef FROM pg_indexes WHERE schemaname='public' AND tablename='messages' AND indexdef ILIKE '%wa_message_id%';
SELECT count(*) AS duplicate_wa_ids FROM (
  SELECT wa_message_id FROM public.messages WHERE wa_message_id IS NOT NULL GROUP BY 1 HAVING count(*) > 1) d;
```
Expected: one UNIQUE index or constraint on `wa_message_id` (a partial unique index `WHERE wa_message_id IS NOT NULL` is fine); `duplicate_wa_ids = 0`. Consider also whether uniqueness should be per business (the id is a global WhatsApp id, so global uniqueness is acceptable).

**A4d. `stripe_webhook_events`**:
```sql
SELECT to_regclass('public.stripe_webhook_events') AS table_present;
SELECT conname, pg_get_constraintdef(oid) FROM pg_constraint WHERE conrelid = to_regclass('public.stripe_webhook_events') AND contype IN ('p','u');
```
Expected: table present; PRIMARY KEY or UNIQUE on `event_id` (the code uses the insert as an atomic claim). Without it, duplicate Stripe deliveries can be processed twice (the code fails open).

**A4e. Duplicate-row risk summary**: record only counts.
Record: "A4 <date>: customers unique=<yes/no> dups=<n>; carts unique=<yes/no> dups=<n>; user_memory unique=<yes/no> dups=<n>; wa_message_id unique=<yes/no> dups=<n>; stripe event_id unique=<yes/no>".

### A5. Foreign keys and delete rules
Why: account purge and tenant deletion depend on cascade rules; tables with no FK to `businesses` leave orphans.
```sql
SELECT conrelid::regclass AS child, conname, confrelid::regclass AS parent,
       CASE confdeltype WHEN 'a' THEN 'NO ACTION' WHEN 'r' THEN 'RESTRICT' WHEN 'c' THEN 'CASCADE'
                        WHEN 'n' THEN 'SET NULL' WHEN 'd' THEN 'SET DEFAULT' END AS on_delete,
       pg_get_constraintdef(oid) AS definition
  FROM pg_constraint WHERE connamespace = 'public'::regnamespace AND contype = 'f' ORDER BY 1, 2;

-- Tables with a business_id column but NO foreign key to businesses:
SELECT c.table_name
  FROM information_schema.columns c
 WHERE c.table_schema='public' AND c.column_name='business_id'
   AND NOT EXISTS (SELECT 1 FROM pg_constraint f
                    WHERE f.contype='f' AND f.conrelid = format('public.%I', c.table_name)::regclass
                      AND f.confrelid = 'public.businesses'::regclass)
 ORDER BY 1;
```
Expected: UNKNOWN until run. Raw output is safe. Record: "A5 <date>: tables lacking a businesses FK: <names>; delete rules summary".

### A6. Migration application status
Why: several migrations are "NOT applied automatically"; the app silently degrades without them.
```sql
SELECT to_regclass('public.whatsapp_consent_events')            AS wa_consent_events,
       to_regclass('public.whatsapp_templates')                 AS wa_templates,
       to_regclass('public.whatsapp_marketing_consent_current') AS wa_consent_view,
       to_regclass('public.revoked_tokens')                     AS revoked_tokens,
       to_regclass('public.notification_log')                   AS notification_log,
       to_regclass('public.stock_movements')                    AS stock_movements,
       to_regclass('public.job_runs')                           AS job_runs,
       to_regclass('public.email_verification_tokens')          AS email_verification_tokens,
       to_regclass('public.stripe_webhook_events')              AS stripe_webhook_events,
       to_regclass('public.rate_limit_counters')                AS rate_limit_counters;
```
A non-NULL value means the object exists. Interpretation:
- **`whatsapp_consent_and_templates.sql` applied** iff `wa_consent_events`, `wa_templates` and `wa_consent_view` are all non-NULL. **Important:** applying it turns marketing-consent enforcement ON (campaigns, broadcasts, cart recovery and re-engagement then send only to customers with a recorded opt-in). If the three are non-NULL, confirm that is the intended production behavior; `WA_MARKETING_CONSENT_REQUIRED=0` is the emergency switch.
- `revoked_tokens` NULL: logout does not revoke server-side (the code fails open and logs a warning).
- `notification_log` NULL: once-only guards reset on restart.
Column-level migrations (`scheduled_campaign_failure_info.sql`, `email_verification.sql`):
```sql
SELECT table_name, column_name FROM information_schema.columns
 WHERE table_schema='public' AND (
   (table_name='scheduled_campaigns' AND column_name IN ('outcome','failure_code','failure_detail','sent_count','failed_count','skipped_count','total_recipients'))
   OR (table_name='businesses' AND column_name IN ('email_verified_at','email_verification_required')))
 ORDER BY 1, 2;
```
Expected: 7 rows for `scheduled_campaigns` if that migration is applied; 2 for `businesses` if email verification is applied.
Record: "A6 <date>: applied: <names>; not applied: <names>".

### A7. Rate-limit functions and `revoked_tokens`
Why: `RATE_LIMIT_BACKEND=supabase` makes `services/security.py` call RPC `rl_hit` (and `rl_peek`, `rl_clear`). If the functions are missing the code silently falls back to per-process limits (weaker with restarts). The definitions are not in the repo.
```sql
SELECT p.proname, pg_get_function_identity_arguments(p.oid) AS args,
       CASE WHEN p.prosecdef THEN 'SECURITY DEFINER' ELSE 'SECURITY INVOKER' END AS security,
       p.proconfig AS settings
  FROM pg_proc p WHERE p.pronamespace = 'public'::regnamespace AND p.proname IN ('rl_hit','rl_peek','rl_clear')
 ORDER BY 1;
SELECT to_regclass('public.rate_limit_counters') AS counters_table, to_regclass('public.revoked_tokens') AS revoked_tokens_table;
```
Expected if `RATE_LIMIT_BACKEND=supabase`: all three functions present and the counters table present. `revoked_tokens_table` non-NULL. Whether a function was deliberately removed is recorded in the project memory note "Applied security SQL": do not recreate anything without approval; report what is found.
Record: "A7 <date>: rl_hit=<present/absent> rl_peek=<..> rl_clear=<..> counters=<..> revoked_tokens=<..>".

### A8. Security-definer functions and function privileges
Why: a `SECURITY DEFINER` function runs with its owner's rights and, if executable by `anon` / `authenticated` through PostgREST `/rpc`, can bypass RLS.
```sql
SELECT p.oid::regprocedure AS function, p.prosecdef AS security_definer, p.proconfig AS settings,
       has_function_privilege('anon', p.oid, 'EXECUTE')          AS anon_can_execute,
       has_function_privilege('authenticated', p.oid, 'EXECUTE') AS authenticated_can_execute
  FROM pg_proc p WHERE p.pronamespace = 'public'::regnamespace AND p.prokind = 'f'
 ORDER BY p.prosecdef DESC, 1;
```
Expected: no function is executable by `anon` or `authenticated` unless intentionally public; any `SECURITY DEFINER` function has `search_path` set in `settings` and is not executable by anon. The repo's functions revoke from PUBLIC, anon and authenticated and grant to `service_role` only. Raw output is safe.
Record: "A8 <date>: definer functions=<n>; executable by anon/authenticated: <names>".

### A9. Legacy plaintext passwords (counts only)
Why: `ALLOW_LEGACY_PLAINTEXT_PASSWORDS` defaults to ON (`core/auth.py`) so non-bcrypt values still log in and are re-hashed on success. It can be turned OFF only when no row holds a non-bcrypt password. The query returns counts only and never prints a password or hash.
```sql
SELECT count(*) AS total_businesses,
       count(*) FILTER (WHERE owner_password IS NULL OR owner_password = '') AS empty_password,
       count(*) FILTER (WHERE owner_password ~ '^\$2[abxy]\$') AS bcrypt_hash,
       count(*) FILTER (WHERE owner_password IS NOT NULL AND owner_password <> '' AND owner_password !~ '^\$2[abxy]\$') AS non_bcrypt
  FROM public.businesses;
```
Expected: `non_bcrypt = 0` before the flag is turned off. Note the `^\$2[abxy]\$` pattern matches `$2a$`, `$2b$`, `$2x$`, `$2y$`; the code accepts `$2a$`, `$2b$`, `$2y$`. Do not run `SELECT owner_password`. Raw output (4 numbers) is safe.
Record: "A9 <date>: total=<n> empty=<n> bcrypt=<n> non_bcrypt=<n>".

### A10. Type check for tenant keys
```sql
SELECT table_name, data_type FROM information_schema.columns
 WHERE table_schema='public' AND ((table_name='businesses' AND column_name='id') OR column_name='business_id')
 ORDER BY data_type, table_name;
```
Expected: all `integer` (the repo migrations use `integer`); any `bigint` / `uuid` mismatch must be fixed before applying further migrations. Raw output is safe.

---

## Part B: Environment variables on Render (presence only)

Look in Render, Environment tab. Record only PRESENT / ABSENT, plus a non-secret value where noted.

| Variable | Why it matters | Expected | Record as |
|---|---|---|---|
| `SECRET_KEY` | Signs JWTs. If unset or weak, `core/auth.py` generates a random key per process (sessions break on every restart) and in production refuses to start if weak or shorter than 32 chars (`MIN_SECRET_KEY_LENGTH`) | PRESENT, 32+ chars, not a default. Check length only if you can see it without copying | "SECRET_KEY present, length >= 32: yes/no" |
| `FERNET_KEY` | Encrypts stored tokens; the app refuses to start without it. See `P0_ENCRYPTION_KEY_ROTATION.md` | PRESENT. Never copy or rotate casually: losing it makes encrypted data unreadable | "FERNET_KEY present: yes/no" |
| `WHATSAPP_APP_SECRET` | Verifies Meta webhook signatures | PRESENT | "present: yes/no" |
| `ALLOW_UNSIGNED_WEBHOOKS` | If truthy, signature verification is skipped | **ABSENT** (the OPERATIONS_RUNBOOK says never in production). If PRESENT, FAIL; record the name only, then remove it | "present: yes/no" |
| `ALLOW_LEGACY_PLAINTEXT_PASSWORDS` | Default ON; turn off only after A9 shows `non_bcrypt = 0` | Absent (default on) until A9 passes | "present: yes/no; value 0/1 if present" |
| `RATE_LIMIT_BACKEND` | `supabase` uses shared DB counters (needs A7 functions); otherwise limits are per process | Value is non-secret: record it. If `supabase`, A7 must pass | value or ABSENT |
| `SHARED_PHONE_NUMBER_ID` | Platform shared WhatsApp number routing | PRESENT if the shared number is in use | "present: yes/no" |
| `SHARED_WA_TOKEN` | Token for the shared number | PRESENT if shared number in use | "present: yes/no" |
| `CRON_SECRET` | All cron endpoints refuse to run if unset; header `X-Cron-Secret` | PRESENT | "present: yes/no" |
| `EDGE_SHARED_SECRET`, `TRUSTED_PROXY_DEPTH` | Edge/Cloudflare client-IP trust (see Part D) | `EDGE_SHARED_SECRET` PRESENT if the Cloudflare Worker is in use; `TRUSTED_PROXY_DEPTH` default 1 | present / value |
| `WEB_CONCURRENCY` | Code relies on one worker (`SCALING_NOTES.md`) | ABSENT or `1` | value or ABSENT |
| `WA_MARKETING_CONSENT_REQUIRED` | `0` disables consent gating | ABSENT (enforced) | value or ABSENT |
| `WA_GRAPH_VERSION` | Selects the Graph API version for every call | See next subsection | value or ABSENT |

### B1. Graph API version
Code default in `backend/core/wa_version.py` is `v25.0` (`DEFAULT_GRAPH_VERSION`, was `v18.0`). `docs/ai-development/GRAPH_API_UPGRADE_PLAN.md` states that v18.0 expired on 26 Jan 2026 (Meta currently redirects expired versions to the next usable one, not guaranteed), recommends target `v25.0` (fallback `v24.0`), minimum `v21.0` (expires 21 Jan 2027), and says the deployed version is unchanged. Record:
- the value of `WA_GRAPH_VERSION` in Render (this is not a secret), or ABSENT meaning `v25.0` once this code is deployed (`v18.0` before);
- PASS only if the effective version is one the plan lists as available and staging-tested. Before deploying, run the staging test in `P0_GRAPH_API.md`. Do not change it in production without the staged test in the upgrade plan.

---

## Part C: Render service shape

### C1. Instance count
Why: `SCALING_NOTES.md` says the code assumes exactly one web instance with one worker (in-process rate limits, daemon-thread jobs for monthly reports and booking reminders, in-memory caches). Two instances would duplicate those jobs.
Check: Render dashboard, service, Settings, Instances (and Scaling). Expected: 1 instance, auto-scaling off. Record: "instances=<n>, autoscale=<on/off>, start command mentions workers: yes/no" (start command is not secret: `uvicorn main:app --host 0.0.0.0 --port $PORT` per `requirements.txt`).

### C2. Cron job list vs endpoints
Why: the cron endpoints exist in code but nothing in the repo schedules them. If a job is not created in Render (or an external scheduler), the feature silently never runs.

Endpoints in code that need `X-Cron-Secret: <CRON_SECRET>` (verified by grep in `routes/growth_routes.py`, `routes/webhook_routes.py`, `routes_saas/billing_routes.py`):

| Endpoint | Recommended cadence (OPERATIONS_RUNBOOK) | Notes |
|---|---|---|
| `POST /campaigns/scheduled/run` | every 15 minutes | without it scheduled campaigns never send |
| `POST /billing/trial-warnings` | daily | |
| `POST /billing/purge-deleted-accounts` | daily | irreversible purge after the deletion grace period; confirm it is intentionally scheduled |
| `POST /billing/cleanup-carts` | daily | |
| `POST /webhook/recover-unanswered` | optional (dry run by default) | |

Not cron endpoints (daemon threads in the web process): monthly report, booking reminders.
Check: list Render Cron Jobs (and any external scheduler such as cron-job.org or GitHub Actions) and for each record schedule and target path only. The secret value must not appear in the job's logged command; confirm it is passed via an environment variable reference, not hard-coded in a shared dashboard note. Also confirm via `GET /admin/saas/job-runs` (superadmin, needs `job_runs` table) that recent runs exist.
Record: "C2 <date>: cron jobs present: <paths and schedules>; missing: <paths>".

---

## Part D: Cloudflare / proxy client IP behavior

Why: rate limits, login lockouts and geoblocking key off the client IP. Behind Render plus Cloudflare, trusting the wrong header lets an attacker spoof an IP (bypassing limits) or makes every request appear to come from the proxy (one shared limit bucket). `services/security.py` uses `TRUSTED_PROXY_DEPTH` (default 1) and honors the Cloudflare client-IP header only when the request carries `X-WZ-Edge` equal to `EDGE_SHARED_SECRET` (stamped by the Cloudflare Worker, see `cloudflare/SETUP.md`).

Safe checks (no production data change):
1. In Render env: `EDGE_SHARED_SECRET` present? `TRUSTED_PROXY_DEPTH` value? (record the presence/value only).
2. In Cloudflare: is the Worker route active on the production hostname, and is the DNS record proxied (orange cloud)? Is the Render origin reachable directly (bypassing Cloudflare)? Direct reachability means the edge secret is what protects IP trust; record yes/no.
3. Use the app's own diagnostic if one exists, or the founder's own browser: make two requests from two different networks to a harmless public page and compare what the app logs as the client IP (the log line contains the IP, not a secret). Expected: your real public IP, not a Cloudflare or Render address.
4. With `RATE_LIMIT_BACKEND` unset, remember limits are per process and reset on restart.
Expected: logged client IP equals the true client IP; spoofing `X-Forwarded-For` or `CF-Connecting-IP` from outside without the edge secret does not change it. A synthetic spoof test against production is **not** to be done without the founder's explicit go-ahead; the unit tests in `backend/tests` cover the logic.
Record: "D <date>: edge secret present=<y/n>; proxied=<y/n>; origin directly reachable=<y/n>; observed IP correct=<y/n/unknown>".

---

## Part E: Summary table to fill in

| Item | Result (PASS / FAIL / UNKNOWN) | Date | Note (counts or names only) |
|---|---|---|---|
| A1 RLS enabled everywhere | | | |
| A2 no anon/authenticated policies or grants | | | |
| A4a customers unique (phone, business_id) | | | |
| A4b carts / user_memory unique | | | |
| A4c messages.wa_message_id unique | | | |
| A4d stripe_webhook_events key | | | |
| A5 FK coverage and delete rules | | | |
| A6 migrations applied | | | |
| A7 rl_* functions and revoked_tokens | | | |
| A8 security definer functions | | | |
| A9 non-bcrypt passwords = 0 | | | |
| B env presence (SECRET_KEY, FERNET_KEY, WHATSAPP_APP_SECRET, ALLOW_UNSIGNED_WEBHOOKS absent, ...) | | | |
| B1 effective Graph version | | | |
| C1 one instance | | | |
| C2 cron jobs match endpoints | | | |
| D client IP behind Cloudflare | | | |

Return this table (not raw output) to Claude so `P0_DB_SCHEMA_BASELINE.md` can be updated with dated findings.
