# P0 shared rate limiter

Date: 2026-12-13. Status: SQL written, **not applied, never run against any database**.

## History of the "missing" SQL

- `backend/sql/rate_limit_shared.sql` was added in commit `506cbaa` and deleted 11 minutes later in `83236dc` (2026-11-02).
- The phase 1 schema dump shows `public.rate_limit_counters`, so at least part of it was probably run. The dump does not show functions. **Whether `rl_hit` / `rl_peek` / `rl_clear` exist in production is unknown.** Do not treat them as missing.
- The replacement is `backend/migrations/20261213_02_rate_limit_shared.sql`: same names, parameters and return types, plus explicit revokes/grants, fixed `search_path`, window bounds, a `window_start` index and opportunistic cleanup.

## Check before applying (read-only)

```sql
SELECT p.oid::regprocedure AS function, pg_get_function_result(p.oid) AS returns, p.prosecdef,
       has_function_privilege('anon', p.oid, 'execute') AS anon_exec,
       pg_get_functiondef(p.oid) AS definition
  FROM pg_proc p
 WHERE p.pronamespace = 'public'::regnamespace AND p.proname IN ('rl_hit','rl_peek','rl_clear');
SELECT to_regclass('public.rate_limit_counters');
```

- Three functions present: compare definitions. Applying the file replaces the bodies (`CREATE OR REPLACE`), keeps the data and tightens grants. It fails, changing nothing, if a live function has a different return type or parameter names.
- Absent: apply in staging first, then production.
- Then set `RATE_LIMIT_BACKEND=supabase`, and confirm the log has no `rate_limit: shared store unavailable` warning after a login, including a successful one (that calls `rl_clear`, which returns no body; client handling of that is unverified here).

## Behaviour and limits

| Topic | Behaviour |
|---|---|
| Window | Shared store: fixed window (up to about twice the limit across a boundary). In-memory: sliding. |
| Database failure | Falls back to per-process memory for 60 s, for all keys. Memory does not hold the shared counts, so each flap grants a fresh budget. Never blocks requests outright. |
| Slow database | The RPC is synchronous on the request path; a hanging database delays requests until the client times out. |
| Clear while down | A successful login cannot clear the shared counter, so the old count applies again after recovery until the window ends. |
| Memory only | `webhook`, `ai_reply`, the (IP, username) failed-login pair, the signup success quota, rate-limit response headers, the security snapshot. |
| Keys | `limit:ip:suffix`, `account_write:<business_id or username>`, `loginip:<ip>`, `loginacct:<username>`. Over 200 characters or unstorable text is hashed. A username that is all digits and has no business could share an `account_write` bucket with that business id. |
| Client IP | Last `X-Forwarded-For` entry (`TRUSTED_PROXY_DEPTH`, default 1). `CF-Connecting-IP` only when `EDGE_SHARED_SECRET` matches. Behind Cloudflare without that secret, users share the Cloudflare edge IP buckets. Verify the production proxy chain. |

## Fixed in this change (`services/security.py`)

- Keys were cut at 200 characters, so long usernames could share a counter.
- A username containing a NUL byte or lone surrogate would likely make the RPC fail and switch the shared store off for everyone for 60 s, repeatably.

## Tests

`backend/tests/test_p0_ratelimit_shared.py`. The Postgres test (concurrency, window expiry, re-run, grants) needs `TEST_DATABASE_URL` (disposable database only; non-local hosts also need `ALLOW_REMOTE_TEST_DATABASE=1`) and `psycopg`. No Postgres was available when this was written, so the SQL is **unexecuted**.

## Rollback

Unset `RATE_LIMIT_BACKEND`. No SQL change is needed.
