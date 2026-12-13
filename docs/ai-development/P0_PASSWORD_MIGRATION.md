# P0: legacy plaintext password migration

Date: 2026-12-13. Based on reading the repository. **No database was queried**, so the number of legacy rows in production is unknown. No code was changed.

## Status

| Behaviour | Where |
|---|---|
| bcrypt for new passwords (signup, change, reset), cost 12 | `core/auth.py` `hash_password`; `routes/auth_routes.py`; `services/password_reset_service.py` |
| Legacy plaintext accepted while `ALLOW_LEGACY_PLAINTEXT_PASSWORDS` is on (the default) | `core/auth.py` `legacy_plaintext_allowed`, `verify_password` (constant-time compare; empty stored value never matches) |
| Upgrade to bcrypt on successful login | `routes/auth_routes.py` `login`, "Transparently upgrade" block (about lines 434-445) |
| Flag off: correct legacy password gets 401 "needs a password reset" | `routes/auth_routes.py` about lines 412-420 |

### Failed authentication never upgrades (verified by reading the code)

The upgrade block sits after every rejection, each of which raises:

1. flag off and plaintext match: raises 401;
2. unknown account or wrong password (`not verify_password(...)`): raises 401;
3. suspended account (`is_active` false): raises 403.

Lockout and rate-limit checks raise even earlier. The superadmin branch returns before reaching the block and never writes to `businesses`. So only a successful sign-in to an active business can write the new hash.

Notes:

- The upgrade is best effort. If the write fails, login still succeeds and a warning is logged; the row stays legacy until the next sign-in. A write that matches no row raises nothing and would still be logged as upgraded. Trust the database count, not the log line.
- The upgrade does not set `password_changed_at`, so it ends no sessions (the password did not change).
- bcrypt uses the first 72 bytes. A legacy password longer than that keeps working after the upgrade, truncated.
- Change password and change username also accept a legacy value through `verify_password` while the flag is on. Change password stores bcrypt; change username does not upgrade.

### Test coverage (`backend/tests/test_p0_auth_hardening.py`)

Tests were read, not run, for this document.

Covered: flag default allows and off rejects; bcrypt unaffected by the flag; env superadmin password still works with the flag off; successful login upgrades and emits an event without leaking the password; flag off returns the reset message, issues no token and writes nothing, and a wrong password gets no reset hint.

**Gaps** (none of these has a test):

- wrong password with the flag **on** never calls `update_business` (the main "failed auth never upgrades" case);
- suspended legacy account never upgrades;
- locked-out or rate-limited request never upgrades;
- write failure during upgrade still returns 200;
- sign-in by **email address** with a legacy password;
- the flag-off wrong-guess request does not assert that nothing was written after it (the assertion runs before that request).

### Behaviour to know before switching the flag off

With the flag off, a legacy owner who signs in with an **email address** instead of a username gets the generic "Invalid credentials", not the reset message: the email branch selects the account only when `verify_password` succeeds, which it cannot.

## Count the legacy rows (read-only)

Also included as check 12 of `backend/sql/verify_production_readonly.sql`. Standalone version, counts only:

```sql
BEGIN;
SET TRANSACTION READ ONLY;
SELECT count(*) AS total,
       count(*) FILTER (WHERE left(owner_password, 4) IN ('$2a$','$2b$','$2y$') AND length(owner_password) = 60) AS valid_bcrypt,
       count(*) FILTER (WHERE left(owner_password, 4) IN ('$2a$','$2b$','$2y$') AND length(owner_password) <> 60) AS malformed_bcrypt,
       count(*) FILTER (WHERE owner_password <> '' AND left(owner_password, 4) NOT IN ('$2a$','$2b$','$2y$')) AS legacy_non_bcrypt,
       count(*) FILTER (WHERE owner_password IS NULL OR owner_password = '') AS empty_or_null
  FROM public.businesses;
ROLLBACK;
```

If the editor shows no rows, highlight and run the `SELECT` alone. Never select the `owner_password` column itself.

To know how many legacy accounts could not reset by themselves (also counts only):

```sql
SELECT count(*) AS legacy_total,
       count(*) FILTER (WHERE coalesce(owner_email, '') = '') AS no_email,
       count(*) FILTER (WHERE owner_email <> lower(btrim(owner_email))) AS email_not_normalised,
       count(*) FILTER (WHERE is_active IS NOT TRUE) AS inactive
  FROM public.businesses
 WHERE owner_password <> '' AND left(owner_password, 4) NOT IN ('$2a$','$2b$','$2y$');
```

## Reset process (existing routes)

1. Owner opens "Forgot password"; the page calls `POST /auth/forgot-password` with the account email.
2. A single-use link valid for 60 minutes is emailed through Resend (`static/reset-password.html`). The response is the same whether or not the account exists.
3. `POST /auth/reset-password` stores a bcrypt hash, sets `password_changed_at` (ending old sessions) and marks the tokens used.

It does not depend on the old password, so it works with the flag off.

Limits, from `services/password_reset_service.py`: the account needs an `owner_email`, must be active, and the stored email must equal the typed one lower-cased (a stored value with capitals or spaces will not match). Before relying on it, confirm that email delivery and `WAZIBOT_URL` work in production. The old unauthenticated direct-reset handler is deliberately not registered; do not re-enable it.

For an account that cannot self-reset, the founder must verify ownership out of band before anything is changed. Setting the email or password in the database is a production data change and needs explicit approval. Never set a plaintext password.

## Deadline plan (proposed; dates and messages need founder approval)

| Step | When | Action |
|---|---|---|
| 1 | Day 0 | Run the count queries. Record numbers only. If `legacy_non_bcrypt` is 0, go to step 5 |
| 2 | Day 0 to 14 | Leave the flag on. Active owners upgrade themselves by signing in. Note that a session refresh is not a login: only an actual sign-in upgrades |
| 3 | Day 14 | Recount. Ask remaining owners to sign in or use "Forgot password" (founder sends; nothing is sent automatically) |
| 4 | Day 30 (deadline) | Recount. Resolve accounts that cannot self-reset. Remaining legacy rows will be required to reset |
| 5 | After the deadline | Set `ALLOW_LEGACY_PLAINTEXT_PASSWORDS=0` on Render (founder) and watch for the `legacy_plaintext_disabled` security event |

Rollback: remove the variable or set it to `1`; the service restarts and legacy sign-in works again. No data is lost.

## Recommendation

Once `legacy_non_bcrypt` is **0**, set `ALLOW_LEGACY_PLAINTEXT_PASSWORDS=0`. With no legacy rows this locks nobody out and stops any future plaintext value (a manual insert, a bad import) from working as a password. Recount just before the change and once after a week. Empty or malformed rows are unaffected by the flag: they cannot sign in either way and need a reset.

Legacy rows are stored readable, so anyone with access to the database or a backup could have read them. Prefer asking those owners to reset (a new password) over relying on hashing the old one. A later, separate change could remove the legacy code path once the flag has been off without incident.
