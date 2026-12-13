# P0: payment webhooks

## Endpoints

| Endpoint | Sender | Authentication | Tenant derived from |
|---|---|---|---|
| `POST /payment/webhook` (`routes/webhook_routes.py`) | No integration found in the repository | Static `X-Payment-Webhook-Secret` | Stored order row |
| `POST /payments/paypal/webhook` (`routes/chat_routes.py`) | PayPal (platform app) | PayPal verify-signature API; refuses if `PAYPAL_WEBHOOK_ID` unset | Stored order (`paypal_order_id`, else `custom_id`) |
| `POST /billing/webhook` (`routes_saas/billing_routes.py`) | Stripe (WaziBot subscriptions) | Stripe signature (`STRIPE_WEBHOOK_SECRET`) | Owned by the billing package |
| `GET /payments/paypal/success` | Customer's browser | PayPal order lookup, validated before capture | Stored order / PayPal `custom_id` |

No Stripe Connect event endpoint was found. EcoCash, bank transfer and BLIK are confirmed manually.

## `/payment/webhook`

No code, script or setup guide in the repository calls it, and its `{reference, amount}` body and custom
header do not match a known provider. Treat the caller as unknown until the production value of
`PAYMENT_WEBHOOK_SECRET` and the access logs say otherwise.

One platform secret is acceptable only for a single operator-run integration. Whoever holds it can mark any
tenant's order paid (given the order number and total), so it must never be given to a business.
If the endpoint is unused, leave `PAYMENT_WEBHOOK_SECRET` unset: it then answers 503.

### Settings (all optional; unset keeps the earlier behaviour)

| Variable | Effect |
|---|---|
| `PAYMENT_WEBHOOK_BUSINESS_IDS` | Comma-separated businesses the integration may settle; others get 404. Malformed value: 503 |
| `PAYMENT_WEBHOOK_REQUIRE_BUSINESS_ID=1` | Body must carry `business_id` matching the order |
| `PAYMENT_WEBHOOK_REQUIRE_CURRENCY=1` | Body must carry `currency` matching the order |

`business_id` and `currency` are checked whenever sent. They are never used to select or change data.

Always enforced now: amount must be finite and above zero; reference at most 80 printable characters.

### Replay, duplicates, refunds
- `claim_order_paid` is atomic and scoped to the business: repeats do not re-run side effects, and
  cancelled or refunded orders are not marked paid.
- The static secret gives no freshness check. A repeated request can mark an order paid again only if
  someone first set it back to unpaid.
- There are no refund or cancellation events on this endpoint; record them in the dashboard.
- No provider transaction ID is received, so one real-world payment cannot be tied to one order.

### Design only, not built
If a real sender is confirmed and can sign requests: `HMAC-SHA256(secret, timestamp + "." + raw_body)` in a
signature header, a 5-minute timestamp window, constant-time comparison, and a required provider transaction
ID claimed once in `notification_log`. Per-tenant secrets are needed only if businesses connect their own
sender; that needs encrypted storage, a migration and a settings screen.
