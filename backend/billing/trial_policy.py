"""
billing/trial_policy.py - one free trial per identity (TRIAL_REUSE_CHECK, default OFF).

Identities: the normalised owner email and the dedicated WhatsApp phone_number_id. A match means
the account is still created, but no NEW trial is granted (it behaves as an expired trial: login,
data and checkout work) and it is recorded for manual review. A super admin can grant a trial with
the existing extend-trial action. A repeated business contact number is only flagged for review
(one owner may legitimately run several shops). No IP or device fingerprinting.

Every lookup/write fails open: an error here never blocks a signup or removes a trial.
The trial_claims table (migrations/20261213_01_trial_claims.sql) is optional; without it only
live accounts are compared, so reuse after account deletion is not detected.
"""
from __future__ import annotations

import hashlib
import hmac
import logging
import os
from datetime import datetime, timezone

log = logging.getLogger("wazibot.trial_policy")

_GMAIL = ("gmail.com", "googlemail.com")


def enabled() -> bool:
    return os.getenv("TRIAL_REUSE_CHECK", "0").strip().lower() in ("1", "true", "yes", "on")


def normalise_email(email: str) -> str:
    """Lower-case, drop +tag; for Gmail also drop dots and unify googlemail.com. '' if not an email."""
    local, sep, domain = (email or "").strip().lower().rpartition("@")
    local = local.split("+", 1)[0]
    if domain in _GMAIL:
        local, domain = local.replace(".", ""), "gmail.com"
    return f"{local}@{domain}" if sep and local and domain else ""


def normalise_phone(phone: str) -> str:
    """Digits only, without a leading 00. Fewer than 8 digits is not an identity."""
    digits = "".join(c for c in (phone or "") if c.isdigit())
    if digits.startswith("00"):
        digits = digits[2:]
    return digits if len(digits) >= 8 else ""


def _hash(value: str) -> str:
    # Always keyed: without a dedicated salt the key is derived from SECRET_KEY (rotating SECRET_KEY
    # then forgets earlier claims, so set TRIAL_IDENTITY_SALT before enabling the reuse check).
    salt = (os.getenv("TRIAL_IDENTITY_SALT") or "trial-identity:" + os.getenv("SECRET_KEY", "")).encode()
    return hmac.new(salt, value.encode(), hashlib.sha256).hexdigest()


def _claim(business_id: int, kind: str, value: str) -> bool:
    """Record the identity; True if it was ALREADY claimed by another business. The unique
    constraint makes this atomic across processes. Missing table or other error -> False."""
    from core.db import supabase
    try:
        supabase.table("trial_claims").insert(
            {"identity_type": kind, "identity_hash": _hash(value), "business_id": business_id}
        ).execute()
        return False
    except Exception as exc:
        text = str(exc).lower()
        if "23505" in text or "duplicate key" in text:
            return True
        log.warning("trial_claims unavailable (%s) - reuse history not checked", type(exc).__name__)
        return False


def _live_email_match(business_id: int, normalised: str) -> bool:
    """Another existing account whose email normalises to the same address (existing columns)."""
    from core.db import supabase
    local, domain = normalised.split("@", 1)
    first = "\\" + local[0] if local[0] in "%_\\" else local[0]
    try:
        for dom in (_GMAIL if domain == "gmail.com" else (domain,)):
            safe = dom.replace("\\", "\\\\").replace("%", "\\%").replace("_", "\\_")
            rows = (supabase.table("businesses").select("id, owner_email")
                    .ilike("owner_email", f"{first}%@{safe}").limit(1000).execute().data or [])
            if any(r.get("id") != business_id and normalise_email(r.get("owner_email")) == normalised
                   for r in rows):
                return True
    except Exception as exc:
        log.warning("trial reuse email lookup failed: %s", type(exc).__name__)
    return False


def _flag(business_id: int, reason: str) -> None:
    """Review record: a log line plus a subscription_events row (never contains the identity)."""
    log.warning("TRIAL_REUSE_REVIEW business=%s reason=%s", business_id, reason)
    try:
        from billing.stripe_service import _log_subscription_event
        _log_subscription_event(business_id, "free", "free", "trialing", "trialing",
                                source=f"trial_reuse_review:{reason}"[:60])
    except Exception as exc:
        log.warning("trial reuse review record failed: %s", type(exc).__name__)


def apply_at_signup(business_id: int, email: str, phone_number_id: str | None,
                    contact_phone: str | None) -> bool:
    """Call once, right after the business row is created. True = the new trial was withheld."""
    if not enabled():
        return False
    try:
        reasons = []
        mail = normalise_email(email)
        if mail:
            claimed = _claim(business_id, "email", mail)
            if claimed or _live_email_match(business_id, mail):
                reasons.append("email")
        if phone_number_id and _claim(business_id, "wa_phone_id", phone_number_id.strip()):
            reasons.append("wa_phone_id")
        contact = normalise_phone(contact_phone)
        if contact and _claim(business_id, "contact_phone", contact):
            if not reasons:
                _flag(business_id, "contact_phone_review_only")
        if not reasons:
            return False
        from core.db import supabase
        supabase.table("businesses").update(
            {"billing_status": "trialing", "trial_ends_at": datetime.now(timezone.utc).isoformat()}
        ).eq("id", business_id).execute()
        _flag(business_id, "+".join(reasons))
        return True
    except Exception as exc:
        log.warning("trial reuse check failed (trial left in place) biz=%s: %s", business_id, type(exc).__name__)
        return False
