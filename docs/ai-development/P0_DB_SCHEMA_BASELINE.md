# P0 database schema baseline (reconstructed from code)

Date: 2026-12-13. Work package: P0 DOCS-CI.

**Status of everything below: UNVERIFIED against production.** This file was reconstructed only from the repository (`.table()` calls, `.select()` / filter / insert keys, `on_conflict` arguments, `backend/migrations/*.sql`, and DDL strings embedded in code). No database was contacted, no dump was read, and no data is included. A previous owner-supplied schema description is summarised in `phase1-completion-report.md` section 9a, but that dump itself is not in the repository, so it is treated here as a secondary, unverified source.

Why this matters: the repository has no authoritative schema. `backend/migrations/billing_lifecycle_hardening.sql` is an intentional no-op placeholder and `backend/sql/` is empty. The real schema exists only in Supabase. Until the founder takes a schema-only dump (section 6), this baseline is the best available map and must not be used to write destructive SQL.

Legend: **Tenant key** = the column that scopes a row to a business. **Source** = where the evidence is. Every row is UNVERIFIED unless a later dated note says otherwise.

## 1. Tenant model

- Tenant key is `business_id` (integer, referencing `businesses.id`), per the repo's migrations (`integer NOT NULL`). The `id` type of `businesses` is itself unverified (`email_verification.sql` tells the owner to confirm it).
- `businesses` is the tenant root. Its own key is `id`.
- Tables with no tenant column (platform-wide): `platform_settings`, `stripe_webhook_events`, `affiliates`, `security_restrictions`, `rate_limit_counters` (not used by live code), `job_runs`. `commissions` is keyed by `affiliate_id` plus `business_id`.
- Per `phase1-completion-report.md` 9a (UNVERIFIED), many tenant tables have no foreign key to `businesses`, and FK delete rules are unknown. Deleting a business therefore depends on explicit per-table deletes in the purge code.

## 2. Tables used by code

Columns are those the code reads or writes. The extraction was heuristic (select lists, filters, insert/update dict keys), so a column listed here is *referenced by code* and is not proof that it exists in production; a column not listed may still exist. Types are given only where a repo DDL source states them.

### 2.1 Core commerce and messaging

| Table | Tenant key | Columns referenced by code | Inferred keys / constraints | Source of inference |
|---|---|---|---|---|
| `businesses` | `id` (is the tenant) | id, business_name, owner_username, owner_password, owner_email, is_active, plan, subscription_tier, billing_status, trial_started_at, trial_ends_at, payment_failed_at, password_changed_at, stripe_customer_id, stripe_subscription_id, features_json (jsonb), referral_code (UNIQUE), referred_by, email_verified_at, email_verification_required, is_service_business, default_slot_mins, booking_lead_hrs, working_hours_start/end, onboarding_step, onboarding_completed, ai_role, tagline, logo_url, theme_colour, slug, currency, currency_symbol, pickup_enabled, cash_enabled, paypal_email, ecocash_name/number, last_monthly_report, ai_daily_limit, ai_requests_today, plus others | PK `id`. `owner_username` reportedly a case-insensitive type (phase1 report). Unique on `owner_username` / `owner_email` NOT established | `crud/businesses.py`; DDL in `billing/stripe_service.py` (BILLING_SCHEMA_SQL ~2036), `services/growth_service.py` ~534-548, `services/booking_service.py` ~1550, `routes/saas_admin_routes.py` ~685-710, `migrations/email_verification.sql` |
| `customers` | `business_id` | id, phone, business_id, customer_name, last_seen, created_at, unread_count, shared_number_id | Code upserts with `on_conflict="phone,business_id"` (`crud/customers.py`, `crud/crud.py`, `routes/tenant_router.py`, `services/tenant_router.py`, `workflows/human_handoff.py` and others). Requires a UNIQUE constraint or unique index on (phone, business_id). Existence NOT established; the phase1 dump showed none in column-level constraints, indexes were invisible | `on_conflict` call sites |
| `messages` | `business_id` | id, business_id, customer_id, phone, direction, text, status, sender_type, is_read, wa_message_id, created_at, agent_id | `wa_message_id` reported UNIQUE (phase1 9a, UNVERIFIED). Webhook dedupe relies on a unique violation at insert (`routes/webhook_routes.py` STEP 5) | `crud/messages.py`, `crud/crud.py:717` |
| `chat_messages` | `business_id` | id, business_id, phone, direction, message, created_at | no dedupe key known | `crud/*` |
| `user_memory` | `business_id` | id, business_id, phone, customer_name, frequent_items (json), last_orders (json), total_spent, order_count, last_seen, updated_at, preferred_language, preferred_payment_method, preferred_fulfillment, source | Code in `routes/business_routes.py` ~2150-2165 states that **no UNIQUE(phone, business_id) exists** (upsert fails with 42P10) and avoids `on_conflict` there; other code upserts it. Conflicting evidence: UNVERIFIED | code comments |
| `carts` | `business_id` | id, business_id, phone, customer_id, items, state_data (json), phone_number_id, updated_at | Upserted with `on_conflict="phone,business_id"` (`services/_ai_state.py:107`, tenant_router). Unique index needed; existence NOT established | call sites |
| `orders` | `business_id` | id, business_id, customer_phone/phone, items, total_price (float per phase1), status, payment_status, payment_method, payment_reference, paypal_order_id, created_at | PK `id`. No unique on `payment_reference` / `paypal_order_id` per phase1 (UNVERIFIED) | `crud/*`, phase1 report |
| `products` | `business_id` | id, business_id, name, price, stock, low_stock_threshold, category and others | PK `id`. `name` not unique per business; no `stock >= 0` CHECK per phase1 (UNVERIFIED). Optional CHECK is proposed in `proposed_phase2_stock_restoration.sql` | phase1 report; migration comments |
| `bookings` | `business_id` | id (bigserial), business_id, customer_phone, booking_date, start_time, end_time, duration_hrs, service_name, notes, status, reminder_24h_sent, reminder_2h_sent, created_at, gcal_event_id, order_id, payment_status, price | PK `id`; indexes `idx_bookings_business_date (business_id, booking_date)`, `idx_bookings_customer (business_id, customer_phone)`. RPC `create_booking_atomic` is called by code; its definition is not in the repo | DDL in `services/booking_service.py:1529` (the live table may have more columns) |
| `ratings` | `business_id` | business_id, customer_phone, rating/rating_score, created_at | unknown | code |
| `handoff_log` | `business_id` | business_id, phone, reason, created_at | unknown | code |
| `campaign_log` | `business_id` | business_id, audience, recipient_count, message_length, created_at | unknown | code |
| `scheduled_campaigns` | `business_id` | id, business_id, message, audience, scheduled_at, status, sent_at, error, plus (migration) outcome, failure_code, failure_detail, sent_count, failed_count, skipped_count, total_recipients | `status` is varchar with no CHECK (phase1); `processing` used as a claim state | `migrations/scheduled_campaign_failure_info.sql` |
| `ai_usage_log` | `business_id` | business_id, requests, total_tokens, estimated_cost, created_at | best-effort table | `crud/ai_usage.py` |

### 2.2 Billing, growth, accounts

| Table | Tenant key | Columns referenced | Inferred keys | Source |
|---|---|---|---|---|
| `stripe_webhook_events` | none (platform) | event_id, event_type, status (processing/processed/failed), attempts, last_error, created_at, updated_at, processed_at | `event_id` documented as PRIMARY KEY (insert-as-claim). Code expects it; phase1 reports the table exists | `crud/stripe_webhook_events.py` docstring |
| `subscription_events` | `business_id` | business_id, previous_tier, new_tier, previous_status, new_status, source, created_at | unknown | code |
| `referrals` | `referrer_business_id` | id (bigserial), referrer_business_id, referred_business_id, referral_code, status, commission_amount, created_at | PK `id` | DDL `services/growth_service.py` ~552 |
| `referral_credits`, `referral_withdrawals` | `business_id` | amounts, status, available_at, withdrawn_at, paypal_email, admin_note, requested_at | unknown | code |
| `affiliates` | none | id, name, email (UNIQUE), affiliate_type, affiliate_code (UNIQUE), commission_pct, tracking_link, status, created_at | as listed | DDL `growth_service.py` ~563 |
| `commissions` | `business_id`, `affiliate_id` | id, affiliate_id, business_id, event_type, amount, status, created_at | index `idx_commissions_affiliate (affiliate_id, status)` | DDL `growth_service.py` ~576 |
| `acquisition_events` | `business_id` | id, business_id, phone, event_type, metadata, qr_scan, whatsapp_click, conversation_started, created_at | unknown | `ENG_REQ_002_ATTRIBUTION_DESIGN.md`, code |
| `account_deletions` | `business_id` (no FK per phase1) | id, business_id, business_name, owner_email, owner_username, requested_at, purge_after, purged_at, reactivated_at, reason, status, backup_path, backup_format | unknown | code |
| `password_reset_tokens` | `business_id` | id, business_id, token_hash, expires_at, used_at, ip_address, user_agent | token hashed; unique on token_hash unknown | code |
| `email_verification_tokens` | `business_id` | id bigserial, business_id integer, email, token_hash (UNIQUE), expires_at, used_at, ip_address, created_at | PK `id`, UNIQUE `token_hash` | `migrations/email_verification.sql` |
| `revoked_tokens` | `business_id` (nullable) | jti, business_id, expires_at, revoked_at | PK `jti`; index on `expires_at` | `migrations/phase3_revoked_tokens.sql` |
| `notification_log` | `business_id` | id, business_id, kind, period_key, created_at | UNIQUE `(business_id, kind, period_key)` named `notification_log_once` | `migrations/notification_ledger.sql` |
| `stock_movements` | `business_id` | id, business_id, order_id, product_id, kind (deduct/restore), quantity, reason, created_at | UNIQUE `(order_id, product_id, kind)`; function `adjust_stock_atomic` | `migrations/proposed_phase2_stock_restoration.sql` (header says PROPOSED, NOT APPLIED) |

### 2.3 WhatsApp compliance

| Table / view | Tenant key | Columns | Constraints | Source |
|---|---|---|---|---|
| `whatsapp_consent_events` | `business_id` | id, business_id, phone, category (marketing), status (opted_in/opted_out), source, evidence, recorded_by, recorded_at | PK `id`; index (business_id, phone, recorded_at DESC, id DESC); append-only by design | `migrations/whatsapp_consent_and_templates.sql` |
| `whatsapp_marketing_consent_current` (view) | `business_id` | latest status per (business_id, phone) | `DISTINCT ON (business_id, phone)` | same file |
| `whatsapp_templates` | `business_id` | id, business_id, purpose, name, language, category, status, param_spec (jsonb), created_at, updated_at | UNIQUE `(business_id, name, language)`; code upserts with the same `on_conflict` | same file; `services/wa_templates.py:90` |

### 2.4 Security and operations

| Table | Tenant key | Columns | Notes | Source |
|---|---|---|---|---|
| `security_events` | `business_id` (nullable) | id, event_type, severity, username, ip, metadata, business_id, created_at | Part 1 DDL was applied by the owner and is **not in the repo** | `soc_04_security_event_counts.sql` header |
| `security_incidents`, `security_incident_notes`, `security_vulnerabilities`, `security_restrictions` | mixed | see `services/security_cases.py`, `services/security_center.py` | DDL not in repo | code |
| `admin_audit_logs` | `business_id` | actor_username, action, business_id, created_at | no FK per phase1 | code |
| `business_admin_notes`, `business_risk_flags` | `business_id` | notes / risk fields | no FK per phase1 | code |
| `platform_settings` | none | key, value, enabled, updated_at, updated_by | key-value | code |
| `job_runs` | none | id, job, status (ok/partial/error), started_at, finished_at, duration_ms, summary jsonb, error_code | indexes `(job, started_at DESC)`, `(started_at DESC)`; 60-day prune by app | `migrations/job_runs.sql` |
| `rate_limit_counters` | none | key (PK), window_start, hits | referenced only by RPCs, not by `.table()` | phase1 report |

## 3. Functions (RPC) called from code

| Function | Called from | Definition in repo? |
|---|---|---|
| `rl_hit`, `rl_peek`, `rl_clear` | `services/security.py` (only when `RATE_LIMIT_BACKEND=supabase`) | No. A SQL file was added and then deleted (see memory note, do not recreate without approval) |
| `increment_unread` | messaging code | No |
| `create_booking_atomic` | `services/booking_service.py` | No |
| `adjust_stock_atomic` | `services/stock_restore.py` | Yes, in `proposed_phase2_stock_restoration.sql` (PROPOSED, not confirmed applied) |
| `record_security_event` | `services/security*` | Only the 15-argument replacement (`soc_04_security_event_counts.sql`); original not in repo |
| `prune_security_events` | security code | No |

## 4. Open questions that block "known schema" status

Each must be answered with `P0_PRODUCTION_VERIFICATION_CHECKLIST.md`:

1. Does a unique constraint or unique index exist on `customers(phone, business_id)`, `carts(phone, business_id)`, `user_memory(phone, business_id)`? Code assumes yes for customers and carts, and a code comment says no for `user_memory`.
2. Is `messages.wa_message_id` unique (constraint or index)?
3. Which migrations in `backend/migrations/` are applied? (`billing_lifecycle_hardening.sql` is a no-op by design.)
4. Is RLS enabled on every public table, and which policies exist?
5. What are the foreign-key delete rules, and which tenant tables lack a business FK?
6. Do `rl_hit/rl_peek/rl_clear`, `create_booking_atomic`, `increment_unread` exist, and with what privileges and `SECURITY` mode?
7. Types of `businesses.id`, `orders.id`, `products.id`, and all `business_id` columns (integer vs bigint vs uuid).

## 5. Known inconsistencies in the repo (do not "fix" without approval)

- Two diverging billing DDL sources (`billing/stripe_service.py` ~2036 and `routes/saas_admin_routes.py` ~685; a second copy exists in `routes_saas/saas_admin_routes.py` ~293-327).
- `services/growth_service.py` ~531 includes a historical backfill `UPDATE` that sets `plan='active'` and a 10-year trial for businesses with no `trial_started_at`. It is flagged in the file as never to be run without review. Do not run it.
- Duplicate modules exist (`routes/tenant_router.py` and `services/tenant_router.py`; `routes/saas_admin_routes.py` and `routes_saas/saas_admin_routes.py`). Document, do not merge.

## 6. Procedure: founder takes a schema-only dump (no data)

Do this from your own machine. Claude does not run it. Use a read-only database role if you have one.

1. Get the direct or pooler connection string from the Supabase dashboard. Treat it as a secret: do not paste it into chat, a ticket, or a file in this repository.
2. Export it for the current shell session only, so it is not stored in shell history:
   - PowerShell: type `$env:PGPASSWORD = "<DB_PASSWORD>"` directly in your own terminal (not in a script file), and clear it afterwards with `Remove-Item Env:PGPASSWORD`.
   - bash: `read -s PGPASSWORD; export PGPASSWORD`, then `unset PGPASSWORD` afterwards.
3. Run (placeholders in angle brackets; replace them yourself):

```
pg_dump --schema-only --no-owner --no-privileges --no-comments \
  --schema=public \
  --host=<DB_HOST> --port=<DB_PORT> --username=<DB_USER> --dbname=<DB_NAME> \
  --file=wazibot_schema_only_<YYYYMMDD>.sql
```

   Notes:
   - `--schema-only` is what guarantees there are no rows. Never use `--data-only`, `--inserts`, or a plain `pg_dump` with no flag (that includes data).
   - Drop `--no-privileges` if you want the dump to contain GRANT/REVOKE statements, which are what show whether `anon` and `authenticated` are locked out. They contain role names only, not secrets. Keep them in a first dump you review privately.
   - Alternative from the Supabase CLI: `supabase db dump --schema public -f wazibot_schema_only_<YYYYMMDD>.sql` (schema only is the default; do not add `--data-only`).
4. **Before sharing or committing**, open the file and check:
   - It contains no `COPY ... FROM stdin` blocks and no `INSERT INTO` statements. `findstr /R /C:"^COPY" /C:"^INSERT" file.sql` (PowerShell: `Select-String -Pattern '^(COPY|INSERT)' file.sql`) must return nothing.
   - It contains no connection strings, passwords, API keys, JWTs, or webhook secrets. Function bodies and `COMMENT` text are the usual places a secret can hide, so search for `key`, `secret`, `token`, `password`, `eyJ`, `postgres://`.
   - Default values (for example `DEFAULT 'sk_...'`) do not embed a credential.
5. Store the dump **outside** the repository, or under a path covered by `.gitignore`. **Do not commit a dump that contains data or credentials**; even a clean schema dump should be committed only after the checks in step 4, and only to a private location the founder chooses (suggested name: `docs/ai-development/schema/wazibot_schema_only_<date>.sql`, committed only on explicit approval).
6. Tell Claude the file path. Claude will then diff it against this baseline and replace the UNVERIFIED markers with dated findings.
7. Delete the local `PGPASSWORD` variable and rotate the database password if it was ever exposed to any log or chat.
