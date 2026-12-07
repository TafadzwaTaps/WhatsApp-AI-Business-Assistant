"""
services/attribution.py — sign-up attribution (ENG-REQ-002, backend half).

The sign-up form may send an optional `attribution` object (first-touch campaign tags kept by the
public pages). Everything in it is untrusted: this module keeps only a short whitelist of keys
with tightly formatted values and stores the result under
businesses.features_json["signup_attribution"] (existing JSON column, no migration).

Rules (mirrors docs/ai-development/ENG_REQ_002_ATTRIBUTION_DESIGN.md):
  utm_source / utm_medium / utm_campaign / utm_content / utm_term
                  lowercase [a-z0-9_-], 1-64 chars (input is trimmed and lowercased first)
  landing_path    starts with a single "/", query string and fragment removed, <= 128 chars,
                  URL-path characters only
  referrer_host   bare hostname only (no scheme, port, path, credentials), <= 253 chars
  first_seen      ISO date (YYYY-MM-DD; a full ISO timestamp is cut to its date), not in the future
Personal-data guard on every value: anything containing "@" or 9+ consecutive digits is dropped.
Unknown keys and non-string values are dropped. Nothing here ever raises to the caller.
"""
import logging
import re
from datetime import date, datetime, timedelta, timezone
from typing import Any, Optional
from urllib.parse import unquote

log = logging.getLogger(__name__)

FEATURE_KEY = "signup_attribution"
UTM_KEYS = ("utm_source", "utm_medium", "utm_campaign", "utm_content", "utm_term")
ALLOWED_KEYS = UTM_KEYS + ("landing_path", "referrer_host", "first_seen")

_MAX_RAW = 512                       # anything longer is rejected before any parsing
_UTM_RE = re.compile(r"^[a-z0-9_-]{1,64}$")
_PATH_RE = re.compile(r"^/[A-Za-z0-9/_.~%-]*$")
_LABEL_RE = re.compile(r"^[a-z0-9]([a-z0-9-]{0,61}[a-z0-9])?$")
_LONG_DIGITS_RE = re.compile(r"\d{9,}")
_EARLIEST_FIRST_SEEN = date(2020, 1, 1)


def _looks_personal(value: str) -> bool:
    """True if the value could carry an email address or a phone/ID number."""
    decoded = unquote(value)
    for v in (value, decoded):
        if "@" in v or _LONG_DIGITS_RE.search(v):
            return True
    return False


def _clean_utm(raw: str) -> Optional[str]:
    v = raw.strip().lower()
    return v if _UTM_RE.match(v) else None


def _clean_path(raw: str) -> Optional[str]:
    v = raw.strip().split("#", 1)[0].split("?", 1)[0]
    if not v.startswith("/") or v.startswith("//") or len(v) > 128:
        return None
    return v if _PATH_RE.match(v) else None


def _clean_host(raw: str) -> Optional[str]:
    v = raw.strip().lower()
    if v.endswith("."):
        v = v[:-1]
    if not v or len(v) > 253:
        return None
    labels = v.split(".")
    if not all(_LABEL_RE.match(label) for label in labels):
        return None
    return v


def _clean_first_seen(raw: str) -> Optional[str]:
    v = raw.strip()
    if len(v) < 10:
        return None
    try:
        d = date.fromisoformat(v[:10])
    except ValueError:
        return None
    if len(v) > 10 and v[10] not in ("T", " "):
        return None
    today = datetime.now(timezone.utc).date()
    if d < _EARLIEST_FIRST_SEEN or d > today + timedelta(days=1):   # +1 day for client time zones
        return None
    return d.isoformat()


_CLEANERS = {k: _clean_utm for k in UTM_KEYS}
_CLEANERS.update({"landing_path": _clean_path, "referrer_host": _clean_host,
                  "first_seen": _clean_first_seen})


def sanitize(raw: Any) -> dict:
    """Return only the whitelisted, well-formed attribution fields. Never raises."""
    if not isinstance(raw, dict):
        return {}
    out: dict = {}
    for key in ALLOWED_KEYS:
        value = raw.get(key)
        if not isinstance(value, str) or not value or len(value) > _MAX_RAW:
            continue
        try:
            if _looks_personal(value):
                continue
            cleaned = _CLEANERS[key](value)
        except Exception:
            cleaned = None
        if cleaned:
            out[key] = cleaned
    return out


def store_signup_attribution(business_id, raw: Any) -> bool:
    """Sanitise and merge into features_json. Fail-soft: returns False instead of raising.

    Does no database work at all when nothing survives sanitising, so clients that send no
    attribution cost sign-up nothing. Logs never include the values themselves.
    """
    try:
        clean = sanitize(raw)
        if not clean or business_id is None:
            return False
        from core.db import supabase
        res = (supabase.table("businesses").select("features_json")
               .eq("id", business_id).limit(1).execute())
        rows = res.data or []
        fj = rows[0].get("features_json") if rows else None
        fj = dict(fj) if isinstance(fj, dict) else {}
        fj[FEATURE_KEY] = {**clean, "captured_at": datetime.now(timezone.utc).isoformat()}
        supabase.table("businesses").update({"features_json": fj}).eq("id", business_id).execute()
        log.info("signup: attribution stored biz=%s fields=%d", business_id, len(clean))
        return True
    except Exception as exc:
        log.warning("signup: attribution not stored biz=%s (non-fatal): %s",
                    business_id, type(exc).__name__)
        return False
