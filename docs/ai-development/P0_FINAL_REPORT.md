# P0 Final Report — Security & Reliability (local, uncommitted)

> Superseded on 2026-12-13 by `P0_FINALIZATION_REPORT.md`. Statements below about the tenant helper, migrations, the rate-limit SQL, the Graph default and the file list describe the earlier state.

Date: 2026-12-13 · Branch `ui-enhancement` · Status: **implemented locally, NOT committed, NOT deployed, NO production access.** Detailed per-package reports live beside this file (`P0_*.md`).

## 1. Executive summary
All twelve approved P0 items were investigated against source; confirmed defects were fixed minimally, production-dependent items are documented as **unverified** with a founder-run read-only checklist. Backend full suite (local, synthetic): **3586 passed, 3 skipped, 0 failed** (run 3×; once by an independent QA reviewer). Mobile: `tsc --noEmit` pass, Jest 18 suites/202 tests pass, lint 0 errors/47 warnings, `expo-doctor` reports 3 failed checks (pre-existing; see §10). Independent security review: no Critical/High findings; 2 Medium + several Low (3 addressed, rest listed). Not P0-complete until the founder-run production checks (§13) and the deployment prerequisites (§15) are done.

## 2. Verified findings / false positives
| Finding | Class | Result |
|---|---|---|
| Random `SECRET_KEY` generated at boot if missing/weak (`core/auth.py`) | Confirmed weakness | Fixed (prod refuses to start) |
| Legacy plaintext password verify | Confirmed weakness (prod data unknown) | Upgrade-on-login + security event + off-switch flag |
| Business token without `business_id` accepted | Potential | Fixed → 401 |
| Plan/AI/product limits fail open on DB error | Confirmed | Fixed → fail closed / degraded rule-based |
| Scheduled campaigns not plan-checked at send time | Confirmed | Fixed (stays pending; never deleted) |
| Shared-number business picker matched substrings ("hi"/"a" picked a business) | **Confirmed vulnerability** (misrouting orders/payments) | Fixed (≥3 chars, unique match, else re-prompt) |
| `get_messages_by_customer` unscoped | Potential | Optional `business_id` added at 3 call sites |
| `TRUSTED_PROXY_DEPTH` bad value silently disabled IP rate limiting | Confirmed | Parsed/clamped 1–10, logged |
| Booking-reminder loop / monthly report duplicates & lost report | Confirmed | Slot claim, fresh re-read, start-up catch-up |
| `/webhook/recover-unanswered` lock per process | Confirmed | Cross-instance in-flight claim |
| `business_llm_quota_ok` returned True on error | Confirmed | Fail closed |
| Decrypt error echoed 16 chars of ciphertext | Confirmed (minor) | Removed |
| XSS: ~40 server-numeric/ID interpolations unescaped; `window.location = resp.url`; `javascript:` links in admin outreach | Potential (server-controlled values) | Fixed with escHtml/`_nid`/safeUrl/safeLink |
| Free-text XSS (names, messages, notes, currency symbol, store.js) | **False positive** — already escaped | Regression tests added |
| Cross-tenant IDOR in routes/crud | **None found** in reviewed paths | 19 tests added |
| Cancelled/expired status written on read error | False positive | Test asserts no DB write on lookup failure |
| Stripe webhook idempotency | Verified OK (claim ledger, 5xx retry) | – |
| Payment webhook settles any tenant's order by id+amount using ONE platform secret (`webhook_routes.py` ~1160) | Potential weakness (not fixed — design change) | Founder decision |
| RLS vs service-role | Production-config / architecture fact | Documented |

## 3. Security changes implemented
See §4 file list. Behaviours (all additive or fail-closed, flags noted):
- Prod (`RENDER`, or `APP_ENV`/`ENVIRONMENT`=production) **refuses to start** with missing/weak/<32-char `SECRET_KEY`. Dev/test unchanged.
- `ALLOW_LEGACY_PLAINTEXT_PASSWORDS` (default **ON**, no lockout) — plaintext logins are re-hashed with bcrypt; flip to `0` only after the non-bcrypt row count is 0. Empty stored password never authenticates.
- Fernet rotation: `FERNET_KEYS` (newest first) → `MultiFernet`; old ciphertext keeps decrypting; `scripts/reencrypt_secrets.py` dry-run by default, `--apply` + `REENCRYPT_CONFIRM=yes` required.
- Plan guard: one retry → last-known-good snapshot (≤1 h, `PLAN_GUARD_STALE_MAX_SECONDS`) → FREE entitlements; `require_plan` returns 503 `plan_check_unavailable` rather than granting; AI limit falls to FREE cap (50); LLM skipped (rule-based continues, orders/payments unaffected); never writes "cancelled/expired" on a read error. Opt-in `BILLING_RESTRICT_LAPSED_SUBSCRIPTIONS` (default off).
- Tenant helper `core/tenant.py` (not wired into routes yet; used only in tests) + shared-number routing fix.
- Campaign send-time entitlement (GROWTH + trial/grace); lapsed >7 days → `failed/plan_required`.
- Worker idempotency (`job_runs.claim_run`), report catch-up, recover-claim.
- CSP: `upgrade-insecure-requests` (skipped on localhost); strict Report-Only policy retained.
- CI workflow (`.github/workflows/ci.yml`): backend pytest, pip-audit, gitleaks, JS syntax check. No deploy, `contents: read`, no secrets.

## 4. Exact files changed (working tree; excludes pre-existing `backend/routes/admin_routes.py`, `marketing/`, `.mcp.json`)
Modified: `backend/core/auth.py`, `core/crypto.py`, `core/plan_guard.py`, `crud/messages.py`, `main.py`, `routes/auth_routes.py`, `routes/chat_routes.py`, `routes/growth_routes.py`, `routes/ux_routes.py`, `routes/webhook_routes.py`, `routes/tenant_router.py`, `services/tenant_router.py` (kept identical), `services/ai_usage_tracker.py`, `services/booking_service.py`, `services/campaign_service.py`, `services/job_runs.py`, `services/security.py`, `services/weekly_report_service.py`, `static/dashboard.js`, `static/inbox.js`, `static/admin_outreach.js`; existing tests edited (justified, no assertion weakened): `test_phase12_cost_optimization.py` (3 fail-open→fail-closed assertions inverted), `test_phase1c_job_idempotency.py`, `test_security_containment.py`, `test_system_audit_fixes.py` (stub `_campaign_entitlement`), `test_security_stage3.py` (synthetic SECRET_KEY for RENDER subprocess).
New: `backend/core/tenant.py`, `backend/scripts/reencrypt_secrets.py`, tests `test_p0_{auth_hardening,crypto_rotation,plan_enforcement,tenant_isolation,workers_claims,xss_js}.py`, `backend/tests/p0_xss_check.js`, `.github/workflows/ci.yml`, docs `docs/ai-development/P0_*.md`, `docs/competitive-analysis/*`.
No migration files were created (P0 needed none).

## 5. Database access architecture
Backend uses the Supabase **service-role** key everywhere (RLS bypassed); tenancy = `business_id` from the JWT, applied per query. No anon/authenticated user-JWT DB path from the backend; the browser holds an anon key but does not query Supabase directly (per reviewers; unverified in production). SQL functions (`rl_hit`, `record_security_event`, `create_booking_atomic`…) are referenced but **not in the repo** — security-definer status unverified. Detail: `P0_DB_ACCESS_ARCHITECTURE.md`.

## 6. Migrations
None added in P0. Conventions for future ones: `P0_MIGRATION_CONVENTIONS.md`. Pre-existing required migration to confirm applied: `whatsapp_consent_and_templates.sql`, `notification_log` (cross-instance dedupe depends on it). `backend/sql/rate_limit_shared.sql` (for `rl_hit`) is **absent** — must be found/recreated before enabling `RATE_LIMIT_BACKEND=supabase`.

## 7. Cross-tenant tests
`test_p0_tenant_isolation.py` 19 tests + existing `test_phase2_tenant_isolation`, `test_idor_orders`, `test_medium_audit_fixes`, `test_support_readonly`: 116 passed together. Caveat (QA): they call route functions with a fake DB; not exercised through real HTTP/JWT + PostgREST.

## 8. Backend regression
`python -m pytest tests -q`: **3586 passed, 3 skipped** (2m20s). Known flake: `test_extend_trial::test_an_expired_trial_restarts_from_today` (fixed-clock timing; failed once under load). A cross-file state leak (login rate limiter) in the new auth tests was found and fixed.

## 9. Web validation
`node --check static/*.js` clean; XSS regression `p0_xss_check.js` + CSP/escape suites pass (132 JS/CSP/XSS tests). Not browser-tested; DOM sinks covered by function-level tests and string guards. 1 skip may be node-gated (confirm in CI). Remaining: ~590 inline `on*=` handlers (dashboard.html 349, dashboard.js 122, inbox 55, others) block removing `'unsafe-inline'` from `script-src`; staged plan in `P0_XSS_CSP_FINDINGS.md`.

## 10. Expo mobile validation (`C:\Users\manix\Wazibot-Mobile\frontend`, Expo SDK 54.0.35, RN 0.81.5, TS 5.9.3)
`tsc --noEmit` pass · Jest 18/18 suites, 202/202 tests · `expo lint` 0 errors, 47 warnings · `expo-doctor`: 3 checks failed — (a) `icon.png`/`adaptive-icon.png` are 1536×1024 (must be square), (b) patch mismatches expo 54.0.35→~54.0.37, expo-constants 18.0.13→~18.0.14, expo-local-authentication 17.0.8→~17.0.9, (c) one further failed check not captured in output. Verified in code: tokens in `expo-secure-store`; logout clears tokens, offline cache and sync queue; revokes refresh token server-side; scheme `wazibot`. **Not run:** Android/iOS native builds, EAS, component tests (none exist), push (not installed: `expo-notifications` absent). No mobile files were changed (a separate mobile-fixes session exists).

## 11. CI
`.github/workflows/ci.yml` (jobs: backend, dependency-audit, secret-scan, web). Parses per its author; **not executed on GitHub**. Gaps: SQL migration validation, real-DB RLS tests, ESLint for web, browser tests, mobile (template in `P0_CI_PLAN.md`, belongs in the mobile repo). Actions pinned to major tags — pin gitleaks to SHA before enforcing; first scan likely flags the public test Fernet key in `tests/conftest.py`.

## 12. Subscription enforcement
Details + lifecycle×capability matrix: `P0_SUBSCRIPTION_ENFORCEMENT_AUDIT.md`. Key facts: past-due grace already 3 days (`BILLING_PAST_DUE_GRACE_DAYS`); Stripe webhook idempotent; duplicate-subscription guard exists; **gaps (proposals, need approval):** (1) cancelled/unpaid keep deterministic replies/new orders — opt-in flag exists; (2) trial abuse: new email ⇒ new 30-day trial (needs schema/fingerprinting); (3) remaining trial days not carried to first payment; (4) customer-facing 403 text uses internal "Free/Pro" wording; (5) if `payment_failed_at` is NULL grace never expires (requires billing migration applied); (6) `growth_service.py` text says 14-day trial vs 30 real. No Stripe prices/IDs/config touched.

## 13. Remaining production verification (founder runs / authorizes; none done)
Use `P0_PRODUCTION_VERIFICATION_CHECKLIST.md`: RLS + policies on all tables; unique indexes `customers(phone,business_id)`, `messages.wa_message_id`, `whatsapp_phone_id`; `notification_log`, `job_runs`, `revoked_tokens`, consent tables exist; `rl_hit/rl_peek/rl_clear` exist; security-definer functions & grants; count of non-bcrypt passwords; env presence (names only): `SECRET_KEY` (≥32 chars!), `FERNET_KEY(S)`, `WHATSAPP_APP_SECRET`, `ALLOW_UNSIGNED_WEBHOOKS` unset, `ALLOW_SHARED_NUMBER_CROSS_TENANT_REPLY` unset, `RATE_LIMIT_BACKEND`, `TRUSTED_PROXY_DEPTH`, `EDGE_SHARED_SECRET`, `WEB_CONCURRENCY`, `CRON_SECRET`; Graph version (code default v18.0; internal docs say v18.0 expired 2026-01-26 — **verify urgently**); Render instance count & cron jobs; Stripe retry schedule vs 3-day grace.

## 14. Performance & cost
Negligible: extra claim rows in `job_runs`, one retry on plan lookup, one in-memory snapshot dict (cap 2000), CI minutes. No new infra.

## 15. Deployment & rollback
**Prerequisites before deploy:** (1) confirm `SECRET_KEY` on Render is ≥32 random chars — otherwise the new build will refuse to boot (Render keeps the previous deploy; logins reset once if the key is rotated); (2) run the checklist items for `notification_log`/unique indexes; (3) keep `ALLOW_LEGACY_PLAINTEXT_PASSWORDS` ON initially. **Order:** commit on a branch → CI → deploy to staging → smoke (login, webhook, campaign cron dry run, dashboard pages) → production. **Rollback:** revert the commit(s); all behaviour flags default to prior behaviour except fail-closed plan/AI limits and SECRET_KEY enforcement (revert code, or temporarily set a strong key). No schema changes ⇒ no DB rollback. Not done by me: no commit, push, deploy, migration, key rotation, or Stripe/Meta/Render change.

## 16. Updated competitive matrix deltas
Closed by P0 (foundations, not features): fail-open limits; CSP/XSS sinks; key rotation (now parity with WACRM's rotation); CI exists (parity); tenant helper (partial vs WACRM RLS). Still gaps: RLS defence-in-depth (production-dependent), roles, tags/notes/CRM, KB, CTWA, API. Full matrix: `docs/competitive-analysis/WACRM_FEATURE_MATRIX.md` (unchanged feature rows).

## 17. Web ↔ Mobile parity matrix (current, pre-Phase 1)
| Capability | Web | Mobile | Plan |
|---|---|---|---|
| Inbox + handoff | Full | Full (WebSocket) | keep |
| Customers list/segments | Full | Partial | Phase 1 profile on both |
| Customer 360 profile / timeline | Partial | Missing | web first, mobile read view same release |
| Tags / notes | Missing | Missing | both (mobile can add/remove tags + notes) |
| Purchase/booking history | Missing | Missing | both (read-only on mobile) |
| Customer CSV import/export | Missing | Missing | web-first; mobile export link only |
| Assignment / staff roles | Missing | Missing | Phase 3, both |
| AI-drafted replies, quick replies | Missing | Missing | Phase 2, both (mobile in conversation screen) |
| Knowledge base | Missing | Missing | web editor; mobile list/quick add |
| Automation recipes | Presets only | Partial | web configure; mobile toggle |
| Analytics | Full | Full | add attribution/funnel both |
| Push notifications | n/a | **Missing** | Phase 1/3, needs `expo-notifications` + EAS build approval |
| Subscription mgmt | Full | Partial (status) | mobile: status + deep link to web billing |
| Super Admin | Full | Missing | web-only by design |
| i18n | Missing (English) | 9 languages | web catalog incrementally |

## 18. Phase 1 implementation plan (CRM) — proposal, awaiting approval
Order per authorization: (1) Customer 360 profile endpoint `GET /crm/customers/{id}/profile` composing existing `customers`, `orders`, `bookings`, `chat_messages`, consent, acquisition — no duplicate customer system; (2) additive tables `customer_tags`, `customer_tag_links`, `customer_notes` (migration per conventions; RLS-locked, `business_id` FK cascade, unique `(business_id, lower(name))`); (3) purchase/booking history + timeline from existing tables; (4) CTWA referral parsing in webhook (whitelisted, length-capped; stored in new nullable columns or `features_json`-style per-customer JSON) and attribution on `/analytics/acquisition`; (5) segmentation: tags + inactivity + spend filters, currency-aware thresholds; (6) customer CSV import/export (formula-injection escaping, size/row caps, dedupe on normalized phone, consent column default "no marketing consent", plan gate, audit event); (7) dedup report/merge-safe tooling; (8) customer export/erasure with legal-retention carve-outs for orders/invoices; (9) mobile: profile, tags, notes, history read views; (10) tests per route incl. cross-tenant; web regression; i18n-ready strings. Prerequisite from P0: schema baseline confirmed (unique `customers(phone,business_id)`), tenant helper adopted for all new routes. Each step ships behind a per-tenant flag, one writer per file.

## 19. Remaining blockers
1. Production checks in §13 (esp. `SECRET_KEY` length, unique indexes, `notification_log`, Graph version).
2. Independent security review Medium M1 (numeric-id coercion in static JS assumes integer ids: verified Integer for businesses/products/orders in `core/models.py`; booking/risk-flag id types unverified) — check before deploy.
3. Founder decision on payment-webhook per-tenant secrets.
4. Mobile `expo-doctor` failures (non-square icons break store builds) — separate from P0 backend.
5. Nothing committed: P0 cannot be considered shipped.

## 20. Decisions requiring founder approval
1. Approve P0 diff for commit (suggest one branch, no push until you review).
2. Authorize/perform production checks (§13).
3. When to flip `ALLOW_LEGACY_PLAINTEXT_PASSWORDS=0` (after count is 0).
4. Enable `BILLING_RESTRICT_LAPSED_SUBSCRIPTIONS`; carry-over of trial days; trial-abuse controls (schema change).
5. Per-tenant payment-webhook secrets.
6. Fail-closed 503 on plan outage: accept the UX (retry) trade-off.
7. Mobile: fix icon aspect ratio and patch versions; approve `expo-notifications` + EAS build cost.
8. Approve moving to Phase 1 and its migrations (staging-first).
