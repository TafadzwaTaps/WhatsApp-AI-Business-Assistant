"""
reencrypt_secrets.py — re-encrypt stored secrets with the NEWEST Fernet key.

SAFE BY DEFAULT
  * Importing this module does nothing (no DB, no crypto, no env access).
  * Default mode is DRY-RUN: reads rows, reports counts, writes nothing.
  * Writing requires BOTH  --apply  AND  env REENCRYPT_CONFIRM=yes.
  * Output never contains plaintext, ciphertext or key material — only
    business ids and counts.

Scope (businesses table):
  * whatsapp_token
  * features_json.stripe.secret_key / features_json.stripe.webhook_secret

Usage (from backend/, with FERNET_KEYS=<new>,<old> + Supabase env set):
  python scripts/reencrypt_secrets.py                 # dry run
  REENCRYPT_CONFIRM=yes python scripts/reencrypt_secrets.py --apply

The script is idempotent: rows already on the newest key are skipped.
See docs/ai-development/P0_ENCRYPTION_KEY_ROTATION.md.
"""
import argparse
import os
import sys
import copy

STRIPE_FIELDS = ("secret_key", "webhook_secret")
PAGE = 500


def plan_row(row: dict, needs, reenc):
    """
    Pure function: given a businesses row, return (updates, counters).
    `needs`/`reenc` are needs_reencrypt/reencrypt_token (injected for tests).
    Raises on undecryptable values (caller records an error for the row id).
    """
    updates, n = {}, 0
    tok = row.get("whatsapp_token")
    if tok and needs(tok):
        updates["whatsapp_token"] = reenc(tok)
        n += 1
    fj = row.get("features_json")
    if isinstance(fj, dict) and isinstance(fj.get("stripe"), dict):
        new_fj = copy.deepcopy(fj)
        changed = False
        for f in STRIPE_FIELDS:
            v = new_fj["stripe"].get(f)
            if isinstance(v, str) and v and needs(v):
                new_fj["stripe"][f] = reenc(v)
                changed = True
                n += 1
        if changed:
            updates["features_json"] = new_fj
    return updates, n


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(description=__doc__.split("\n")[1])
    ap.add_argument("--apply", action="store_true",
                    help="write changes (also requires REENCRYPT_CONFIRM=yes)")
    args = ap.parse_args(argv)

    if args.apply and os.getenv("REENCRYPT_CONFIRM", "") != "yes":
        print("Refusing to write: set REENCRYPT_CONFIRM=yes together with --apply.")
        return 2

    # Lazy imports: these connect to Supabase / validate keys at import time.
    sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
    from core.crypto import needs_reencrypt, reencrypt_token, TokenDecryptionError
    from core.db import supabase

    mode = "APPLY" if args.apply else "DRY-RUN"
    print(f"reencrypt_secrets: mode={mode}")
    scanned = changed_rows = secrets = errors = 0
    start = 0
    while True:
        res = (supabase.table("businesses").select("id,whatsapp_token,features_json")
               .order("id").range(start, start + PAGE - 1).execute())
        rows = res.data or []
        for row in rows:
            scanned += 1
            try:
                updates, n = plan_row(row, needs_reencrypt, reencrypt_token)
            except TokenDecryptionError:
                errors += 1
                print(f"  ERROR business id={row.get('id')}: undecryptable with configured keys (skipped)")
                continue
            if not updates:
                continue
            changed_rows += 1
            secrets += n
            if args.apply:
                try:
                    supabase.table("businesses").update(updates).eq("id", row["id"]).execute()
                except Exception as exc:
                    errors += 1
                    print(f"  ERROR business id={row.get('id')}: update failed ({type(exc).__name__})")
        if len(rows) < PAGE:
            break
        start += PAGE

    verb = "updated" if args.apply else "would update"
    print(f"scanned={scanned} rows_{verb.replace(' ', '_')}={changed_rows} secrets={secrets} errors={errors}")
    if not args.apply:
        print("Dry run only. Nothing was written.")
    return 1 if errors else 0


if __name__ == "__main__":
    sys.exit(main())
