# P0 Worker Reliability (background jobs, cron endpoints, rate limiting)

Status: code changes made, not committed or deployed. Date: 2026-12-13.

## Key dependency
Cross-instance exactly-once behaviour depends on the `notification_log` table with `UNIQUE (business_id, kind, period_key)`
(`backend/migrations/notification_ledger.sql`). Where code uses `claim(..., table_only=True)` (booking reminders, monthly
report, payment reminders) a MISSING table means NO cross-process protection (claim returns True). Check it first (list below).
Likewise inbound WhatsApp de-duplication across instances depends on the unique index on `messages.wa_message_id`
(docs record it as present in the live catalog; re-verify).

## Findings

| # | Item | Class | Result / action |
|---|------|-------|-----------------|
| 1 | Booking reminders: every instance runs the 30-min loop | Confirmed (only duplicate-prone if `notification_log` missing) | Per-booking claim already exists. Added slot claim `job_runs.claim_run("booking_reminders", slot)` so one instance sweeps per 25-min slot; fail-open (per-unit claims remain the guard). |
| 2 | Monthly report: restart/deploy after 08:00 on the 1st sleeps to next month, so the month's reports are lost | Confirmed (lost job) | Start-up catch-up on days 1-3 (after 08:00 UTC), 2-5 min jitter, safe because each business is claimed once per month. Disabled under pytest and by `REPORT_STARTUP_CATCHUP=0`. |
| 3 | Monthly report uses a stale `features_json` snapshot for the "already sent" check and overwrites `features_json` with it after sending | Confirmed (duplicate + lost-update of dashboard settings) | Fresh re-read of `last_monthly_report` before sending; marker write merges into a fresh copy. |
| 4 | Scheduled campaigns claim (`pending`->`processing`, conditional UPDATE), stalled sweep, no auto re-send | False positive (correct) | Verified by tests. Residual: a campaign running >60 min is marked failed by the sweep while still sending (potential, rare). No retries by design (at-most-once). |
| 5 | Scheduled campaigns had no plan check at send time | Confirmed | Added `_campaign_entitlement` (GROWTH tier + trial/grace restriction via read-only `core.plan_guard`). `lapsed`: stays `pending` (goes out if plan restored), marked `failed`/`plan_required` once >7 days overdue (never deleted). `retry` (lookup failed): nothing sent, stays pending. Response adds `skipped_plan_lapsed`, `skipped_plan_unverified`. |
| 6 | `/broadcast` plan check | False positive | Already `require_plan("STARTER")` + restriction + email-verified guards. Unchanged. |
| 7 | `/webhook/recover-unanswered`: per-customer lock is per process | Confirmed (2 instances replaying concurrently) | Added in-flight claim `recover_inflight` held only during replay then released; `has_reply_since` still covers sequential runs. Dry-run default and secret check untouched. |
| 8 | Inbound dedup: `message_exists` read-then-write | Mitigated | Correctness rests on the unique `messages.wa_message_id` insert guard (duplicate -> ignored). With 1 instance the per-customer lock also serialises. Without the unique index, 2 instances could double-reply. No code-only defense added (an extra query per message; the right fix is the index). Verify index. |
| 9 | Trial warnings (`billing_routes.py`, not edited) | Potential | Uses `claim()` without `table_only`: falls back to a process-local features_json marker if the table is missing; with the table it is atomic. Claim-then-send means a crash between them loses one email (at-most-once, accepted). |
| 10 | Cart cleanup / account purge | False positive | Idempotent deletes; purge is tracked by job_runs. |
| 11 | `restrictions.py` refresh thread, `security_events` writer | False positive for duplicates | Read-only cache refresh per process; events are append-only. Per-process staleness bounded by CACHE_SECONDS/STALE_SECONDS. No change. |
| 12 | `TRUSTED_PROXY_DEPTH` invalid ("abc") or 0 raised inside `rate_limit`, which swallowed it and silently disabled IP limiting | Confirmed | Value parsed defensively, clamped to 1..10; unexpected limiter errors now logged at WARNING (type only, once/min). |
| 13 | Shared limiter (`RATE_LIMIT_BACKEND=supabase`) when RPC/table missing or returns junk | False positive (verified) | Falls back to per-process memory for 60 s, then retries; never disables limiting. Tests added. Note `backend/sql/rate_limit_shared.sql` is NOT in the repo (the `rl_hit/rl_peek/rl_clear` SQL is only referenced in docs). Locate/recreate before enabling. |
| 14 | `business_llm_quota_ok` failed open | Confirmed | Now fails closed (False -> rule-based path). `test_business_llm_quota_ok_fails_open_on_error` renamed/inverted to match the approved requirement. |
| 15 | Per-business limits | Verified | `check_account_write` keys by business id (default 600 writes/min, `USER_WRITE_LIMIT_PER_MIN`); public/IP limits keyed by IP. Webhook and ai_reply limits are memory-only by design (per process). |

## Client-IP / proxy-trust assumptions
- Render appends the connecting peer to `X-Forwarded-For`; code takes the value `TRUSTED_PROXY_DEPTH` from the end (default 1).
- With Cloudflare in front, the last value is a Cloudflare edge IP, so IP limits would bucket by edge. Preferred safe config:
  Cloudflare Worker stamps `X-WZ-Edge` = `EDGE_SHARED_SECRET`; the code then trusts `CF-Connecting-IP` only when the secret matches
  (direct onrender.com requests cannot forge it). Do NOT set `TRUSTED_PROXY_DEPTH=2` unless the origin is reachable only through
  Cloudflare, otherwise a client can forge the leading values.
- Nothing is hardcoded; all via env.

## Founder-run read-only verification list (env names only; no values to share)
1. Supabase SQL editor: `select to_regclass('public.notification_log');` (must not be NULL) and
   `select count(*) from information_schema.table_constraints where table_name='notification_log' and constraint_type='UNIQUE';` (>=1).
2. `select indexdef from pg_indexes where tablename='messages' and indexdef ilike '%wa_message_id%';` (must be UNIQUE).
3. `select to_regclass('public.job_runs');` and check Super Admin job-runs view shows recent `booking_reminders`, `monthly_report`, `scheduled_campaigns`.
4. `select proname from pg_proc where proname in ('rl_hit','rl_peek','rl_clear');` (3 rows) before enabling `RATE_LIMIT_BACKEND=supabase`.
5. Render dashboard (read only): confirm instance count and whether `WEB_CONCURRENCY` is set; confirm `CRON_SECRET`, `RATE_LIMIT_BACKEND`,
   `TRUSTED_PROXY_DEPTH`, `EDGE_SHARED_SECRET` are set or unset as intended (report set/unset only).
6. Check cron schedules call `/campaigns/scheduled/run`, `/billing/trial-warnings`, `/billing/purge-deleted-accounts`, `/webhook/recover-unanswered` (dry_run default) with the secret header.
7. In logs after deploy, search for `claim_run`, `report_scheduler: start-up catch-up`, `rate_limit internal error`, `campaign entitlement check failed`.

## Proposed main.py diff (main.py is owned by another agent; not applied)
```diff
@@ scheduler block (~line 881)
-# Fires every Monday at 08:00 UTC. Fails silently if email not configured.
+# Monthly (1st, 08:00 UTC) with a start-up catch-up on days 1-3. Fails silently if email not configured.
@@ (~line 890)
     if _workers > 1:
         log.warning("WEB_CONCURRENCY=%d: ... (duplicate sends and concurrent state edits are possible).", _workers)
+    if not os.getenv("RATE_LIMIT_BACKEND", "").strip():
+        log.warning("RATE_LIMIT_BACKEND unset: rate limits are per process (set 'supabase' once rl_hit exists "
+                    "if running more than one instance).")
```
Both are log/comment only. Multi-instance duplicate protection is delivered by `notification_log`, not by main.py.

## Rollback
All changes are additive and local to the listed files; revert them with git. `REPORT_STARTUP_CATCHUP=0` disables only the catch-up. Job-slot rows (`kind` like `job:%`, business_id 0) are pruned after 7 days and can be deleted safely.
