# P0: adoption of core/tenant.py

## What changed

- Tenant-scoped handlers in `routes/business_routes.py`, `chat_routes.py`, `ux_routes.py`,
  `expansion_routes.py` and `marketing_routes.py` take the business id from
  `require_business_id(user)`, that is, only from the verified auth context.
- `scope()` is used for the direct writes in booking status update (booking and linked order) and in
  conversation delete (messages, chat_messages, customer unread count). The queries are unchanged.
- Data access mostly stays in `crud/*`, which already filters by business id. `crud/*.py` was not changed
  in this step. `get_owned_row` / `scoped_update` / `scoped_delete` were not adopted: they would replace
  specific 404 messages with "Not found" and bypass crud behaviour.
- 500 responses no longer include exception text: booking status, booking list and export, referral QR,
  agent notes (add and read), customer name save, product CSV import, CRM backfill. Status codes are unchanged.

## One behaviour difference

A session with no business id (a superadmin that has not selected a business) now gets 403
"Business account required" on the migrated handlers. Before, it reached the handler with
`business_id=None`. Business logins and support "view as business" tokens are unaffected.
`/analytics/{business_id}` keeps its superadmin path.

## Not migrated

| Handlers | Reason |
|---|---|
| `GET /analytics/{business_id}` | Allows superadmin cross-business access by design; already checks the role. |
| `GET /onboarding/status`, `GET /health/status` | Deliberately answer a session with no business instead of refusing it. |
| Trial, referral, withdrawal and marketing copy handlers in `expansion_routes.py` | Outside this package (plans, billing, payouts). |
| Public `/go/{slug}`, `/qr/{slug}`, PayPal callbacks and webhooks | No authenticated user. |
| `booking_routes.py`, `growth_routes.py`, `auth_routes.py`, `webhook_routes.py`, admin routes | Owned by others or outside this package. |

## Unscoped access found (not changed)

1. `POST /payments/manual/confirm` loads the order by id without a tenant filter and answers 403 for another
   business's order but 404 for an unknown id, so order ids can be probed. Nothing is changed or returned.
   `tests/test_phase3_payments.py` asserts the 403; changing it to 404 needs approval.
2. `_shared_number_customer_lookup` (`chat_routes.py`) reads another tenant's customer by design when both
   businesses use the shared number and the cross-tenant reply flag is on.
3. `_handoff_get_customer` (`chat_routes.py`) reads by id only to log a cross-tenant attempt; answers 404.
4. `crud/messages.py:get_recent_messages(customer_id)` has no business filter. Its caller is
   `services/conversation_context.py`; safe only while that caller passes an already-scoped customer id.
5. `crud/crud.py` is a legacy duplicate of the crud submodules with unscoped helpers. Only one test
   imports it. Candidate for later removal (needs approval).
6. The `/payments/reminders/{order_id}` routes (`nudge`, `preview`) load by id and then compare the
   business id; they answer 404 correctly.

## Tests

`backend/tests/test_p0_tenant_routes_adoption.py`, together with `test_p0_tenant_isolation.py`. It has a
static guard that route handlers do not read `user["business_id"]` directly, plus behaviour tests for the
main conversation, order, product, booking and marketing analytics routes. Not every migrated route has its
own behaviour test (for example payment settings, uploads, broadcast, voice transcription).

## Rollback

Code only; no schema or data changes. Revert the route edits.
