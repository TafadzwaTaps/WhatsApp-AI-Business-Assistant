# WaziBot P0 Finalization Report (2026-12-13)

## Status: READY FOR STAGING (not ready for production)

- **Staging:** the code passes its local tests and two independent reviews. Do the staging conditions in section 22 first.
- **Production:** blocked until the checks in sections 3, 4 and 11 are done. The production database, environment variables and Meta settings were not looked at.
- **Limit of the evidence:** backend tests run against a fake database. None of the new SQL has ever been executed.

Nothing was committed, pushed, deployed, migrated or built. No live Stripe, PayPal, Meta, Render or Supabase setting was changed, no message or notification was sent, and no `.env` or credential file was read.

One thing to know: during browser testing, the local dashboard tried to call `https://wazibothq.com/auth/login` twice, because that address is hardcoded in the page script. The browser stopped each attempt at the CORS preflight, so only an `OPTIONS` request reached production and no password was sent. The values were synthetic test values. The test harness was then changed to keep all calls local.

## 1. Completed improvements

- Production refuses a missing, weak or short (under 32 characters) `SECRET_KEY`; a business token without `business_id` gets 401.
- Encryption keys can be rotated (`FERNET_KEYS`, `scripts/reencrypt_secrets.py`).
- Plan, product and AI limits fail closed. A payer is not downgraded by a read error (last known plan, 1 hour).
- Campaigns are plan-checked at send time. Scheduled jobs and replay recovery use claims so two instances do not both act.
- Business routes take the business from the sign-in token through one helper; exception text no longer appears in several 500 responses.
- XSS escaping in dashboard, inbox and admin outreach.
- Lapsed-subscription restriction, trial reuse check and trial preservation, all off by default.
- `/payment/webhook` and PayPal DENIED hardened.
- Graph API default moved to v25.0.
- CI workflow, secret scan, and opt-in real-database tests written.
- Mobile: Expo Doctor, lint and tests clean.
- Fixes from the final review: lapsed voice notes now get the pause notice; trial identity hashes are always keyed; payment flags accept `on`; a weak test tightened; stale documents corrected.

Behaviour changes **not** behind a flag (check these in staging): the items in the first four bullets; the shared-number picker needs 3+ characters and a unique match; `/payment/webhook` rejects amounts of 0 or less, bad references, and wrong `currency` or `business_id` when sent; a super admin session with no business gets 403 on business routes; the monthly report start-up catch-up is on by default; signup re-checks email and phone ID inside a lock; CSP adds `upgrade-insecure-requests`; Graph v25.0.

## 2. Remaining vulnerabilities and weaknesses

The independent security review of the finalization changes found no Critical, High or Medium issue. It was a static, limited review and does not show the system is secure. Still open:

| Severity | Item |
|---|---|
| Unknown | Production row-level security, grants, indexes and functions are unverified |
| Low | Trial reuse (flag on): a previously used WhatsApp number added later through `PATCH /me` or onboarding is not checked |
| Low | A crash during a message replay leaves its `recover_inflight` claim, so that one message is skipped afterwards |
| Low | `POST /payments/manual/confirm` returns 403 for another business's order and 404 for an unknown one, so order IDs can be probed. An existing test asserts the 403 |
| Low | `crud/messages.get_recent_messages(customer_id)` has no business filter (caller: `services/conversation_context.py`) |
| Low | CSP still allows `unsafe-inline` (kept so pages keep working) |
| Low | PayPal DENIED cannot be matched when the event or order has no PayPal order ID |
| Residual | `/payment/webhook` uses one shared secret with no HMAC, timestamp or transaction ID |
| Residual | Shared rate limiter uses a fixed window (about twice the limit at a boundary) and falls back to per-process memory |
| Residual | Mobile: `npm` reports 62 vulnerabilities (2 critical, 12 high); not triaged |
| Temporary | `ALLOW_LEGACY_PLAINTEXT_PASSWORDS` is still on |
| Unverified | `verify_paypal_webhook_signature` re-serialises the body; test real events in the PayPal sandbox |

**Non-security bugs found, not changed** (both are in the committed code):

1. **Handoff internal notes were never saved.** Fixed afterwards as a separate change (section 25); it works only once its migration is applied.
2. **The dashboard is blank after a reload** until a menu item is clicked: `init()` in `static/dashboard.js` never opens a section. Seen locally.

## 3. Production verification SQL

`backend/sql/verify_production_readonly.sql`: one `SELECT` that creates and changes nothing. Run it in the Supabase SQL Editor as the default role and filter for `FAIL`, then `REVIEW`. Output is counts and object names only. It covers RLS, policies, API-role privileges, unique indexes and duplicate counts, foreign keys, expected tables, functions, key types, password counts and the rate-limit objects. **It has never been run**; if it errors, send back the error message only.

Read the rate-limit rows (check 13) carefully: the rate-limit SQL may already be applied. It was added to the repository and deleted 11 minutes later, and the earlier schema dump shows `rate_limit_counters`. Your note of 2026-11-27 about deleting applied SQL files does not mention this file, so this is only a possibility.

## 4. Environment checklist

Record present/absent only; never copy secret values.

| Variable | Needed state |
|---|---|
| `SECRET_KEY` | **Check before deploying.** 32+ characters and not a known weak value, or the app will not start. See `P0_SECRET_KEY_VERIFICATION.md`. Rotating it also breaks unsubscribe links in sent emails |
| `WA_GRAPH_VERSION` | **Check before deploying.** If absent, deploying moves to v25.0 at once. If set, it overrides the new default |
| `FERNET_KEY` / `FERNET_KEYS` | Present; `FERNET_KEYS` only when rotating |
| `ALLOW_LEGACY_PLAINTEXT_PASSWORDS` | Leave on for now (section 9) |
| `BILLING_RESTRICT_LAPSED_SUBSCRIPTIONS` | Unchanged until you approve |
| `TRIAL_REUSE_CHECK`, `TRIAL_IDENTITY_SALT`, `STRIPE_PRESERVE_TRIAL_DAYS` | Off; set the salt before ever enabling the check |
| `PAYMENT_WEBHOOK_SECRET`, `_BUSINESS_IDS`, `_REQUIRE_BUSINESS_ID`, `_REQUIRE_CURRENCY` | Leave the secret unset if the endpoint is unused (it then answers 503) |
| `RATE_LIMIT_BACKEND` | Unset until section 10 is done |
| `PLAN_GUARD_STALE_MAX_SECONDS` | Optional, default 3600 |
| `REPORT_STARTUP_CATCHUP` | Default on; set `0` in any environment that must not send email |
| `TRUSTED_PROXY_DEPTH`, `EDGE_SHARED_SECRET` | See `P0_PRODUCTION_VERIFICATION_CHECKLIST.md` |
| `COOKIE_AUTH_ENABLED` | **Staging only:** needed for staging web pages to call staging (section 22) |

## 5. Subscription lifecycle

With the restriction flag on, cancelled, unpaid, paused and past-due-beyond-grace accounts (and expired trials) get: no AI engine, a neutral pause message at most once per 30 minutes, no LLM calls, and a 409 on public checkout and public booking. Login, records, billing, support and in-progress orders or bookings keep working. An unreadable plan never restricts. State table: `P0_LIFECYCLE.md`. Tests: `test_p0_lifecycle_states.py`, `test_p0_lifecycle_public_booking.py`, `test_p0_plan_enforcement.py` (mocked).

With the flag off, expired trials behave as before. Review old `cancelled` accounts before enabling: they would lose live inbox and handoff.

## 6. Trial abuse

With `TRIAL_REUSE_CHECK` on, a reused normalised owner email or dedicated WhatsApp number still creates an account but grants no new trial (`trial_granted: false`). A reused contact number is only flagged. No IP or device fingerprinting. Appeals use the existing audit-logged extend-trial actions. Without the `trial_claims` migration only live accounts are compared, by email. It keeps hashed identifiers after account deletion, so check the privacy policy.

Trial upgrade: with `STRIPE_PRESERVE_TRIAL_DAYS` on, Checkout keeps the existing trial end when 49 hours or more remain; otherwise the customer is charged at once. The 48-hour Stripe rule was not verified against Stripe.

## 7. Payment webhook

Existing `{reference, amount}` calls still work. Added: finite positive amount, bounded reference, optional currency and business checks, optional business allowlist. **No caller of this endpoint was found** in the code or guides. Check access logs before deciding its future. Details: `P0_PAYMENT_WEBHOOK.md`.

## 8. Graph API

Default is `v25.0` (was `v18.0`, which Meta lists as expired on 26 Jan 2026). No change between those versions was found that affects fields the code uses, based on summarised official changelogs. No authenticated Meta call was made, so real sends, media, templates and webhook payloads are untested. Roll back by setting `WA_GRAPH_VERSION=v24.0`. Details and staging steps: `P0_GRAPH_API.md`.

## 9. Password migration

Legacy plaintext passwords still work and are upgraded on a successful sign-in; failed sign-ins never upgrade. The number of legacy rows in production is unknown. Run the count queries, give owners about 30 days, then set `ALLOW_LEGACY_PLAINTEXT_PASSWORDS=0` once the count is 0. With the flag off, a legacy owner signing in by email sees "Invalid credentials" rather than the reset message. Details: `P0_PASSWORD_MIGRATION.md`.

## 10. Shared rate limit

`backend/migrations/20261213_02_rate_limit_shared.sql` restores the deleted function names and adds RLS, `service_role`-only grants and cleanup. **Do not apply until section 3 shows what exists.** Order: check, apply on staging, set `RATE_LIMIT_BACKEND=supabase`, watch the log after a successful sign-in (the client's handling of `rl_clear`'s empty reply is unverified), then production. Details: `P0_RATE_LIMIT_SHARED.md`.

## 11. Real database integration tests

**Not run.** `backend/tests/integration/test_rls_postgres.py` and one rate-limit test are opt-in and only verified to skip. There is no Postgres here and the Docker daemon is not running; downloading a `postgres` image needs your approval. Commands, including a read-only staging mode: `P0_TEST_RELIABILITY.md`.

## 12. Web browser validation

Run in the built-in browser against a local app with synthetic data, a fake database and outbound network blocked in the server.

| Area | Result |
|---|---|
| Business sign-in, sidebar sections, settings | Loaded, no script errors |
| Live inbox, opening a conversation | Worked |
| Hostile `<img onerror>` text in inbox, storefront, public website, super admin | Shown as text or not run; script never executed |
| Bookings | List and detail worked for integer IDs |
| Store `/store/harness-shop`, site `/site/harness-shop` | Rendered |
| Website generator panel | Visible |
| Super admin: overview, businesses, security, controls, cohorts | Loaded, no errors |
| 375px width: overview, orders, products, customers, bookings, settings | No horizontal overflow |
| Other business's data | Not seen in the inbox |

Not covered: real subscription checkout, QR images (the `qrcode` package is not installed on this machine; it is in `requirements.txt`), signup and password reset submission, saving settings, sending messages, creating orders or products, and other browsers. The non-integer booking ID in the test data rendered as `0`; the old code would have thrown a script error, and the table definition in the code uses integer IDs (production type: section 3).

## 13. Expo Doctor

**18/18 passing** (was 15/18). Fixed by square icons, three patch updates, and removing `yarn.lock` and the yarn `packageManager` field (two lock files).

## 14. Mobile lint

0 errors, **0 warnings** (was 47 warnings). No rule was disabled.

## 15. Mobile tests

`npx jest --ci`: 19 suites, **205 passed**. `npx tsc --noEmit`: passes. The local contract check against the backend routes exited 0.

## 16. Native build validation

**Not done.** No prebuild, emulator, device or EAS build. Check the new icons on a real launcher. A mark-only icon would read better at small sizes (design decision). Review the `RECORD_AUDIO` permission before store submission.

## 17. Backend tests

| Run | Result |
|---|---|
| Forward, forward, reversed order (before the review fixes) | 3741 passed, 23 skipped, 0 failed, each |
| After the review fixes | 3740 passed, 1 failed (a test I had just tightened) |
| Final, after correcting that test | 3741 passed, 23 skipped, 0 failed |

`node --check` passes on `static/*.js`. The skips are mostly the 19 real-database tests (section 11).

## 18. CI

`.github/workflows/ci.yml` (tests, JS checks, dependency audit, secret scan) with actions pinned to commit SHAs. **It has never run on GitHub**; Linux, lock-file install, `pip-audit` and gitleaks are unchecked. It runs once you push. The mobile repository has no workflow; ready text is in `P0_CI_PLAN.md` section 4.

## 19. Migration inventory

New, **not applied**:

| File | Purpose | Rollback |
|---|---|---|
| `20261213_01_trial_claims.sql` | Trial reuse history | `DROP TABLE IF EXISTS public.trial_claims;` |
| `20261213_02_rate_limit_shared.sql` | Shared rate limit | See `P0_RATE_LIMIT_SHARED.md` |

`20261213_03_customer_notes.sql` (section 25) is also new and not applied.

The code runs without any of the three. Older files already in `backend/migrations/` were not changed, and which of them are applied is unverified; section 3 checks the resulting objects.

## 20. Deployment and rollback order

1. Run the read-only SQL (section 3) and the `SECRET_KEY` check. Resolve every `FAIL`.
2. Record `WA_GRAPH_VERSION`. To change one thing at a time, set it to `v18.0` in production before deploying.
3. Commit, push (your approval), let CI run.
4. Deploy to staging with its own database, test WhatsApp number and Stripe test mode. Run the Graph checklist and the flows not covered in section 12.
5. Deploy to production with all new flags off. Watch sign-ins, webhooks, delivery failures and 503 `plan_check_unavailable`.
6. Move Graph to v25.0 in a quiet period.
7. Later, one at a time: rate limiter, password flag off, trial check, trial preservation, lapsed restriction.

**Rollback:** redeploy the previous release. For single features unset the flag; for Graph set `WA_GRAPH_VERSION` explicitly (unsetting gives the code default). The migrations are additive. If `FERNET_KEYS` rotation has started, keep old keys until every value is re-encrypted.

## 21. Exact files changed

Committed on branch `ui-enhancement` on top of `9ee2abf` (not pushed). Notes-fix files are listed in section 25.

**Backend, modified:** `billing/stripe_service.py`, `core/{auth,crypto,plan_guard,wa_version}.py`, `crud/messages.py`, `main.py`, `routes/{auth_routes,booking_routes,business_routes,chat_routes,expansion_routes,growth_routes,marketing_routes,tenant_router,ux_routes,webhook_routes}.py`, `routes_saas/billing_routes.py`, `services/{ai,ai_usage_tracker,booking_service,campaign_service,job_runs,security,tenant_router,weekly_report_service}.py`.

**Backend, new:** `billing/trial_policy.py`, `core/tenant.py`, `migrations/20261213_01_trial_claims.sql`, `migrations/20261213_02_rate_limit_shared.sql`, `scripts/reencrypt_secrets.py`, `sql/verify_production_readonly.sql`.

**Tests, modified:** `conftest.py`, `test_extend_trial.py`, `test_graph_version_central.py`, `test_phase12_cost_optimization.py`, `test_phase1c_job_idempotency.py`, `test_security_containment.py`, `test_security_stage3.py`, `test_system_audit_fixes.py`, `test_wa_consent_templates.py`. Changed expectations follow the new behaviour or default; no test was disabled.

**Tests, new:** `integration/test_rls_postgres.py`, `p0_xss_check.js`, and `test_p0_{auth_hardening,crypto_rotation,graph_contract,lifecycle_public_booking,lifecycle_states,lifecycle_trials,payhook_payment_webhook,payhook_paypal_tenant,paypal_denied,plan_enforcement,ratelimit_shared,tenant_isolation,tenant_routes_adoption,workers_claims,xss_js}.py`.

**Web:** `static/{admin_outreach,dashboard,inbox}.js`. **CI:** `.github/workflows/ci.yml`, `.gitleaks.toml`.

**Docs:** `docs/ai-development/P0_*` (including this file), `PHASE_1_CRM_WORK_PACKAGES.md`, `GRAPH_API_UPGRADE_PLAN.md`, `OPERATIONS_RUNBOOK.md`; `docs/competitive-analysis/*` (from the audit).

**Mobile** (`C:\Users\manix\Wazibot-Mobile\frontend`, separate repository): `app.json`, `package.json`, `package-lock.json` (large: it was out of step with `package.json`), `yarn.lock` deleted, two new square icons, hook and unused-code fixes in screens and components, `__tests__/accountSwitch.test.tsx`.

**Not part of this work; keep out of the commit unless you intend them:** `backend/routes/admin_routes.py`, `marketing/**`, `.mcp.json`.

## 22. Blockers and staging conditions

**Before staging**
1. A staging service with a **separate** database and test WhatsApp number. Schedulers and catch-up can send real messages and email.
2. `SECRET_KEY` of 32+ characters.
3. `COOKIE_AUTH_ENABLED=1` on staging (check `COOKIE_AUTH_ALLOWED_ORIGINS`). `dashboard.js`, `inbox.js` and `signup.html` hardcode `https://wazibothq.com`; only the cookie-session script redirects those calls to the current host, and only in that mode. Confirm in the browser's network tab that staging pages call staging.

**Before production**
1. Read-only SQL run and every `FAIL` resolved.
2. `SECRET_KEY` and `WA_GRAPH_VERSION` checked in Render.
3. Staging smoke test of v25.0 and the unflagged behaviour changes.
4. Real-database tests run at least once.
5. CI green.

## 23. Phase 1 plan

`PHASE_1_CRM_WORK_PACKAGES.md`: 11 work packages (customer profile, tags, internal notes, history, timeline, click-to-WhatsApp referral capture, attribution, segments, CSV import/export, deduplication, export and erasure), with production checks V1 to V9. Phase 1 has **not** started.

## 24. Founder decisions

1. Approve committing and pushing (so CI runs), and say whether admin, marketing and `.mcp.json` changes are excluded.
2. Run the production checks, and provide or approve a staging environment.
3. Approve downloading a `postgres` Docker image for the real-database tests.
4. Apply the notes migration (section 25)? Approved to fix; applying it is still yours.
5. Fix the blank-dashboard-on-reload bug now?
6. Enable lapsed restriction, trial reuse check, trial preservation: when, and with what review?
7. Is `/payment/webhook` used? If not, leave its secret unset.
8. Legacy password deadline.
9. May `/payments/manual/confirm` return 404 instead of 403 for another business's order?
10. Phase 1 choices listed in its plan: attribution plan level, lapsed-account read/export/erase, erasure method, merge in Phase 1, marketing opt-in on import, mobile scope, migration approval.

## 25. Addendum: internal notes fix (approved after the report)

Handoff notes were reported saved and then lost, because the bot's memory table has no column for them.

- **Change:** notes now go to their own `customer_notes` table (`crud/customer_notes.py`, the two routes in `routes/ux_routes.py`). Same addresses and response shapes, so the web inbox and mobile app need no change. Notes are kept out of the bot's memory, AI prompts and WhatsApp. They are included in the account-deletion backup.
- **Migration:** `backend/migrations/20261213_03_customer_notes.sql`, **not applied** and never executed. Until it is applied, saving returns 503 and both apps show a failure instead of "Note saved". Apply on staging, run the validate query at the foot of the file, save a note, reload, then production.
- **Rollback:** redeploy the previous release; keep the table.
- **Lost notes:** notes typed before this fix were never stored and cannot be recovered.
- **Tests:** `tests/test_p0_customer_notes.py` (8, fake database). Full suite: 3749 passed, 23 skipped, 0 failed.
- **Not changed:** the note text still travels in the URL, so it can appear in access logs. Sending it in the request body needs a web and mobile change (planned in Phase 1, WP3).
- **Extra files:** the three named above, `services/account_deletion.py` and `sql/verify_production_readonly.sql`.
