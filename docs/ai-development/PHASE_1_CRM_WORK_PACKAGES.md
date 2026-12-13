# Phase 1 CRM work packages (planning only)

Date: 2026-12-13. Branch `ui-enhancement`. Status: **PROPOSAL, not approved. Nothing implemented, no migration applied, no database contacted.**

Sources: repo code (file:line, located by grep/read on the current working tree, which includes uncommitted P0 changes, so line numbers can drift), `docs/competitive-analysis/*`, `P0_FINAL_REPORT.md`, `P0_DB_SCHEMA_BASELINE.md`, `P0_MIGRATION_CONVENTIONS.md`, `P0_PRODUCTION_VERIFICATION_CHECKLIST.md`. Schema facts are **UNVERIFIED** against production. Paths are relative to `backend/` unless they start with `static/` or `mobile:` (`C:\Users\manix\Wazibot-Mobile\frontend`).

## 0. Findings that shape the plan

1. **Internal notes are not persisted today.** `routes/ux_routes.py:229-267` puts `agent_notes` into the `user_memory` dict, but `save_user_memory` (`crud/customers.py:242-333`) writes only a fixed column list that does not include `agent_notes`, and no other code writes it (grep: only `ux_routes.py:238-280`). The POST returns `ok` with the note, then `GET .../notes` (`:270`) finds nothing. Web (`static/inbox.js:1894-1925`) and mobile (`mobile:app/conversation/[phone].tsx:123,359`) both show "saved". Confirm on staging; fix is in WP3 and could ship alone as a hotfix.
2. **Two customer lists.** Chats come from `customers`; CRM segments from `user_memory` (`crud/analytics.py:403-490`); `/customers` comes from `chat_messages` (`crud/customers.py:18`). A backfill route papers over the gap (`routes/business_routes.py:2102`). Phase 1 keys the profile on `customers.id` and reads `user_memory`/`orders`/`bookings` by phone.
3. **Phone formats vary** between tables. Matching must use a digits-only key (as at `crud/customers.py:31`), never exact string equality alone.
4. **Plan names.** Code gates use `FREE/STARTER/GROWTH/PRO` (`core/plan_guard.py:50-72`); trial resolves to `PRO` (`:254-258`). Commercial mapping: 30-day trial = internal `PRO`; Starter = `starter`; Growth = `growth`; Custom = `enterprise` (internal `PRO`; `billing/stripe_service.py:124`). The stored tiers `pro` and `business` are legacy aliases that billing labels "Growth" (`stripe_service.py:144-154`), but the guard ranks `pro` as `PRO` and `business` as `GROWTH`. So gate on `require_plan("GROWTH")`, which includes all of them, and never gate on `PRO`. Internal `FREE` means **lapsed / not entitled** and is not a plan to sell. 403 messages must not say "Free" or "Pro".

## 1. Common rules for every package

- **Code layout:** new router `routes/crm_routes.py`, new data module `crud/crm.py`, `services/crm_*.py`; one `include_router` line in `main.py`. Do not grow `dashboard.js`; do not touch `services/ai.py`.
- **Auth/tenancy:** `require_business`; `business_id` only from the token; resolve the customer with `crud.get_customer_by_id(id, bid)` (`crud/customers.py:100`) and return 404 for foreign ids; every query filters `business_id`; use `core/tenant.py` helpers (P0, uncommitted) for new code.
- **Support sessions:** writes already guarded by `core/auth.py:440`. Bulk export, import, merge and erasure also use `require_not_impersonated` (`core/auth.py:571`), because GET exports would otherwise be allowed to a read-only support session.
- **Phone in URLs:** new endpoints use numeric `customer_id` only (no personal data in paths or query strings). Existing phone routes stay.
- **Existing contracts stay.** All changes are new routes or added optional fields. Add each new mobile route to `mobile:contract/verified-routes.json`.
- **Migrations:** files `backend/migrations/YYYYMMDD_NN_*.sql`, full header, `lock_timeout`, RLS enabled with no policies, `REVOKE ALL ... FROM anon, authenticated`, grants to `service_role`, sequence grants, `NOTIFY pgrst`, commented rollback, plus `_validate.sql`. Founder applies, staging first. New code must tolerate a missing table/column (return empty or 503 `feature_unavailable`, never 500), so deploy order is free.
- **Account deletion:** every new tenant table is added to `_BACKUP_DATASETS` (`services/account_deletion.py:36-70`) and has `business_id ... REFERENCES businesses(id) ON DELETE CASCADE` (purge is only a `businesses` delete, `crud/businesses.py:267`).
- **XSS:** all names, notes, tags, CSV cells and referral text rendered with `escHtml` or `textContent`; no new inline `on*=` handlers.
- **Errors:** generic messages; do not copy the `str(exc)` pattern (`ux_routes.py:267`, `business_routes.py:1492`).
- **Tests:** pytest with the existing fake Supabase pattern; a two-tenant isolation case for **every** new endpoint; `node --check`; Jest and `tsc --noEmit` for mobile.

## 2. Production verification gates

| Gate | Check (checklist item) | Blocks |
|---|---|---|
| V1 | Types of `businesses.id`, `customers.id`, `orders.id`, `bookings.id`, all `business_id` (A10) | All migrations: WP2, 3, 6, 9 (job log), 10, 11 |
| V2 | Unique index `customers(phone,business_id)` and duplicate count, including digits-only duplicates (A3/A4) | WP9 import, WP10; reliability of WP1 |
| V3 | `user_memory` uniqueness and columns (`agent_notes`, `customer_name`, `total_spent`...) (A4 + column query) | WP3 legacy-note handling, WP8, WP10 |
| V4 | FK and delete rules for `customers`, `messages`, `chat_messages`, `orders`, `bookings`, `carts`, `user_memory`, `ratings`, `handoff_log`, `acquisition_events` (A5) | WP10, WP11 |
| V5 | RLS/grants on existing tables (A1, A2) | Production release of WP9 export and WP11 (more personal data surface) |
| V6 | Consent tables/view exist (A6) | Consent column in WP9/WP11, consent panel in WP1, consent filter in WP8 |
| V7 | `acquisition_events` columns, `metadata` is jsonb (new column query) | WP6 first-event metadata, WP7 |
| V8 | Phone format sample: counts of `+`, spaces, leading 0 per table (counts only; new query) | WP1/4/5 matching, WP10 |
| V9 | `bookings` actual columns (`customer_name`, `customer_email` are used by export at `expansion_routes.py:172-174` but absent from repo DDL) | WP4, WP9, WP11 |

WP1, 4, 5 and 8 can be built and tested locally before any gate; they need no migration.

## 3. Order and sizes

```
WP3 hotfix decision
WP1 (profile) -> WP4 (history) -> WP5 (timeline)
V1 -> WP2 (tags) + WP3 (notes) -> WP8 (segments)
V1,V7 -> WP6 (referral) -> WP7 (attribution)
V5,V6 -> WP9 export -> V2,V8 -> WP9 import -> V2,V4 -> WP10 (dedup) -> WP11 erasure
WP11 export can ship right after WP4.
```

Sizes (relative, including web + mobile + tests): WP1 M, WP2 M, WP3 S, WP4 S, WP5 M, WP6 S, WP7 M, WP8 M, WP9 L, WP10 L, WP11 L.

Start WP6 early: referral data not captured at message time is lost for good.

---

## WP1. Customer 360 (M)

**Existing.** `GET /customers` (`routes/business_routes.py:1445`); `/crm/segments*` (`:1453-1466`); name edit (`:1469`); handoff summary composes memory, segment, state, recent messages (`routes/ux_routes.py:130-226`); web drawer `openCustomerDrawer` (`static/dashboard.js:5206`, `static/dashboard.html:4146`); CRM section (`dashboard.html:3870`, `loadCrm` `dashboard.js:4995`); mobile list `mobile:app/customers.tsx`.
**Backend.** `services/crm_profile.py` composes `customers`, `user_memory`, orders/bookings summary, consent (`services/wa_consent.py:93`), acquisition, tags, note count. Each block fails independently and returns `null` with its name in `partial`. No new customer table.
**Migrations.** None. Depends on V2/V8 for correctness.
**Web.** `static/crm_profile.js` renders a profile panel reusing drawer styles; the existing View button (`dashboard.js:5152`) delegates to it when loaded, else current drawer.
**Expo.** New `app/customer/[id].tsx`; `crmEndpoints` additions in `services/endpoints/index.ts:250`; open from list and conversation.
**API.**
- `GET /crm/customers?q=&page=1&page_size=50` -> `{items:[{id,phone,customer_name,segment,order_count,total_spent,last_seen,tags:[]}],total,page}` (`q` matches name or phone; note `q` is personal data in a query string, so redact it from logs or use `POST /crm/customers/search`).
- `GET /crm/customers/{id}/profile` -> `{customer:{id,phone,name,first_seen,last_seen},stats:{order_count,total_spent,currency,booking_count},segment,consent:{marketing:"opted_in|opted_out|unknown"},acquisition:{source,first_seen_at}|null,tags:[],notes_count,preferences:{payment_method,fulfillment,language},partial:[]}`
**Security.** Pagination cap 100; no cart `state_data` or payment references in the response.
**Plans.** All entitled plans. Lapsed: read stays available (owner's own data).
**Acceptance.** One profile per customer; foreign id 404; missing consent/memory renders "unknown", not an error.
**Tests.** `test_crm_profile.py`: composition, partial failure, phone-format match, tenant isolation, page cap.
**Rollback.** Remove router include and script tag; no data change.

## WP2. Tags (M)

**Existing.** None (grep for `customer_tags|"tags"` in backend: no hits).
**Backend.** Tag CRUD, assignment, `tag` filter on the list, lower-cased uniqueness, limits (100 tags per business, 20 per customer, name 1-40).
**Migration** `_01_customer_tags.sql`: `customer_tags(id bigserial PK, business_id <V1> FK cascade, name text CHECK length, color text, created_at)`, unique index `(business_id, lower(name))`; `customer_tag_links(business_id, tag_id FK cascade, customer_id <V1> FK cascade, created_at, PK(tag_id,customer_id))`, index `(business_id, customer_id)`. The `customers` FK requires a PK on `customers.id` (V4). Both tables RLS-locked.
**Web.** `static/crm_tags.js`: chips, add/remove, filter, tag manager.
**Expo.** Chips on profile; add/remove; no tag manager in v1.
**API.** `GET /crm/tags` -> `[{id,name,color,count}]`; `POST /crm/tags {name,color?}` -> 201 (409 duplicate); `PATCH /crm/tags/{tag_id}`; `DELETE /crm/tags/{tag_id}`; `PUT /crm/customers/{id}/tags/{tag_id}` (idempotent); `DELETE` same path.
**Security.** Verify both tag and customer belong to the business before linking (a link with mismatched tenants must be impossible); colour from a fixed palette.
**Plans.** Proposal: all entitled plans. Writes blocked when lapsed.
**Acceptance.** Case-insensitive uniqueness; deleting a tag removes links only.
**Tests.** CRUD, limits, cross-tenant tag/customer mix returns 404, missing-table 503.
**Rollback.** Revert code; `DROP TABLE` links then tags (tag data lost).

## WP3. Internal notes (S)

**Existing.** Handoff notes routes (`ux_routes.py:229,270`), not persisting (section 0.1), max 500 chars, last 20, note passed as query parameter `note_text`.
**Backend.** New `customer_notes` store. Keep the two old routes and response shapes, re-pointed at the new table, so current web and mobile builds start working. Accept a JSON body as well as the legacy query parameter.
**Migration** `_02_customer_notes.sql`: `customer_notes(id bigserial PK, business_id FK cascade, customer_id FK cascade, body text CHECK(length 1..2000), author_username text, created_at, updated_at, deleted_at)`, index `(business_id, customer_id, created_at DESC)`. No backfill expected (nothing was stored); if V3 shows an `agent_notes` column with data, write a separate reviewed copy script.
**Web.** `static/crm_notes.js` in the profile; `inbox.js:1919` switches to a JSON body (notes no longer appear in access logs).
**Expo.** Same switch at `conversation/[phone].tsx:359`; notes on profile.
**API.** Legacy: `POST /chat/handoff/{customer_id}/note` -> `{ok,note_count,notes:[{text,agent,timestamp}]}`; `GET .../notes` -> `{customer_id,notes,count}`. New: `GET|POST /crm/customers/{id}/notes {body}`; `PATCH|DELETE /crm/notes/{note_id}`.
**Security.** Never sent to WhatsApp and never added to AI context (test this). Notes text not logged.
**Plans.** All entitled plans.
**Acceptance.** A note survives reload and restart on web and mobile.
**Tests.** Round-trip through the legacy route with a fake DB that rejects unknown columns (the current tests would not catch the bug); isolation; length limits.
**Rollback.** Revert code (returns to the non-persisting behavior); keep the table.

## WP4. Purchase and booking history (S)

**Existing.** `GET /orders` business-wide (`business_routes.py:1258`, `crud/orders.py:50`); per-product aggregate (`crud/orders.py:61`); top/repeat customers (`business_routes.py:1687,1908`); `GET /bookings` (`expansion_routes.py:107`); index `(business_id, customer_phone)` on bookings (`services/booking_service.py:1529` DDL); memory totals from orders (`workflows/order_lifecycle.py:417`, exact phone equality).
**Backend.** Read-only queries by business and phone variants.
**Migrations.** None; optional `(business_id, customer_phone)` index on `orders` (`CONCURRENTLY`, own run) if slow.
**Web/Expo.** `static/crm_history.js` tabs; mobile read-only list linking to `app/order/[id].tsx`.
**API.** `GET /crm/customers/{id}/orders?limit=25&before=` -> `{items:[{id,created_at,items,total_price,currency,status,payment_status,payment_method}],next_before}`; `GET /crm/customers/{id}/bookings` -> `{items:[{id,booking_date,start_time,service_name,status,payment_status,price}],next_before}`.
**Security.** Select explicit columns; omit payment references and PayPal ids.
**Plans.** Order history: all entitled. Booking history follows existing booking entitlement.
**Acceptance.** Totals agree with orders screen rules (paid/delivered); legacy single-item orders (`crud/orders.py:18-35`) display.
**Tests.** Format variants, pagination, isolation, legacy rows.
**Rollback.** Code revert.

## WP5. Activity timeline (M)

**Existing.** Chat only (`routes/chat_routes.py:133`); no unified feed. Sources: `messages`, `orders`, `bookings`, `handoff_log`, `ratings`, `whatsapp_consent_events`, `acquisition_events`, notes, tags.
**Backend.** `services/crm_timeline.py`: bounded query per source, merge, cursor. No new events table.
**Migrations.** None.
**Web/Expo.** `static/crm_timeline.js`; mobile read-only, paged list.
**API.** `GET /crm/customers/{id}/timeline?limit=30&before=<iso>&types=order,booking,note,message,handoff,consent,rating,acquisition` -> `{items:[{type,at,title,detail,ref:{kind,id}}],next_before}`. Messages are grouped per day (`{count,preview}`) to avoid flooding.
**Security.** Preview max 100 chars; titles are server-built, user text stays data.
**Plans.** All entitled plans.
**Acceptance.** Stable newest-first order across sources; a failed source is reported in `partial`.
**Tests.** Merge order, equal-timestamp cursor, missing tables, isolation.
**Rollback.** Code revert.

## WP6. Click-to-WhatsApp referral capture (S)

**Existing.** None. Webhook reads `value["messages"][0]` (`routes/webhook_routes.py:281`) and ignores `referral`. First-conversation event: `:482-490` -> `services/acquisition_service.py:70-95` (deduped per phone).
**Backend.** `services/referral_capture.py`: parse `msg_obj["referral"]`; whitelist `source_type, source_id, source_url, headline, ctwa_clid, media_type`; cap lengths; `source_url` https only; wrap so it can never fail or delay the webhook. Run after STEP 5 insert succeeds (inherits dedupe). Verify field names against the Graph version in use before coding.
**Migration** `_03_customer_referrals.sql`: `customer_referrals(id, business_id FK cascade, customer_id FK cascade, wa_message_id text, source_type, source_id, source_url, headline, ctwa_clid, media_type, created_at)`, unique `(business_id, wa_message_id)`, index `(business_id, customer_id)`. A table (not `customers` columns) keeps repeat ad clicks and leaves the hot upsert untouched.
**Web/Expo.** "Came from an ad" line on profile and timeline.
**API.** No new endpoint; appears in WP1/WP5/WP7 responses.
**Security.** Untrusted input; never put headline/body into the AI prompt; do not store media URLs or the ad body; `ctwa_clid` is personal data (include in WP11); sending conversions back to Meta is out of scope.
**Plans.** Capture for every tenant; display on all entitled plans.
**Acceptance.** Replay of the same webhook stores one row; malformed referral does not change the reply. Shared-number traffic is stored only after a business is resolved (a referral on the picker message is lost; document or buffer it).
**Tests.** Signed payload fixtures: valid, absent, oversized, hostile URL, duplicate, missing table.
**Rollback.** Remove the call; keep the table.

## WP7. Acquisition attribution (M)

**Existing.** `acquisition_events` with QR/click/booking events and stats (`services/acquisition_service.py:30-160`); short links `/go/{slug}` (matrix); signup attribution is **platform** level (`services/attribution.py:113`, `/admin/attribution/summary` `admin_outreach_routes.py:328`) and is not customer attribution.
**Backend.** First-touch per customer: `ad` (WP6) else a link/QR signal else `direct/unknown`. Aggregate to conversations, ordering customers and paid revenue. A click and a first message cannot be joined today without a code in the prefilled text; report QR/link clicks as counts only and say so.
**Migrations.** None (computed). Depends on WP6, V7.
**Web.** `static/crm_attribution.js` card with "since <capture start date>". **Expo.** Summary card in `app/growth.tsx`.
**API.** `GET /crm/attribution?days=30` -> `{since,sources:[{source,source_id,customers,ordering_customers,orders,revenue,currency}],unattributed}`.
**Security.** Aggregates only; no phone numbers.
**Plans.** Proposal: Growth, Custom, trial (`require_plan("GROWTH")`, as `growth_routes.py:133`); Starter sees the upgrade state.
**Acceptance.** No revenue double-counted; unknown is shown, never guessed.
**Tests.** First-touch precedence, window edges, unpaid excluded, plan matrix, isolation.
**Rollback.** Code revert.

## WP8. Segmentation (M)

**Existing.** Computed segments (`crud/analytics.py:364-390`, money thresholds 50/20 are currency-blind; duplicated in `mobile:app/customers.tsx:43-49` and `services/customer_retention.py:292`); inactive (`business_routes.py:1495`); campaign audiences (`services/campaign_service.py:108-150`, `/campaigns/audiences` `business_routes.py:1572`, preview `:1578`).
**Backend.** Keep the fixed segments unchanged. Add an ad-hoc filter (tags any/all, segment, inactive days, min orders/spend, source, booking yes/no) with a fixed field whitelist. Hand-off to campaigns through the existing `audience:"custom"` + `phone_list` (`campaign_service.py:117-130`), so consent and plan checks stay in one place. Saved segments are a follow-up.
**Migrations.** None in v1 (saved segments later: `customer_segments(business_id,name,filter jsonb)`).
**Web.** `static/crm_segments.js` filter bar, "Use in campaign". **Expo.** Filter by tag and segment only.
**API.** `POST /crm/segments/query {filters:{tag_ids,tag_mode,segment,inactive_days,min_orders,min_spent,source,has_booking},page,page_size}` -> `{items,total,marketing_eligible,opted_out,no_consent}`. A new POST path, so it does not collide with `GET /crm/segments/{segment}`.
**Security.** No free-form expressions; cap result and recipient sizes; filtering never overrides consent.
**Plans.** Filtering: all entitled. Sending keeps existing gates (Starter `business_routes.py:1516`; scheduled Growth `growth_routes.py:358`).
**Acceptance.** Counts match the campaign preview; existing audiences unchanged.
**Tests.** Each filter and combinations, >1000-row paging (PostgREST row cap), consent split, isolation.
**Rollback.** Code revert.

## WP9. CSV import and export (L)

**Existing.** Product import (`business_routes.py:1943`, size cap and rate limit; mobile wording `mobile:lib/csvImport.ts`); bookings export (`expansion_routes.py:144`); CSV writer (`services/data_export.py:140`, no formula-injection guard); consent record route (`routes/wa_compliance_routes.py:66`). No customer import/export.
**Backend.** `services/crm_csv.py`. Export: stream, explicit columns, neutralize cells starting with `= + - @`, tab or CR. Import: two steps (dry run, then commit), UTF-8, max 5 MB / 5,000 rows, normalize with `services/phone_utils` and the business dialing code, create or fill blanks only (never overwrite, never delete), tags by name. **Importing never creates marketing opt-in**; an explicit consent column is honoured only with a source and an owner attestation, written through `wa_consent.record` (`services/wa_consent.py:75`); an existing opt-out always wins. Imported contacts must not fire messages, acquisition events or unread counts.
**Migration.** Optional `customers.source text` (nullable) so imports are distinguishable; otherwise none. V1, V2 first.
**Web.** `static/crm_import.js` (mapping, preview, error report). **Expo.** No import in v1; "export/import on web" link.
**API.** `POST /crm/customers/export {filters?}` -> `text/csv` (`phone,name,tags,first_seen,last_seen,order_count,total_spent,currency,marketing_consent,source`). `POST /crm/customers/import?dry_run=true` multipart `file` -> `{ok,to_create,to_update,skipped,errors:[{row,reason}],import_token}`; `POST /crm/customers/import/commit {import_token,attest_consent?}` -> `{ok,created,updated,skipped}`. Stateless alternative: re-upload with `dry_run=false` (preferred with multiple instances).
**Security.** `require_not_impersonated`, verified email, restriction guard and rate limit; audit event as at `expansion_routes.py:166`; no file retention.
**Plans.** Export: every plan **including lapsed** (portability). Import: proposal all entitled, with per-plan row caps as a founder decision.
**Acceptance.** Re-importing the same file creates nothing; export opens safely in a spreadsheet.
**Tests.** Injection cells, bad encoding, oversize, duplicates within file, opt-out preservation, isolation, support session refused.
**Rollback.** Code revert. Imported rows are not auto-removed; with `source` they can be listed for reviewed cleanup.

## WP10. Contact deduplication (L)

**Existing.** `get_or_create_customer` upsert `on_conflict="phone,business_id"` with select/insert fallbacks (`crud/customers.py:38-85`); without the unique index the fallbacks can insert duplicates; digit-key dedup only in `/customers` (`:31`).
**Backend.** Phase A (read-only): duplicate report grouped by normalized phone. Phase B: owner-confirmed merge of one pair, in one database function: repoint `messages.customer_id`, tags, notes, referrals; merge `user_memory` (recompute totals from orders); keep the **most restrictive** consent; record an audit row; mark the loser `merged_into` (no hard delete). Phone-keyed history (orders, bookings, carts) is matched by variants, not rewritten. Do not change the webhook upsert until the data is clean.
**Migration** `_04_customer_merge.sql`: `customers.merged_into <id type> NULL`; `customer_merges(id,business_id,winner_id,loser_id,snapshot jsonb,merged_by,merged_at)`; function `merge_customers(p_business_id,p_winner,p_loser)` (`SECURITY INVOKER`, fixed `search_path`, execute revoked from PUBLIC/anon/authenticated). A unique index on normalized phone is a **later, separate** migration after zero duplicates. Gates V1-V4, V8.
**Web.** `static/crm_dedup.js` review screen. **Expo.** None.
**API.** `GET /crm/duplicates` -> `[{key,customers:[{id,phone,name,messages,orders,last_seen}]}]`; `POST /crm/duplicates/merge {winner_id,loser_id,confirm:true}` -> `{ok,merge_id}`.
**Security.** Owner only, no support sessions; both ids tenant-checked inside the function; never automatic; never across tenants (watch `business_id=0` shared-number rows, `webhook_routes.py:420`).
**Plans.** All entitled.
**Acceptance.** No message, order or opt-out lost; merged record hidden from lists; a new inbound from the losing format resolves to the winner (needs a lookup change; specify before approval).
**Tests.** Merge function on a staging database (fake DB is not enough), repeat call, cross-tenant, consent precedence.
**Rollback.** Snapshot-based manual unmerge; hide the screen; keep columns.

## WP11. Customer export and erasure (L)

**Existing.** Business-level only: account backup (`services/account_deletion.py:36-70`, omits `user_memory`, `messages`, `bookings`, consent) and purge (`:199-225`); conversation delete (`routes/chat_routes.py:535`), message clear (`crud/messages.py:573`), cart clear (`chat_routes.py:591`). None erases a customer.
**Backend.** `services/crm_privacy.py` with one table registry shared by export and erasure: `customers, user_memory, messages, chat_messages, carts, orders, bookings, ratings, handoff_log, acquisition_events, consent events, customer_tag_links, customer_notes, customer_referrals, customer_merges, campaign/notification records holding phones`. Erasure: delete conversational and profile data; **anonymize** orders and paid bookings (keep amounts and dates for accounting); keep a minimal suppression record so an opted-out number is not messaged again; refuse or warn while an order, booking or payment is open. Idempotent, resumable, per-table result. Legacy and backup copies are stated in the response.
**Migration** `_05_customer_erasure_log.sql`: `customer_erasures(id,business_id,phone_hash,requested_by,requested_at,completed_at,result jsonb)`; suppression by keyed hash, or retained opt-out row in `whatsapp_consent_events` (decision; the ledger is append-only by design). Gates V1, V4, V5, V9.
**Web.** Profile "Download data" and "Erase customer" with typed confirmation, in `static/crm_privacy.js`. **Expo.** Deep link to web in v1 (confirm store data-deletion expectations).
**API.** `POST /crm/customers/{id}/export` -> zip/JSON; `GET /crm/customers/{id}/erasure-preview` -> `{delete:{table:count},anonymize:{...},blockers:[]}`; `POST /crm/customers/{id}/erase {confirm:"ERASE"}` -> `{ok,erasure_id,result}`.
**Security.** Owner only, `require_not_impersonated`, recent re-authentication recommended, rate limit, audit without personal data.
**Plans.** Every plan including lapsed.
**Acceptance.** After erasure no registry table returns the phone in any format (except suppression); a later inbound creates a clean profile; other tenants untouched.
**Tests.** Registry completeness test (fails when a new phone-bearing table is added without an entry), partial failure and retry, open-order block, format variants, isolation, staging run.
**Rollback.** **Erasure is irreversible.** Ship behind `CRM_ERASURE_ENABLED` (default off), export first, staging rehearsal and a confirmed backup policy.

---

## 4. Open founder decisions

1. Ship the notes persistence fix (WP3) on its own, ahead of Phase 1?
2. Confirm the gates: attribution Growth+, everything else all entitled plans, import row caps.
3. Lapsed accounts: read, export and erasure stay available?
4. Erasure: anonymize orders (proposed) or delete; accounting retention period; suppression method.
5. Phone as merge key, and whether merge is in Phase 1 or deferred until the duplicate report shows a need.
6. Consent on import: allow attested opt-in at all?
7. Mobile scope: read profile, tags, notes; import/merge/erase web-only.
8. Approve migrations (staging first) and run gates V1-V9.
