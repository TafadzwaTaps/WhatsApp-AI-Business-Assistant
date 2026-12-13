# P0 - Database access architecture (read-only analysis)

Scope: backend/ at branch `ui-enhancement`. Credentials and `.env` files were not read; key types are
taken from code and comments only.

## Key fact
**The application talks to Supabase with the service-role key. Row Level Security (RLS) does NOT
protect service-role requests** (service role bypasses RLS). Tenant isolation is therefore enforced
only by application-level `business_id` filters in routes/crud/services. RLS policies, if enabled,
only protect anon/authenticated-user access made directly from a browser or other client.

## Access paths by credential type

| # | Path | Credential | Where | RLS applies? |
|---|------|-----------|-------|--------------|
| 1 | Process-wide PostgREST client `supabase` (supabase-py) | **service_role** (`SUPABASE_KEY`; `core/db.py` logs a CRITICAL if the key's JWT role is not `service_role`) | `backend/core/db.py` (singleton), imported by every `crud/*.py`, `routes/*.py`, `services/*.py`, `workflows/*.py` | **No (bypassed)** |
| 2 | RPC / SQL functions via the same client | service_role | `rl_hit`/`rl_peek`/`rl_clear` (`services/security.py`), `record_security_event`/`prune_security_events` (`crud/security_events.py`), `increment_unread` (`crud/messages.py`), `create_booking_atomic` (`services/booking_service.py`), `adjust_stock_atomic` (`services/stock_restore.py`) | Function bodies run as invoker or definer per their (not-in-repo) definitions; the call itself is service_role. Function definitions are not present in `backend/sql` or `backend/migrations` (applied SQL was deleted on purpose), so SECURITY DEFINER status could not be verified from the repo |
| 3 | Anon key | anon (`SUPABASE_ANON_KEY`) | Only published to the browser by `GET /config/public` in `backend/main.py` (unauthenticated; refuses to publish a non-anon-role key). Browser use of it is subject to RLS | **Yes** - this is the only path where RLS matters |
| 4 | Authenticated-user (Supabase Auth JWT) client | none found | The app issues its own JWTs (`core/auth.py`); no per-user Supabase client | n/a |
| 5 | Direct DB connection (SQLAlchemy) | `DATABASE_URL` (DB password) | `backend/core/database.py` defines `engine`/`SessionLocal`/`get_db`; only `core/models.py` imports it (`Base`). No route or service uses `get_db` | Superuser-ish connection would bypass RLS; currently unused at runtime |
| 6 | Supabase Storage | service_role (via the client) | product image upload in `routes/business_routes.py`; public bucket `product-images` | Bucket policy |
| 7 | Webhooks / cron / background jobs | service_role | `routes/webhook_routes.py`, `services/job_runs.py`, schedulers | Bypassed; tenant comes from stored rows |

SQL files under `backend/migrations/*.sql` are DDL for tables/functions (email verification, job runs,
notification ledger, revoked tokens, consent/templates, etc.). None of them is a runtime path.

## Where `business_id` originates

| Source | Trustworthy? | Examples |
|--------|--------------|----------|
| JWT claim `business_id` (set at login in `core/auth.py`, re-validated against the DB for suspension and password change) surfaced as `user["business_id"]` by `get_current_user` / `require_business` | **Yes** - the only trusted source for dashboard routes | all of `routes/business_routes.py`, `chat_routes.py`, `ux_routes.py`, `expansion_routes.py`, `growth_routes.py`, `onboarding_routes.py` |
| Impersonation token (superadmin "view as"): same claim plus `impersonated_by`; non-GET blocked by `_enforce_support_read_only` | Yes (server-signed) | `core/auth.py` |
| URL path parameter | **Only after comparison to the token** | `GET /analytics/{business_id}` (403 unless token matches or superadmin); `WS /ws/chat/{business_id}` (token checked in `webhook_routes.py`); unsubscribe `/email/unsubscribe/{business_id}` takes an HMAC token |
| Public slug in path | Resolved server-side to a business | `/api/store/{slug}`, `/site/{slug}`, `/api/public/booking/{slug}`, `/qr/{slug}`, `/go/{slug}` |
| Request body / query | **Never used as tenant** in the routes reviewed. `PATCH /products/{id}` strips `business_id`/`id`; `BusinessUpdate` has no tenant column | - |
| Webhook payload `phone_number_id` -> `crud.get_business_by_phone_id` | Trusted after Meta signature check; uniqueness of `whatsapp_phone_id` is enforced in `PUT /me` ("already registered"), not by a verified DB unique constraint | `routes/webhook_routes.py` |
| Shared number: sender phone -> platform state -> selected business | Customer-chosen among active businesses (see audit doc) | `services/tenant_router.py` |
| Order referenced by payment provider (PayPal `custom_id`, payment webhook `reference`) | Business taken from the **stored order row** (`order["business_id"]`), not from the event | `routes/chat_routes.py`, `routes/webhook_routes.py` |

## Recommendations (not implemented here)
1. Confirm in production that RLS is enabled on all tenant tables with no permissive anon policies;
   it is the only protection if the anon key is abused, and it is irrelevant to server code.
2. Keep adding `.eq("business_id", ...)` (or `core/tenant.py` helpers) to every by-id read/write.
3. Add DB-level uniqueness on `businesses.whatsapp_phone_id` (production-config check).
4. Re-export the live SQL function definitions into the repo (or a private doc) to verify
   SECURITY DEFINER/`search_path` and `EXECUTE` grants for the RPCs above.
