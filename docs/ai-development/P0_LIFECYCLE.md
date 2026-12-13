# P0 Lifecycle: restriction, trial reuse, upgrade during trial

All behaviour below is behind flags that default to OFF. Nothing was deployed or applied.

## Flags

| Variable | Default | Effect when on |
|---|---|---|
| `BILLING_RESTRICT_LAPSED_SUBSCRIPTIONS` | off | Restricts cancelled / unpaid / paused / past-due-beyond-grace accounts, and adds the WhatsApp, AI and public-store gates for expired trials |
| `BILLING_PAST_DUE_GRACE_DAYS` | 3 (existing) | Payment-failure grace |
| `TRIAL_REUSE_CHECK` | off | A reused identity gets an account but no new trial |
| `TRIAL_IDENTITY_SALT` | empty | HMAC key for stored identity hashes. Set once before enabling; changing it forgets history |
| `STRIPE_PRESERVE_TRIAL_DAYS` | off | Checkout carries the remaining trial into Stripe (`subscription_data.trial_end`) |

## Lifecycle states

| State | Restricted, flag off | Restricted, flag on |
|---|---|---|
| Trial active; expired under 24h; paid active; cancel scheduled (still `active`); past-due within grace | no | no |
| Trial expired beyond 24h grace | yes (existing) | yes |
| Cancelled (ended), unpaid, paused, past-due beyond grace | no | yes |
| Plan unreadable (outage) | no | no |

Restricted with the flag on:
- WhatsApp: the engine is not run; the customer gets "Sorry, this business can't take new orders right now. Please contact them directly." at most once per 30 minutes. Inbound messages are stored before this point. Only replies to inbound messages.
- No LLM calls (`check_ai_usage_limit`).
- Public product checkout returns 409 with the same neutral text.
- Premium routes, analytics, broadcasts and scheduled campaigns: blocked by the existing plan checks.
- Kept: login, records, order and booking management, exports, billing, security, support, payment callbacks.

With the flag off, an expired trial keeps its existing behaviour (checkout steps refused, browsing works).

### In-flight transactions

An order or booking that already exists may finish: conversation states `awaiting_payment`, `awaiting_proof`, `awaiting_fulfillment`, `awaiting_address`, `awaiting_cancel_confirm`, `awaiting_reminder_response`, `survey`, `reschedule_*`, and any message containing "cancel". Cart, confirm, checkout and new-booking states have written nothing yet, so they are stopped.

### Public booking page

`POST /api/public/booking/{slug}` (`routes/booking_routes.py`) is gated: a restricted business gets 409 with the neutral pause message.

## Trial reuse

Checked at signup when `TRIAL_REUSE_CHECK` is on:
- Normalised owner email (case, `+tag`, Gmail dots, googlemail) and dedicated WhatsApp phone_number_id: match means no new trial.
- Business contact number: flagged for review only.
- No IP or device fingerprinting.

A withheld trial is stored as `trialing` with `trial_ends_at` = signup time, so the account behaves as an expired trial (24h grace, then restricted). The signup response then includes `trial_granted: false`.

`migrations/20261213_01_trial_claims.sql` (not applied) makes the check atomic and keeps history after account deletion. Without it only live accounts are compared by email.

Not covered: a phone number id changed later in Settings; signups made while the flag was off are not in `trial_claims`. Admin trial extensions are already audit-logged by both extend-trial routes.

### Review and appeal

1. Find flagged accounts: `subscription_events` rows whose source starts with `trial_reuse_review:` (also the `TRIAL_REUSE_REVIEW` log line).
2. The owner contacts support.
3. A super admin verifies ownership and, if legitimate, uses the existing extend-trial action with a reason. That restores the trial and is audit-logged.

## Upgrade during trial

With `STRIPE_PRESERVE_TRIAL_DAYS` on, Checkout receives `trial_end` = the stored `trial_ends_at` when it is between 49 hours and 730 days away. The response adds `trial_preserved` and `first_billing_date` (null means charged immediately). The date is copied, never pushed later; plan changes do not send `trial_end`; the existing live-subscription guard still prevents a second subscription. With under 49 hours left, the customer is charged immediately (current behaviour) and the UI should say so.

Stripe requires `trial_end` to be at least 48 hours ahead. This comes from API knowledge and was not verified against live or test Stripe; confirm with a test-mode Checkout before enabling.

Also check before enabling: the pricing/checkout UI copy shows the first billing date; no "subscription confirmed" email is sent when a preserved trial converts; Stripe's own trial-reminder email settings.

## Rollback

Unset the flag concerned. The migration is additive; rollback is `DROP TABLE IF EXISTS public.trial_claims;`.
