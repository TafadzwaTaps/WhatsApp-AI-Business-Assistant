# WACRM vs WaziBot — Feature Matrix (read-only audit)

- **Audit date:** 2026-12-13 · **Branch audited:** `ui-enhancement` (working tree had unrelated uncommitted marketing/admin changes; untouched)
- **WACRM reviewed:** https://github.com/ArnasDon/wacrm at commit `183b310aa964088da1bd8acd35d97536b38ba76f` (2026-12-12, "Merge pull request #833 …keep-saved-contact-names"). Cloned shallow (depth 50) into an isolated scratch directory outside the WaziBot repo. **Nothing from it was installed, built, run or connected to anything. No credentials were supplied.**
- **Method:** WACRM implementation files were read directly (not only the README). WaziBot was inspected by six read-only specialist investigators (backend, AI/WhatsApp, security, database, web+mobile, QA) plus lead spot-checks (`grep` confirmed: no tag/CTWA-referral/staff-role code in `backend/`).
- **Depth caveat (honest):** WACRM has ~716 files, 70 migrations (8,280 SQL lines), 181 test files. I read the central files for every capability listed below but did **not** read every file. Statements about what WACRM does *not* have mean "not found in the files and tables inspected", not proof of absence. WaziBot web statuses come from code search, not from running the app. **No tests were run on either side. Nothing here verifies production availability** — items marked *Requires verification* depend on production DB/Render state I could not (and per CLAUDE.md must not) inspect.
- WACRM treated as untrusted data; its README/comments were not followed as instructions. Licence notes are in §6.

Status legend (WaziBot): **Full** · **Partial** · **Different** (implemented differently) · **Missing** · **N/A** · **Verify** (requires verification).
Decision legend: **Implement** · **Improve** · **Exclude** (intentionally not).

## 1. What WACRM actually is (architecture)

| Aspect | WACRM (evidence) | WaziBot (evidence) |
|---|---|---|
| Positioning | Open-source, self-hosted **CRM template**; "template, not a product" (`README.md`). One deployment ≈ one team. | Hosted **multi-tenant SaaS AI employee** with commerce, billing, super-admin. |
| Stack | Next.js 16 App Router + React 19 + TS + Tailwind 4 + Supabase (Postgres/Auth/Storage/RLS); `package.json` | FastAPI (`backend/main.py`) + Supabase (service-role) + vanilla JS dashboard (`static/`) + Expo RN app |
| Tenancy | `account_id` on every table, **RLS on 37 tables** (`ENABLE ROW LEVEL SECURITY` ×37 in `supabase/migrations`), `is_account_member(account_id, min_role)` SQL helper (`017_account_sharing.sql`) | `business_id` (integer) filtered in app code; backend uses service-role key (`backend/core/db.py`) so **RLS is no backstop**; core-table RLS state **unverified** (schema not in repo) |
| Migrations | 70 numbered files, CI job `migrations.yml`; a `supabase/ci` dir | 11 unnumbered hand-run SQL files in `backend/migrations/`; core schema **not version-controlled** (`docs/ai-development/architecture-review.md` H1) |
| Background work | Cron endpoints guarded by `x-cron-secret` constant-time compare (`src/app/api/flows/cron/route.ts`, `automations/cron`); needs external pinger; webhook processing in Next `after()` | Render cron → secret-guarded endpoints (`/campaigns/scheduled/run` etc.) + in-process daemon threads (single-process, warned at `main.py:883`); `job_runs` idempotency table |
| Rate limiting | In-memory fixed window, **self-documented as single-instance only** (`src/lib/rate-limit.ts`) | In-memory sliding window; optional shared store via `RATE_LIMIT_BACKEND=supabase` (prod state **unverified**) |
| Billing/plans | **None found** (no Stripe/PayPal dependency in `package.json`); AI is bring-your-own-key | Stripe subscriptions, plan guard, trials, grace, referral credits (`billing/stripe_service.py`, `core/plan_guard.py`) |
| Mobile | Responsive web only; no native app found | Expo RN app, 5 tabs, offline queue, WebSocket inbox (`Wazibot-Mobile/frontend`) |
| i18n | 4 locales (en/ko/pt/es) via next-intl (`messages/`) | Mobile: 9 languages; web dashboard **hard-coded English** |
| Tests/CI | 181 `*.test.ts(x)` (Vitest), GitHub Actions `ci.yml` + `migrations.yml` | ~170 backend test files (pytest) + 18 mobile Jest files + JS static checks; **no CI** found in either repo |
| Deploy | `Dockerfile`, `docker-compose.yml`, Hostinger guide | Render (config only in dashboard; no render.yaml in repo) + Cloudflare maintenance worker |

**WACRM strengths:** database-enforced tenancy (RLS + role SQL helper), numbered CI-checked migrations, AES-256-GCM secret encryption with key rotation (`docs/encryption-key-rotation.md`, `src/lib/whatsapp/encryption.ts`), SSRF-safe pinned outbound fetch (`webhooks/pinned-fetch.ts`, `ssrf.ts`), API keys hashed + scoped, a real visual builder (`@xyflow/react`, `@dagrejs/dagre`), strong unit-test culture, CTWA referral capture.
**WACRM limits:** not multi-tenant SaaS (self-host per team), no billing/entitlements, no commerce/orders/bookings/inventory/payments, no mobile app, in-memory rate limiter, CSP only *Report-Only* with `'unsafe-inline' 'unsafe-eval'` (`next.config.ts:9-45`), webhooks single-attempt with no durable retry (`webhooks/deliver.ts` header), no dedicated audit-log table found, prompt-injection defences for the KB bot not evident in `src/lib/ai/context.ts`/`defaults.ts` (unverified), AI/automation crons need an external pinger.

## 2. Feature matrix

Columns: WACRM implementation · WaziBot status + evidence · Limitations · Value (customer) · Security notes · Complexity (S/M/L/XL) · Dependencies · Priority · Decision.

### A. CRM

| Feature | WACRM | WaziBot | Limitations / notes | Value | Security | Cx | Deps | Pri | Decision |
|---|---|---|---|---|---|---|---|---|---|
| Customer profile | `contacts` table, contact pages (`src/components/contacts`) | **Partial**: `customers` + `user_memory` (`crud/customers.py:38,88,336`); web drawer `openCustomerDrawer` (`static/dashboard.js` ~5203); mobile `app/customers.tsx`. Only name editable (`PATCH /crm/customers/{phone}/name`, `routes/business_routes.py:1469`) | No email/notes/address editing; no unified profile | High | Tenant filter per query | M | none | P1 | Improve |
| Timeline | messages + automation logs per contact (inferred; unverified depth) | **Partial**: chat view only (`/chat/messages/{id}`, `routes/chat_routes.py:133`); no unified orders+bookings+messages timeline | | High | | M | profile | P1 | Improve |
| Tags | `tags`, `contact_tags`, RPC `filter_contacts_by_tags` (`025`), tag events trigger automations (`contacts/tag-events.ts`) | **Missing** (lead grep: no tag code in `backend/`) | | High | Per-business unique tag names | S | new table | P1 | Implement |
| Custom fields | `custom_fields`, `contact_custom_values` | **Missing** | Over-complex for small shops; start with 3–5 fixed extra fields | Med | Validate type/length | M | | P2 | Implement (limited) |
| Segmentation | tag/phone-country filters, saved audiences in broadcasts (`broadcast-audience.ts`) | **Different**: fixed computed segments vip/loyal/regular/new/prospect (`crud/crud.py:1414`), `/crm/segments`, `/crm/inactive` | Hard-coded thresholds in USD, no user-defined segments | High | | S–M | tags | P1 | Improve |
| CSV import | `parse-contact-csv.ts`, tag resolution, dedup on import | **Missing for customers** (product CSV only: `/products/import-csv`, `business_routes.py:1943`; mobile `lib/csvImport.ts`) | | High | CSV injection, consent flag required, size caps | M | tags, consent | P1 | Implement |
| CSV export | broadcast CSV (`broadcast-csv.ts`) | **Missing for customers** (bookings export `expansion_routes.py:144`) | GDPR portability value | Med | Plan gate, audit | S | | P1 | Implement |
| Dedup | generated `phone_normalized` unique per account (`022`), `findExistingContact` shared by webhook/form/import | **Full (basic)**: upsert `on_conflict="phone,business_id"` (`crud/customers.py`); DB constraint **unverified**; `user_memory` lacks the constraint (`business_routes.py:2150` comment) | Name-only duplicates and trunk-prefix variants not handled | Med | | S | schema baseline | P0/P1 | Improve |
| Purchase history | none (no commerce) | **Partial**: orders queryable; `/analytics/top-customers`, `/repeat-customers`; no per-customer history route | WaziBot advantage once exposed | High | | S | profile | P1 | Implement |
| LTV | none | **Partial**: `user_memory.total_spent`/`order_count` only | | Med | | S | | P2 | Implement |
| Marketing consent | referral/opt-in not found; no consent ledger found | **Full, gated**: `services/wa_consent.py`, `whatsapp_consent_events`, `/me/whatsapp/consent`; active only if `whatsapp_consent_and_templates.sql` applied (**Verify**) | WaziBot advantage | High | | – | | P0 verify | Keep |
| Opportunities / Kanban pipeline | `pipelines`, `pipeline_stages`, `deals` (`002`, `068`), dnd-kit board, `create_deal` automation step | **Missing** for leads; **Different**: order Kanban (`dashboard.js` ~5936); order lifecycle (`workflows/order_lifecycle.py`) | Pipeline is manual in WACRM too — no auto-transitions from business events (no orders there) | Med (small shops: orders ARE the pipeline) | | M | | P2 | Improve (orders/bookings-driven board) |
| Auto stage transitions | none from commerce events | **Missing**; WaziBot has the real events (orders, bookings, payments) | Differentiator | High | | M | event bus | P2 | Implement |

### B. Team

| Feature | WACRM | WaziBot | Notes | Val | Security | Cx | Pri | Decision |
|---|---|---|---|---|---|---|---|---|
| Invites | token links, hashed token, RPCs (`019_invitation_rpcs.sql`, `src/lib/auth/invitations.ts`) | **Missing**: only `business` + `superadmin` roles (`core/auth.py:450,510`) | Biggest structural gap | High | token hashing, expiry | L | P1 | Implement |
| RBAC | owner/admin/agent/viewer, `roles.ts` predicates mirrored by SQL `is_account_member` | **Missing** (single owner login) | | High | server-side checks per route | L | P1 | Implement (3 roles) |
| Granular permissions | none (flat ordinal) | Missing | | Low | | M | P3 | Exclude (v1) |
| Conversation assignment | `inbox/assignment.ts`, `conversation_assigned` trigger | **Missing** (handoff is bot→human flag; `chat_routes.py:239-496`) | | High | | M | P1 | Implement |
| Internal notes | `contact_notes` (`001`) + handoff note | **Partial**: handoff notes (`routes/ux_routes.py:229,270`); no general conversation/customer note | | High | XSS escape | S | P1 | Implement |
| Staff activity / audit (tenant-facing) | no audit-log table found | **Partial**: admin-only `admin_audit_logs` (`crud/admin_audit.py`, `saas_admin_routes.py:466`), `security_events` | WaziBot stronger internally | Med | | M | P2 | Implement (tenant audit view) |
| Session revocation | Supabase global sign-out (`account` UI) | **Partial**: per-token `revoked_tokens` + password-change invalidation (`core/auth.py:274-342,473`); no "log out everywhere"/device list | | Med | | S | P1 | Improve |
| Performance analytics (staff) | response-time dashboard (`dashboard/overview.ts`, `059`) | **Missing** | needs assignment | Med | | M | P2 | Implement |
| Super-admin view-as-business | n/a (no platform admin) | **Full**: `POST /admin/saas/tenants/{id}/impersonate` 30-min token, read-only guard, audited (`saas_admin_routes.py:1262`, `core/auth.py:400-432`, `tests/test_superadmin_2_impersonation.py`) | WaziBot advantage | – | | – | – | Keep |

### C. Broadcasts / templates

| Feature | WACRM | WaziBot | Notes | Val | Cx | Pri | Decision |
|---|---|---|---|---|---|---|---|
| Audience selection | tag/country filters, CSV (`broadcast-audience.ts`) | **Full (fixed list)**: all/vip/loyal/…/inactive_Nd/unpaid/custom (`services/campaign_service.py:540`, `/campaigns/preview|send`) | no tag-based audiences | High | S | P1 | Improve (after tags) |
| Template create/submit/sync with Meta | `/api/whatsapp/templates/submit`,`sync`, template webhook (`template-webhook.ts`) | **Partial/Different**: register already-approved template + manual status (`services/wa_templates.py`, `wa_compliance_routes.py:86-115`); no Meta submit/sync found | | High | M | P1 | Implement |
| Scheduling | n/a in CRM broadcasts | **Full**: `/campaigns/scheduled` (`growth_routes.py:347-395`), atomic claim, Render cron | WaziBot advantage | | – | – | Keep |
| Delivery/read tracking | per-recipient wamid, statuses, counts incremental (`003`,`005`,`037`) | **Partial**: message status applied (`crud/messages.apply_delivery_status`), `campaign_log`; no per-campaign delivered/read rollup found | | Med | M | P2 | Improve |
| Retry/resume | `broadcast-retry.ts`, resume route, delivery lease | **Partial**: scheduled campaign back to pending; no per-recipient retry | | Med | M | P2 | Improve |
| 24h-window / template fallback | present | **Full**: `services/wa_window.py`, `wa_outbound.py` | | | – | – | Keep |

### D. Automation / Flows

| Feature | WACRM | WaziBot | Notes | Val | Cx | Pri | Decision |
|---|---|---|---|---|---|---|---|
| Visual builder | `@xyflow/react` canvas (`src/components/flows`, `src/lib/flows`) + linear automation builder | **Missing** (Growth Automation presets only; `static/dashboard.js`) | | Med | XL | P2 | Implement as presets-first (see roadmap) |
| Triggers | 8: new message, first inbound, keyword, new contact, assigned, tag_added, time_based, interactive_reply (`automations/trigger-meta.ts`) | **Missing** engine; fixed workflows (`workflows/`), `services/events.py` (4 of 5 events defined, **only `broadcast_sent` emitted outside module**; `order_created` emitted inside `events.py:35`) | event bus is in-process, non-durable | | M | P2 | Improve bus first |
| Conditions/branches | `condition` step with branches (`automations/validate.ts`); Flow `condition` node | Missing | | | M | P2 | Implement |
| Actions | send message/buttons/list/template, webhook, tag, update field, wait, create deal, assign (`automations/engine.ts` types) | Missing as user-configurable | WaziBot actions available: orders, bookings, payments, stock | | M | P2 | Implement |
| Delay/scheduling | `wait` + `wait_for_reply` (`045`), `time_based`, `time-of-day.ts` | Missing (payment reminder + booking reminder + cart recovery are hard-coded: `workflows/payment_reminder.py`, `services/booking_service.py:1520`, `growth/cart_recovery.py:99`) | | | M | P2 | Implement |
| Execution history | `automation_logs`, `flow_runs`, `flow_run_events` | Missing; `job_runs` for cron only | | | S | P2 | Implement |
| Idempotency / loop prevention | meta_message_id idempotency, optimistic UPDATE, partial unique index one-active-run-per-contact (`flows/engine.ts` header), `MAX_TAG_CHAIN_DEPTH` | n/a | Good reference design | | | | |
| Draft/published, templates | `flows/templates.ts`, activate route | Missing | | | M | P2 | Implement |
| Emergency stop / per-tenant limits | per-flow active toggle; no global kill-switch or limit seen | Super-admin `restrictions` can pause AI (`services/restrictions.py`) | | | S | P2 | Implement |
| Interactive WhatsApp (buttons/lists) | `interactive.ts` full outbound | **Verify/Partial**: inbound reduced to title text; no outbound buttons/lists found (`webhook_routes.py:283`) | | Med | M | P1/P2 | Implement |

### E. AI

| Feature | WACRM | WaziBot | Notes | Val | Cx | Pri | Decision |
|---|---|---|---|---|---|---|---|
| Model/billing | BYO key: OpenAI, Anthropic, OpenAI-compatible (`src/lib/ai/providers`) | **Different**: platform-paid gpt-4o-mini / claude haiku **rephrase layer** over a deterministic rules/intent chain (`services/ai.py` 3,639 lines, `llm_response.py`, `model_routing.py`) | Most WaziBot traffic needs no LLM → cheap, predictable | | – | – | Keep |
| Knowledge base | `ai_knowledge_documents/chunks` (`030`), chunking, pgvector + FTS hybrid (`ai/knowledge.ts`), reindex route | **Missing/Different**: fixed `businesses` columns only (`services/business_knowledge.py`); no FAQ/policy/doc/URL ingestion | Key gap | High | L | P1 | Implement (FAQ text → FTS first) |
| Source-grounded answers | retrieval into prompt | **Full for facts** (prices/stock from DB, `sanitize_llm_facts`) — different mechanism | | | – | – | Keep |
| Confidence / escalation | handoff with auto note (`ai/handoff.ts`) | **Full**: many triggers (`ai.py:676-742`, `services/handoff_triggers.py`, `workflows/human_handoff.py`) | WaziBot stronger | | – | – | Keep |
| AI-assisted manual replies | `/api/ai/draft`, playground | **Missing** | | High | M | P1 | Implement |
| Prompt-injection protection | not evident in KB prompt files (unverified) | **Partial**: regex guard `services/prompt_injection_guard.py`, fact allowlist, tests `test_phase11_prompt_injection` | bypassable by nature | | M | P0/P1 | Improve |
| Tenant-isolated retrieval | `account_id` on chunks + RLS | n/a until KB exists; **design requirement** | | | | | |
| Cost controls | `ai_usage_log`, per-conversation reply cap | **Full**: per-plan daily caps FREE 50/STARTER 200/GROWTH 1000/PRO ∞ (`core/plan_guard.py:525`), model routing; **fails open on query error** (`:573`) | | | S | P0 | Improve |
| Voice / image | n/a found | **Full**: voice transcription, image understanding | WaziBot advantage | | – | – | Keep |

### F. Developer platform / MCP

| Feature | WACRM | WaziBot | Notes | Val | Sec | Cx | Pri | Decision |
|---|---|---|---|---|---|---|---|---|
| REST API `/api/v1` | contacts, conversations, messages, broadcasts, webhooks, me (`src/app/api/v1`, `docs/public-api.md`) | **Missing** (internal API only; `/api/directory`, `/api/store/{slug}`, booking public routes) | internal endpoints must NOT be exposed | Med | high | L | P3 | Implement later, separate router |
| API keys | `api_keys`, SHA-256 hash, `wacrm_live_` prefix, 7 scopes, revoke/expiry, last-used, per-key rate limit (`src/lib/api-keys`, `auth/api-context.ts`) | **Missing** | Service-role + manual account filter = same discipline WaziBot already needs | Med | high | M | P3 | Implement |
| Outbound webhooks | 3 events, HMAC `t=,v1=` signature, SSRF guard + DNS-pinned fetch, auto-disable after failures; **single attempt, no durable retry** | **Missing** | design should add retry via DB-backed queue | Med | high | L | P3 | Implement (with retries) |
| MCP server | `mcp-server/` (npm `wacrm-mcp`): read-only default, opt-in writes, confirm on broadcast; wraps public API | **Missing** | | Low–Med | high | M | P3 | Implement last, read-only |
| Developer UI/docs/sandbox | settings UI, `docs/public-api.md`; no sandbox (key prefix reserves `test_`) | Missing | | | | M | P3 | Implement |

### G. Analytics / attribution

| Feature | WACRM | WaziBot | Val | Cx | Pri | Decision |
|---|---|---|---|---|---|---|
| CTWA referral capture | `contacts/referral-source.ts`, migration `063`, `ctwa_clid` etc. | **Missing** (lead grep: no `referral`/`ctwa` parsing in webhook) | High (ad-spending SMBs) | S | P1 | Implement |
| Sign-up attribution | n/a | **Full**: `services/attribution.py`, `features_json.signup_attribution`, `/admin/attribution/summary` (ENG-REQ-002) | – | – | – | Keep |
| Acquisition events / QR / short links | n/a | **Full**: `acquisition_events`, `/qr/{slug}`, `/go/{slug}`, `GET /analytics/acquisition` (`marketing_routes.py:92-142`) | | | | Keep |
| Dashboard (response time, volume, pipeline value, activity feed) | `dashboard/overview.ts`, `059` | **Partial/Different**: revenue, top customers, satisfaction, conversation insights, cohorts/churn (admin) | Med | M | P2 | Improve |
| Funnel / retention / repeat purchase | none | **Partial**: `/retention/reorders`, `/analytics/repeat-customers`, admin cohorts | Med | M | P2 | Improve |
| Revenue attribution (channel→order) | none (no orders) | **Missing**; WaziBot uniquely able | High | M | P2 | Implement |
| Business health score | none | Missing | Low | S | P3 | Implement (optional) |

### H. Inbox, security, platform

| Feature | WACRM | WaziBot | Pri | Decision |
|---|---|---|---|---|
| Shared inbox | realtime inbox, presence (`024`), unread, quick replies (`src/lib/quick-replies`) | **Full/Partial**: inbox web + mobile WS; no quick replies, presence, assignment | P1 | Improve (quick replies S) |
| Webhook signature + idempotency | HMAC, multi-app secret binding (`app-binding.ts`), unique (conversation_id,message_id) `037` | **Full**: `verify_meta_signature` (`services/security.py:721`), `wa_message_id` insert guard (`webhook_routes.py:498`), 503 retry path. Dedup is read-then-write at `:351` → unique index **unverified** | P0 verify | Keep/verify |
| Secrets at rest | AES-256-GCM, versioned keys, rotation tooling | Fernet single key, **no rotation/versioning**, legacy plaintext tolerated (`core/crypto.py`) | P0/P1 | Improve |
| CSP | Report-Only, unsafe-inline/eval | **Enforced + Report-Only**, but `script-src 'unsafe-inline'`; 287 inline `onclick`, 174 `innerHTML` in `dashboard.js` | P0 | Improve |
| Super-admin, security center/cases/containment, geoblock, content moderation | none | **Full** | – | Keep |
| Billing, entitlements, trials, referral credits | none | **Full** | – | Keep |
| Orders, bookings, catalogs, inventory, payments, invoices, storefront, marketplace, shared+dedicated numbers, voice/image AI, native app, offline queue, managed onboarding | none | **Full** (see roadmap §Differentiation) | – | Keep |
| Push notifications (mobile) | n/a | **Missing** (`expo-notifications` absent) | P1 | Implement |
| Click-to-chat attribution links | – | Full (`/go/{slug}`) | – | Keep |
| Account deletion / data export / GDPR | – | **Partial**: account deletion + export code (`crud/account_deletions.py`), customer-level erasure/export **Verify** | P1 | Improve |

## 3. WaziBot features WACRM lacks
Multi-tenant SaaS with Stripe plans, trials, grace, referral/affiliate programme; automated orders from WhatsApp (NL commerce, cart, stock atomicity), bookings with public booking pages, catalogs, inventory, payments (manual confirm, PayPal, Stripe Connect, reminders), invoices/PDF, storefront/site generator, marketplace directory, shared + dedicated WhatsApp numbers with tenant routing, voice transcription and image understanding, multilingual AI, native mobile app with offline queue, super-admin console with support-session guard, security center/cases/containment, geoblock, content moderation, signup attribution, QR/short-link acquisition tracking, weekly/monthly reports, job idempotency ledger, managed onboarding. (Production availability of each: **Verify**; evidence is local code and tests only.)

## 4. Security comparison (evidence-based, not a verdict)

| Area | WACRM | WaziBot | Edge |
|---|---|---|---|
| Tenant isolation | RLS 37 tables + role SQL helper + service-role routes manually filtered (`api-context.ts` comment) | App-layer `business_id` only; core RLS unverified; tests `test_phase2_tenant_isolation`, `test_idor_orders` | WACRM (defence in depth) |
| AuthN | Supabase Auth | Own JWT HS256, bcrypt-12, HIBP check, cookie+CSRF, jti revocation, pwd_ts invalidation; **random SECRET_KEY at boot if unset** (`core/auth.py:36-45`); legacy plaintext verify path | WaziBot richer, with two fail-open smells |
| Roles | owner/admin/agent/viewer | business/superadmin | WACRM |
| Webhook auth | HMAC + app binding | HMAC, size cap, replay-flag stripping, Stripe event ledger | Even |
| Secret storage | AES-256-GCM + rotation | Fernet, no rotation | WACRM |
| Rate limiting | in-memory, single instance | in-memory + optional DB-backed | WaziBot slightly |
| SSRF | pinned-DNS fetch, full IPv4/6 range logic (`webhooks/ssrf.ts`) | no generic fetch; voice URL allowlist (`_is_safe_media_url`) | n/a today; WACRM is the **reference pattern** for future outbound actions |
| Audit/security events | none dedicated | `security_events`, `admin_audit_logs`, support-session audit with write failsafe | WaziBot |
| Support access | none | read-only impersonation, denylist, audited | WaziBot |
| Headers/CSP | report-only CSP | HSTS, enforced CSP (with unsafe-inline) | WaziBot slightly |
| Supply chain | 1,000+ lock entries, MIT/ISC/Apache dominant | `requirements.lock` + pip-audit note; python-jose advisory noted; Python version unpinned | Even |
| Tests | 181 unit tests, CI | ~170 + JS checks, no CI | WACRM (CI) |

## 5. Test/CI facts
WaziBot: `backend/tests` (pytest, `pytest.ini`), 18 mobile Jest files, `contract/verified-routes.json`; thin on CRM (only `test_products_customers_crosslink`, `test_stage5_phone_address`); no live-DB/RLS/E2E tests; no `.github/workflows`. **Tests were not run.** WACRM: Vitest, `ci.yml` (typecheck/build), `migrations.yml`.

## 6. Licensing review
- WACRM `LICENSE`: **MIT**, © 2026 Arnas Donauskas; `mcp-server/package.json` also MIT. MIT permits reuse with copyright + licence notice retained.
- Lock-file licence census (from `package-lock.json` `license` fields; not a legal review): MIT 619, Apache-2.0 44, ISC 41, **MPL-2.0 13**, **LGPL-3.0-or-later 10 (+ combined)** (the `@img/sharp-libvips-*` native binaries — optional platform binaries of the image library), BSD 20, BlueOak 4, 0BSD 2. No GPL/AGPL seen in this census.
- Branding: README contains a Hostinger referral banner/affiliate code and the "wacrm.tech" brand; none of this may be reused.
- **Decision: reference only. WaziBot will implement originals in Python/vanilla JS/Expo; no WACRM code, assets, text or schema is to be copied.** Design *ideas* (e.g., scoped hashed API keys, Stripe-style signed webhooks, pinned-DNS SSRF guard) are common industry patterns. If any reuse is ever proposed, it requires: written approval, recording origin file + commit hash, retaining the MIT notice in a `THIRD_PARTY_NOTICES` file, a fresh security review, and compatibility check. Language mismatch (TypeScript vs Python) makes direct reuse impractical anyway.

## 7. Items needing verification before relying on this matrix
1. Production RLS state of core tables; existence of `UNIQUE(phone,business_id)` on `customers` and of a unique index on `messages.wa_message_id` (run `docs/ai-development/PHASE_0_BASELINE_AUDIT.md` §7 read-only queries).
2. Whether `whatsapp_consent_and_templates.sql` is applied in production (consent enforcement depends on it).
3. `RATE_LIMIT_BACKEND`, `ALLOW_UNSIGNED_WEBHOOKS`, `SECRET_KEY` presence and Render instance count in production (founder to confirm; I did not read env/config).
4. Whether `services/ai_new.py` is live code or legacy; which of the two `marketplace_routes.py` is loaded by `main.py`.
5. Whether outbound WhatsApp interactive messages (buttons/lists) exist anywhere.
6. Graph API version in use (`core/wa_version.py` default v18.0; see `docs/ai-development/GRAPH_API_UPGRADE_PLAN.md`).
7. Web XSS posture of `innerHTML` interpolations (not audited line by line).
