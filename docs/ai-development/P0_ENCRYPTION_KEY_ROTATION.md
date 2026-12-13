# P0 - Fernet encryption key rotation

## What is encrypted
- `businesses.whatsapp_token` (via `core.crypto.encrypt_token` in `crud/businesses.py` and `crud/crud.py`).
- Stripe `secret_key` / `webhook_secret` in `businesses.features_json.stripe` (via `_encrypt_secret` in `routes/business_routes.py`).

## Configuration
| Variable | Meaning |
|---|---|
| `FERNET_KEYS` | Optional. Comma-separated, **newest first**. Takes precedence when set. |
| `FERNET_KEY` | Original single key. Used when `FERNET_KEYS` is unset. |

New encryptions use the first key. Decryption tries every key. The app still refuses to start (exit 1) if no key is set or any listed key is invalid (not URL-safe base64 / not 32 bytes / empty list entry). Error messages never contain key material or plaintext.

Legacy plaintext tolerance is unchanged: `decrypt_token` returns non-`gAAA` values as-is with a warning (`allow_plaintext=True`).

## Runbook
1. Generate the new key (do not store it in the repo):
   `python -c "from cryptography.fernet import Fernet; print(Fernet.generate_key().decode())"`
2. In Render, set `FERNET_KEYS=<NEW>,<OLD>`. Leave `FERNET_KEY=<OLD>` in place for now (it is ignored while `FERNET_KEYS` is set, and `/admin` diagnostics read `FERNET_KEY` only).
3. Deploy. Verify startup and that a WhatsApp send still works (old ciphertext decrypts).
4. Dry run the re-encryption (read-only) from `backend/` with production env supplied by you:
   `python scripts/reencrypt_secrets.py`
   Confirm `errors=0`.
5. Apply:
   `REENCRYPT_CONFIRM=yes python scripts/reencrypt_secrets.py --apply`
   Idempotent; safe to re-run. Rows already on the newest key are skipped. Re-run the dry run: expect `secrets=0`.
6. Retire the old key only after step 5 shows 0 remaining and a soak period (and after any DB backup that predates rotation is no longer needed for restore): set `FERNET_KEYS=<NEW>` (and update `FERNET_KEY=<NEW>`), redeploy.

## Rollback
- Before step 6: the old key is still configured, so everything decrypts. Revert to `FERNET_KEY=<OLD>` only if no row was re-encrypted; otherwise keep `FERNET_KEYS=<NEW>,<OLD>` (or `<OLD>,<NEW>`; order only affects which key new writes use).
- After step 5, ciphertext is under NEW: rolling back requires NEW to stay in the list. Never remove NEW.
- After step 6: restoring the old key into the list is enough to read any backup/row still under it.
- Keep both keys in a secret manager until the soak period ends. A lost key means affected tokens must be re-entered in Settings.

## Notes
- Do not run the script against production without approval; it is dry-run by default and requires `--apply` plus `REENCRYPT_CONFIRM=yes` to write.
- Script output lists only business ids and counts.
- `routes/admin_routes.py` diagnostics check `FERNET_KEY` only; a deployment using only `FERNET_KEYS` would show it as NOT SET there (cosmetic; owner of that file should check `FERNET_KEYS` too).
