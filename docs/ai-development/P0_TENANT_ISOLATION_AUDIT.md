# P0 - Tenant isolation audit (routes/, crud/, shared-number routing)

Method: grep of `.table(` / `.eq("id"` across `routes/ crud/ services/ workflows/`, plus manual read of
every business-owned endpoint that takes an id, phone or business id. Tests: `backend/tests/test_p0_tenant_isolation.py`.
Excluded from edits (read-only review): admin_routes, growth_routes, webhook_routes, core/auth, services/security.

## Findings

| # | Finding | Location | Class | Action |
|---|---------|----------|-------|--------|
| 1 | `get_messages_by_customer(customer_id)` has no `business_id` filter. Every caller verified ownership first, so not exploitable today, but one forgotten check leaks another tenant's messages | `crud/messages.py` | Potential weakness | Fixed: optional `business_id` argument (backward compatible); adopted in `chat_routes.py` (2 sites) and `ux_routes.py` (handoff summary) |
| 2 | Shared-number business picker: partial/substring name match picked the **first** business containing the text ("hi", "a") and persisted it for the sender's phone, so later orders/payments for that customer went to a business they did not choose | `services/tenant_router.py::parse_business_selection` | **Confirmed vulnerability** (wrong-tenant conversation/order binding) | Fixed: partial match needs >= 3 chars and a unique candidate; ambiguous input re-shows the picker. Numeric and exact-name selection and `START <slug>` unchanged |
| 3 | Cross-tenant reply/close via shared-number fallback (`_shared_number_customer_lookup`) lets a shared-number business message another shared-number business's customer by id | `routes/chat_routes.py` | Production-config (OFF unless `ALLOW_SHARED_NUMBER_CROSS_TENANT_REPLY=1`) | No change; test asserts default OFF. Make sure the env var is unset in Render |
| 4 | `crud/crud.py` is a legacy duplicate of the split crud modules (only imported by one test). Contains unscoped writes, e.g. `clear_customer_messages` resets `customers.unread_count` by id only, `crud.py:822`, `:1107` | `crud/crud.py` | Potential weakness (dead code) | Not edited (rule: no deletion/rename). Not reachable via `import crud` |
| 5 | Internal helpers update by id without business filter: `set_message_wa_id`, `mark_message_failed`, `apply_delivery_status` (by wa_message_id), `booking_service` order link, `services/inventory.py` stock by product id | crud/messages.py, services | False positive | ids come from rows just created/read server-side, never from a client |
| 6 | `get_order(id)` (unscoped) in many routes | routes/business_routes, chat_routes, admin_routes | False positive | each call is followed by `order["business_id"] == user["business_id"]` check (404/403); verified by tests for nudge/preview/manual confirm |
| 7 | `GET /analytics/{business_id}` takes the id from the path | business_routes | False positive | 403 unless token business matches or superadmin; tested |
| 8 | Booking routes, scheduled campaigns, products, orders, customers, notes, handoff routes | expansion/growth/business/chat/ux routes | False positive | all by-id reads/writes carry `business_id`; covered by tests |
| 9 | Payment provider events (PayPal webhook/return, `/payments/webhook`) locate an order by id/reference from the payload; tenant is the order's stored `business_id`. The generic payment webhook is protected by a single platform-wide shared secret, so a holder can settle any tenant's order (amount must equal order total) | `routes/chat_routes.py`, `routes/webhook_routes.py` (excluded) | Potential weakness (design) | report to lead; consider per-tenant secrets or provider-signed events |
| 10 | `whatsapp_phone_id` uniqueness only checked in application code (`PUT /me`), race or direct DB write could create two businesses with one id; `get_business_by_phone_id` returns the first | `crud/businesses.py`, `business_routes.py` | Production-config | add DB unique index |
| 11 | RLS does not protect service-role requests | architecture | Production-config / known | see P0_DB_ACCESS_ARCHITECTURE.md |
| 12 | `PATCH /bookings/{id}/status` returns `str(exc)` in a 500 | `expansion_routes.py` | Potential weakness (info leak, not tenant) | not changed |

## Shared WhatsApp number routing
- Sender -> business: `resolve_business_for_shared_number` (services/tenant_router.py). State lives in the `carts` table under a
  platform pseudo-business id keyed by the customer's phone (`selected_business_id`). Explicit "switch" clears it; `START <slug>`
  (exact slug, unique) overrides it; unknown/ambiguous slug shows the picker.
- Per-business data (carts, customers, orders, messages) is always written with the **resolved** business id, so an order for A cannot be
  created under B unless the sender selected B. The only way to get a wrong binding was finding #2 (now fixed).
- A stored selection pointing at an inactive business is cleared and the picker shown.
- Remaining design risk: a customer can legitimately switch business mid-conversation; pending payment state is per `(phone, business_id)` cart so it
  does not carry across.

## Tests
`backend/tests/test_p0_tenant_isolation.py` (19 tests): customers, messages (read/clear/delete/send), notes, orders (invoice, status, nudge,
preview, manual payment confirm), products, bookings (incl. linked order untouched), scheduled campaigns, analytics path id,
`core/tenant.py` helpers, picker ambiguity. Impersonation read-only rules are covered by the existing `test_superadmin_2_impersonation.py` and
`test_support_readonly.py` (re-run, unaffected).
