# P0: verifying the production SECRET_KEY without revealing it

Date: 2026-12-13. Status: **NOT VERIFIED**. Nobody has checked the Render value. This is a procedure for the founder; no environment variable was read or changed.

## Requirements (from `backend/core/auth.py`)

In production (`RENDER` set, or `APP_ENV` / `ENVIRONMENT` = `production` / `prod`), `_resolve_secret_key` refuses to start the app when either is true:

- **weak**: `raw.strip()` is one of the known defaults: `change_this_in_production_use_env_file`, `secret`, `dev`, `mysecret`, or empty;
- **short**: `len(raw) < 32` (length of the unstripped value).

These checks are in the current repository code. Whether the deployed build already includes them is not known. **Run this check before deploying**: if the live key is weak or short, the new build will not start.

The check is a floor, not proof of randomness. 32 repeated characters would pass.

## How to check (Render Shell)

Render dashboard, the web service, **Shell** tab. Paste this exactly. It reads the variable inside Python and prints only booleans and PASS/FAIL. The value is never an argument, is never echoed and is not written to shell history.

```sh
python3 -c '
import os
raw = os.getenv("SECRET_KEY", "change_this_in_production_use_env_file")
weak_list = {"change_this_in_production_use_env_file", "secret", "dev", "", "mysecret"}
present = "SECRET_KEY" in os.environ
long_enough = len(raw) >= 32
weak = raw.strip() in weak_list
print("present:", present)
print("length_at_least_32:", long_enough)
print("in_weak_list:", weak)
print("RESULT:", "PASS" if (present and long_enough and not weak) else "FAIL")
'
```

Rules:

- Do not run `env`, `printenv`, `echo $SECRET_KEY`, or anything that prints the value. Do not reveal or screenshot it in the Environment tab.
- Do not add `print(raw)` or the exact length.
- Do not import `core.auth` for this check: it is not needed.
- If Shell is unavailable on the Render plan, do not work around it by adding an endpoint or a log line. The alternative signal after deploying the current code is that the service starts at all: startup fails with `SECRET_KEY is missing or a known insecure default` or `shorter than 32 characters` (the message never contains the value).
- A `.env` file on the server could in theory supply the value (`load_dotenv()`), which this command would not see. Render uses dashboard variables; if the result says `present: False` while the app works, check for a secret file.

Record only: `SECRET_KEY check <date>: PASS` or `FAIL (which boolean)`.

## If PASS: keep it

Do not rotate. Rotation has the user-visible costs below and gains nothing unless the value may have leaked (pasted into a chat, committed, logged, shared with someone who has left).

## What derives from SECRET_KEY

Found by searching `backend/` for `SECRET_KEY` (Stripe and `EDGE_SHARED_SECRET` / `CRON_SECRET` variables are separate):

| Use | Where | Effect of rotating |
|---|---|---|
| Access tokens (60 min), refresh tokens (7 days), support impersonation tokens (30 min), signed HS256 | `core/auth.py` | All become invalid at once. Every business and the superadmin must sign in again |
| Token revocation (`revoke_token` decodes with the key) | `core/auth.py` | Old tokens cannot be decoded, which is harmless as they are already rejected. Existing `revoked_tokens` rows become dead weight until they expire |
| CSRF key for cookie sessions, `HMAC(SECRET_KEY, "wazibot-csrf-key-v1")` | `core/cookie_auth.py` | Existing CSRF tokens invalid (cookie sessions are behind a flag, off by default) |
| Email unsubscribe tokens, per business and per address | `services/email_service.py` | **Unsubscribe links in emails already sent stop working.** There is no dual-key fallback. This matters for CAN-SPAM and similar rules, which expect the link to keep working for a period after sending |
| Recognising an expired superadmin token (401 instead of 403) from a blocked address | `services/restrictions.py` | Old superadmin token no longer recognised; affects only a signed-in superadmin on a blocked IP |
| Presence indicator only | `routes/admin_routes.py` | None |

Not derived from SECRET_KEY: passwords (bcrypt), password-reset and email-verification tokens (random, stored hashed), WhatsApp token encryption (`FERNET_KEY` / `FERNET_KEYS`, see `P0_ENCRYPTION_KEY_ROTATION.md`), Meta webhook signatures (`WHATSAPP_APP_SECRET`). Password reset therefore keeps working across a rotation.

The CI workflow sets its own throwaway value (`.github/workflows/ci.yml`). Never reuse it in production.

## If FAIL: rotation plan (founder performs, needs approval)

1. Pick a low-traffic window. Note whether any marketing or lifecycle email went out recently, because its unsubscribe links will break. If so, be ready to honour opt-out requests received by reply, and hold further campaigns until the new key is live.
2. Generate the new value on your own machine, straight to the clipboard so it is not displayed: PowerShell `python -c "import secrets; print(secrets.token_hex(32), end='')" | Set-Clipboard`. If clipboard history or cloud sync is on, turn it off first.
3. Paste it into Render, Environment, `SECRET_KEY`. Do not keep a copy elsewhere except your password manager. Clear the clipboard.
4. Save and let Render restart the service. The restart also clears in-process caches (rate limits, refresh reuse tracking).
5. Run the check above again (expect PASS), then verify: sign in works; a previously open dashboard is sent to the login screen; a password reset email still works.
6. Tell users only if needed: "you may be asked to sign in again".

Rollback: restoring the old value revives old sessions and old unsubscribe links. Do that only if the old value was not exposed, and never restore a value that failed the check (the current code will not start with it).
