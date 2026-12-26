"""
routes/business_routes.py — Business profile, products, orders, conversations,
broadcast, customers, CRM, campaigns, templates, analytics, and voice endpoints.

Routes: /me, /me/*, /products, /orders, /conversations, /customers, /broadcast,
        /crm/*, /campaigns/*, /templates/*, /analytics/*, /voice/transcribe
"""

import logging
from core.wa_version import graph_url
from typing import Optional

from starlette.concurrency import run_in_threadpool
from fastapi import APIRouter, Request, HTTPException, Depends, Query, UploadFile, File
from pydantic import BaseModel, validator

import crud
from core.auth import require_business, require_not_impersonated, get_current_user, verify_password
from core.plan_guard import require_plan, require_not_restricted, require_email_verified
from core.crypto import TokenDecryptionError
from services.ai import generate_reply
from services.invoice_service import generate_invoice_text
from services.security import check as _rate_check
from workflows.order_lifecycle import (
    create_order_supabase, update_order_status_supabase, get_order, VALID_STATUSES,
)
from core.tenant import require_business_id

log = logging.getLogger("wazibot")
router = APIRouter()

# Runtime config — set by main.py
send_whatsapp  = None
SHARED_WA_TOKEN = ""
SHARED_PHONE_NUMBER_ID = ""


# ── Business profile ──────────────────────────────────────────────────────────

class BusinessUpdate(BaseModel):
    name:              Optional[str]  = None
    whatsapp_phone_id: Optional[str]  = None
    whatsapp_token:    Optional[str]  = None
    is_active:         Optional[bool] = None
    payment_number:    Optional[str]  = None
    payment_name:      Optional[str]  = None
    ecocash_number:    Optional[str]  = None
    ecocash_name:      Optional[str]  = None
    paypal_email:      Optional[str]  = None
    # Per-business AI customisation
    welcome_message:   Optional[str]  = None  # Custom greeting on "hi" / first contact
    currency:          Optional[str]  = None  # e.g. "USD", "ZWL", "ZAR"
    currency_symbol:   Optional[str]  = None  # e.g. "$", "R", "ZWL$"
    menu_header:       Optional[str]  = None  # Custom header shown above menu items
    # H3 fix: allow growth automation and other feature flags to be persisted
    features_json:     Optional[dict] = None  # arbitrary feature flags, stored as JSONB
    # H5: allow business owners to add/update their contact email
    owner_email:       Optional[str]  = None
    # Cash & Currency panel: these existed on the business record (used in
    # get_me's setdefault) but had no field here to receive updates through
    # — meaning Cash on Delivery / Pickup Available toggles always silently
    # reverted on reload because they were never actually persisted.
    cash_enabled:      Optional[bool] = None
    pickup_enabled:    Optional[bool] = None
    # Profile fields — were missing from BusinessUpdate so saveProfile() calls
    # sent them but Pydantic silently dropped them, causing them to be erased
    # on every reload (they appeared to save but were never actually persisted).
    description:       Optional[str]  = None
    contact_phone:     Optional[str]  = None
    support_email:     Optional[str]  = None
    address:           Optional[str]  = None
    city:              Optional[str]  = None
    business_hours:    Optional[str]  = None
    instagram:         Optional[str]  = None
    facebook:          Optional[str]  = None
    # Business category and type — were missing from this model, meaning
    # saveProfile() sent them but Pydantic silently dropped both (unknown
    # fields are ignored by default), so Category and the Products/Services
    # toggle always appeared to save successfully but were never actually
    # persisted, reverting to the old DB value on next load.
    category:            Optional[str]  = None
    is_service_business: Optional[bool] = None
    # Delivery fee — the Settings form has always had this input, but it was
    # never in this model (silently dropped on save) and the column didn't
    # exist in the database at all, so every delivery order silently charged
    # the same total as pickup regardless of what was configured. Run the
    # accompanying SQL migration to add the column before this takes effect.
    delivery_fee:        Optional[float] = None
    # SECURITY: Stripe billing identifiers (stripe_customer_id,
    # stripe_subscription_id, stripe_plan) are deliberately NOT accepted here.
    # They are written only by the verified Stripe webhook / billing service;
    # letting a tenant set them would allow opening another customer's billing
    # portal. Unknown fields are ignored by Pydantic.


# A support ("view as") session may edit the profile, but not where money goes or the WhatsApp
# credentials: those change only if the value actually differs, so an unchanged round-trip still saves.
_SUPPORT_LOCKED_FIELDS = ("payment_number", "payment_name", "ecocash_number", "ecocash_name", "paypal_email",
                          "whatsapp_token", "whatsapp_phone_id")
_SUPPORT_LOCKED_FEATURE_KEYS = ("payment_toggles",)


def _refuse_support_locked_fields(safe: dict, business_id) -> None:
    current = crud.get_business_by_id(business_id) or {}
    for field in _SUPPORT_LOCKED_FIELDS:
        if field in safe and str(safe[field] or "") != str(current.get(field) or ""):
            raise HTTPException(403, "This action is not available while viewing as another business.")
    if isinstance(safe.get("features_json"), dict):
        cur_fj = current.get("features_json") if isinstance(current.get("features_json"), dict) else {}
        fj = dict(safe["features_json"])
        for key in _SUPPORT_LOCKED_FEATURE_KEYS:      # payment on/off switches keep their stored value
            if key in cur_fj:
                fj[key] = cur_fj[key]
            else:
                fj.pop(key, None)
        safe["features_json"] = fj


@router.get("/me")
def get_me(user=Depends(require_business)):
    b = crud.get_business_by_id(require_business_id(user))
    if not b: raise HTTPException(404, "Not found")
    b.pop("owner_password", None)
    b.pop("whatsapp_token", None)
    # H2: provide safe defaults for columns that may not exist if the schema
    # migration hasn't been run yet — prevents frontend undefined checks
    b.setdefault("subscription_tier",  "free")
    b.setdefault("billing_status",     "free")
    b.setdefault("trial_ends_at",      None)
    b.setdefault("features_json",      {})
    b.setdefault("onboarding_step",    1)
    b.setdefault("onboarding_completed", False)
    b.setdefault("owner_email",        None)
    b.setdefault("contact_phone",      None)
    b.setdefault("use_shared_number",  False)
    # User profile fields — stored in features_json to avoid schema migration
    fj = b.get("features_json") or {}
    b["user_profile"] = {
        "owner_name":     fj.get("owner_name",     ""),
        "display_name":   fj.get("display_name",   ""),
        "phone":          fj.get("user_phone",     ""),
        "bio":            fj.get("bio",            ""),
        # Global Rebrand: neutral fallback for a business that hasn't set a
        # timezone yet — was hardcoded to "Africa/Harare" for every business
        # regardless of location. Matches booking_service.py's own already-
        # established "UTC" fallback for this same features_json field.
        "timezone":       fj.get("timezone",       "UTC"),
        "language":       fj.get("language",       "en"),
        "country":        fj.get("country",        ""),
        # Stage 5b: optional default dialing code (digits, no '+') and the code actually in effect.
        "default_dialing_code":   fj.get("default_dialing_code", ""),
        "effective_dialing_code": _effective_dial(fj),
        "postal_code_label":      _postal_label(fj.get("country", "")),
        "date_format":    fj.get("date_format",    "DD/MM/YYYY"),
        "avatar_url":     fj.get("avatar_url",     ""),
        "prefs": {
            "dark_mode":           fj.get("pref_dark_mode",          True),
            "email_notifications": fj.get("pref_email_notifications", True),
            "wa_notifications":    fj.get("pref_wa_notifications",    True),
            "marketing_emails":    fj.get("pref_marketing_emails",    False),
            "weekly_reports":      fj.get("pref_weekly_reports",      True),
            "system_alerts":       fj.get("pref_system_alerts",       True),
        },
    }
    b.setdefault("ecocash_number",     None)
    b.setdefault("paypal_email",       None)
    b.setdefault("cash_enabled",       False)
    # Additive readiness flags (booleans only — no payment details exposed
    # beyond what this response already returns) so the dashboard can count
    # every payment method when judging "payments ready".
    _has = lambda v: bool(str(v).strip()) if v is not None else False
    b["ecocash_configured"]       = _has(b.get("ecocash_number"))
    b["paypal_configured"]        = _has(b.get("paypal_email"))
    b["bank_transfer_configured"] = _has(b.get("bank_transfer_details"))
    b["blik_configured"]          = _has(b.get("blik_number"))
    return _redact_stripe_secrets(b)


# Currency symbol → ISO code map — keeps symbol and currency column in sync
_SYM_TO_ISO: dict = {
    "$": "USD", "US$": "USD",
    "£": "GBP", "€": "EUR",
    "R": "ZAR", "ZWL$": "ZWL", "ZWL": "ZWL",
    "zł": "PLN", "zl": "PLN",
    "₦": "NGN", "KSh": "KES", "GH₵": "GHS",
    "UGX": "UGX", "TZS": "TZS", "ZMW": "ZMW",
    "₹": "INR", "PKR": "PKR", "BDT": "BDT",
    "A$": "AUD", "C$": "CAD", "AED": "AED",
    "SGD": "SGD", "RM": "MYR",
}

_FEATURES_JSON_MAX_BYTES = 64_000
# Written only by the server (unsubscribe links, Super Admin outreach, report scheduler).
# Keys starting "_" are also server-managed.
_SERVER_FEATURE_KEYS = frozenset({
    "marketing_emails_opt_out", "trial_restarts", "last_trial_restart",
    "last_outreach", "last_monthly_report",
})


_SG_ENUM_RE = __import__("re").compile(r"^[a-z0-9_]{1,40}$")
_SG_ACCENT_RE = __import__("re").compile(r"^#(?:[0-9a-fA-F]{3}|[0-9a-fA-F]{6})$")
_SG_LANGS = ("en", "pl", "fr", "pt", "es", "de", "ar")


def _clean_text(v, limit: int, multiline: bool = False) -> str:
    if not isinstance(v, str):
        return ""
    # control characters become spaces (newlines are kept for multi-line text only)
    v = "".join(" " if (ch < " " or ch == "\x7f") and not (ch == "\n" and multiline) else ch for ch in v)
    if multiline:
        return "\n".join(line.rstrip() for line in v.strip().split("\n"))[:limit]
    return " ".join(v.split())[:limit]


def _sanitize_site_settings(cfg):
    """Server-side validation of features_json.site_generator (the dashboard
    already limits these client-side, but the API accepted anything). Unknown
    keys are kept (other features share this object); known keys are coerced:
    enums must look like preset ids, accent must be a hex colour, texts are
    control-char-stripped and length-capped, toggles are booleans, language must
    be a supported site language. Invalid values are dropped (-> defaults)."""
    if not isinstance(cfg, dict):
        return {}
    out = dict(cfg)
    for k in ("theme_style", "font", "layout"):
        if k in out and not (isinstance(out[k], str) and _SG_ENUM_RE.match(out[k])):
            out.pop(k)
    if "accent_color" in out:
        out["accent_color"] = out["accent_color"] if (isinstance(out["accent_color"], str)
                                                     and _SG_ACCENT_RE.match(out["accent_color"])) else ""
    for k, lim in (("hero_title", 80), ("hero_tagline", 160), ("cta_text", 40), ("contact_title", 60),
                   ("business_hours", 300), ("location", 200)):
        if k in out:
            out[k] = _clean_text(out[k], lim)
    if "description" in out:
        out["description"] = _clean_text(out["description"], 2000, multiline=True)
    for k in ("show_hours", "show_location", "show_reviews", "show_gallery", "show_ordering", "show_map"):
        if k in out:
            out[k] = bool(out[k])
    if "logo_url" in out:
        lu = out["logo_url"]
        ok = (isinstance(lu, str) and lu.lower().startswith(("https://", "http://")) and len(lu) <= 600
              and not any(c.isspace() or c in "\"'<>\\" for c in lu))
        out["logo_url"] = lu if ok else ""
    if "language" in out and out["language"] not in _SG_LANGS:
        out["language"] = ""
    return out


def _encrypt_secret(value: str) -> str:
    from core.crypto import encrypt_token, is_encrypted
    return value if is_encrypted(value) else encrypt_token(value)


def _redact_stripe_secrets(b: dict) -> dict:
    """Never send a merchant's Stripe secret/webhook keys back to the browser —
    only whether they are set (also scrubs values saved before encryption)."""
    fj = b.get("features_json")
    if isinstance(fj, dict) and isinstance(fj.get("stripe"), dict):
        cfg = dict(fj["stripe"])
        for k in ("secret_key", "webhook_secret"):
            if cfg.pop(k, None):
                cfg[f"{k}_configured"] = True
        b["features_json"] = {**fj, "stripe": cfg}
    return b


@router.patch("/me")
def update_me(data: BusinessUpdate, user=Depends(require_business), request: Request = None):
    safe = data.dict(exclude_none=True)
    safe.pop("is_active", None)
    if user.get("impersonated_by"):
        _refuse_support_locked_fields(safe, require_business_id(user))
    if isinstance(safe.get("features_json"), dict):
        # The "stripe" section is managed only by /me/payment-settings/stripe.
        # GET /me redacts the keys, so a client that round-trips features_json
        # must not be able to erase (or inject) them here.
        current = crud.get_business_by_id(require_business_id(user)) or {}
        cur_fj = current.get("features_json") if isinstance(current.get("features_json"), dict) else {}
        fj = dict(safe["features_json"])
        # Security audit F-08: server-managed keys keep their stored value.
        for k in {k for k in (*fj, *cur_fj) if str(k).startswith("_") or k in _SERVER_FEATURE_KEYS}:
            if k in cur_fj:
                fj[k] = cur_fj[k]
            else:
                fj.pop(k, None)
        if "stripe" in cur_fj:
            fj["stripe"] = cur_fj["stripe"]
        else:
            fj.pop("stripe", None)
        if "site_generator" in fj:
            fj["site_generator"] = _sanitize_site_settings(fj["site_generator"])
        if len(__import__("json").dumps(fj, default=str).encode("utf-8")) > _FEATURES_JSON_MAX_BYTES:
            raise HTTPException(413, "Settings are too large to save.")
        safe["features_json"] = fj
    new_phone_id = safe.get("whatsapp_phone_id")
    if new_phone_id:
        existing = crud.get_business_by_phone_id(new_phone_id)
        if existing and existing["id"] != require_business_id(user):
            raise HTTPException(400, "That WhatsApp Phone Number ID is already registered.")
        # A business with its own number no longer uses the shared one (follow-ups and site links read this).
        # Not for a support session: it can only re-save the unchanged number (checked above),
        # and that must not switch how the business sends.
        if not user.get("impersonated_by"):
            safe["use_shared_number"] = False

    if safe.get("currency_symbol") is not None:
        from crud._helpers import clean_currency_symbol
        try:
            safe["currency_symbol"] = clean_currency_symbol(safe["currency_symbol"])
        except ValueError:
            raise HTTPException(400, "Currency symbol must be at most 8 characters and contain no quotes or markup.")

    # Auto-sync: if currency_symbol is set but currency is not, derive the ISO code.
    # This prevents mismatches where the symbol is zł but currency column stays USD.
    sym = (safe.get("currency_symbol") or "").strip()
    if sym and "currency" not in safe:
        iso = _SYM_TO_ISO.get(sym) or _SYM_TO_ISO.get(sym.upper())
        if iso:
            safe["currency"] = iso
            log.info("currency auto-synced  biz=%s  symbol=%s  iso=%s",
                     require_business_id(user), sym, iso)

    # Phase 4 follow-up: changing the owner email invalidates verification. The new address must be
    # confirmed before trial/report emails and campaigns resume; a link goes to the NEW address.
    _email_changed_to = None
    if safe.get("owner_email") is not None:
        _new_email = str(safe["owner_email"]).strip().lower()
        safe["owner_email"] = _new_email
        _cur_biz = crud.get_business_by_id(require_business_id(user)) or {}
        if _new_email and _new_email != (_cur_biz.get("owner_email") or "").strip().lower() and user.get("impersonated_by"):
            # Changing the owner email changes who can reset the password: never as a support session.
            raise HTTPException(403, "This action is not available while viewing as another business.")
        if _new_email and _new_email != (_cur_biz.get("owner_email") or "").strip().lower():
            from services.email_verification_service import columns_ready, mark_required
            if columns_ready():
                # A verification link goes to the NEW address, so this is rate limited like resend.
                # Only while verification is active: without the migration nothing changes.
                from services.security import rate_limit as _email_rl
                if request is not None:             # None only when called directly (tests)
                    _email_rl("email_change", request, 3, 3600, key_suffix=str(require_business_id(user)))
                _email_changed_to = _new_email
                # A verified (or already required) account must prove the new address. Flag it
                # BEFORE saving, so a failure here can never leave "verified" on an unproven
                # address; a grandfathered account is only sent a voluntary link.
                if (_cur_biz.get("email_verification_required") is True or _cur_biz.get("email_verified_at")) \
                        and not mark_required(require_business_id(user)):
                    raise HTTPException(503, "Could not update your email right now. Please try again.")

    class _D:
        def dict(self, **_): return safe
    b = crud.update_business(require_business_id(user), _D())
    if not b: raise HTTPException(404, "Not found")
    if _email_changed_to:
        try:
            from services.email_verification_service import send_verification
            send_verification(require_business_id(user), _email_changed_to, b.get("name") or "", "")
        except Exception as _ve:
            log.warning("update_me: verification email failed (non-fatal): %s", type(_ve).__name__)
    b.pop("owner_password", None)
    b.pop("whatsapp_token", None)
    return _redact_stripe_secrets(b)


@router.get("/me/translation-status")
def translation_status(user=Depends(require_business)):
    """Which languages the generated website can ACTUALLY translate on this server
    (fixed labels always; owner text only when the Argos engine + pair is installed)."""
    from services.translation_service import engine_status
    return engine_status()


@router.get("/me/test-whatsapp")
def test_whatsapp_connection(user=Depends(require_business)):
    import requests as http_requests
    b = crud.get_business_by_id(require_business_id(user))
    if not b or not b.get("whatsapp_phone_id"):
        return {"ok": False, "reason": "No Phone Number ID saved"}
    try:
        token = crud.get_decrypted_token(b)
    except TokenDecryptionError as exc:
        return {"ok": False, "reason": f"Token decryption failed — {exc}"}
    if not token:
        return {"ok": False, "reason": "No access token saved"}
    try:
        resp = http_requests.get(
            graph_url(f"{b['whatsapp_phone_id']}"),
            headers={"Authorization": f"Bearer {token}"}, timeout=5,
        )
        if resp.status_code == 200:
            return {"ok": True, "reason": "Connected to Meta API ✅"}
        return {"ok": False, "reason": resp.json().get("error", {}).get("message", "Unknown")}
    except Exception as exc:
        log.warning("whatsapp connection check failed: %s", exc)
        return {"ok": False, "reason": "Could not reach Meta API"}


# ── Payment settings ──────────────────────────────────────────────────────────

class EcoCashSettingsUpdate(BaseModel):
    ecocash_number: str
    ecocash_name:   str

class PayPalSettingsUpdate(BaseModel):
    paypal_email: str

class BankTransferSettingsUpdate(BaseModel):
    bank_transfer_details: str

class BlikSettingsUpdate(BaseModel):
    blik_number: str

class PaymentSettingsUpdate(BaseModel):
    ecocash_number: Optional[str] = None
    ecocash_name:   Optional[str] = None
    paypal_email:   Optional[str] = None


@router.get("/me/payment-settings")
def get_payment_settings(user=Depends(require_business)):
    b = crud.get_business_by_id(require_business_id(user))
    if not b: raise HTTPException(404, "Business not found")
    ecocash_number = b.get("ecocash_number") or b.get("payment_number") or ""
    ecocash_name   = b.get("ecocash_name")   or b.get("payment_name")  or ""
    paypal_email   = b.get("paypal_email") or ""
    bank_details   = b.get("bank_transfer_details") or ""
    blik_number    = b.get("blik_number") or ""
    return {
        "business_name": b.get("name", ""),
        "ecocash_number": ecocash_number, "ecocash_name": ecocash_name,
        "ecocash_configured": bool(ecocash_number),
        "paypal_email": paypal_email, "paypal_configured": bool(paypal_email),
        "bank_transfer_details": bank_details, "bank_transfer_configured": bool(bank_details),
        "blik_number": blik_number, "blik_configured": bool(blik_number),
        "payment_number": ecocash_number, "payment_name": ecocash_name,
        "payment_toggles": ((b.get("features_json") or {}).get("payment_toggles") or {})
                           if isinstance(b.get("features_json") or {}, dict) else {},
    }


class PaymentTogglesUpdate(BaseModel):
    toggles: dict


@router.post("/me/payment-settings/toggles")
def update_payment_toggles(data: PaymentTogglesUpdate, user=Depends(require_not_impersonated)):
    """Owner switches each payment method on/off for the WhatsApp checkout menu."""
    allowed = ("ecocash", "banktransfer", "blik", "paypal", "cash")
    clean = {k: bool(v) for k, v in (data.toggles or {}).items() if k in allowed}
    if not clean: raise HTTPException(422, "No valid payment methods provided")
    b = crud.get_business_by_id(require_business_id(user))
    if not b: raise HTTPException(404, "Business not found")
    feats = dict(b.get("features_json") or {}) if isinstance(b.get("features_json") or {}, dict) else {}
    merged = {**(feats.get("payment_toggles") or {}), **clean}
    feats["payment_toggles"] = merged
    class _D:
        def dict(self, **_): return {"features_json": feats}
    if not crud.update_business(require_business_id(user), _D()):
        raise HTTPException(500, "Failed to save payment options")
    return {"ok": True, "payment_toggles": merged}


@router.post("/me/payment-settings")
def update_payment_settings(data: PaymentSettingsUpdate, user=Depends(require_not_impersonated)):
    bid, updates, errors = require_business_id(user), {}, []
    if data.ecocash_number is not None:
        n = data.ecocash_number.strip()
        if n and len(n) < 7: errors.append("EcoCash number too short — include country code")
        elif n: updates["ecocash_number"] = n; updates["payment_number"] = n
        else:   updates["ecocash_number"] = None; updates["payment_number"] = None
    if data.ecocash_name is not None:
        n = data.ecocash_name.strip()
        updates["ecocash_name"] = n or None; updates["payment_name"] = n or None
    if data.paypal_email is not None:
        e = data.paypal_email.strip().lower()
        if e and "@" not in e: errors.append("PayPal email is invalid — must contain @")
        elif e: updates["paypal_email"] = e
        else:   updates["paypal_email"] = None
    if errors: raise HTTPException(422, "; ".join(errors))
    if not updates: raise HTTPException(422, "No valid fields provided")
    class _D:
        def dict(self, **_): return updates
    b = crud.update_business(bid, _D())
    if not b: raise HTTPException(500, "Failed to update payment settings")
    ecocash_number = b.get("ecocash_number") or b.get("payment_number") or ""
    ecocash_name   = b.get("ecocash_name")   or b.get("payment_name")  or ""
    paypal_email   = b.get("paypal_email") or ""
    return {
        "ok": True, "message": "Payment settings saved successfully.",
        "ecocash_number": ecocash_number, "ecocash_name": ecocash_name,
        "paypal_email": paypal_email,
        "ecocash_configured": bool(ecocash_number), "paypal_configured": bool(paypal_email),
    }


@router.post("/me/payment-settings/ecocash")
def update_ecocash_settings(data: EcoCashSettingsUpdate, user=Depends(require_not_impersonated)):
    number, name = data.ecocash_number.strip(), data.ecocash_name.strip()
    if not number: raise HTTPException(422, "EcoCash number is required")
    if len(number) < 7: raise HTTPException(422, "EcoCash number too short — include country code")
    if not name: raise HTTPException(422, "Business name is required")
    class _D:
        def dict(self, **_): return {"ecocash_number": number, "ecocash_name": name, "payment_number": number, "payment_name": name}
    b = crud.update_business(require_business_id(user), _D())
    if not b: raise HTTPException(500, "Failed to save EcoCash settings")
    return {"ok": True, "message": f"EcoCash number saved. Customers will send money to {number}.", "ecocash_number": number, "ecocash_name": name}


@router.post("/me/payment-settings/paypal")
def update_paypal_settings(data: PayPalSettingsUpdate, user=Depends(require_not_impersonated)):
    email = data.paypal_email.strip().lower()
    if not email: raise HTTPException(422, "PayPal email is required")
    if "@" not in email or "." not in email.split("@")[-1]: raise HTTPException(422, "Invalid PayPal email")
    class _D:
        def dict(self, **_): return {"paypal_email": email}
    b = crud.update_business(require_business_id(user), _D())
    if not b: raise HTTPException(500, "Failed to save PayPal settings")
    return {"ok": True, "message": f"PayPal email saved. Customers will send money to {email}.", "paypal_email": email}


@router.post("/me/payment-settings/banktransfer")
def update_bank_transfer_settings(data: BankTransferSettingsUpdate, user=Depends(require_not_impersonated)):
    details = data.bank_transfer_details.strip()
    if not details: raise HTTPException(422, "Bank transfer details are required")
    class _D:
        def dict(self, **_): return {"bank_transfer_details": details}
    b = crud.update_business(require_business_id(user), _D())
    if not b: raise HTTPException(500, "Failed to save bank transfer settings")
    return {"ok": True, "message": "Bank transfer details saved.", "bank_transfer_details": details}


@router.post("/me/payment-settings/blik")
def update_blik_settings(data: BlikSettingsUpdate, user=Depends(require_not_impersonated)):
    number = data.blik_number.strip()
    if not number: raise HTTPException(422, "BLIK phone number is required")
    if len(number) < 7: raise HTTPException(422, "Include the full phone number")
    class _D:
        def dict(self, **_): return {"blik_number": number}
    b = crud.update_business(require_business_id(user), _D())
    if not b: raise HTTPException(500, "Failed to save BLIK settings")
    return {"ok": True, "message": f"BLIK number saved. Customers will send to {number}.", "blik_number": number}


# ── Stripe settings ──────────────────────────────────────────────────────────

class StripeSettingsUpdate(BaseModel):
    stripe_pub_key:        Optional[str] = None
    stripe_secret_key:     Optional[str] = None
    stripe_webhook_secret: Optional[str] = None

@router.post("/me/payment-settings/stripe")
def update_stripe_settings(data: StripeSettingsUpdate, user=Depends(require_not_impersonated)):
    """Save Stripe API keys into features_json (encrypted fields go here).
    We store them in features_json rather than top-level columns so no schema
    migration is required. Secret/webhook keys are stored as-is — consider
    encrypting them using core.crypto if needed in future.
    """
    bid = require_business_id(user)
    b = crud.get_business_by_id(bid)
    if not b:
        raise HTTPException(404, "Business not found")
    existing_fj = b.get("features_json") or {}
    stripe_cfg = existing_fj.get("stripe", {}) if isinstance(existing_fj.get("stripe"), dict) else {}
    if data.stripe_pub_key:
        stripe_cfg["pub_key"] = data.stripe_pub_key.strip()
    if data.stripe_secret_key:
        stripe_cfg["secret_key"] = _encrypt_secret(data.stripe_secret_key.strip())
    if data.stripe_webhook_secret:
        stripe_cfg["webhook_secret"] = _encrypt_secret(data.stripe_webhook_secret.strip())
    new_fj = {**existing_fj, "stripe": stripe_cfg}
    class _D:
        def dict(self, **_): return {"features_json": new_fj}
    result = crud.update_business(bid, _D())
    if not result:
        raise HTTPException(500, "Failed to save Stripe settings")
    configured = bool(stripe_cfg.get("secret_key"))
    return {"ok": True, "configured": configured, "message": "Stripe keys saved." if configured else "Stripe public key saved."}

@router.get("/me/payment-settings/stripe")
def get_stripe_settings(user=Depends(require_business)):
    """Return Stripe config status (never return secret keys to client)."""
    b = crud.get_business_by_id(require_business_id(user))
    if not b:
        raise HTTPException(404, "Business not found")
    fj = b.get("features_json") or {}
    stripe_cfg = fj.get("stripe", {}) if isinstance(fj.get("stripe"), dict) else {}
    return {
        "pub_key_configured":     bool(stripe_cfg.get("pub_key")),
        "secret_key_configured":  bool(stripe_cfg.get("secret_key")),
        "webhook_configured":     bool(stripe_cfg.get("webhook_secret")),
        # Return masked pub key (safe to expose)
        "pub_key": stripe_cfg.get("pub_key", ""),
    }


# ── User Profile endpoints ────────────────────────────────────────────────────

def _effective_dial(fj: dict) -> str:
    from services.phone_utils import business_dialing_code
    return business_dialing_code({"features_json": fj}) or ""


def _postal_label(country) -> str:
    from services.address_utils import postal_label
    return postal_label(country)


class UserProfileUpdate(BaseModel):
    owner_name:             Optional[str]  = None
    display_name:           Optional[str]  = None
    user_phone:             Optional[str]  = None
    bio:                    Optional[str]  = None
    timezone:               Optional[str]  = None
    language:               Optional[str]  = None
    country:                Optional[str]  = None
    default_dialing_code:   Optional[str]  = None
    date_format:            Optional[str]  = None
    avatar_url:             Optional[str]  = None
    # Preferences
    pref_dark_mode:           Optional[bool] = None
    pref_email_notifications: Optional[bool] = None
    pref_wa_notifications:    Optional[bool] = None
    pref_marketing_emails:    Optional[bool] = None
    pref_weekly_reports:      Optional[bool] = None
    pref_system_alerts:       Optional[bool] = None


@router.patch("/me/user-profile")
def update_user_profile(data: UserProfileUpdate, user=Depends(require_business)):
    """
    Save user profile fields (personal info + preferences) into features_json.
    No schema migration needed — all stored as features_json keys.
    """
    bid = require_business_id(user)
    b   = crud.get_business_by_id(bid)
    if not b:
        raise HTTPException(404, "Business not found")

    existing_fj = b.get("features_json") or {}
    updates = {}

    field_map = {
        "owner_name": "owner_name", "display_name": "display_name",
        "user_phone": "user_phone", "bio": "bio", "timezone": "timezone",
        "language": "language", "country": "country", "date_format": "date_format",
        "avatar_url": "avatar_url",
        "pref_dark_mode": "pref_dark_mode",
        "pref_email_notifications": "pref_email_notifications",
        "pref_wa_notifications": "pref_wa_notifications",
        "pref_marketing_emails": "pref_marketing_emails",
        "pref_weekly_reports": "pref_weekly_reports",
        "pref_system_alerts": "pref_system_alerts",
    }

    for field, fj_key in field_map.items():
        val = getattr(data, field, None)
        if val is not None:
            updates[fj_key] = val

    # Stage 5b: the default dialing code is validated ("" clears it); the owner's own phone is stored in the
    # international form when it can be made one with confidence (otherwise exactly as typed).
    from services.phone_utils import clean_dialing_code, normalise_phone, display_number, dialing_code_for_country
    if data.default_dialing_code is not None:
        if data.default_dialing_code.strip() == "":
            updates["default_dialing_code"] = ""
        else:
            _dial = clean_dialing_code(data.default_dialing_code)
            if not _dial:
                raise HTTPException(422, "Dialing code must be 1 to 4 digits, e.g. 44 or +263")
            updates["default_dialing_code"] = _dial
    if updates.get("user_phone"):
        _eff = (clean_dialing_code(updates.get("default_dialing_code", existing_fj.get("default_dialing_code")))
                or dialing_code_for_country(updates.get("country", existing_fj.get("country"))))
        _n = normalise_phone(updates["user_phone"], _eff)
        if _n:
            updates["user_phone"] = display_number(_n)

    if not updates:
        return {"ok": True, "message": "Nothing to update"}

    new_fj = {**existing_fj, **updates}

    class _D:
        def dict(self, **_): return {"features_json": new_fj}

    result = crud.update_business(bid, _D())
    if not result:
        raise HTTPException(500, "Failed to save profile")
    return {"ok": True, "message": "Profile updated"}


@router.post("/me/check-username")
def check_username_availability(body: dict, user=Depends(require_business)):
    """Check if a username is available before attempting a change (POST /auth/change-username)."""
    from services import usernames
    username = usernames.normalise(body.get("username") or "")
    if not username:
        raise HTTPException(400, "Username required")
    problem = usernames.format_problem(username)
    if problem:
        return {"available": False, "reason": problem}

    try:
        taken = usernames.is_taken(username, require_business_id(user))
        return {
            "available": not taken,
            "reason": usernames.TAKEN if taken else "",
        }
    except Exception as exc:
        log.error("check-username error: %s", exc)
        raise HTTPException(500, "Could not check username")


def _upload_rate_limit(request: Request, bid, name: str = "upload", max_calls: int = 30) -> None:
    """Phase 4: per-business limit on upload / AI-moderated / transcription routes. Each call can
    trigger a paid AI request, so an authenticated tenant could otherwise drive unbounded spend."""
    from services.security import rate_limit as _rl
    _rl(name, request, max_calls, 60, key_suffix=str(bid))


@router.post("/me/upload-avatar")
async def upload_avatar(
    request: Request,
    file: UploadFile = File(...),
    user=Depends(require_business),
):
    """Upload a profile avatar. Reuses the same Supabase Storage pattern as product images."""
    bid = require_business_id(user)
    _upload_rate_limit(request, bid)
    allowed = {"image/jpeg", "image/png", "image/webp", "image/gif"}
    ct = file.content_type or "image/jpeg"
    if ct not in allowed:
        raise HTTPException(400, f"File type {ct} not supported. Use JPEG, PNG, or WebP.")

    import uuid as _uuid
    from core.db import supabase
    import os as _os

    data  = await file.read(3 * 1024 * 1024 + 1)     # bounded read: never buffer more than the cap
    if len(data) > 3 * 1024 * 1024:
        raise HTTPException(400, "File too large. Maximum 3 MB.")

    from services.content_moderation import screen_upload
    from services.security import get_client_ip
    ok, err = screen_upload(
        data=data, content_type=ct, filename=file.filename or "",
        business_id=bid, username=user.get("username"), ip=get_client_ip(request),
        endpoint="/me/upload-avatar",
    )
    if not ok:
        raise HTTPException(422, err)

    ext       = {"image/jpeg": "jpg", "image/png": "png", "image/webp": "webp", "image/gif": "gif"}.get(ct, "jpg")
    safe_name = f"avatars/{bid}_{_uuid.uuid4().hex[:8]}.{ext}"

    supabase_url = _os.getenv("SUPABASE_URL", "")
    try:
        supabase.storage.from_("product-images").upload(
            safe_name, data, {"content-type": ct, "upsert": "true"}
        )
    except Exception as exc:
        log.error("avatar upload error: %s", exc)
        raise HTTPException(500, "Avatar upload failed")

    public_url = f"{supabase_url}/storage/v1/object/public/product-images/{safe_name}"

    # Save to features_json
    b  = crud.get_business_by_id(bid) or {}
    fj = {**(b.get("features_json") or {}), "avatar_url": public_url}

    class _D:
        def dict(self, **_): return {"features_json": fj}
    crud.update_business(bid, _D())

    log.info("avatar uploaded  biz=%s  path=%s", bid, safe_name)
    return {"ok": True, "avatar_url": public_url}


@router.post("/me/upload-site-logo")
async def upload_site_logo(
    request: Request,
    file: UploadFile = File(...),
    user=Depends(require_business),
):
    """Upload a logo for the public website. Stored at features_json.site_generator.logo_url
    and used instead of the initial-letter placeholder. Same storage/moderation as avatars."""
    bid = require_business_id(user)
    _upload_rate_limit(request, bid)
    allowed = {"image/jpeg", "image/png", "image/webp", "image/gif"}
    ct = file.content_type or "image/jpeg"
    if ct not in allowed:
        raise HTTPException(400, f"File type {ct} not supported. Use JPEG, PNG, or WebP.")

    import uuid as _uuid
    from core.db import supabase
    import os as _os

    data = await file.read(3 * 1024 * 1024 + 1)
    if len(data) > 3 * 1024 * 1024:
        raise HTTPException(400, "File too large. Maximum 3 MB.")

    from services.content_moderation import screen_upload
    from services.security import get_client_ip
    ok, err = screen_upload(
        data=data, content_type=ct, filename=file.filename or "",
        business_id=bid, username=user.get("username"), ip=get_client_ip(request),
        endpoint="/me/upload-site-logo",
    )
    if not ok:
        raise HTTPException(422, err)

    ext = {"image/jpeg": "jpg", "image/png": "png", "image/webp": "webp", "image/gif": "gif"}.get(ct, "jpg")
    safe_name = f"logos/{bid}_{_uuid.uuid4().hex[:8]}.{ext}"
    try:
        supabase.storage.from_("product-images").upload(
            safe_name, data, {"content-type": ct, "upsert": "true"}
        )
    except Exception as exc:
        log.error("site logo upload error: %s", exc)
        raise HTTPException(500, "Logo upload failed")

    public_url = f"{_os.getenv('SUPABASE_URL', '')}/storage/v1/object/public/product-images/{safe_name}"
    _save_site_logo(bid, public_url)
    log.info("site logo uploaded  biz=%s  path=%s", bid, safe_name)
    return {"ok": True, "logo_url": public_url}


@router.delete("/me/site-logo")
def remove_site_logo(user=Depends(require_business)):
    """Remove the uploaded website logo (the site falls back to the initial-letter mark)."""
    _save_site_logo(require_business_id(user), "")
    return {"ok": True, "logo_url": ""}


def _save_site_logo(bid: int, url: str) -> None:
    b = crud.get_business_by_id(bid) or {}
    fj = dict(b.get("features_json") or {})
    sg = dict(fj.get("site_generator") or {})
    if url:
        sg["logo_url"] = url
    else:
        sg.pop("logo_url", None)
    fj["site_generator"] = sg

    class _D:
        def dict(self, **_): return {"features_json": fj}
    crud.update_business(bid, _D())


# ── Account deletion ─────────────────────────────────────────────────────────

class DeleteAccountRequest(BaseModel):
    password: str
    confirm:  str            # must be the literal text "DELETE"
    reason:   str = ""       # optional exit feedback


@router.post("/me/delete-account")
async def delete_account(payload: DeleteAccountRequest, request: Request, user=Depends(require_not_impersonated)):
    """
    Self-service account deletion.

    - Requires the account password AND typing "DELETE", so this can't be
      triggered by a stray click or a stolen/active session alone.
    - Backs up the business's own data (products, orders, customers,
      messages, profile) to a CSV bundle in storage BEFORE anything is
      deactivated — see services/account_deletion.py for why that
      ordering is load-bearing, not incidental.
    - Deactivates the account immediately and invalidates every existing
      session (the business is logged out everywhere within ~60s).
    - The account and its backup are kept for 90 days, then permanently
      purged by a scheduled job — support can restore the account
      (POST /platform/businesses/{id}/activate) any time before then,
      but there is no self-service undo after this call succeeds.
    """
    if payload.confirm.strip().upper() != "DELETE":
        raise HTTPException(400, 'Type "DELETE" to confirm account deletion.')

    bid = require_business_id(user)
    biz = crud.get_business_by_id(bid)
    if not biz:
        raise HTTPException(404, "Business not found")

    if not verify_password(payload.password, biz.get("owner_password", "")):
        raise HTTPException(401, "Incorrect password.")

    from services.security import get_client_ip
    ip = get_client_ip(request)

    from services.account_deletion import request_deletion, PURGE_AFTER_DAYS
    try:
        result = request_deletion(business_id=bid, business_row=biz, reason=payload.reason)
    except Exception as exc:
        log.error("account deletion failed for business_id=%s: %s", bid, exc)
        raise HTTPException(
            500,
            "We couldn't complete your account deletion because we couldn't "
            "safely back up your data first. Nothing has changed — please "
            "try again, or contact support if this keeps happening.",
        )

    from services.containment import close_live_sessions_async
    await close_live_sessions_async(bid)

    try:
        import crud.security_events as _sec_events
        _sec_events.log_security_event(
            event_type="account_deletion_requested",
            ip=ip, username=user.get("username"), business_id=bid,
            metadata={"reason": payload.reason, "purge_after": result["purge_after"]},
        )
    except Exception as exc:
        log.debug("account deletion: security event log failed (non-fatal): %s", exc)

    log.warning("ACCOUNT DELETION requested  business_id=%s  username=%s  ip=%s",
                bid, user.get("username"), ip)

    return {
        "ok": True,
        "message": (
            f"Your account has been deactivated. We've kept a backup of your "
            f"data and will hold it for {PURGE_AFTER_DAYS} days — after that "
            "it's permanently deleted and cannot be recovered. If you change "
            "your mind before then, contact support; we can restore your "
            "account, but you can't undo this yourself."
        ),
        "purge_after": result["purge_after"],
    }


@router.get("/me/payment")
def get_payment_settings_legacy(user=Depends(require_business)):
    return get_payment_settings(user)


@router.post("/me/payment")
def update_payment_legacy():
    raise HTTPException(410, "Deprecated. Use POST /me/payment-settings.")


# ── Products ──────────────────────────────────────────────────────────────────

class ProductCreate(BaseModel):
    name:                str
    price:               float
    image_url:           Optional[str] = None
    stock:               int           = 0
    low_stock_threshold: int           = 5
    category:            Optional[str] = None
    description:         Optional[str] = None


@router.post("/products/upload-image")
async def upload_product_image(
    request: Request,
    file:    UploadFile = File(...),
    user=Depends(require_business),
):
    """
    Upload a product image to Supabase Storage.
    Returns the public HTTPS URL that WhatsApp can access.
    Uses the service_role key server-side — never exposes it to the frontend.
    """
    import os, mimetypes
    from core.db import supabase
    _upload_rate_limit(request, require_business_id(user), "upload_product", 120)   # bulk catalogue uploads

    # Validate file type
    allowed = {"image/jpeg", "image/png", "image/webp", "image/gif"}
    content_type = file.content_type or "image/jpeg"
    if content_type not in allowed:
        raise HTTPException(400, f"Unsupported file type: {content_type}. Use JPG, PNG, or WebP.")

    # Max 5MB
    data = await file.read(5 * 1024 * 1024 + 1)
    if len(data) > 5 * 1024 * 1024:
        raise HTTPException(400, "File too large. Maximum size is 5MB.")

    bid = require_business_id(user)
    from services.content_moderation import screen_upload
    from services.security import get_client_ip
    ok, err = screen_upload(
        data=data, content_type=content_type, filename=file.filename or "",
        business_id=bid, username=user.get("username"), ip=get_client_ip(request),
        endpoint="/products/upload-image",
    )
    if not ok:
        raise HTTPException(422, err)

    # Build storage path: products/{business_id}_{timestamp}.ext
    ext        = mimetypes.guess_extension(content_type) or ".jpg"
    ext        = ext.replace(".jpe", ".jpg")  # normalise
    timestamp  = int(__import__("time").time() * 1000)
    safe_name  = f"products/{bid}_{timestamp}{ext}"

    # Upload to Supabase Storage using the storage client
    try:
        # supabase-py storage upload
        res = supabase.storage.from_("product-images").upload(
            path        = safe_name,
            file        = data,
            file_options= {"content-type": content_type, "upsert": "true"},
        )
    except Exception as exc:
        log.error("storage upload error: %s", exc)
        # Fallback: try raw HTTP with service_role key
        try:
            import httpx
            supabase_url = os.getenv("SUPABASE_URL", "").rstrip("/")
            supabase_key = os.getenv("SUPABASE_KEY", "")
            upload_url   = f"{supabase_url}/storage/v1/object/product-images/{safe_name}"
            resp = httpx.put(
                upload_url,
                content  = data,
                headers  = {
                    "Authorization": f"Bearer {supabase_key}",
                    "Content-Type":  content_type,
                    "x-upsert":      "true",
                },
                timeout  = 20,
            )
            if resp.status_code not in (200, 201):
                raise HTTPException(500, f"Upload failed: {resp.text[:200]}")
        except HTTPException:
            raise
        except Exception as exc2:
            log.error("storage upload fallback error: %s", exc2)
            raise HTTPException(500, "Image upload failed. Check Supabase Storage is configured.")

    # Build the public URL
    supabase_url = os.getenv("SUPABASE_URL", "").rstrip("/")
    public_url   = f"{supabase_url}/storage/v1/object/public/product-images/{safe_name}"

    log.info("product image uploaded  biz=%s  path=%s", bid, safe_name)
    return {"url": public_url, "path": safe_name}


@router.get("/products")
def get_products(user=Depends(require_business)):
    return crud.get_products(require_business_id(user))


@router.post("/products", status_code=201)
def create_product(product: ProductCreate, user=Depends(require_business)):
    bid = require_business_id(user)
    if not product.name or not product.name.strip(): raise HTTPException(422, "Product name cannot be empty")
    if product.price < 0: raise HTTPException(422, "Product price must be non-negative")
    # Sprint 2: Plan-based product limit (edit/delete/import are NOT affected)
    try:
        from core.plan_guard import check_product_limit
        limit_error = check_product_limit(bid)
        if limit_error:
            raise HTTPException(403, detail=limit_error)
    except HTTPException:
        raise
    except Exception as _lim_exc:
        log.warning("product limit check failed (non-blocking): %s", _lim_exc)
    try:
        created = crud.create_product(bid, product)
    except ValueError as exc: raise HTTPException(422, str(exc))
    except RuntimeError as exc:
        log.error("create_product failed biz=%s: %s", bid, exc)
        raise HTTPException(500, "Could not create product. Please try again.")
    return created


@router.patch("/products/{product_id}")
def update_product(product_id: int, data: dict, user=Depends(require_business)):
    for _k in ("business_id", "id", "created_at", "updated_at"):   # server-managed columns
        data.pop(_k, None)
    if not data: raise HTTPException(422, "No fields to update")
    updated = crud.update_product(product_id, require_business_id(user), data)
    if not updated: raise HTTPException(404, f"Product {product_id} not found")
    return updated


@router.delete("/products/{product_id}")
def delete_product(product_id: int, user=Depends(require_business)):
    try:
        p = crud.delete_product(product_id, require_business_id(user))
    except RuntimeError as exc:
        log.error("delete_product failed product=%s: %s", product_id, exc)
        raise HTTPException(500, "Could not delete product. Please try again.")
    if not p: raise HTTPException(404, f"Product {product_id} not found or access denied")
    return {"deleted": product_id, "name": p.get("name", "")}


# UI/UX audit — Phase 9 recommendation ("Products -> Customers: who bought
# this?"), previously flagged as needing new backend work and left for a
# follow-up. Additive, read-only endpoint — no changes to any existing
# /products route above.
@router.get("/products/{product_id}/customers")
def get_customers_for_product_route(product_id: int, user=Depends(require_business)):
    bid = require_business_id(user)
    product = crud.get_product_by_id(product_id, bid)
    if not product:
        raise HTTPException(404, f"Product {product_id} not found")

    rows = crud.get_customers_for_product(bid, product.get("name", ""))

    # Best-effort enrichment with CRM name/last_seen for phones we recognize —
    # never blocks the core phone/order_count/total_spent data above.
    if rows:
        try:
            crm_by_phone = {c["phone"]: c for c in crud.get_customers_for_business(bid)}
            for r in rows:
                crm = crm_by_phone.get(r["phone"])
                if crm:
                    r["customer_name"] = crm.get("customer_name")
                    r["last_seen"] = crm.get("last_seen")
        except Exception as exc:
            log.warning("customer enrichment for product %s failed: %s", product_id, exc)

    return {"product_id": product_id, "product_name": product.get("name", ""), "customers": rows}


# ── Currency conversion (preview + confirm-and-apply) ──────────────────────────
# Changing a business's currency in Settings only ever relabelled the symbol
# (19.50 USD became "19.50 zł" instead of the real ~80 PLN). These two
# endpoints let a business owner explicitly convert their product prices
# using a live exchange rate, with a mandatory preview step first — nothing
# is written until the owner reviews old→new prices and confirms.

class CurrencyConvertPreviewRequest(BaseModel):
    from_currency: str
    to_currency:   str


@router.post("/products/convert-currency/preview")
def preview_currency_conversion(
    body: CurrencyConvertPreviewRequest, user=Depends(require_business)
):
    """
    Read-only. Returns the live exchange rate and, for every product owned
    by this business, the old price and what it would become if converted.
    Does NOT modify any data — purely a preview for the owner to review.
    """
    from services.fx_rates import get_exchange_rate

    from_cur = (body.from_currency or "").upper().strip()
    to_cur   = (body.to_currency or "").upper().strip()
    if not from_cur or not to_cur:
        raise HTTPException(422, "from_currency and to_currency are required")

    if from_cur == to_cur:
        return {"rate": 1.0, "from_currency": from_cur, "to_currency": to_cur, "items": []}

    rate = get_exchange_rate(from_cur, to_cur)
    if rate is None:
        raise HTTPException(
            503,
            f"Could not fetch an exchange rate for {from_cur} → {to_cur} right now. "
            f"Please try again in a moment.",
        )

    products = crud.get_products(require_business_id(user)) or []
    items = []
    for p in products:
        old_price = float(p.get("price") or 0)
        new_price = round(old_price * rate, 2)
        items.append({
            "id":        p.get("id"),
            "name":      p.get("name", ""),
            "old_price": old_price,
            "new_price": new_price,
        })

    return {
        "rate":          rate,
        "from_currency": from_cur,
        "to_currency":   to_cur,
        "items":         items,
    }


class CurrencyConvertApplyRequest(BaseModel):
    from_currency: str
    to_currency:   str
    rate:          float   # the exact rate shown in the preview, re-confirmed
                            # here so a stale/changed rate can't silently apply
                            # different numbers than what the owner reviewed


@router.post("/products/convert-currency/apply")
def apply_currency_conversion(
    body: CurrencyConvertApplyRequest, user=Depends(require_business)
):
    """
    Applies the previously previewed conversion: updates every product's
    price for this business using the exact rate the owner confirmed, then
    updates the business's currency. Each product update is independently
    try/excepted so one failure doesn't abort the whole batch — the
    response reports exactly which products succeeded and which didn't.
    """
    bid = require_business_id(user)
    from_cur = (body.from_currency or "").upper().strip()
    to_cur   = (body.to_currency or "").upper().strip()
    rate     = body.rate

    if not from_cur or not to_cur:
        raise HTTPException(422, "from_currency and to_currency are required")
    if rate is None or rate <= 0:
        raise HTTPException(422, "A valid positive rate is required")

    products = crud.get_products(bid) or []
    updated, failed = [], []

    for p in products:
        pid = p.get("id")
        try:
            old_price = float(p.get("price") or 0)
            new_price = round(old_price * rate, 2)
            crud.update_product(pid, bid, {"price": new_price})
            updated.append({"id": pid, "name": p.get("name", ""),
                             "old_price": old_price, "new_price": new_price})
        except Exception as exc:
            log.warning("convert_currency: failed for product=%s biz=%s: %s", pid, bid, exc)
            failed.append({"id": pid, "name": p.get("name", "")})

    # Update the business's own currency/symbol now that products are converted.
    # crud.update_business() already filters out any column that doesn't
    # exist yet on the live table (see crud/businesses.py _has_business_col),
    # so this is safe even before any pending schema migration runs.
    try:
        symbol_map = {"USD": "$", "EUR": "€", "GBP": "£", "PLN": "zł", "ZAR": "R"}
        crud.update_business(bid, BusinessUpdate(
            currency=to_cur,
            currency_symbol=symbol_map.get(to_cur),
        ))
    except Exception as exc:
        log.warning("convert_currency: business currency update failed biz=%s: %s", bid, exc)

    try:
        from crud.analytics import _cache_invalidate_business
        _cache_invalidate_business(bid)
    except Exception as _swallowed_exc:
        from core.safelog import swallow as _swallow; _swallow(__name__, _swallowed_exc)

    return {
        "ok":            True,
        "from_currency": from_cur,
        "to_currency":   to_cur,
        "rate":          rate,
        "updated_count": len(updated),
        "failed_count":  len(failed),
        "updated":       updated,
        "failed":        failed,
    }


# ── Orders ────────────────────────────────────────────────────────────────────

class OrderCreateRequest(BaseModel):
    customer_phone: str
    items: list

class OrderStatusUpdate(BaseModel):
    status: str
    @validator("status")
    def status_valid(cls, v):
        if v not in VALID_STATUSES: raise ValueError(f"status must be one of {VALID_STATUSES}")
        return v


@router.get("/orders")
def get_orders(user=Depends(require_business)):
    return crud.get_orders(require_business_id(user))


@router.post("/orders", status_code=201)
def create_order_api(data: OrderCreateRequest, user=Depends(require_business)):
    try:
        order = create_order_supabase(business_id=require_business_id(user),
                                      customer_phone=data.customer_phone, cart=data.items)
    except ValueError as exc: raise HTTPException(400, str(exc))
    # Sprint 1: Notify business owner — fail silently
    try:
        from crud.orders import notify_owner_new_order
        notify_owner_new_order(require_business_id(user), order)
    except Exception as _swallowed_exc:
        from core.safelog import swallow as _swallow; _swallow(__name__, _swallowed_exc)
    return {"message": "Order created", "order_id": order.get("id"),
            "order": order, "invoice": generate_invoice_text(order)}


@router.put("/orders/{order_id}/status")
def update_order_status_api(order_id: int, data: OrderStatusUpdate, user=Depends(require_not_impersonated)):
    existing = crud.get_order_by_id(order_id, require_business_id(user))
    if not existing: raise HTTPException(404, "Order not found")
    try:
        # Passing business_id here too — belt-and-suspenders alongside the
        # existence check above, now that update_order_status_supabase()
        # can enforce it directly at the database write itself.
        order = update_order_status_supabase(order_id, data.status, business_id=require_business_id(user))
    except ValueError as exc: raise HTTPException(400, str(exc))
    resp = {"message": "Status updated", "order_id": order_id, "status": order["status"]}
    if order.get("_stock_restore") is not None:        # set only when this call cancelled the order
        resp["stock"] = order["_stock_restore"]
    # Tell the customer, once, when the status genuinely changed. Never affects the update itself.
    if order.get("_transitioned"):
        try:
            from services.order_notifications import notify_order_status
            note = notify_order_status({**existing, **{k: v for k, v in order.items() if not str(k).startswith("_")}},
                                       order["status"], source="dashboard")
            resp["notification"] = {"outcome": note["outcome"], "reason": note["reason"], "customer_notified": note["notified"],
                                    "stage": note.get("stage")}
        except Exception as exc:
            log.warning("order status notification skipped: %s", type(exc).__name__)
    return resp


@router.get("/orders/{order_id}/invoice")
def get_invoice_text(order_id: int, user=Depends(require_business)):
    order = crud.get_order_by_id(order_id, require_business_id(user))
    if not order: raise HTTPException(404, "Order not found")
    return {"invoice": generate_invoice_text(order)}


# ── Legacy conversations ──────────────────────────────────────────────────────

@router.get("/conversations")
def get_conversations(user=Depends(require_business)):
    return crud.get_conversations(require_business_id(user))


@router.get("/conversations/{phone}")
def get_chat(phone: str, user=Depends(require_business)):
    return crud.get_messages_for_phone(require_business_id(user), phone)


# ── Broadcast ─────────────────────────────────────────────────────────────────

class BroadcastRequest(BaseModel):
    message:      str
    phone_filter: list[str] | None = None
    @validator("message")
    def msg_valid(cls, v):
        v = v.strip()
        if len(v) < 3:    raise ValueError("Message too short")
        if len(v) > 1024: raise ValueError("Message too long (max 1024 chars)")
        return v


@router.post("/broadcast")
def broadcast(body: BroadcastRequest, request: Request, user=Depends(require_business), _plan=Depends(require_plan("STARTER")), _restrict=Depends(require_not_restricted()), _verified=Depends(require_email_verified())):
    _rate_check("broadcast", request)
    bid      = require_business_id(user)
    from services.restrictions import feature_blocked
    if feature_blocked(bid, "campaigns"):
        raise HTTPException(403, "Broadcasts are temporarily restricted for this account. Please contact support.")
    business = crud.get_business_by_id(bid)
    try:
        token = crud.get_decrypted_token(business)
    except TokenDecryptionError as exc:
        raise HTTPException(503, "WhatsApp token cannot be decrypted. Re-enter it in Settings.")

    # Fall back to WaziBot's shared WhatsApp number when this business
    # hasn't connected its own dedicated number/token — same fallback
    # chat_routes.py's send_message() already uses. Previously this route
    # only ever checked the per-business token/phone_id, so every business
    # on the shared number (the default, no-Meta-account-needed option
    # offered at onboarding) got a hard "WhatsApp token not configured"
    # error and could never use Broadcast at all.
    phone_number_id = business.get("whatsapp_phone_id")
    if not (token and phone_number_id):
        if SHARED_WA_TOKEN and SHARED_PHONE_NUMBER_ID:
            token, phone_number_id = SHARED_WA_TOKEN, SHARED_PHONE_NUMBER_ID
        elif not token:
            raise HTTPException(400, "WhatsApp token not configured.")
        else:
            raise HTTPException(400, "WhatsApp Phone Number ID not configured.")

    all_phones = crud.get_all_customer_phones(bid)
    if not all_phones: return {"sent": 0, "failed": 0, "total": 0, "message": "No customers found"}

    if body.phone_filter:
        from services.phone_utils import digits as _digits
        filter_set = {_digits(p) for p in body.phone_filter if p}
        phones = [p for p in all_phones if _digits(p) in filter_set]
    else:
        phones = all_phones

    if not phones:
        return {"sent": 0, "failed": 0, "total": len(all_phones), "message": "No recipients matched"}

    # Skip customers outside WhatsApp's 24-hour window (free text would fail with 131047 and could hurt
    # the number's quality rating); unknown windows are still attempted.
    # A broadcast is MARKETING: (1) only customers with recorded marketing consent; (2) free text only inside the
    # 24-hour window, an approved marketing template (if registered) for customers outside it.
    from services.wa_window import WINDOW_NOTE as _WA_NOTE
    from services.wa_outbound import plan_marketing, run_reference, template_for_closed_window, CONSENT_NOTE
    _plan = plan_marketing(bid, phones)
    _ref = run_reference(body.message)
    all_selected = list(phones)
    _closed = [p for p in all_selected if str(p).strip() in _plan["closed"]]
    _no_consent = [p for p in all_selected if str(p).strip() in _plan["no_consent"] or str(p).strip() in _plan["opted_out"]]
    phones = [p for p in all_selected if str(p).strip() in _plan["allowed"] and str(p).strip() not in _plan["closed"]]
    sent, failed, failed_phones, sent_template, _skipped_window = 0, 0, [], 0, []
    _stopped: list = []       # not sent because campaigns were restricted while this was running
    for phone in _closed:
        if feature_blocked(bid, "campaigns"):
            _stopped.append(phone)
            continue
        tr = template_for_closed_window(business, bid, phone, "campaign", {"business_name": business.get("name", "")},
                                        _ref, sent_in_run=sent_template)
        if tr.get("ok"):
            sent += 1
            sent_template += 1
        elif tr.get("skipped") in ("no_template", "cap", "duplicate", "no_consent", "opted_out"):
            _skipped_window.append(phone)
        else:
            failed += 1
            failed_phones.append(phone)
    if (_skipped_window or _no_consent) and not phones and not sent and not failed and not _stopped:
        return {"sent": 0, "failed": 0, "total": len(all_selected), "skipped_window": len(_skipped_window),
                "skipped_window_numbers": list(_skipped_window), "skipped_no_consent": len(_no_consent),
                "skipped_no_consent_numbers": list(_no_consent),
                "window_note": _WA_NOTE if _skipped_window else "", "consent_note": CONSENT_NOTE if _no_consent else "",
                "failed_numbers": []}
    for phone in phones:
        if feature_blocked(bid, "campaigns"):
            _stopped.append(phone)
            continue
        try:
            result = send_whatsapp(phone_number_id, token, phone, body.message)
            if "error" in result: raise RuntimeError(result["error"])
            crud.log_message(bid, phone, "out", f"[BROADCAST] {body.message}")
            sent += 1
        except Exception as exc:
            failed += 1
            failed_phones.append(phone)

    out = {"sent": sent, "failed": failed, "total": len(all_selected), "failed_numbers": failed_phones}
    if _stopped:
        from services.campaign_service import RESTRICTED_NOTE
        out["stopped_restricted"] = len(_stopped)
        out["stopped_restricted_numbers"] = _stopped
        out["restriction_note"] = RESTRICTED_NOTE
    if _skipped_window:
        out["skipped_window"] = len(_skipped_window)
        out["skipped_window_numbers"] = list(_skipped_window)
        out["window_note"] = _WA_NOTE
    if _no_consent:
        out["skipped_no_consent"] = len(_no_consent)
        out["skipped_no_consent_numbers"] = list(_no_consent)
        out["consent_note"] = CONSENT_NOTE
    if sent_template:
        out["sent_template"] = sent_template
    return out


@router.get("/customers")
def get_customers(user=Depends(require_business)):
    phones = crud.get_all_customer_phones(require_business_id(user))
    return {"phones": phones, "total": len(phones)}


# ── CRM segments ──────────────────────────────────────────────────────────────

@router.get("/crm/segments")
def crm_segments(user=Depends(require_business)):
    return crud.get_segment_summary(require_business_id(user))


@router.get("/crm/segments/{segment}")
def crm_segment_customers(segment: str, user=Depends(require_business)):
    valid = {"vip", "loyal", "regular", "new", "prospect", "all"}
    if segment not in valid: raise HTTPException(400, f"Invalid segment. Use: {', '.join(sorted(valid))}")
    bid = require_business_id(user)
    rows = crud.get_customers_by_segment(bid, segment)
    try:                      # added field: lets the clients open the profile without a phone in the URL
        from crud import crm
        ids = crm.customer_ids_by_phone(bid)
        rows = [dict(r, customer_id=ids.get(str(r.get("phone"))) or
                     ids.get("".join(c for c in str(r.get("phone") or "") if c.isdigit())))
                for r in rows]
    except Exception as exc:
        log.warning("crm segments: customer ids unavailable: %s", type(exc).__name__)
    return rows


class CustomerNameUpdate(BaseModel):
    customer_name: str


@router.patch("/crm/customers/{phone}/name")
def crm_update_customer_name(phone: str, body: CustomerNameUpdate, user=Depends(require_business)):
    """
    Save or update a customer's display name, keyed by phone number.
    Lets a business owner attach a human-friendly name to a phone number so
    customers are recognisable across the Customers list, CRM segments, and
    campaign recipient picker — instead of being shown only as raw digits.
    """
    name = (body.customer_name or "").strip()
    if not name:
        raise HTTPException(400, "Name cannot be empty")
    if len(name) > 100:
        raise HTTPException(400, "Name is too long (max 100 characters)")
    try:
        updated = crud.update_customer_name(phone, require_business_id(user), name)
        try:
            from crud.analytics import _cache_invalidate_business
            _cache_invalidate_business(require_business_id(user))
        except Exception as _swallowed_exc:
            from core.safelog import swallow as _swallow; _swallow(__name__, _swallowed_exc)
        return {"ok": True, "phone": phone, "customer_name": updated.get("customer_name", name)}
    except Exception as exc:
        log.error("crm_update_customer_name failed phone=%s: %s", phone, exc)
        raise HTTPException(500, "Could not save name. Please try again.")


@router.get("/crm/inactive")
def crm_inactive(days: int = 30, user=Depends(require_business)):
    if days < 1 or days > 365: raise HTTPException(400, "days must be between 1 and 365")
    return crud.get_inactive_customers(require_business_id(user), inactive_days=days)


# ── Campaigns ─────────────────────────────────────────────────────────────────

class CampaignRequest(BaseModel):
    audience:        str
    message:         str
    phone_list:      list[str] | None = None
    personalise_msg: bool = True
    dry_run:         bool = False


_RECENT_CAMPAIGNS: dict = {}
_CAMPAIGN_DUP_WINDOW = 60.0


@router.post("/campaigns/send")
async def campaign_send(body: CampaignRequest, request: Request, user=Depends(require_business), _plan=Depends(require_plan("STARTER")), _restrict=Depends(require_not_restricted()), _verified=Depends(require_email_verified())):
    # SuperAdmin 2.0 emergency control — platform-wide campaign pause.
    from core.platform_controls import is_paused
    if is_paused("campaigns") and not body.dry_run:
        raise HTTPException(503, "Campaign sending is temporarily paused platform-wide. Please try again shortly.")
    _rate_check("campaign", request)
    from services.campaign_service import CampaignService, AUDIENCE_INFO
    bid = require_business_id(user)
    if body.audience not in AUDIENCE_INFO: raise HTTPException(400, f"Unknown audience: {list(AUDIENCE_INFO.keys())}")
    if len(body.message.strip()) < 3: raise HTTPException(400, "Message too short")
    if len(body.message) > 1024: raise HTTPException(400, "Message too long (max 1024 chars)")
    # Double-click / client retry guard: an identical campaign (same business, audience, text
    # and explicit phone list) is refused for 60 s after it was started. In-process, which is
    # exactly right while WaziBot runs as a single worker (see docs/ai-development/SCALING_NOTES.md).
    _dup_key = None
    if not body.dry_run:
        import hashlib as _hl, time as _tm
        _dup_key = (bid, body.audience,
                    _hl.sha256(body.message.encode("utf-8")).hexdigest()[:16],
                    tuple(sorted(str(p) for p in (body.phone_list or []))))
        _now_m = _tm.monotonic()
        for _k in [k for k, v in _RECENT_CAMPAIGNS.items() if _now_m - v > _CAMPAIGN_DUP_WINDOW]:
            _RECENT_CAMPAIGNS.pop(_k, None)
        if _dup_key in _RECENT_CAMPAIGNS:
            raise HTTPException(409, "This exact campaign was just sent. Wait a minute before sending it again.")
        _RECENT_CAMPAIGNS[_dup_key] = _now_m          # no await between check and set: atomic here
    # Sends to many recipients with blocking HTTP/DB calls: keep it off the event loop so other
    # tenants' requests and webhooks are not stalled for the whole campaign.
    try:
        result = await run_in_threadpool(
            CampaignService.run, business_id=bid, audience=body.audience, message=body.message,
            phone_list=body.phone_list, personalise_msg=body.personalise_msg, dry_run=body.dry_run)
    except Exception:
        if _dup_key is not None:
            _RECENT_CAMPAIGNS.pop(_dup_key, None)    # nothing was sent: allow an immediate retry
        raise
    if _dup_key is not None and (not result.get("ok", True) or result.get("sent", 0) == 0):
        _RECENT_CAMPAIGNS.pop(_dup_key, None)        # nothing went out: allow a corrected retry
    if not body.dry_run and result.get("sent", 0) > 0:
        try:
            from services.events import Events
            Events.emit("broadcast_sent", {"business_id": bid, "audience": body.audience,
                                            "sent": result["sent"], "failed": result.get("failed", 0)})
        except Exception as _swallowed_exc: from core.safelog import swallow as _swallow; _swallow(__name__, _swallowed_exc)
        # SuperAdmin 2.0 (Phase 10) — persist the send for platform-wide
        # campaign-abuse detection. Best-effort, never blocks a real send.
        try:
            from crud.campaign_log import log_campaign_send
            log_campaign_send(
                business_id=bid, audience=body.audience,
                recipient_count=result["sent"], message_length=len(body.message),
            )
        except Exception as _swallowed_exc: from core.safelog import swallow as _swallow; _swallow(__name__, _swallowed_exc)
    return result


@router.get("/campaigns/audiences")
def campaign_audiences():
    from services.campaign_service import AUDIENCE_INFO
    return AUDIENCE_INFO


@router.post("/campaigns/preview")
async def campaign_preview(body: CampaignRequest, user=Depends(require_business)):
    from services.campaign_service import CampaignService
    return await run_in_threadpool(
        CampaignService.run, business_id=require_business_id(user), audience=body.audience,
        message=body.message, phone_list=body.phone_list,
        personalise_msg=body.personalise_msg, dry_run=True)


# ── Templates ─────────────────────────────────────────────────────────────────

@router.get("/templates")
def list_templates():
    from services.templates import list_templates as _list
    return _list()


@router.get("/templates/{template_id}")
def get_template(template_id: str):
    from services.templates import get_template as _get, TEMPLATES
    if template_id not in TEMPLATES: raise HTTPException(404, f"Template '{template_id}' not found")
    return _get(template_id).to_dict()


# ── Payment reminders ─────────────────────────────────────────────────────────

@router.get("/payments/reminders/pending")
def reminders_pending(user=Depends(require_business)):
    from workflows.payment_reminder import FIRST_REMINDER_HOURS, get_reminder_tier
    stale = crud.get_stale_payment_orders(require_business_id(user), older_than_hours=FIRST_REMINDER_HOURS)
    enriched = [{
        "order_id": o.get("id"), "customer_phone": o.get("customer_phone"),
        "total_price": float(o.get("total_price") or 0),
        "payment_method": o.get("payment_method", ""), "payment_status": o.get("payment_status", ""),
        "payment_reference": o.get("payment_reference", ""), "created_at": o.get("created_at", ""),
        "reminder_tier": get_reminder_tier(o),
    } for o in stale]
    return {"count": len(enriched), "orders": enriched}


@router.post("/payments/reminders/send")
async def reminders_send(dry_run: bool = False, user=Depends(require_business)):
    from workflows.payment_reminder import run_reminders_for_business
    return run_reminders_for_business(require_business_id(user), dry_run=dry_run)


@router.post("/payments/reminders/{order_id}/nudge")
async def reminder_nudge(order_id: int, dry_run: bool = False, user=Depends(require_business)):
    from workflows.payment_reminder import send_reminder, get_reminder_tier, _last_reminder_sent
    bid   = require_business_id(user)
    order = get_order(order_id)
    if not order or order.get("business_id") != bid: raise HTTPException(404, f"Order {order_id} not found")
    pstatus = order.get("payment_status", "")
    if pstatus not in ("awaiting_payment", "payment_review", "pending_cash"):
        raise HTTPException(422, f"Order {order_id} has payment_status={pstatus!r}")
    business = crud.get_business_by_id(bid)
    if not business: raise HTTPException(404, "Business not found")
    tier = get_reminder_tier(order) or 1
    _last_reminder_sent.pop(order_id, None)
    return send_reminder(order, business, tier, dry_run=dry_run, force=True)


@router.get("/payments/reminders/{order_id}/preview")
def reminder_preview(order_id: int, user=Depends(require_business)):
    from workflows.payment_reminder import build_reminder_message, get_reminder_tier
    bid   = require_business_id(user)
    order = get_order(order_id)
    if not order or order.get("business_id") != bid: raise HTTPException(404, f"Order {order_id} not found")
    business = crud.get_business_by_id(bid)
    biz_name = business.get("name", "WaziBot") if business else "WaziBot"
    tier = get_reminder_tier(order) or 1
    return {"order_id": order_id, "tier": tier, "customer_phone": order.get("customer_phone", ""),
            "payment_status": order.get("payment_status", ""),
            "preview_message": build_reminder_message(order, biz_name, tier)}


# ── Analytics ─────────────────────────────────────────────────────────────────

@router.get("/analytics/stats")
def analytics_stats(user=Depends(require_business)):
    # Sprint 4: use 60s cached version to reduce Supabase load
    try:
        from crud.analytics import get_business_stats_cached
        return get_business_stats_cached(require_business_id(user))
    except Exception:
        return crud.get_business_stats(require_business_id(user))


@router.get("/analytics/conversation-insights")
def analytics_conversation_insights(days: int = 30, user=Depends(require_business)):
    """
    Phase 14 — Conversation Analytics. Non-blocking plan check (same
    pattern as every other feature-gated endpoint in this file): a
    business below the required plan still gets a 200 with `allowed:
    False` and an upgrade pointer, rather than a hard 403, so the
    dashboard can show an upsell card instead of an error.
    """
    from core.plan_guard import feature_access
    access = feature_access("advanced_analytics", require_business_id(user))
    if not access.get("allowed"):
        return {"allowed": False, "required_tier": access.get("required_tier"),
                "upgrade_url": access.get("upgrade_url", "/pricing")}

    days = max(1, min(days, 90))
    from services.conversation_analytics import get_conversation_analytics
    data = get_conversation_analytics(require_business_id(user), hours=days * 24)
    return {"allowed": True, **data}


@router.get("/analytics/top-customers")
def analytics_top_customers(limit: int = 10, user=Depends(require_business)):
    return crud.get_top_customers(require_business_id(user), limit=limit)


@router.get("/analytics/low-stock")
def analytics_low_stock(user=Depends(require_business)):
    return crud.get_low_stock_products(require_business_id(user))


@router.post("/analytics/notify-low-stock")
async def notify_low_stock_to_owner(user=Depends(require_business)):
    bid  = require_business_id(user)
    biz  = crud.get_business_by_id(bid)
    if not biz: raise HTTPException(404, "Business not found")
    owner_phone = biz.get("contact_phone", "").strip()
    if not owner_phone: return {"ok": False, "message": "No contact_phone set."}
    low = crud.get_low_stock_products(bid)
    if not low: return {"ok": True, "message": "All products are well-stocked! ✅"}
    lines = [f"  • *{p['name']}* — {p.get('stock', 0)} left" for p in low]
    msg = f"⚠️ *Low Stock Alert — {biz.get('name', 'Your Store')}*\n\n" + "\n".join(lines) + "\n\n_Please restock soon._"
    try:
        token    = crud.get_decrypted_token(biz)
        phone_id = biz.get("whatsapp_phone_id", "")
        if not token or not phone_id:
            if SHARED_WA_TOKEN and SHARED_PHONE_NUMBER_ID:
                token, phone_id = SHARED_WA_TOKEN, SHARED_PHONE_NUMBER_ID
            else:
                return {"ok": False, "message": "No WhatsApp token configured."}
        result = send_whatsapp(phone_id, token, owner_phone, msg)
        return {"ok": "error" not in result, "products_alerted": len(low)}
    except Exception as exc:
        log.error("low-stock alert failed: %s", exc)
        raise HTTPException(500, "Could not send low-stock alert. Please try again.")




# NOTE: /analytics/{business_id} (parameterized int route) was moved below
# all literal /analytics/* routes. FastAPI matches routes in registration
# order — having {business_id}: int registered first caused every literal
# path like /analytics/repeat-customers and /analytics/satisfaction to be
# captured as business_id="repeat-customers", fail int coercion, and return
# 422 Unprocessable Entity instead of reaching the real handler.


# ── Voice transcribe ──────────────────────────────────────────────────────────

from services.whatsapp_service import is_safe_media_url as _is_safe_media_url  # shared allow-list
_MAX_AUDIO_BYTES = 16 * 1024 * 1024


class VoiceTranscribeRequest(BaseModel):
    customer_id: int
    audio_url:   str
    phone:       str
    language:    str = "en"


@router.post("/voice/transcribe")
async def voice_transcribe(body: VoiceTranscribeRequest, request: Request, user=Depends(require_business)):
    import os
    bid      = require_business_id(user)
    _upload_rate_limit(request, bid)
    customer = crud.get_customer_by_id(body.customer_id, bid)
    if not customer: raise HTTPException(404, "Customer not found")

    from services.restrictions import feature_blocked
    if feature_blocked(bid, "ai_replies"):       # before the paid transcription call
        return {"ok": False, "transcript": None,
                "reply": "AI replies are temporarily restricted for this account. Please contact support."}

    openai_key = os.getenv("OPENAI_API_KEY", "").strip()
    transcript = None

    if openai_key:
        if not await run_in_threadpool(_is_safe_media_url, body.audio_url):
            raise HTTPException(400, "audio_url must be an https WhatsApp media URL")
        try:
            import httpx
            biz   = crud.get_business_by_id(bid)
            token = crud.get_decrypted_token(biz) if biz else ""
            async with httpx.AsyncClient(follow_redirects=False) as client:
                async with client.stream("GET", body.audio_url,
                                         headers={"Authorization": f"Bearer {token}"}, timeout=30) as r:
                    r.raise_for_status()
                    chunks, size = [], 0
                    async for part in r.aiter_bytes():
                        size += len(part)
                        if size > _MAX_AUDIO_BYTES:
                            raise ValueError("audio too large")
                        chunks.append(part)
                    audio_bytes = b"".join(chunks)
            async with httpx.AsyncClient() as client:
                resp = await client.post(
                    "https://api.openai.com/v1/audio/transcriptions",
                    headers={"Authorization": f"Bearer {openai_key}"},
                    files={"file": ("voice.ogg", audio_bytes, "audio/ogg")},
                    data={"model": "whisper-1", "language": body.language if body.language != "auto" else ""},
                    timeout=60,
                )
                resp.raise_for_status()
                transcript = resp.json().get("text", "").strip()
        except Exception as exc:
            log.warning("voice_transcribe whisper error: %s", exc)

    if not transcript:
        return {"ok": False, "transcript": None,
                "reply": "🎤 Sorry, I couldn't process your voice note. Could you type your order instead? Type *menu* to get started! 😊"}

    biz      = crud.get_business_by_id(bid)
    products = crud.get_products(bid)
    reply    = generate_reply(
        message=transcript, phone=body.phone, business_id=bid,
        business_name=biz.get("name", "") if biz else "",
        products=products, voice_transcript=transcript,
    )
    return {"ok": True, "transcript": transcript, "reply": reply}
@router.get("/analytics/handoff-stats")
def analytics_handoff_stats(user=Depends(require_business)):
    """
    #12 — Dashboard: Human Handoff & Agent Activity Analytics.

    Returns:
      pending_handoffs:  list of active handoffs (from get_pending_handoffs)
      agent_activity:    list of agents who sent messages, with last-reply time + count
      avg_wait_seconds:  average time customers wait before agent replies
      total_today:       number of handoffs initiated today
    All data derived from existing tables — no new schema required.
    """
    import time as _time
    import datetime as _dt
    from core.db import supabase as _sb

    bid = require_business_id(user)

    # ── Active pending handoffs (from existing function) ──────────────────────
    from workflows.human_handoff import get_pending_handoffs
    pending = get_pending_handoffs(bid)

    # ── Average wait time across active handoffs ───────────────────────────────
    wait_times   = [p["wait_seconds"] for p in pending if p.get("wait_seconds") is not None]
    avg_wait     = round(sum(wait_times) / len(wait_times)) if wait_times else 0

    # ── Handoffs initiated today ───────────────────────────────────────────────
    total_today  = 0
    today_start  = _dt.datetime.now(_dt.timezone.utc).replace(
        hour=0, minute=0, second=0, microsecond=0).isoformat()
    agent_msgs_today = []
    try:
        # Fix: sender_type/sender_name are optional columns on `messages`
        # (added in a later migration). Querying them unconditionally threw
        # an uncaught exception when the live DB hadn't been migrated yet,
        # which 500'd this entire endpoint and left the whole Handoff tab
        # permanently stuck on "—" with no error shown to the user.
        from crud.messages import _has_messages_col
        select_cols = "id, created_at"
        if _has_messages_col("sender_name"):
            select_cols += ", sender_name"
        if _has_messages_col("sender_type"):
            select_cols += ", sender_type"

        query = (
            _sb.table("messages")
            .select(select_cols)
            .eq("business_id", bid)
            .eq("direction", "outgoing")
            .gte("created_at", today_start)
        )
        if _has_messages_col("sender_type"):
            query = query.eq("sender_type", "agent")
        res = query.execute()
        agent_msgs_today = res.data or []
    except Exception as exc:
        log.warning("handoff_stats: messages query failed: %s", exc)
        agent_msgs_today = []

    # ── Agent activity: unique agents, message counts, last-reply time ─────────
    agent_activity_map: dict = {}
    for msg in agent_msgs_today:
        name = msg.get("sender_name") or "Agent"
        if name not in agent_activity_map:
            agent_activity_map[name] = {"agent_name": name, "messages_today": 0, "last_reply_at": None}
        agent_activity_map[name]["messages_today"] += 1
        t = msg.get("created_at")
        if t and (agent_activity_map[name]["last_reply_at"] is None
                  or t > agent_activity_map[name]["last_reply_at"]):
            agent_activity_map[name]["last_reply_at"] = t
    agent_activity = sorted(agent_activity_map.values(),
                            key=lambda a: a["last_reply_at"] or "", reverse=True)

    # ── Handoffs initiated today (approximate via first-handoff-ack messages) ──
    # Count messages with text starting with the handoff ack emoji as a proxy
    try:
        res2 = (
            _sb.table("messages")
            .select("id")
            .eq("business_id", bid)
            .eq("direction", "outgoing")
            .ilike("text", "🙋%")
            .gte("created_at", today_start)
            .execute()
        )
        total_today = len(res2.data or [])
    except Exception:
        total_today = len(pending)

    return {
        "pending_handoffs": pending,
        "agent_activity":   agent_activity,
        "avg_wait_seconds": avg_wait,
        "total_today":      total_today,
        "active_count":     len(pending),
    }


# ═══════════════════════════════════════════════════════════════════════════
# Feature 2 — REPEAT CUSTOMER ANALYTICS
# Simple endpoint: reads user_memory.order_count. No new tables.
# ═══════════════════════════════════════════════════════════════════════════

@router.get("/analytics/repeat-customers")
def analytics_repeat_customers(user=Depends(require_business)):
    """
    Return repeat customer metrics for the dashboard overview card.
    Repeat customer = has order_count > 1 in user_memory.
    """
    bid = require_business_id(user)
    try:
        from core.db import supabase as _sb
        res = (
            _sb.table("user_memory")
            .select("phone, order_count")
            .eq("business_id", bid)
            .execute()
        )
        rows             = res.data or []
        total_customers  = len(rows)
        repeat_customers = sum(1 for r in rows if (r.get("order_count") or 0) > 1)
        repeat_rate      = round(repeat_customers / total_customers * 100, 1) if total_customers else 0
        return {
            "total_customers":   total_customers,
            "repeat_customers":  repeat_customers,
            "repeat_rate_pct":   repeat_rate,
        }
    except Exception as exc:
        log.warning("analytics_repeat_customers error: %s", exc)
        return {"total_customers": 0, "repeat_customers": 0, "repeat_rate_pct": 0}


# ═══════════════════════════════════════════════════════════════════════════
# Feature 4 — CSV PRODUCT IMPORT
# Accepts a CSV file, parses it, inserts valid rows. Skips invalid ones.
# Uses existing products table and validation patterns.
# ═══════════════════════════════════════════════════════════════════════════

@router.post("/products/import-csv")
async def import_products_csv(
    request: Request,
    file: UploadFile = File(...),
    user=Depends(require_business),
):
    """
    Bulk product import via CSV.
    Accepted column aliases (case-insensitive):
      name/product_name/item/title, price/cost/unit_price,
      description/desc, category/cat, stock/quantity/qty,
      image_url/image/photo
    Returns {ok, imported, skipped, errors, columns_found}
    """
    import csv, io
    bid       = require_business_id(user)
    _upload_rate_limit(request, bid)
    imported  = 0
    skipped   = 0
    row_errors: list[str] = []
    NAME_COLS  = ["name","product_name","item","product","title","item_name"]
    PRICE_COLS = ["price","cost","amount","unit_price","rate","selling_price"]
    DESC_COLS  = ["description","desc","details","notes","about"]
    CAT_COLS   = ["category","cat","type","group","section"]
    STOCK_COLS = ["stock","quantity","qty","units","inventory"]
    IMG_COLS   = ["image_url","image","photo","img","picture_url"]
    def _pick(row: dict, aliases: list) -> str:
        for a in aliases:
            v = row.get(a, "")
            if v: return v.strip()
        return ""
    try:
        raw_bytes = await file.read(10 * 1024 * 1024 + 1)
        if not raw_bytes:
            raise HTTPException(400, "Uploaded file is empty.")
        if len(raw_bytes) > 10 * 1024 * 1024:
            raise HTTPException(400, "File too large. Maximum size is 10MB.")
        text = ""
        for enc in ("utf-8-sig", "utf-8", "latin-1"):
            try:
                text = raw_bytes.decode(enc); break
            except UnicodeDecodeError:
                continue
        if not text:
            text = raw_bytes.decode("latin-1", errors="replace")
        # Normalise line endings (Windows \r\n, old Mac \r)
        text = text.replace("\r\n", "\n").replace("\r", "\n")
        reader     = csv.DictReader(io.StringIO(text))
        fieldnames = [f.strip().lower() for f in (reader.fieldnames or [])]
        if not fieldnames:
            raise HTTPException(400, "CSV has no header row.")
        cols_found = {
            "name":        next((c for c in NAME_COLS  if c in fieldnames), None),
            "price":       next((c for c in PRICE_COLS if c in fieldnames), None),
            "description": next((c for c in DESC_COLS  if c in fieldnames), None),
            "category":    next((c for c in CAT_COLS   if c in fieldnames), None),
            "stock":       next((c for c in STOCK_COLS if c in fieldnames), None),
            "image_url":   next((c for c in IMG_COLS   if c in fieldnames), None),
        }
        if not cols_found["name"]:
            raise HTTPException(400,
                f"No name column found. Your CSV columns: {fieldnames}. "
                "Rename product name column to 'name'.")
        if not cols_found["price"]:
            raise HTTPException(400,
                f"No price column found. Your CSV columns: {fieldnames}. "
                "Rename price column to 'price'.")
        rows = [{k.strip().lower(): (v or "").strip() for k, v in row.items()}
                for row in reader]
        if not rows:
            raise HTTPException(400, "CSV has headers but no data rows.")
        from core.db import supabase as _sb
        payloads: list[dict] = []
        for i, row in enumerate(rows, start=2):
            if not any(row.values()): continue  # skip blank rows
            name = _pick(row, NAME_COLS)
            if not name:
                skipped += 1; row_errors.append(f"Row {i}: no name"); continue
            price_raw   = _pick(row, PRICE_COLS)
            price_clean = price_raw.replace("$","").replace(",","").replace(" ","").strip()
            try:
                price_f = float(price_clean)
                if price_f < 0: raise ValueError
            except (ValueError, TypeError):
                skipped += 1
                row_errors.append(f"Row {i}: invalid price '{price_raw}'")
                continue
            payload: dict = {"business_id": bid, "name": name[:200], "price": round(price_f, 2)}
            desc = _pick(row, DESC_COLS)
            if desc: payload["description"] = desc[:1000]
            cat  = _pick(row, CAT_COLS)
            if cat:  payload["category"]    = cat[:100]
            stk  = _pick(row, STOCK_COLS)
            if stk:
                try: payload["stock"] = int(float(stk))
                except (ValueError, TypeError): pass
            img = _pick(row, IMG_COLS)
            if img and img.startswith("http"): payload["image_url"] = img[:500]
            payloads.append(payload)
        if not payloads:
            return {"ok": False, "imported": 0, "skipped": skipped,
                    "errors": row_errors[:20], "columns_found": cols_found,
                    "message": "No valid rows to import."}
        BATCH = 50
        for start in range(0, len(payloads), BATCH):
            batch = payloads[start:start + BATCH]
            try:
                await run_in_threadpool(lambda b=batch: _sb.table("products").insert(b).execute())
                imported += len(batch)
            except Exception:
                for p in batch:
                    try:
                        await run_in_threadpool(lambda r=p: _sb.table("products").insert(r).execute())
                        imported += 1
                    except Exception as re:
                        skipped += 1
                        row_errors.append(f"DB: {str(re)[:80]}")
        log.info("csv_import: biz=%s imported=%d skipped=%d", bid, imported, skipped)
        return {"ok": imported > 0, "imported": imported, "skipped": skipped,
                "errors": row_errors[:20], "columns_found": cols_found}
    except HTTPException:
        raise
    except Exception as exc:
        log.error("import_products_csv error: %s", exc)
        raise HTTPException(500, "Import failed. Please try again.")

@router.get("/analytics/satisfaction")
def analytics_satisfaction(user=Depends(require_business)):
    """Sprint 5 — Customer satisfaction score from user_memory.last_rating."""
    from crud.analytics import get_satisfaction_score
    return get_satisfaction_score(require_business_id(user))


# Parameterized route registered LAST among /analytics/* paths on purpose —
# see note above. Must come after every literal /analytics/<word> route or
# it will shadow them and cause 422s on valid string-suffixed paths.
@router.get("/analytics/{business_id}")
def get_analytics(business_id: int, user=Depends(get_current_user)):
    if user["role"] != "superadmin" and user.get("business_id") != business_id:
        raise HTTPException(403, "Access denied")
    business = crud.get_business_by_id(business_id)
    if not business: raise HTTPException(404, "Business not found")
    try:
        stats = crud.get_dashboard_stats(business_id)
        stats["business_name"] = business.get("name", "")
        return stats
    except Exception as exc:
        raise HTTPException(500, "Failed to load analytics")


@router.get("/trial/status")
def trial_status(user=Depends(require_business)):
    """
    Return trial status for the dashboard banner.
    Used by dashboard.js to show/hide the trial banner and upgrade prompts.
    """
    from core.plan_guard import get_trial_status_response
    return get_trial_status_response(user["business_id"])

@router.post("/crm/backfill-from-chats")
def crm_backfill_from_chats(user=Depends(require_business)):
    """
    One-time fix: create user_memory rows for customers who appear in the
    "customers" table (this is the actual source of the Conversations page —
    crud.get_chat_conversations() reads from "customers", not "chat_messages")
    but have no user_memory row yet. These customers had active conversations
    but were invisible in the CRM/Customers page because the CRM only reads
    user_memory.

    Safe to call multiple times — upsert on (phone, business_id), only fills
    in missing rows, never overwrites existing order/spend data.
    """
    bid = require_business_id(user)
    try:
        from core.db import supabase
        from datetime import datetime, timezone

        # Get all customers for this business — this is the same table the
        # Conversations page reads from (crud.get_chat_conversations).
        cust_res = (
            supabase.table("customers")
            .select("phone, created_at, last_seen")
            .eq("business_id", bid)
            .execute()
        )
        customer_rows = cust_res.data or []

        # Get phones that already have a user_memory row
        mem_res = (
            supabase.table("user_memory")
            .select("phone")
            .eq("business_id", bid)
            .execute()
        )
        existing_phones = {r["phone"] for r in (mem_res.data or [])}

        created = 0
        skipped_no_phone = 0
        for row in customer_rows:
            phone = row.get("phone")
            if not phone:
                skipped_no_phone += 1
                continue
            if phone in existing_phones:
                continue
            try:
                seen_at = row.get("last_seen") or row.get("created_at") or datetime.now(timezone.utc).isoformat()
                # Fix: was upsert(on_conflict="phone,business_id") which fails
                # with PostgREST error 42P10 ("no unique or exclusion
                # constraint matching the ON CONFLICT specification") because
                # user_memory has no UNIQUE(phone, business_id) constraint.
                # This caused every single backfill insert to fail silently,
                # producing "Synced 0 customers from chats" even with real
                # customers present.
                #
                # Since `phone` was already filtered against existing_phones
                # above, every row reaching here is confirmed new — a plain
                # insert() is correct and avoids the broken ON CONFLICT path
                # entirely. (Permanent fix: add the unique constraint via
                # `ALTER TABLE user_memory ADD CONSTRAINT
                # user_memory_phone_business_id_key UNIQUE (phone,
                # business_id);` — once that's run, on_conflict-based
                # upserts elsewhere in the app will also work correctly.)
                supabase.table("user_memory").insert({
                    "phone":          phone,
                    "business_id":    bid,
                    "frequent_items": {},
                    "last_orders":    [],
                    "customer_name":  "",
                    "total_spent":    0.0,
                    "order_count":    0,
                    "last_seen":      seen_at,
                    "updated_at":     datetime.now(timezone.utc).isoformat(),
                }).execute()
                created += 1
            except Exception as row_exc:
                log.warning("backfill: failed for phone=%s: %s", phone, row_exc)

        # Clear cache so the Customers page reflects new rows immediately
        try:
            from crud.analytics import _cache_invalidate_business
            _cache_invalidate_business(bid)
        except Exception as _swallowed_exc:
            from core.safelog import swallow as _swallow; _swallow(__name__, _swallowed_exc)

        return {
            "ok":                True,
            "total_customers":   len(customer_rows),
            "already_existed":   len(existing_phones),
            "created":           created,
            "skipped_no_phone":  skipped_no_phone,
        }
    except Exception as exc:
        log.error("crm_backfill_from_chats error: %s", exc)
        raise HTTPException(500, "Backfill failed. Please try again.")
