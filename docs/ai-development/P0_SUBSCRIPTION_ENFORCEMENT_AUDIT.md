# P0 Subscription Enforcement Audit (PLAN work package)

Date: 2026-12-13. Scope: backend plan/billing enforcement. Synthetic data only; no production access.
Line numbers refer to the working tree after this change (`backend/core/plan_guard.py` = PG).

## 1. Commercial model vs internal enums (no renames)

| Commercial (customer-facing) | Internal representation |
|---|---|
| 30-day free trial | `billing_status` = `trialing` + `trial_ends_at` (set at signup, `crud/businesses.py:43-45`); `_normalise_tier` gives **PRO-level** entitlements while active (PG:240) |
| Starter | `subscription_tier` = `starter` -> `STARTER` |
| Growth | `growth` (legacy alias `business`) -> `GROWTH` |
| Custom | `enterprise` (legacy alias) -> internal `PRO`; Checkout refuses it (`enterprise_contact_sales`, `billing/stripe_service.py:623`) |
| (not a product) | internal `FREE` = "no paid entitlement": expired trial, cancelled, unpaid, legacy rows. Never sold; never shown as a plan to customers by this work. Internal `PRO` = the Custom/trial ceiling. |

Existing entitlements/limits were not removed or renamed. (Note: UI copy in `PG _PLAN_LABELS` and messages still prints "Free"/"Pro" in 403 text. Customer-facing wording change is a founder/frontend decision, listed in section 7.)

## 2. Findings

Legend: C = confirmed, P = potential, FP = false positive, CFG = production-config (cannot be verified from code).

| # | Finding | Class | Action |
|---|---|---|---|
| 1 | `check_ai_usage_limit` failed OPEN on usage-count error; `get_ai_daily_limit` returned unlimited on error | C | FIXED: error -> lowest-tier cap / degraded quota dict -> LLM skipped, deterministic path continues |
| 2 | `get_product_limit` / `check_product_limit` failed OPEN | C | FIXED: FREE limit; count/plan failure -> `plan_check_unavailable` (create refused, retryable; PATCH/DELETE/import untouched) |
| 3 | `_get_business_plan` returned FREE on any read error, so a transient blip made a paying business look unpaid (premium 403s, bookings/campaign gating) | C | FIXED: 1 retry, then last-known-good (<= `PLAN_GUARD_STALE_MAX_SECONDS`, default 1h), else flagged `lookup_failed`; `require_plan` -> 503 (not 403/downgrade). No DB write ever happens on a read error |
| 4 | Is `cancelled`/`expired` ever written because of a read error? | FP | Only Stripe-sourced `_sync_subscription` writes status; `_fetch_subscription` raises on non-`resource_missing` errors (stripe_service.py:1442). `expired` is never written by code (expired trial stays `trialing` with past `trial_ends_at`, evaluated at read time) |
| 5 | Past-due grace | C (verified) | Actual value already 3 days in both `PG:78` and `stripe_service._past_due_grace_days` (:422), same env var `BILLING_PAST_DUE_GRACE_DAYS`, invalid value -> 3. No change needed. Bounded: after grace `past_due` -> `unpaid` -> FREE |
| 6 | Past-due with `payment_failed_at` NULL = grace never expires | P | Only when billing migration not applied (column absent) or a legacy row. `_sync_subscription` always stamps it on `past_due` (stripe_service.py:1586). Founder/ops: confirm `billing_lifecycle_hardening.sql` is applied in prod (CFG) |
| 7 | Stripe retry schedule vs 3-day grace | CFG | Stripe dashboard Smart Retries / "after all retries" action decides when Stripe itself moves to `unpaid`/`canceled`. Code grace (3d) is the hard ceiling for entitlements regardless. Verify dashboard retry window is >= 3 days or intentionally shorter |
| 8 | Stripe webhook idempotency / retry | C (OK) | Signature verified; env mismatch rejected; ledger `already_processed` -> `claim_event` (PK insert) -> handler -> `mark_processed`; handler exception -> `mark_failed` + HTTP 500; concurrent delivery -> 409; all non-2xx so Stripe retries (`billing_routes.py:635`). Handlers are state-convergent (re-read Stripe). `_load_biz` raises on outage (no silent "unknown business"). Ledger table missing -> fails open (processes; safe because convergent) |
| 9 | Scheduled campaigns created during trial/paid still send after cancellation/expiry: runner checks only email verification and admin `feature_blocked("campaigns")`, no plan check at send time (`routes/growth_routes.py:540-550`; `services/campaign_service.py:249,332`) | C (NOT enforced) | Not my file. Proposal: call `core.plan_guard.get_access_status(bid)["restricted"]` / `feature_access("campaigns", bid)` in the runner |
| 10 | After a subscription is **cancelled/unpaid/paused**, WhatsApp AI replies and new orders are NOT paused: `get_access_status` only restricts expired trials (`services/ai.py:1763,1851,2286`, `webhook_routes.py:541` is admin-restriction only). Deterministic ordering stays on; LLM cap drops to 50/day (FREE) | C (NOT enforced) | Added opt-in `BILLING_RESTRICT_LAPSED_SUBSCRIPTIONS` (default OFF = zero behaviour change) in `get_access_status` (PG:759). Founder decision to enable (section 7) |
| 11 | Trial abuse: every `create_business` grants a new 30-day trial (`crud/businesses.py:43`). Dedup only on email + WhatsApp phone-id at signup (`routes/auth_routes.py:194,206`). A new email + new username = new trial; no phone/payment-fingerprint/IP dedup | C (gap) | Proposal only (section 7) |
| 12 | Trial extension | FP | `services/trials.py` is super-admin only, refuses `active/paid`, max 90 days, moves Stripe trial first |
| 13 | Duplicate subscription on upgrade during trial | FP (guarded) | Trial is owned by WaziBot (no Stripe `trial_period_days`, asserted by `test_billing_lifecycle.py:259`). `create_checkout_session` asks Stripe for live subs on the verified customer (`stripe_service.py:654`) and returns `already_subscribed`; idempotency key per 5 min window; `_sync_subscription` rejects a second live sub (`DUPLICATE_ACTIVE_SUBSCRIPTION`, :1553). Remaining trial days are forfeited on first payment (status -> `active`); not a bug, but a product decision (section 7) |
| 14 | `get_access_status` for `lookup_failed` | design | Returns not restricted (an infrastructure error must not tell end-customers "business is not accepting orders"). The costly premium path (LLM) still fails closed |
| 15 | `ai_usage_tracker.business_llm_quota_ok` has its own `except -> True` | P | Unreachable for plan/limit errors now (`check_ai_usage_limit` no longer raises); only an unrelated `emit` failure could reach it. Not my file; left |
| 16 | `growth_service.py` docs say trial = 14 days; real code = 30; its SQL backfill gives a 10-year trial to rows without `trial_started_at` | P | Docs mismatch / one-off migration text only; verify prod rows (CFG). Not edited |

## 3. Lifecycle x capability matrix

E = enforced (where). N = NOT enforced. "kept" = intentionally never blocked.
Trial-active and paid-active grant premium. Columns: Trial (active) / Trial expired (after 24h grace) / Paid active / Cancelled-at-period-end (still `active` until Stripe sends `deleted`) / Cancelled (ended) / Past-due in 3d grace / Past-due beyond grace (`unpaid`).

| Capability | Trial active | Trial expired | Paid active | Cancel scheduled | Cancelled ended | Past-due <=3d | Unpaid / past-due >3d |
|---|---|---|---|---|---|---|---|
| Login, records, exports, subscription mgmt, security, support | kept | kept | kept | kept | kept | kept | kept (billing routes use `require_business` only; `billing_routes.py:86-176`) |
| Orders / bookings *management* (dashboard) | allowed | allowed (orders); bookings routes need GROWTH `expansion_routes.py:118-411` | allowed | allowed | orders allowed; bookings E blocked (GROWTH) | allowed | orders allowed; bookings blocked |
| AI WhatsApp replies: LLM calls | allowed, 'PRO' unlimited | E cap 50/day (PG:610 via `ai_usage_tracker.py:86`) | E per tier (200/1000/unlimited) | per tier | E cap 50 | per tier | E cap 50 |
| AI WhatsApp replies / new customer orders (deterministic flow) | allowed | E paused after grace: `ai.py:1763,1851,2286` (`get_access_status`) | allowed | allowed | **N** (unless `BILLING_RESTRICT_LAPSED_SUBSCRIPTIONS=1`, PG:759) | allowed | **N** (same flag) |
| Automated bookings (WhatsApp booking + reminders) | allowed | E blocked (GROWTH gate `ai.py:1959`, `booking_service.py:1452`) | E GROWTH+ | allowed | E blocked | per tier | E blocked |
| Broadcasts / campaigns (manual) | allowed | E 403 `business_routes.py:1338,1516` (STARTER + `require_not_restricted`) | E STARTER+ | allowed | E 403 (tier FREE) | per tier | E 403 |
| Scheduled campaigns: create | allowed | E (GROWTH + restricted) `growth_routes.py:358` | E GROWTH+ | allowed | E 403 | per tier | E 403 |
| Scheduled campaigns: **send** by cron | allowed | **N** (no plan check at send, `growth_routes.py:540-550`) | allowed | allowed | **N** | allowed | **N** |
| Win-back / growth & opportunity insights (premium AI recommendations) | allowed | E (`growth_routes.py:99,133,243`) | E GROWTH+ | allowed | E | per tier | E |
| Advanced analytics | allowed | E `business_routes.py:1676` (`feature_access`) | E GROWTH+ | allowed | E | per tier | E |
| Image understanding (vision LLM) | allowed | E `webhook_routes.py:847` | E GROWTH+ | allowed | E | per tier | E |
| Product count limit | unlimited | E 10 (`business_routes.py:1043`) | E 25 / unlimited | per tier | E 10 | per tier | E 10 |
| Plan lookup / count / usage read error | n/a | | | | | | covered by fail-closed (section 4) |

Cancel scheduled: Stripe keeps status `active` and `cancel_at_period_end=true`; entitlements stay until the `customer.subscription.deleted` sync flips status to `cancelled` + tier `free` (`stripe_service.py:1568-1569`). Paid access therefore ends at the Stripe effective date, not at click time.

## 4. Fail-closed behaviour implemented (PG)

* `_get_business_plan` (PG:138): retry once -> last-known-good snapshot (never persisted, grace re-evaluated on stale data) -> `lookup_failed`.
* `require_plan` (PG:352): `lookup_failed` -> HTTP 503 `plan_check_unavailable` + `Retry-After` (FREE-minimum routes unaffected).
* `feature_access`: unverifiable -> FREE -> premium denied.
* `get_ai_daily_limit` (PG:610): error -> FREE cap (50), never unlimited.
* `check_ai_usage_limit` (PG:627): count error -> `{"error":"ai_quota","degraded":true}`; `should_call_llm` then returns False, so the reply uses the rule-based flow. Orders and payments are not blocked; only the paid LLM call is skipped.
* `get_product_limit`/`check_product_limit`: error -> FREE limit / `plan_check_unavailable`; only new product creation is refused.
* `get_access_status`: unverifiable -> not restricted (flagged) so end-customers' orders are not blocked by an outage.
* Tests changed (justified): `tests/test_phase12_cost_optimization.py` two tests asserted the old fail-open contract; renamed `*_fails_closed_*` and inverted.

## 5. Env settings

| Variable | Default | Purpose |
|---|---|---|
| `BILLING_PAST_DUE_GRACE_DAYS` | 3 (existing) | payment-failure grace; invalid -> 3; 0 = no grace |
| `PLAN_GUARD_STALE_MAX_SECONDS` | 3600 | max age of last-known-good plan used during a read outage |
| `BILLING_RESTRICT_LAPSED_SUBSCRIPTIONS` | off | pause new premium automation for cancelled/unpaid/paused businesses (like expired trial) |

## 6. Tests

`backend/tests/test_p0_plan_enforcement.py` (32 tests): lifecycle entitlements, grace, `require_plan`/`require_not_restricted`/`feature_access`/product limit enforcement, every fail-closed path, no-write-on-error, stale bound, webhook 500/409/duplicate/success + route non-2xx mapping.

## 7. Proposals needing founder approval (not implemented)

1. Enable `BILLING_RESTRICT_LAPSED_SUBSCRIPTIONS=1` (review legacy `cancelled` tenants first; end-customers of those tenants will see "not accepting orders").
2. Plan check at send time in the scheduled-campaign runner and booking-reminder cron (owners: `routes/growth_routes.py`, `services/campaign_service.py`) - one `get_access_status`/`feature_access` call per campaign.
3. Trial-abuse hardening: one trial per owner email domain-normalised (gmail dots/plus), per WhatsApp business phone, and per Stripe payment-method fingerprint; flag repeat signups for admin review. Needs schema (e.g. `trial_consumed_at`, fingerprint table) - schema owner.
4. Carry remaining trial days into the first paid period (Stripe `trial_end`) instead of forfeiting them, if desired commercially.
5. Customer-facing copy: replace "Free"/"Pro" labels in 403 messages with "trial ended"/"Custom" wording (`_PLAN_LABELS`, `check_trial_status` messages) - needs frontend/copy alignment.
6. Ops (CFG): confirm `billing_lifecycle_hardening.sql` applied; Stripe retry window; webhook endpoint subscribed to `invoice.payment_failed`, `customer.subscription.*`, `checkout.session.completed`.
