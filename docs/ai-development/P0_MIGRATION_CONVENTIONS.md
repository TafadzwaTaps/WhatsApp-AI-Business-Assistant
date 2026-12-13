# P0 migration conventions

Date: 2026-12-13. Work package: P0 DOCS-CI.

Status: a proposed standard for NEW migration files. It does not rename, move or alter any existing file in `backend/migrations/`, and it does not apply anything to any database. The founder approves it before it is enforced.

Why: today the migrations are hand-written SQL run manually in the Supabase SQL editor. Existing files have varied headers, one is an empty placeholder (`billing_lifecycle_hardening.sql`), one belongs to a part that is not in the repo (`soc_04_security_event_counts.sql` needs "part 1"), and the file name does not say order or status. This standard makes each new file self-describing, safe to re-run, reviewable, and testable in staging first.

## 1. Naming and location

- Directory: `backend/migrations/` (unchanged).
- New files only, named `YYYYMMDD_NN_short_snake_description.sql`, for example `20261214_01_customers_unique_phone_business.sql`. `NN` orders several files on the same day. Existing un-numbered files keep their names.
- One logical change per file. A paired read-only validation file uses the suffix `_validate.sql` (existing example: `email_verification_validate.sql`).
- Never edit a migration after it has been applied anywhere. Fix forward with a new file.
- Each applied migration is recorded by the founder in a private log (date, environment, file, result). Until a migrations table is approved, the log is the record. Do not add a tracking table without a separate approval.

## 2. Principles

1. **Additive only.** Allowed: `CREATE TABLE IF NOT EXISTS`, `ADD COLUMN IF NOT EXISTS` (nullable, or with a constant default), `CREATE INDEX IF NOT EXISTS`, new functions. Not allowed in a routine migration: `DROP`, `RENAME`, type changes, `NOT NULL` on an existing column without a backfill plan, data-modifying `UPDATE` / `DELETE`. A destructive change needs its own written impact analysis and explicit approval.
2. **Idempotent.** Re-running the file must be harmless.
3. **Tenant-safe.** Every new tenant-owned table has `business_id` (same type as `businesses.id`, verified, see `P0_PRODUCTION_VERIFICATION_CHECKLIST.md` A10) and every access path in code filters by it.
4. **Backward compatible.** The code that is already deployed must keep working both before and after the migration (deploy order is stated in the header).
5. **Not applied by Claude.** Claude writes and reviews the file. The founder applies it, staging first.

## 3. Required header

Every new file begins with this comment block, filled in completely (copy it):

```sql
-- =====================================================================================
-- MIGRATION: <file name>
-- PURPOSE: <one or two sentences: what problem it solves, link to the plan or ticket>
-- AFFECTED TABLES / FUNCTIONS: <schema-qualified list, new vs altered>
-- TENANT ISOLATION: <business_id column and type; RLS and grants; how app queries stay scoped>
-- CONSTRAINTS / INDEXES: <each one, why, and the lock it takes>
-- EXISTING DATA IMPACT: <rows touched (none, for additive); duplicate/pre-check queries that must return 0 rows>
-- BACKWARD COMPATIBILITY: <behavior of the currently deployed code before and after applying>
-- DEPLOYMENT ORDER: <migrate first / deploy code first / either; flags such as env switches>
-- ROLLBACK / FORWARD RECOVERY: <exact statements, and what data would be lost; or why forward-fix is safer>
-- TESTS: <repo tests covering the behavior; staging validation file; read-only checks to run afterwards>
-- STATUS: PROPOSED (not applied anywhere). Update after application: environment, date, applied by.
-- =====================================================================================
```

Header rules:
- STATUS stays `PROPOSED` in the repository until the founder confirms in writing which environments it was applied to.
- Pre-checks are read-only `SELECT`s in the header or in the `_validate.sql` pair and state the expected result.
- If the migration changes behavior (for example `whatsapp_consent_and_templates.sql` turns consent enforcement on), the first lines say so in capitals and name the emergency switch.

## 4. Body pattern (mirrors existing files)

```sql
SET lock_timeout = '5s';      -- fail fast instead of queueing behind a long transaction; re-run if it times out
-- Optional: SET statement_timeout = '30s';

CREATE TABLE IF NOT EXISTS public.example_table (
    id          bigserial   PRIMARY KEY,
    business_id integer     NOT NULL,                 -- same type as public.businesses.id (verify first)
    ...
    created_at  timestamptz NOT NULL DEFAULT now()
);
CREATE INDEX IF NOT EXISTS example_table_business_idx ON public.example_table (business_id, created_at DESC);

-- Service-role only: RLS on, deliberately no policies (anon / authenticated get nothing).
ALTER TABLE public.example_table ENABLE ROW LEVEL SECURITY;
REVOKE ALL ON public.example_table FROM anon, authenticated;
REVOKE ALL ON SEQUENCE public.example_table_id_seq FROM anon, authenticated;
GRANT ALL ON public.example_table TO service_role;
GRANT USAGE, SELECT ON SEQUENCE public.example_table_id_seq TO service_role;

NOTIFY pgrst, 'reload schema';   -- so PostgREST sees the change without a restart

-- ROLLBACK:
--   DROP TABLE IF EXISTS public.example_table;
```

Patterns copied from the repo: `lock_timeout` (`email_verification.sql`, `job_runs.sql`, `whatsapp_consent_and_templates.sql`), RLS + `REVOKE ... FROM anon, authenticated` (`job_runs.sql`, `phase3_revoked_tokens.sql`), explicit `GRANT ... TO service_role` and sequence grants (`notification_ledger.sql`, `proposed_phase2_stock_restoration.sql`), `NOTIFY pgrst, 'reload schema'`, a commented rollback at the foot of the file, and `BEGIN; SET LOCAL lock_timeout ...; COMMIT;` for multi-statement function changes (`soc_04_security_event_counts.sql`).

### Functions
- `SET search_path` explicitly (`= public` or `= ''` with fully qualified names). Prefer `SECURITY INVOKER`. If `SECURITY DEFINER` is unavoidable, say why in the header and set `search_path`.
- `REVOKE ALL ON FUNCTION ... FROM PUBLIC, anon, authenticated;` then `GRANT EXECUTE ... TO service_role;` (PostgreSQL grants EXECUTE to PUBLIC by default; see `proposed_phase2_stock_restoration.sql`).
- Changing a function signature leaves two overloads and PostgREST cannot choose: drop the old signature in the same transaction (as `soc_04` does).

### Indexes and constraints on tables that already hold rows
- `CREATE INDEX` blocks writes on the table while it builds. For a large or busy table use `CREATE INDEX CONCURRENTLY IF NOT EXISTS ...`. **Constraint:** `CONCURRENTLY` cannot run inside a transaction block, so run that statement on its own (in the Supabase SQL editor, run it as a separate single-statement query, not inside `BEGIN ... COMMIT`) and do not combine it with other statements in the same run. A failed concurrent build leaves an `INVALID` index; check with `SELECT indexrelid::regclass FROM pg_index WHERE NOT indisvalid;`, drop it, and retry.
- Adding a unique index to a table that may hold duplicates will fail. The header must include a duplicate-count pre-check that returns 0. Never auto-delete duplicates in the migration; a separate reviewed cleanup is required (and a backup).
- Adding a `CHECK` or `FOREIGN KEY` to an existing table: use `NOT VALID` first, then `VALIDATE CONSTRAINT` in a separate step (as the optional stock check in `proposed_phase2_stock_restoration.sql` shows).
- `ADD COLUMN` with a constant default is metadata-only on PostgreSQL 11+ but takes a brief exclusive lock; keep `lock_timeout`.

## 5. Founder procedure: staging first

1. **Staging copy.** Use a separate Supabase project or a restored backup, never production. Confirm its URL is not the production one before running anything.
2. **Pre-checks.** Run the header's read-only pre-checks. Record results (counts only).
3. **Apply** the migration once in the staging SQL editor. Read any error in full; do not re-run blindly. A `lock_timeout` error is safe to retry.
4. **Re-run** the same file a second time. It must succeed and change nothing (idempotence).
5. **Validate** with the file's `_validate.sql` or the read-only checks: object exists, constraints present, RLS enabled, no grants to `anon` / `authenticated` (`P0_PRODUCTION_VERIFICATION_CHECKLIST.md` A1, A2, A8).
6. **Run the app against staging** with the new code and exercise the affected flows; run the backend tests locally (`cd backend; python -m pytest -q`).
7. **Rehearse rollback** on staging once, then re-apply.
8. **Production**: only with the founder's explicit approval, at a quiet time, after a backup / point-in-time-recovery check. Apply in the order stated in the header's DEPLOYMENT ORDER. Watch the app log for the first hour (see `OPERATIONS_RUNBOOK.md` section 5).
9. **Record** date, environment, file and result in the private migration log, and update the file's STATUS line in a follow-up change.

## 6. What Claude does and does not do

- Claude writes the file, the header, the validation SQL and the tests; reviews it for tenant isolation; and states risks.
- Claude does **not** run any migration on any database, does not connect to Supabase, and does not change production data. It does not read `.env` files or connection strings.
- Claude does not recreate migrations or SQL that the founder deliberately applied and removed (see the project memory note "Applied security SQL").

## 7. Pre-existing files: not renamed, flagged for the founder

| File | Observation |
|---|---|
| `billing_lifecycle_hardening.sql` | Empty placeholder (`SELECT 1`). Referenced by code comments (`stripe_service.py`, `plan_guard.py`, `stripe_webhook_events.py`). A real migration should be authored after the schema dump (`P0_DB_SCHEMA_BASELINE.md` section 6). |
| `proposed_phase2_stock_restoration.sql` | Header says NOT APPLIED and NOT TESTED against a database. |
| `soc_04_security_event_counts.sql` | Depends on "part 1" not in the repository. |
| `whatsapp_consent_and_templates.sql` | Applying it enables consent enforcement. |
| Missing from the repo | DDL for `customers`, `messages`, `orders`, `products`, `carts`, `user_memory`, security incident tables, `rl_*` and `create_booking_atomic`. Baseline: `P0_DB_SCHEMA_BASELINE.md`. |
