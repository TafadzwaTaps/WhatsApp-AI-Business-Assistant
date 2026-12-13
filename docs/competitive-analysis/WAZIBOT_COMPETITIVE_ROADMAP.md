# WaziBot Competitive Roadmap (proposal — NOT approved, nothing implemented)

Companion to `WACRM_FEATURE_MATRIX.md` (WACRM commit `183b310aa964088da1bd8acd35d97536b38ba76f`). Status: **proposal awaiting founder approval.** Per CLAUDE.md, no application code, schema, billing config or deployment was touched by this audit. Evidence limits: local code only, no tests run, production state unverified (see matrix §7). Cost figures are order-of-magnitude estimates to be re-checked against current provider pricing.

## 1. Executive summary
- WACRM is a polished **self-hosted CRM template**; WaziBot is a **hosted AI employee that runs a small business's sales** (orders, bookings, payments, stock). They overlap on inbox, broadcasts, handoff and attribution, but the product categories differ. Copying WACRM wholesale would make WaziBot a heavier, worse CRM.
- **Real, confirmed gaps** (code-searched): customer tags/notes/custom fields, customer CSV import/export, staff accounts + roles + assignment, AI knowledge base (FAQ/docs) and AI-drafted agent replies, CTWA ad-referral capture, Meta template submit/sync, any user-configurable automation, public API/API keys/outbound webhooks/MCP, tenant-facing audit log, mobile push, web i18n.
- **WaziBot advantages WACRM cannot match without a rewrite:** commerce + billing + super-admin + mobile app + shared/dedicated numbers + deterministic, low-cost AI.
- **Biggest risk is not features, it is foundations:** tenant isolation is app-layer only with the service-role key and unverified core RLS; the core schema is not version-controlled; rate limiting/background workers are single-process; two fail-open paths (SECRET_KEY, plan-limit checks). Every proposed feature (staff, API keys, flows, KB, MCP) multiplies the number of code paths that must filter `business_id`. **P0 therefore comes before any customer-facing work.**
- **Recommended thesis:** "CRM-lite on top of commerce events." Build small, owner-friendly CRM (tags, notes, timeline, purchase history, segments, consent), team seats with 3 roles, an FAQ knowledge base with AI-drafted replies, then rule-based "Automations" driven by real order/booking/payment events. Defer the developer platform and MCP to last.

## 2. Differentiation: making existing strengths work together
Small-business owner mental model: *"Who is my customer, what did they buy/book, what should I do next?"* Avoid exposing pipelines/custom-field schemas up front.
1. **Customer 360 from commerce data:** one profile combining chat, orders, bookings, payments, tags, notes, consent, acquisition source (QR/short link/CTWA ad). Orders/bookings *are* the pipeline; "Sales board" = orders/bookings by status, with leads as an optional extra column.
2. **Event-driven follow-ups ("Recipes", not a canvas):** pre-built, one-toggle automations on real events: order paid → thank-you + review request; booking tomorrow → reminder; cart abandoned → nudge; customer inactive 30 days → win-back (marketing-consented only); stock low → owner alert; payment unpaid 24h → reminder. Reuse existing hard-coded workflows (`workflows/payment_reminder.py`, booking reminders, `growth/cart_recovery.py`) as the first recipe implementations, then expose toggles/delays/templates.
3. **Knowledge + commerce:** AI answers policy/FAQ from KB, prices/stock from DB (existing grounding rule), escalates with a summary; agents get AI-drafted replies.
4. **Channel economics:** attribution (QR, `/go/{slug}`, CTWA referral, signup UTM) joined to orders → "which channel brought paying customers".
5. **Shared vs dedicated numbers:** all new features key on `business_id` (resolved by `services/tenant_router.py`); automations must respect that shared-number conversations may belong to a not-yet-selected business — never fire flows before tenant resolution.
6. **Mobile-first for owners:** push notifications for handoffs/new orders; assignment and notes on mobile; web gets the heavier configuration screens.
7. **Managed onboarding:** ship industry preset packs (tags, recipes, FAQ templates) so a new tenant starts with a configured system, not an empty builder.

## 3. Proposed product architecture (additive, no framework changes)
Keep FastAPI + Supabase + WhatsApp Cloud API + Render + static web + Expo. No Docker/K8s/Redis/Celery (CLAUDE.md). Proposed additions:
- **Tenant data-access helper** (`backend/core/tenant.py`, new file): all new tables accessed only through helpers that require `business_id`; lint-style test that new routes call it; **cross-tenant test per new route** (pattern: `tests/test_phase2_tenant_isolation.py`).
- **New tables (additive, `CREATE TABLE IF NOT EXISTS`, RLS enabled with no policies + revoke anon/authenticated + grant service_role — the pattern in existing `backend/migrations/*`)**, each with `business_id integer NOT NULL REFERENCES businesses(id) ON DELETE CASCADE` (verify id type first), `(business_id, …)` indexes, paired `*_validate.sql` and rollback comment: `customer_tags`+`customer_tag_links`, `customer_notes`, `business_users` (+`business_invites`), `conversation_assignments`, `kb_entries` (+`kb_chunks` later), `automation_rules`+`automation_runs`, `api_keys`, `webhook_endpoints`+`webhook_deliveries`, `audit_events` (tenant-facing).
- **Existing tables: only `ADD COLUMN IF NOT EXISTS`** (nullable). Do not add unique constraints before duplicate checks.
- **Durable job runner without new infra:** a Postgres-backed `jobs` table claimed with `FOR UPDATE SKIP LOCKED`-style atomic claim (pattern already used for scheduled campaigns, `growth_routes.py:436`) driven by an existing Render cron endpoint every minute. Used for webhook retries, automation delays, KB ingestion. This replaces reliance on in-process threads for anything new.
- **Event bus:** extend `services/events.py` to persist events (outbox row) at order/booking/payment/stock/customer creation points; automations consume from the outbox. Today only `broadcast_sent` is emitted from outside the module — emit calls must be added deliberately and idempotently.
- **Auth:** keep existing JWT for owners; add `role` + `user_id` claims for staff (backward compatible: absence ⇒ owner). Central permission predicates module (pattern: WACRM `roles.ts` idea, written fresh). Support-session guard unchanged.
- **Public API (P3):** a *separate* router/prefix `/public/v1` with its own auth dependency (scoped, hashed keys), response models distinct from internal ones, never reusing internal route functions' auth. **No internal endpoint is exposed.** Requires its own security design doc before work starts.
- **Subscription enforcement:** every new feature gated via `core/plan_guard.py` `require_plan`/limit helpers; decide fail-closed for paid-feature gates (see P0-4).
- **WhatsApp policy:** automations/AI/MCP send only through `services/wa_outbound.py` (consent + 24h window + template fallback + per-business caps); no new direct sends.
- **GDPR:** add customer-level export/erasure, retention note, data-processing note for AI vendors; KB content and notes are customer data covered by account deletion (`crud/account_deletions.py` cascade list must be updated per new table).

## 4. Module evaluation (A–G)
| Module | Verdict | Smallest useful version | Why / risk |
|---|---|---|---|
| A Advanced CRM | **Implement, trimmed** | Tags, notes, timeline, purchase history, saved segment = tag/inactive/spend filters, customer CSV import/export with consent column, dedup report | Skip opportunities/custom-field schema editor in v1; pipeline = orders/bookings board |
| B Team | **Implement** (largest P1) | Owner invites staff by link; roles Owner/Manager/Agent; assignment; internal notes; tenant audit view; "log out all devices" | Touches auth → highest regression risk; feature-flag, staged |
| C Flows | **Implement later, presets first** | "Recipes" (toggle + delay + template) on 6 real events; run history; kill-switch; limits. Visual canvas only if recipes prove demand | Canvas is XL; owners rarely need it; loop/consent/limit controls are the real work |
| D AI KB | **Implement** | FAQ/policy text entries (title+answer, ≤N per plan) → Postgres full-text retrieval; show source in dashboard; AI-drafted agent replies; low-confidence → handoff. Upload/URL ingestion + embeddings later | Cheapest high-value item; prompt-injection hardening required (KB text is tenant-authored but customer text is hostile) |
| E Developer platform | **Defer (P3)**, design first | Read-only API + scoped keys + signed webhooks w/ retries for 3–4 events | Large attack surface; needs P0 isolation work first |
| F MCP | **Defer; last** | Read-only, key-scoped, thin wrapper over E; no write tools in v1 | Prompt-injection via customer messages reaching an agent holding write scopes is the core risk |
| G Analytics | **Implement incrementally** | CTWA referral capture; channel→order attribution; funnel (message→order→paid); staff response time (after B) | Highest differentiation (commerce data) |

## 5. Phased roadmap
Each item: Problem · Customer · Benefit · Existing · Backend/Web/Mobile · Migration · Security · Tests · Complexity · Op. cost · Plan · Acceptance · Rollback. Complexity S ≈ days, M ≈ 1–2 wks, L ≈ 3–5 wks, XL ≈ 6+ wks (single developer, indicative).

### P0 — existing security / billing / reliability blockers (do first; no new features)
| # | Item | Problem & evidence | Smallest fix | Cx | Acceptance | Rollback |
|---|---|---|---|---|---|---|
| P0-1 | **Schema baseline + RLS verification** | Core tables' DDL/RLS not in repo (`architecture-review.md` H1); app uses service-role | Founder runs read-only queries (PHASE_0 §7) / redacted `pg_dump --schema-only`; commit baseline under `docs/`; confirm RLS on, UNIQUE(phone,business_id) on `customers`, unique `messages.wa_message_id`, `stripe_webhook_events` constraints | S | Baseline committed, gaps listed | n/a (read-only) |
| P0-2 | **Remove fail-open auth defaults** | Random `SECRET_KEY` at boot if unset (`core/auth.py:36-45`); legacy plaintext password verify (`:123-142`) | Refuse to start in production without a strong key; migrate any plaintext rows (check count first); keep dev override | S | Boot fails without key on Render env flag; test | Revert env flag |
| P0-3 | **Plan-limit fail mode** | AI/product limit checks fail open on query error (`plan_guard.py:490,573`) | Decide per limit; paid-feature gates fail closed, cost-bearing AI limit fail closed with a safe fallback (rule-based reply) | S | Test simulating DB error | Config flag |
| P0-4 | **Shared rate limiting & workers** | In-memory limiter per process; daemon threads single-process (`main.py:883`); IP trust chain unverified (Stage 4d F3) | Confirm instance count; enable `RATE_LIMIT_BACKEND=supabase` (if verified) ; document single-instance constraint; move new background work to DB-claimed jobs | S–M | Limits hold across restart in staging | Env flag revert |
| P0-5 | **Confirm production flags** | `ALLOW_UNSIGNED_WEBHOOKS` unset; consent migration applied; Graph version; `proposed_phase2_stock_restoration.sql` applied? | Founder checklist (no secrets): list of env names/values-presence only | S | Checklist signed | n/a |
| P0-6 | **XSS/CSP debt before more UI** | 174 `innerHTML` + 287 inline handlers; `script-src 'unsafe-inline'` | Audit customer-controlled interpolations (names, messages, notes); central `escHtml`; continue `csp-actions.js` migration | M | Test with hostile names/messages; no unescaped sink | Per-sink revert |
| P0-7 | **Minimal CI** | No CI in either repo | GitHub Actions running backend pytest + mobile jest on PRs (no deploy) | S | Green run on PR | Delete workflow |
| P0-8 | **Settings-save integrity** | Sibling audit: settings accepted but not stored (`BusinessUpdate`, `business_routes.py:39`) | Already tracked in sibling session `audit-settings-that-save`; dependency for trust in new settings screens | – | per that audit | – |
| P0-9 | **Central tenant-scoped access + cross-tenant tests** | One missed `business_id` filter = leak | Helper + test template (see §3) required for all later work | M | Template used in P1 PRs | n/a |
| P0-10 | Key rotation + python-jose | Fernet no rotation; python-jose advisory | Versioned Fernet keys (MultiFernet) additive; plan PyJWT swap as separate approved change | M | Decrypt old+new | keep old key |

### P1 — high-value customer-facing gaps
**P1-1 Tags + notes + Customer 360 (module A core).** Problem: owners can't label or annotate customers; profile is name-only. Customer: all tiers (retail, salons, restaurants). Benefit: organise, target campaigns, remember context. Existing: `customers`, `/crm/*`, drawer in `dashboard.js`, handoff notes. Backend: tag + note CRUD, `GET /crm/customers/{id}/profile` (orders, bookings, messages, consent, source). Web: profile drawer sections + tag chips. Mobile: `customers.tsx` detail + notes. Migration: `customer_tags`, `customer_tag_links`, `customer_notes`. Security: per-business unique tags, length caps, escape output, tenant tests. Tests: new `test_crm_*`. Cx M. Cost: negligible. Plan: Free: 5 tags/notes; Starter+: unlimited (proposal). Acceptance: tag/untag, filter, note visible on web+mobile, cross-tenant access 404. Rollback: feature flag; tables left inert.
**P1-2 Customer CSV import/export + dedup.** Smallest: import name/phone(+email) with required consent column (default "not opted-in for marketing"), preview, normalise phone, skip duplicates; export all customers. Security: formula-injection escaping, 5 MB/5k-row cap, plan gated, audit event. Reuse `/products/import-csv` + mobile `lib/csvImport.ts` patterns. Cx M. Acceptance: round-trip import/export, dup count reported. Rollback: flag.
**P1-3 Team: invites, roles, assignment (module B).** Problem: only one login per business; no delegation (largest structural gap vs WACRM/respond.io-class tools). Smallest: `business_users` + invite links; roles Owner/Manager/Agent; Agent sees inbox/orders, no billing/settings/danger zone; assign conversation; assigned filter; tenant audit view; "log out everywhere". Backend: role claim, permission predicates, `Depends` per route group; Web: Team page; Mobile: assignment + "my chats". Migration: `business_users`, `business_invites`, `conversation_assignments`, `audit_events`. Security: invite tokens hashed + expiry, role checks server-side only, impersonation guard untouched, seat limits by plan, regression run of all auth tests. Cx L (highest risk; stage behind flag, start with Agent role only). Plan: seats Free 1, Starter 2, Growth 5, Pro 10+ (proposal). Acceptance: agent cannot reach billing/settings/admin APIs (negative tests for every router); owner flow unchanged. Rollback: flag off ⇒ owner-only.
**P1-4 AI knowledge base + AI-assisted replies (module D).** Smallest: FAQ/policy entries in dashboard → retrieval (Postgres FTS, per-business) injected into the existing LLM rephrase layer; if no confident match → existing "not sure" + handoff; "Suggest reply" button in inbox (web+mobile) using conversation context + KB, never auto-sent. Existing: `services/business_knowledge.py`, `llm_response.py`, `model_routing.py`, `ai_usage_tracker.py`. Security: retrieval strictly `business_id`-filtered; KB text and customer text delimited as untrusted; output allowlist; extend `prompt_injection_guard` tests; no tool/side-effect access from KB path. Migration: `kb_entries`. Cost: LLM draft ≈ 1 small call per click (see §6). Plan: KB entries Free 10 / Starter 50 / Growth 200 / Pro 1000 (proposal); drafts count toward daily AI cap. Acceptance: answer cites entry; unknown ⇒ handoff; cross-tenant retrieval test. Rollback: flag; keep rule-based path.
**P1-5 CTWA referral capture + channel attribution.** Smallest: parse `messages[].referral` in webhook (source_url, headline, ctwa_clid, whitelisted/length-capped fields), store on customer (`features`/new nullable columns), show in profile and `/analytics/acquisition`. Cx S. Security: validate URLs, cap lengths, never trust for authz. Acceptance: fixture webhook payload test. Rollback: ignore field.
**P1-6 Meta template submit/sync + status webhook.** Existing manual registration (`wa_templates.py`). Smallest: sync statuses (read) from WABA, then submit. Cx M. Verify Graph version first (P0-5). Rollback: manual mode stays.
**P1-7 Quick replies + interactive messages (buttons/lists)** — S–M; verify outbound support first.
**P1-8 Mobile push notifications** (handoff, new order, assignment) — M; Expo push tokens table; opt-in; no PII in payload.
**P1-9 Customer data export/erasure (GDPR)** — S–M.

### P2 — advanced automation and BI
**P2-1 Event outbox + durable job runner** (enabler; Cx M): outbox table, idempotent emit at order/booking/payment/stock/customer points, `jobs` claim runner via Render cron. Acceptance: duplicate webhook ⇒ single event (reuse `wa_message_id` guard); crash mid-run resumes.
**P2-2 Recipes (module C v1):** 6–8 preset event→(delay)→(condition)→action rules; actions = send approved template / text inside window / add tag / notify owner / create task; per-tenant limits (e.g., ≤N sends/day by plan), kill-switch (tenant + super-admin), loop guard (max chain depth, one active run per customer per recipe — pattern from WACRM flows header, reimplemented), consent + 24h window via `wa_outbound`, run history UI, dry-run/test-send-to-owner, draft/published. Cx L. Plan: Growth+ (basic recipes Starter). Cost: WhatsApp template fees dominate (customer's Meta bill), not infra. Rollback: kill-switch + flag.
**P2-3 Orders/bookings-driven board + optional leads** (Cx M); auto transitions from existing statuses (`workflows/order_lifecycle.py`, booking status).
**P2-4 Analytics:** funnel, repeat purchase, LTV, channel→revenue, campaign delivered/read rollups, staff response time (needs P1-3), business-health score (optional). Cx M each, query-only.
**P2-5 Custom fields (limited 5/tenant), saved segments, tenant audit log UI, campaign per-recipient retry.**
**P2-6 Visual builder (canvas)** — only if recipes show demand; Cx XL; separate approval.

### P3 — developer ecosystem / strategic
**P3-0 Dedicated security design** (required gate; includes threat model, key format `wzb_live_`, hashed SHA-256 storage (acceptable for 256-bit random keys), scopes, per-key rate limits in shared store, replay window, idempotency keys, audit, entitlement limits, sandbox keys).
**P3-1 Public API v1** (`/public/v1`, read-heavy: customers, orders, products, conversations; writes: create customer, send message **via wa_outbound only**). Cx L.
**P3-2 Outbound signed webhooks** (HMAC `t=,v1=` + timestamp tolerance, SSRF-safe pinned-DNS fetch, DB-backed retry with backoff, auto-disable, delivery log, replay by event id). Cx L.
**P3-3 Developer dashboard + docs + sandbox.** Cx M.
**P3-4 MCP server** — read-only, wraps P3-1 with the same scopes; write tools excluded until separately approved; sensitive actions need explicit confirmation token; every call audited; customer text returned to the agent is wrapped as untrusted data. Cx M. Plan: Pro/Enterprise.

## 6. AI and infrastructure cost implications (estimates; verify current vendor pricing)
- **Today:** WaziBot pays LLM costs but most traffic is rule-based; LLM only rephrases (max_tokens 150, gpt-4o-mini/claude-haiku class) and plan caps bound spend (FREE 50 … PRO unlimited/day). Fail-open cap behaviour is the main cost-exposure bug (P0-3).
- **KB (FTS):** no embedding cost; small Postgres storage. **Embeddings later:** small-embedding models cost on the order of cents per million tokens; a typical SMB KB (50–200 short entries) is well under a dollar to index. pgvector requires the Supabase extension and index memory — verify on current Supabase plan.
- **AI-drafted replies:** one short call per click, typically fractions of a cent; cap via existing daily AI limits. **Unlimited Pro AI is the exposure** — add a soft fair-use ceiling.
- **Recipes:** compute negligible; real cost is Meta template conversations billed to the tenant's WABA (shared-number tenants: confirm who bears cost — founder decision).
- **Job runner:** Render cron every minute + Postgres rows; no new service. If webhook/job volume grows, DB load and Supabase tier are the first limit.
- **Push notifications:** Expo push is free at small scale.
- **Public API/MCP:** rate-limit store and abuse traffic; require shared limiter.
- **Operational:** CI minutes (free tier sufficient), more support load from team/permissions.

## 7. Subscription packaging (proposal; do not change pricing/Stripe without approval)
Existing tiers: FREE < STARTER < GROWTH < PRO (`core/plan_guard.py:50`). Align with the already-enforced limits and the pricing-claims tests (`test_pricing_claims`, `test_plan_description_consistency`) — any packaging change must update both.
| Capability | Free | Starter | Growth | Pro |
|---|---|---|---|---|
| Tags/notes/profile | basic (5 tags) | full | full | full |
| Customer CSV import/export | – | import ≤1k | ≤10k | ≤50k |
| Staff seats | 1 | 2 | 5 | 10+ |
| Assignment/audit view | – | – | ✔ | ✔ |
| KB entries | 10 | 50 | 200 | 1000 |
| AI-drafted replies | counts toward AI cap | ✔ | ✔ | ✔ (fair use) |
| Recipes | – | 3 basic | all presets | all + higher send caps |
| Attribution/funnel | basic | ✔ | full | full |
| API/webhooks/MCP | – | – | – | ✔ (read-only first) |
Note: these numbers are starting hypotheses to test with the founder and a few customers, not facts.

## 8. Web and mobile requirements
- **Web (`static/`):** no framework change. New sections added as separate JS files (not into the 445 KB `dashboard.js` monolith) to limit regression; escape all user-controlled strings; no new inline handlers; keyboard/ARIA basics; mobile breakpoints; English strings centralised to allow future i18n (decision).
- **Mobile (Expo):** profile/tags/notes, assignment/"my chats", push notifications, Recipes toggles (read/toggle only), KB suggest-reply button; heavy editors stay web-only. Keep API additive so the shipped app version continues to work (`contract/verified-routes.json` contract test must be updated per new route and old routes retained). New fields optional in responses. App-store review lead time for any native module (`expo-notifications`) — plan an OTA-compatible release.
- **Compatibility rules:** no renamed/removed routes or response keys; new role claim absent ⇒ owner; feature flags per tenant (`businesses.features_json` already used for attribution).

## 9. Features to intentionally avoid (for now)
Visual canvas builder in v1; fully custom CRM pipelines/fields UI; granular per-permission matrices; bring-your-own-AI-key (WaziBot's value is managed AI); self-hosting/white-label template distribution; per-recipient broadcast engine rewrite; embedding all customer messages into a vector store; AI agents with write tools (orders/refunds) driven by customer text; exposing any internal route as public API; mass-messaging recipes without consent checks; copying any WACRM code, text, assets, schema or branding; replacing FastAPI/Supabase/vanilla JS; Redis/Celery/Docker/K8s.

## 10. Decisions needed from the founder
1. Approve P0 (recommended **before** any P1) and who runs the read-only production checks (RLS, constraints, env presence, Render instance count, consent migration, Graph version).
2. Priority order within P1 — recommended: P1-1 → P1-5 → P1-4 → P1-2 → P1-3 → P1-6/8.
3. Team roles: Owner/Manager/Agent (3) vs also Viewer; seat limits by plan.
4. Automations: presets-only "Recipes" (recommended) vs visual canvas.
5. Packaging/limits in §7; whether AI-drafted replies and KB are paid-tier features; fair-use ceiling for Pro AI.
6. Fail-closed policy for plan/AI limits (P0-3) and SECRET_KEY startup refusal (P0-2) — behaviour changes for tenants during DB errors.
7. Who bears WhatsApp template costs for shared-number tenants when recipes send marketing/utility templates.
8. Web i18n now or later; GDPR scope (erasure/export per customer).
9. Public API/MCP: defer to P3 (recommended) and require a security design review first.
10. Approval to create schema-baseline and new-table migrations in `backend/migrations/` (numbered/dated naming from now on), applied to staging first by the founder — I will not run migrations.
11. Whether to publish a CI workflow (P0-7).

**Next step:** wait for founder approval of the above. No implementation has started.
