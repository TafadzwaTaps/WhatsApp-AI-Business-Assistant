# Trial lifecycle audit (read-only) and proposed policy changes

Date: 2026-12-07. Source: security-engineer read-only review. **No enforcement logic has been changed.** Every change below needs founder approval.
Paths are relative to `backend/`. Items marked UNVERIFIED were not reviewed.

## Founder's preferred policy
Account and records stay accessible; existing orders stay manageable; premium AI and new automated orders/bookings pause; upgrade any time; no data deleted; clear messages; never charged without authorisation; Starter is paid (no permanent free plan).

## Current behaviour (summary)
1. Signup (`crud/businesses.py:40-45`) sets `billing_status="trialing"` and a hard-coded 30-day trial (not `TRIAL_DAYS`). `growth_service.start_trial` is then a no-op but returns an `ends_at` that was never stored.
2. Active trial = PRO (`core/plan_guard.py:202-207`). After expiry the tier is FREE immediately; the 24h grace in `get_access_status` (`:633-710`) only affects "restricted".
3. Only `trialing`/`trial` rows can become restricted (`:663-667`). Cancelled, unpaid, past-due beyond grace and "free" businesses are never restricted and keep automated WhatsApp ordering at FREE limits: **a de-facto permanent free plan**.
4. Expired trial: the bot still replies (menu, cart, FAQ); LLM capped at 50/day; checkout blocked after grace (`services/ai.py:2280-2292`, `1756-1768`, `1845-1858`); bookings blocked at expiry with no grace via the GROWTH gate (`ai.py:1955-1963`), including customers' own cancel/reschedule.
5. Owner access to orders, products, customers and settings is not gated (only broadcasts, campaigns, win-back, insights, opportunities, scheduled campaigns use `require_not_restricted`). Matches policy. Dashboard `_navGuard` UNVERIFIED.
6. Trial emails (`routes_saas/billing_routes.py:450-550`) are deduplicated via `crud/notification_ledger.py`. A legacy `POST /admin/trials/reminders` (`routes/expansion_routes.py:466-497`) sends WhatsApp with no dedupe or opt-out (probably matches no rows today, UNVERIFIED).
7. Email copy is wrong: "$5.99/month" (`services/email_service.py:413,457`) vs $4.99 in TIERS vs $1.99 in `growth_service.py:91`; says "read-only" and "AI replies are paused", which is not what happens.
8. Only Super Admin can restart (`admin_outreach_routes.py:194-236`, does not sync Stripe, allowed from cancelled/past_due) or extend (`services/trials.py`, syncs Stripe) a trial. Owners cannot reset their own trial, but a new signup with a new or empty email is possible (email optional, no phone uniqueness).
9. Stripe Checkout always collects a payment method; no path found that charges without authorisation. Subscribing mid-trial charges immediately and forfeits remaining trial days.
10. No trial-expiry data deletion found in reviewed code (`services/account_deletion.py` UNVERIFIED).

## Gaps vs policy
| Policy | Current | Gap |
|---|---|---|
| Records accessible | Core owner routes ungated | Likely met; `_navGuard` unverified |
| Premium AI pauses | LLM capped, deterministic replies continue | "Pause" undefined; emails overstate it |
| New automated orders/bookings pause | Checkout after 24h grace; bookings at expiry | Timing mismatch; customers lose self-service on existing bookings; `ai_new.py` path unverified |
| Applies to every non-paying state | Only expired trials | Cancelled/unpaid/lapsed/"free" unrestricted |
| No free plan | FREE tier usable; admin can set free+active | Contradiction |
| Upgrade any time | Yes; mid-trial upgrade drops trial days | Decision needed |
| Clear messages | Three different prices, "read-only", "14-day" comments, two banner sources | Copy and single source of truth |
| Never charged without authorisation | Met | None |

## Risks
- **High:** cancelling or lapsing payment gives unrestricted FREE-tier automated ordering; an expired trial is worse off than a cancelled subscriber.
- **Medium:** trial reset via a new signup; Super Admin restart can mask live Stripe past_due/cancelled state.
- **Low-Medium:** legacy WhatsApp reminder job has no dedupe; ledger fallback is not multi-worker safe.
- Fail-open: restriction checks in `ai.py` fail open on DB errors (availability choice).
- Expired trial with no `trial_ends_at` gets grace forever (`plan_guard.py:691-697`).

## Proposed changes (NOT implemented; need approval)
### Backend
1. One helper `is_entitled_to_automation(business_id)`; extend `get_access_status` additively with `reason` (`trial_expired | cancelled | unpaid | no_plan`) and restrict non-paying non-trial statuses. Behind env flag `RESTRICT_NON_PAYING` (off by default) for rollback.
2. Bookings: use the same grace rule; always allow customers to view, cancel and reschedule existing bookings; block only new bookings when restricted.
3. Define "premium AI paused" (recommended: no LLM calls when restricted; deterministic replies plus a polite "not taking new orders" notice). **Product decision.**
4. Treat FREE as "restricted, manage only", not a usable plan; keep `TIERS["free"]` in the API for compatibility.
5. `create_business` uses `TRIAL_DAYS`; `start_trial` returns stored dates.
6. Route the legacy WhatsApp reminder job through the ledger, or disable it.
7. `restart-trial`: refuse when a live Stripe subscription exists, or route via `trials.extend_trial`.
8. Signup abuse (verified email before PRO trial, soft duplicate-phone check): needs privacy and impact review.
9. Expired trial with no `trial_ends_at`: expire at `trial_started_at + TRIAL_DAYS`.
10. Confirm `ai_new.py` is not routed, or add the same checks.

### Web
- Single status source `/trial/status`; show `reason`. Banners: trial (N days), grace (hours), paused (reason), each with "Your data is safe; orders and customers remain available" and an Upgrade button.
- Keep Orders, Products, Customers, Settings open in `_navGuard`.
- Checkout note on mid-trial upgrade (charged today; trial days kept or not, per decision).

### Mobile (`C:\Users\manix\Wazibot-Mobile`, describe only)
- Read the same `/trial/status` fields; never block order/customer/product management; pause banner with upgrade link to web checkout; handle 403 `trial_restricted` as an upgrade prompt. Also fix the bookings toast at `frontend/app/bookings.tsx:125` once the bookings rule is decided.

### Emails
- Price from config, not literals. Replace "read-only" with: "Your account and records stay available. Automated WhatsApp orders, bookings and premium AI replies are paused until you subscribe. Nothing is deleted, and you are never charged unless you subscribe with a payment method."
- Optional grace/day-0 notice; a "plan lapsed" email if restriction extends to cancelled/unpaid.

## Existing-customer impact
- Cancelled, unpaid, past-due-beyond-grace: would lose automated ordering (largest change; notify in advance).
- `free`/null legacy rows and admin free+active overrides: decide whether to grandfather.
- Expired trials: bookings and LLM behaviour change only.
- Paying Starter: unchanged, but never get WhatsApp bookings (GROWTH gate) — confirm intended.
- `trialing` with no end date: move from grace-forever to expired.

## Rollout and rollback
No schema change for the core rule. Ship behind the flag, off. Before enabling, run a read-only count by `billing_status` and `subscription_tier` (needs founder approval for production read). Confirm the `notification_log` table exists before new email kinds. Rollback: flag off.

## Tests to add (none run yet)
`test_plan_guard.py` (each status, flag on/off), `test_billing_lifecycle.py`, AI flow (browse ok, checkout paused, existing bookings manageable, LLM not called), email idempotency and copy, `restart-trial` refused with live Stripe subscription, signup uses `TRIAL_DAYS`.

## Not reviewed
`static/dashboard.js` `_navGuard`/banner, `services/account_deletion.py`, `services/data_export.py`, scheduled-campaign runner, other cron senders, mobile repo; live schema defaults and production status distribution.
