# P0 AUTH findings and changes

Scope: backend/core/auth.py, backend/routes/auth_routes.py. Synthetic data only; nothing deployed.

## Findings

| # | Item | Classification | Action |
|---|------|----------------|--------|
| 1 | Missing/weak SECRET_KEY silently replaced by a random per-process key in production (sessions reset every restart, multi-instance tokens fail to verify, misconfiguration hidden) | Confirmed weakness (not a forgery hole: the key was never the known default) | Fixed: production refuses to start |
| 1b | Short (<32 char) SECRET_KEY only warned | Potential weakness | Fixed: refused in production, warning in dev/test |
| 2 | Plaintext password compare in `verify_password` (login, change-password, delete-account, email login) | Confirmed weakness (depends on legacy rows existing; production data unverified) | Upgrade-on-login already existed (auth_routes.py); added security events and an off-switch flag |
| 2b | `SUPER_ADMIN_PASSWORD` env value is compared as plaintext by design | Production-config issue | Kept working when the flag is off; set a bcrypt hash in env if preferred (bcrypt is already supported) |
| 3a | Revocation lookup (`revoked_tokens`) failure fails OPEN | Potential weakness (deliberate availability tradeoff, documented in code) | NOT changed. A logged-out token stays usable during a DB outage; result cached 60s |
| 3b | Suspended-business / password-changed lookup failure fails OPEN | Potential weakness (same tradeoff) | NOT changed. A suspended tenant keeps access during a DB outage |
| 3c | Token with no `role` defaults to `business`; business token with no `business_id` was accepted with no tenant scope | Potential weakness (tokens are signed by the server, so not exploitable without the key) | Fixed: 401 when role is business and `business_id` is absent. Absent role is never superadmin |
| 3d | Missing/invalid/refresh/forged tokens | False positive: all return 401 (refresh tokens rejected for API use, `HS256` pinned) | Tests added |
| 3e | Error text leakage | False positive: 401/403 details are generic; exception details are logged by type only | None |
| 3f | Email login iterates candidate accounts and bcrypt-checks each | Potential weakness (CPU cost, bounded by login rate limits) | Not changed |

## Changes

1. `core/auth.py`
   - `is_production_env()`: true if `RENDER` is set (existing convention in main.py and chat_routes.py), or `APP_ENV`/`ENVIRONMENT` is `production`/`prod`.
   - `_resolve_secret_key()`: in production, a missing, known-weak or under-32-character key raises `InsecureConfigurationError` at import (message never echoes the value). Dev/test behaviour is unchanged.
   - `ALLOW_LEGACY_PLAINTEXT_PASSWORDS` (default ON). `0/false/no/off` makes `verify_password` reject non-bcrypt stored values (constant-time compare retained when on). A match against the configured `SUPER_ADMIN_PASSWORD` is always allowed so the superadmin is never locked out.
   - `get_current_user`: 401 for a business-role token without `business_id`.
2. `routes/auth_routes.py`
   - Successful legacy login: re-hash with bcrypt (already existed), now also emits a security event (type `admin_action`, rule `legacy_password_upgraded_to_bcrypt`; existing event types reused because crud/security_events.py is not in this package; no password in the event) and logs a warning if the upgrade write fails.
   - Flag off and the correct plaintext password supplied: 401 telling the user to use Forgot password, emits `login_failed` with rule `legacy_plaintext_disabled`, not counted as a failed attempt. A wrong password gets the usual generic message.
3. Existing test changed (minimal): `tests/test_security_stage3.py::test_localhost_origins_are_dropped_on_render` simulates `RENDER=true` in a subprocess; it now also passes a synthetic 48-character `SECRET_KEY`, because production now refuses to boot without one.

## BEFORE DEPLOYING (founder actions)

- Confirm the Render `SECRET_KEY` is set and at least 32 characters. If it is shorter, the new deploy will fail to start (Render should keep the previous deploy serving). Rotating to a 32+ character key logs everyone out once.
- Confirm `SUPER_ADMIN_PASSWORD` is set (unchanged behaviour: login is disabled if weak).

## Legacy plaintext: read-only SQL for the founder

Run in the Supabase SQL editor (read-only, returns counts only):

```sql
select count(*) as non_bcrypt_rows
from businesses
where owner_password is not null
  and owner_password !~ '^\$2[aby]\$';

-- how many of those were active recently / have an email to send a reset to
select count(*) filter (where coalesce(owner_email,'') <> '') as with_email,
       count(*) filter (where coalesce(owner_email,'') = '')  as without_email
from businesses
where owner_password is not null
  and owner_password !~ '^\$2[aby]\$';
```

Do not select the `owner_password` column itself.

## Rollout plan for ALLOW_LEGACY_PLAINTEXT_PASSWORDS

1. Leave the flag unset (ON) after deploy. Each legacy owner is upgraded to bcrypt the next time they sign in.
2. Re-run the count after a few weeks. When it is 0, set `ALLOW_LEGACY_PLAINTEXT_PASSWORDS=0` in Render.
3. If rows remain: for rows with an email, trigger the existing password-reset email (services/password_reset_service.py) before turning the flag off; for rows without an email, support sets a temporary reset through the superadmin tools, or leave the flag ON until they sign in.
4. With the flag off, an affected owner who types the right password sees "use Forgot password"; the reset flow writes a bcrypt hash. Rollback: unset the flag.

Side effects with the flag off: change-password and delete-account also refuse a plaintext-stored current password (owner must reset first); email-address login skips plaintext-stored accounts (username login shows the reset message).
