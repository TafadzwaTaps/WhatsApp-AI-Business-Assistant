"""
crypto.py — Fernet encryption for WhatsApp tokens.

PRODUCTION RULES (read before touching this file):
───────────────────────────────────────────────────
1. FERNET_KEY must live in environment variables (Render dashboard / .env).
   The app REFUSES TO START if the key is absent or malformed — intentional.

2. NEVER generate the key at runtime. A dynamic key is discarded on every
   redeploy, permanently corrupting all stored tokens.

3. encrypt_token() is IDEMPOTENT — calling it twice on the same value is
   safe. Already-encrypted tokens are detected and returned unchanged.

4. decrypt_token() RAISES TokenDecryptionError on failure instead of
   silently returning "". Callers must handle this and return a meaningful
   HTTP error, not try to send WhatsApp messages with an empty token.

5. safe_decrypt_token() wraps decrypt_token() for non-critical paths where
   a missing/broken token should be tolerated (e.g. health checks).

6. Migration path: plaintext tokens stored before encryption was introduced
   are handled by decrypt_token(allow_plaintext=True) — they are returned
   as-is with a warning log so the system keeps working while you migrate.

Generate a key ONCE and store it permanently in Render env vars:
  python -c "from cryptography.fernet import Fernet; print(Fernet.generate_key().decode())"

Rotation: set FERNET_KEYS=<new>,<old> (newest first). Old ciphertext still
decrypts; new writes use the first key. Then re-encrypt stored secrets with
scripts/reencrypt_secrets.py and only afterwards retire the old key.
See docs/ai-development/P0_ENCRYPTION_KEY_ROTATION.md.
FERNET_KEYS takes precedence over FERNET_KEY when both are set.
"""

import os
import base64
import logging
import sys

from cryptography.fernet import Fernet, InvalidToken, MultiFernet
from dotenv import load_dotenv

load_dotenv()
log = logging.getLogger(__name__)


# ─── Custom exception ──────────────────────────────────────────────────────────

class TokenDecryptionError(RuntimeError):
    """
    Raised when a stored token cannot be decrypted with the current FERNET_KEY.
    Contains a human-readable explanation of the likely cause.
    """


# ─── Startup key validation ────────────────────────────────────────────────────

def _fatal(msg: str) -> None:
    log.critical("❌  STARTUP FAILURE — crypto.py\n%s", msg)
    sys.exit(1)


def _validate_key(raw: str, label: str) -> Fernet:
    """Validate one key and return a Fernet. Never echoes key material."""
    try:
        # Add padding before decoding to be lenient about trailing '='
        decoded = base64.urlsafe_b64decode(raw + "==")
    except Exception:
        _fatal(f"{label} is not valid URL-safe base64.")
    if len(decoded) != 32:
        _fatal(
            f"{label} decoded to {len(decoded)} bytes — must be exactly 32.\n"
            "  The key is probably truncated or copied incorrectly.\n"
            "  Generate a fresh one with the command above."
        )
    try:
        return Fernet(raw.encode())
    except Exception:
        _fatal(f"{label} was rejected by the Fernet library.")


def _bootstrap() -> MultiFernet:
    """
    Load the key list from the environment and validate every key.

    Source order:
      1. FERNET_KEYS — comma-separated, NEWEST FIRST (rotation mode).
      2. FERNET_KEY  — single key (original behaviour).

    New encryptions use the first key; decryption tries every key in order.
    Calls sys.exit(1) on any problem so Render's deploy pipeline shows the
    failure immediately rather than letting the app limp along with broken
    token handling.
    """
    global _keys
    multi = os.getenv("FERNET_KEYS", "").strip()
    if multi:
        parts = [p.strip() for p in multi.split(",")]
        if any(not p for p in parts):
            _fatal("FERNET_KEYS contains an empty entry (check for stray commas).")
        label = "FERNET_KEYS entry"
    else:
        single = os.getenv("FERNET_KEY", "").strip()
        parts = [single] if single else []
        label = "FERNET_KEY"

    if not parts:
        _fatal(
            "FERNET_KEY is not set in the environment.\n"
            "\n"
            "  ➜  Generate a key (run this once):\n"
            "       python -c \"from cryptography.fernet import Fernet; "
            "print(Fernet.generate_key().decode())\"\n"
            "\n"
            "  ➜  Add it to Render:\n"
            "       Dashboard → Your Service → Environment → Add Variable\n"
            "       Key: FERNET_KEY   Value: <paste key here>\n"
            "\n"
            "  ➜  For local dev, add to .env:\n"
            "       FERNET_KEY=<paste key here>\n"
            "\n"
            "  ⚠  Do not swap the key after tokens are stored in the DB — use\n"
            "     FERNET_KEYS (newest first) to rotate. See\n"
            "     docs/ai-development/P0_ENCRYPTION_KEY_ROTATION.md"
        )

    instances = []
    for i, raw in enumerate(parts, start=1):
        instances.append(_validate_key(raw, f"{label} #{i}" if multi else label))

    _keys = instances
    log.info("Fernet key(s) loaded: %d", len(instances))
    return MultiFernet(instances)


_keys: list = []

# Module-level singleton — created once, shared by every import
_fernet: MultiFernet = _bootstrap()


# ─── Public helpers ────────────────────────────────────────────────────────────

def is_encrypted(value: str) -> bool:
    """
    True if *value* is a Fernet ciphertext.
    All Fernet tokens begin with 'gAAA' (base64 of the 0x80 version byte).
    """
    return bool(value) and value.startswith("gAAA")


def encrypt_token(plaintext: str) -> str:
    """
    Encrypt *plaintext* → ciphertext string.

    Idempotency: already-encrypted values are returned unchanged so
    calling this twice on the same token is always safe.

    Empty / None input → returns "" (no token configured).
    """
    if not plaintext:
        return ""

    if is_encrypted(plaintext):
        log.debug("encrypt_token: value already encrypted — returning as-is")
        return plaintext

    ct = _fernet.encrypt(plaintext.encode()).decode()
    log.info("encrypt_token: success")
    return ct


def decrypt_token(ciphertext: str, *, allow_plaintext: bool = True) -> str:
    """
    Decrypt *ciphertext* → plaintext token string.

    Args:
        ciphertext:      Stored token value (encrypted or legacy plaintext).
        allow_plaintext: When True, values not starting with 'gAAA' are
                         assumed to be legacy plaintext tokens and returned
                         as-is with a warning.  Set False to enforce strict
                         encryption after a migration is complete.

    Returns:
        Decrypted token string, or "" if input is empty.

    Raises:
        TokenDecryptionError: If the value is encrypted but cannot be
                              decrypted — caller must surface this as an
                              HTTP error, not silently swallow it.
    """
    if not ciphertext:
        return ""

    # ── Legacy plaintext migration path ───────────────────────────────────────
    if not is_encrypted(ciphertext):
        if allow_plaintext:
            log.warning(
                "decrypt_token: value is plaintext, not Fernet-encrypted. "
                "Returning raw. Re-save via Settings to encrypt."
            )
            return ciphertext
        raise TokenDecryptionError(
            "Value is not Fernet-encrypted and "
            "allow_plaintext=False."
        )

    # ── Normal decryption path ────────────────────────────────────────────────
    try:
        pt = _fernet.decrypt(ciphertext.encode()).decode()
        log.debug("decrypt_token: success")
        return pt

    except InvalidToken:
        raise TokenDecryptionError(
            "Fernet InvalidToken — the ciphertext cannot be decrypted with "
            "any configured Fernet key.\n"
            "  Most likely cause : the key was changed, regenerated, or not "
            "persisted between Render deployments (or the old key was "
            "retired before re-encryption finished).\n"
            "  Fix               : Restore the previous key in FERNET_KEYS "
            "(newest first), or re-enter the WhatsApp token in Settings so it "
            "is re-encrypted with the current key."
        ) from None

    except Exception as exc:
        # Type name only: exception text could echo ciphertext/plaintext.
        raise TokenDecryptionError(
            f"Unexpected decryption error ({type(exc).__name__})."
        ) from None


def needs_reencrypt(value: str) -> bool:
    """
    True if *value* is a non-empty secret that is NOT already encrypted with
    the newest key (legacy plaintext, or ciphertext from an older key).
    Raises TokenDecryptionError if the value is encrypted with an unknown key.
    """
    if not value:
        return False
    if not is_encrypted(value):
        return True
    try:
        _keys[0].decrypt(value.encode())
        return False
    except InvalidToken:
        pass
    # Encrypted but not under the newest key: confirm an older key works.
    decrypt_token(value, allow_plaintext=False)
    return True


def reencrypt_token(value: str) -> str:
    """
    Return *value* encrypted with the NEWEST key.

    - empty/None          -> ""
    - legacy plaintext    -> encrypted with newest key
    - ciphertext (any configured key) -> decrypted and re-encrypted with newest
    Raises TokenDecryptionError if the ciphertext matches no configured key.
    Never logs or includes plaintext/key material in errors.
    """
    if not value:
        return ""
    if not is_encrypted(value):
        return _fernet.encrypt(value.encode()).decode()
    try:
        return _fernet.rotate(value.encode()).decode()
    except InvalidToken:
        raise TokenDecryptionError(
            "Fernet InvalidToken — cannot re-encrypt: ciphertext matches no "
            "configured Fernet key."
        ) from None


def safe_decrypt_token(ciphertext: str) -> str:
    """
    Like decrypt_token() but returns "" instead of raising on failure.

    Use ONLY for non-critical paths (health checks, debug endpoints).
    For actual WhatsApp sending use decrypt_token() so failures propagate
    as proper HTTP errors rather than silent empty-string sends.
    """
    try:
        return decrypt_token(ciphertext)
    except TokenDecryptionError as exc:
        log.error("safe_decrypt_token failed: %s", exc)
        return ""
