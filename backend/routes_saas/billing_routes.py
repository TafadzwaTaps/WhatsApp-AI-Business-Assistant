"""
routes/billing_routes.py — WaziBot Stripe Billing API

Endpoints:
  GET  /billing/status            — current tier + features for logged-in business
  POST /billing/checkout          — create Stripe Checkout Session
  POST /billing/cancel            — cancel subscription at period end
  POST /billing/resume            — undo a scheduled cancellation
  POST /billing/change-plan       — upgrade an existing subscription (prorated)
  POST /billing/portal            — Stripe Customer Portal (own business only)
  GET  /billing/invoices          — real invoice history from Stripe
  GET  /billing/tiers             — list all available tiers + pricing
  POST /billing/webhook           — Stripe webhook receiver (public, sig-verified)
  GET  /billing/success           — landing page after successful checkout
  GET  /billing/cancel-page       — landing page after cancelled checkout

None of these routes modify existing WhatsApp flows, orders, or AI behaviour.
"""

from fastapi import APIRouter, Depends, HTTPException, Request
from pydantic import BaseModel
from typing import Optional
import logging
import os  # Bug fix: os.getenv() is used throughout this file (CRON_SECRET
           # checks, etc.) but "os" was never imported — every call to
           # those endpoints raised NameError at runtime. Confirmed via
           # test_cron_security.py: this predates the CRON_SECRET
           # fail-closed fix, the endpoints were non-functional before
           # that fix too.

from core.auth import require_business

log = logging.getLogger(__name__)
router = APIRouter()


def _cron_secret_ok(provided: str, expected: str) -> bool:
    """Constant-time CRON_SECRET comparison (bytes, so non-ASCII can't raise)."""
    import hmac
    return hmac.compare_digest((provided or "").encode("utf-8"), (expected or "").encode("utf-8"))



# ── Pydantic models ───────────────────────────────────────────────────────────

class CheckoutRequest(BaseModel):
    tier:           str              # "starter" | "growth" | "enterprise"
    billing_period: str = "monthly"  # "monthly" | "annual"
    country_code:   str = ""         # ISO-3166-1 alpha-2 (e.g. "ZW") for regional pricing
    success_url:    Optional[str] = None
    cancel_url:     Optional[str] = None


class CancelRequest(BaseModel):
    confirm: bool = False


class ChangePlanRequest(BaseModel):
    tier:              str
    billing_period:    str = "monthly"
    confirm_proration: bool = False


def require_own_business(user=Depends(require_business)):
    """Money-moving billing actions (checkout, cancel, resume, plan change, billing portal,
    payout setup) are refused for a support "view as business" token: a superadmin looking at
    a customer's dashboard must not be able to cancel or change that customer's subscription."""
    if user.get("impersonated_by"):
        log.warning("billing action blocked for impersonation token  admin=%s  business=%s",
                    user.get("impersonated_by"), user.get("business_id"))
        raise HTTPException(403, "This action is not available while viewing as another business.")
    return user


def _billing_error(result: dict):
    """Map a service error to an HTTP status (never leaks internals)."""
    code = result.get("code")
    status = {"already_subscribed": 409, "confirmation_required": 409, "cancel_scheduled": 409,
              "not_cancelling": 409, "payment_required": 402, "no_customer": 400, "no_subscription": 404,
              "mismatch": 403, "unconfigured": 503, "cancel_failed": 502, "resume_failed": 502}.get(code, 400)
    raise HTTPException(status, result["error"])


# ── Endpoints ─────────────────────────────────────────────────────────────────

@router.get("/billing/status")
def billing_status(user=Depends(require_business)):
    """Return current subscription tier and feature flags for this business."""
    from billing.stripe_service import get_subscription_status
    return get_subscription_status(user["business_id"])


@router.get("/billing/tiers")
def billing_tiers():
    """Return all subscription tiers and their pricing — public endpoint."""
    from billing.stripe_service import TIERS
    # Exclude internal stripe_price_id fields from public response
    # Only expose purchasable tiers to the frontend
    PURCHASABLE = {"starter", "growth", "enterprise"}
    public_tiers = {}
    for k, v in TIERS.items():
        if k not in PURCHASABLE:
            continue
        public_tiers[k] = {f: val for f, val in v.items()
                           if not f.startswith("stripe_price_id")}
    return public_tiers


@router.post("/billing/checkout")
def billing_checkout(body: CheckoutRequest, user=Depends(require_own_business)):
    """
    Create a Stripe Checkout Session for upgrading to a paid tier.
    Returns {"url": "https://checkout.stripe.com/..."} for the frontend to redirect to.
    """
    from billing.stripe_service import create_checkout_session, get_price_id_for_checkout
    import crud
    # Get business owner email for pre-filling Stripe checkout
    try:
        biz   = crud.get_business_by_id(user["business_id"])
        email = biz.get("owner_email", "") if biz else ""
    except Exception:
        email = ""

    # Resolve correct Stripe Price ID for the user's region
    # Falls back to global price ID if no regional price is configured
    regional_price_id = get_price_id_for_checkout(
        body.tier, body.billing_period, getattr(body, "country_code", "")
    )

    result = create_checkout_session(
        business_id       = user["business_id"],
        tier              = body.tier,
        billing_period    = body.billing_period,
        success_url       = body.success_url or "",
        cancel_url        = body.cancel_url  or "",
        customer_email    = email,
        price_id_override = regional_price_id,
    )
    if "error" in result:
        _billing_error(result)
    return result


@router.post("/billing/cancel")
def billing_cancel(body: CancelRequest, user=Depends(require_own_business)):
    """Cancel the business's Stripe subscription at end of current period."""
    if not body.confirm:
        raise HTTPException(400, "Set confirm=true to cancel your subscription")
    from billing.stripe_service import cancel_subscription
    result = cancel_subscription(user["business_id"])
    if "error" in result:
        _billing_error(result)
    return result


@router.post("/billing/resume")
def billing_resume(user=Depends(require_own_business)):
    """Undo a scheduled end-of-period cancellation (before it takes effect)."""
    from billing.stripe_service import resume_subscription
    result = resume_subscription(user["business_id"])
    if "error" in result:
        _billing_error(result)
    return result


@router.post("/billing/change-plan")
def billing_change_plan(body: ChangePlanRequest, user=Depends(require_own_business)):
    """Upgrade the business's existing subscription (no second subscription is created)."""
    from billing.stripe_service import change_plan
    result = change_plan(user["business_id"], body.tier, body.billing_period, body.confirm_proration)
    if "error" in result:
        _billing_error(result)
    return result


@router.get("/billing/invoices")
def billing_invoices(user=Depends(require_business)):
    """Invoice/payment history for the caller's own business (Stripe-hosted links)."""
    from billing.stripe_service import list_invoices
    return list_invoices(user["business_id"])


@router.get("/billing/pricing")
def billing_pricing(country: str = "", request: Request = None):
    """
    Public endpoint — returns pricing for the given country code.
    Frontend calls this on load to display correct regional pricing.
    Falls back to global pricing if country not found.
    """
    from billing.stripe_service import get_pricing_for_country, TIERS
    cc = country.strip().upper()

    # Also try to detect from CF-IPCountry or X-Country header if not passed
    if not cc and request:
        cc = (request.headers.get("CF-IPCountry", "") or
              request.headers.get("X-Country", "")).strip().upper()

    pricing = get_pricing_for_country(cc)
    # Display-only local-currency estimate (None unless an operator supplied indicative rates). The USD
    # amounts below stay authoritative: they are what Stripe charges. See services/pricing_display.py.
    from services.pricing_display import BILLING_CURRENCY, local_estimate
    try:
        estimate = local_estimate(cc, pricing)
    except Exception as exc:                       # never let a display extra break the pricing page
        log.warning("pricing estimate skipped: %s", type(exc).__name__)
        estimate = None
    return {
        "country_code":    cc or "GLOBAL",
        "region":          pricing["region"],
        "region_label":    pricing["region_label"],
        "currency":        BILLING_CURRENCY,          # the currency actually charged at checkout
        "billing_currency": BILLING_CURRENCY,
        "local_estimate":  estimate,
        "starter_monthly": pricing["starter_monthly"],
        "starter_annual":  pricing["starter_annual"],
        "growth_monthly":  pricing["growth_monthly"],
        "growth_annual":   pricing["growth_annual"],
        # Also return plan features (same for all regions)
        "plans": {
            "starter": {k: v for k, v in TIERS.get("starter", {}).items()
                        if not k.startswith("stripe_price_id")},
            "growth":  {k: v for k, v in TIERS.get("growth",  {}).items()
                        if not k.startswith("stripe_price_id")},
        }
    }


@router.post("/billing/portal")
def billing_portal(user=Depends(require_own_business)):
    """Stripe Customer Portal for the caller's own business. The Stripe customer
    always comes from the server-side mapping (verified against Stripe), never
    from the request."""
    from billing.stripe_service import create_portal_session
    result = create_portal_session(user["business_id"])
    if "error" in result:
        _billing_error(result)
    return result


# ── Stripe Connect — Merchant onboarding (Phase 1) ───────────────────────────

@router.post("/billing/connect")
def billing_connect(user=Depends(require_own_business)):
    """Start Stripe Connect Express onboarding for this merchant."""
    from billing.stripe_service import create_connect_account
    from core.db import supabase
    bid = user["business_id"]
    biz = supabase.table("businesses").select("name,owner_email").eq("id", bid).limit(1).execute()
    b   = (biz.data or [{}])[0]
    result = create_connect_account(bid, b.get("name",""), b.get("owner_email",""))
    if "error" in result:
        raise HTTPException(400, result["error"])
    return result


@router.get("/billing/connect/status")
def billing_connect_status(user=Depends(require_business)):
    """Return Stripe Connect account status for this merchant."""
    from billing.stripe_service import get_connect_account_status
    return get_connect_account_status(user["business_id"])


@router.post("/billing/connect/dashboard")
def billing_connect_dashboard(user=Depends(require_own_business)):
    """Generate a Stripe Express Dashboard login link for this merchant."""
    from billing.stripe_service import create_connect_dashboard_link
    result = create_connect_dashboard_link(user["business_id"])
    if "error" in result:
        raise HTTPException(400, result["error"])
    return result


# ── Product Checkout — Customer purchases (Phase 2 & 3) ──────────────────────

class ProductCheckoutRequest(BaseModel):
    business_id:    int        # public endpoint — business identified by ID from storefront
    items:          list       # [{"name", "price", "quantity", "description"?, "image_url"?}]
    currency:       str = "usd"
    customer_email: str = ""
    success_url:    str = ""
    cancel_url:     str = ""

# Map of currency symbols → ISO codes used to resolve currency when the
# client-sent value may be stale (old cached site HTML).
_SYMBOL_TO_ISO: dict = {
    "$": "usd", "US$": "usd", "USD": "usd",
    "£": "gbp", "GBP": "gbp",
    "€": "eur", "EUR": "eur",
    "R": "zar", "ZAR": "zar",
    "ZWL$": "zwl", "ZWL": "zwl",
    "zł": "pln", "PLN": "pln", "zl": "pln",
    "₦": "ngn", "NGN": "ngn",
    "KSh": "kes", "KES": "kes",
    "GH₵": "ghs", "GHS": "ghs",
    "UGX": "ugx", "TZS": "tzs", "ZMW": "zmw",
    "₹": "inr", "INR": "inr",
    "PKR": "pkr", "BDT": "bdt",
    "A$": "aud", "AUD": "aud",
    "C$": "cad", "CAD": "cad",
    "AED": "aed", "SGD": "sgd",
    "RM": "myr", "MYR": "myr",
}


def _resolve_currency(business_id: int, client_currency: str) -> str:
    """
    Return the correct lowercase ISO-4217 currency code for a business.
    Always reads from the DB — never trusts the client-sent value alone,
    because the storefront HTML may be cached and still embed old currency.

    Priority:
      1. Business `currency` column in DB  (most authoritative)
      2. Derived from `currency_symbol` column via _SYMBOL_TO_ISO
      3. Client-sent value (fallback for unknown symbols)
      4. "usd" (final default)
    """
    try:
        from core.db import supabase
        res = (
            supabase.table("businesses")
            .select("currency, currency_symbol")
            .eq("id", business_id)
            .limit(1)
            .execute()
        )
        biz = (res.data or [{}])[0]
        db_cur = (biz.get("currency") or "").strip().upper()
        db_sym = (biz.get("currency_symbol") or "").strip()

        # Use DB currency column if it looks like a valid 3-letter ISO code
        if db_cur and len(db_cur) == 3 and db_cur.isalpha():
            return db_cur.lower()

        # Derive from the symbol (e.g. "zł" → "pln")
        if db_sym:
            iso = _SYMBOL_TO_ISO.get(db_sym) or _SYMBOL_TO_ISO.get(db_sym.upper())
            if iso:
                return iso

    except Exception as exc:
        log.debug("_resolve_currency: DB lookup failed: %s", exc)

    # Fall back to what the client sent, then usd
    c = (client_currency or "").strip().lower()
    return c if (c and len(c) == 3 and c.isalpha()) else "usd"


def _server_priced_items(business_id: int, items: list) -> list:
    """
    Re-price storefront items from the business's own products table. The
    browser only says WHICH products (id, else exact name) and how many — the
    name, price and description charged are always the server's, so a visitor
    can't edit the cart to pay less. Items that aren't this business's
    products are rejected.
    """
    from core.db import supabase
    if not isinstance(items, list) or not items:
        raise HTTPException(400, "No items provided")
    rows = (supabase.table("products").select("*").eq("business_id", business_id).execute().data) or []
    # Stock is enforced here, not only by the disabled button on the page: a crafted request could
    # otherwise buy an out-of-stock item. Same rule as the page: NULL = unlimited, a service business
    # does not track stock, anything else needs stock >= the quantity asked for.
    is_service = False
    try:
        _b = supabase.table("businesses").select("is_service_business").eq("id", business_id).limit(1).execute().data
        is_service = bool((_b or [{}])[0].get("is_service_business"))
    except Exception:
        is_service = False
    by_id   = {str(r.get("id")): r for r in rows}
    by_name = {(r.get("name") or "").strip().lower(): r for r in rows}
    priced = []
    for it in items[:50]:
        if not isinstance(it, dict):
            raise HTTPException(400, "Invalid item")
        row = by_id.get(str(it.get("id"))) if it.get("id") not in (None, "") else None
        row = row or by_name.get(str(it.get("name") or "").strip().lower())
        if not row:
            raise HTTPException(400, "One or more items are no longer available")
        try:
            qty = max(1, min(99, int(it.get("quantity", 1) or 1)))
            price = float(row.get("price") or 0)
        except (TypeError, ValueError):
            raise HTTPException(400, "Invalid item")
        if price <= 0:
            continue
        _stock = row.get("stock")
        if not is_service and _stock is not None:
            try:
                _s = int(_stock)
            except (TypeError, ValueError):
                _s = None
            if _s is not None and _s < qty:
                _nm = row.get("name") or "This item"
                raise HTTPException(409, f"{_nm} is out of stock." if _s <= 0 else f"There is not enough stock of {_nm} for that quantity.")
        priced.append({"name": row.get("name") or "Item", "price": price, "quantity": qty,
                       "description": row.get("description") or None})
    if not priced:
        raise HTTPException(400, "No payable items in cart")
    return priced


@router.post("/billing/product-checkout")
def billing_product_checkout(body: ProductCheckoutRequest, request: Request):
    """
    Public endpoint — no auth required.
    Called by storefront customers who are not logged in to WaziBot.
    business_id comes from the storefront page (embedded at generation time).
    Rate limiting is handled upstream by the Render/Cloudflare layer.

    Currency is always resolved from the business DB record so that cached
    or stale storefront HTML cannot cause the wrong currency to be charged.
    """
    from services.security import check as _rate_check
    _rate_check("product_checkout", request)
    if not body.business_id or body.business_id < 1:
        raise HTTPException(400, "Invalid business_id")
    from core import plan_guard as _pg
    if _pg.automation_restricted(body.business_id):    # flag off: never restricts
        raise HTTPException(409, _pg.CUSTOMER_PAUSE_MESSAGE)
    priced_items = _server_priced_items(body.business_id, body.items)

    # Look up the real currency from the DB — never trust client alone
    currency = _resolve_currency(body.business_id, body.currency)
    log.info("product-checkout: biz=%s client_currency=%s resolved=%s",
             body.business_id, body.currency, currency)

    from billing.stripe_service import create_product_checkout_session
    result = create_product_checkout_session(
        business_id    = body.business_id,
        items          = priced_items,
        currency       = currency,
        customer_email = body.customer_email,
        success_url    = body.success_url,
        cancel_url     = body.cancel_url,
    )
    if "error" in result:
        raise HTTPException(409 if result.get("code") == "merchant_not_connected" else 400, result["error"])
    return result


# ── Payment Analytics (Phase 4) ───────────────────────────────────────────────

@router.get("/billing/analytics")
def billing_analytics(user=Depends(require_business)):
    """Return payment analytics from connected Stripe account."""
    from billing.stripe_service import get_payment_analytics
    return get_payment_analytics(user["business_id"])



# ── Trial expiry warning job ───────────────────────────────────────────────────

def _already_subscribed(business_id) -> bool:
    """Only with STRIPE_PRESERVE_TRIAL_DAYS: a trialing business that already has a Stripe
    subscription gets no trial-expiry email. Any error -> False (email as before)."""
    from billing.stripe_service import trial_preservation_enabled
    if not trial_preservation_enabled():
        return False
    try:
        from core.db import supabase
        rows = (supabase.table("businesses").select("stripe_subscription_id")
                .eq("id", business_id).limit(1).execute().data or [])
        return bool(rows and rows[0].get("stripe_subscription_id"))
    except Exception:
        return False


@router.post("/billing/trial-warnings")
def send_trial_warnings(request: Request):
    """
    Scheduled endpoint — send trial expiry warning emails.
    Call daily from Render cron or external scheduler.
    Protected by CRON_SECRET env var header to prevent abuse.
    """
    from services import job_runs as _jr
    _jr_started = _jr._now()
    secret = os.getenv("CRON_SECRET", "")
    # Fixed: previously "if secret and ..." meant an UNSET secret skipped
    # this check entirely, leaving the endpoint wide open to anyone who
    # discovered the URL. Unlike the WhatsApp webhook (where failing closed
    # would block live customer messaging), this endpoint only runs a daily
    # background job — failing closed here costs a delayed cron run, not
    # broken customer-facing functionality, so there's no reason not to
    # require the secret unconditionally.
    if not secret:
        log.error("🚨 CRON_SECRET not configured — refusing to run this endpoint unauthenticated")
        raise HTTPException(503, "Cron endpoint not configured")
    if not _cron_secret_ok(request.headers.get("x-cron-secret", ""), secret):
        raise HTTPException(403, "Forbidden")

    from core.db import supabase
    from services.email_service import send_trial_expiry_warning, send_trial_expired
    from datetime import datetime, timezone

    now  = datetime.now(timezone.utc)
    sent = 0; errors = 0; already = 0; opted_out = 0; unverified = 0

    try:
        res = (
            supabase.table("businesses")
            .select("id, name, owner_email, trial_ends_at")
            .eq("billing_status", "trialing")
            .not_.is_("trial_ends_at", "null")
            .not_.is_("owner_email",   "null")
            .execute()
        )
    except Exception as exc:
        log.error("trial-warnings: DB query failed: %s", exc)
        raise HTTPException(500, "DB error")

    for biz in (res.data or []):
        try:
            email   = biz.get("owner_email", "")
            name    = biz.get("name", "")
            if _already_subscribed(biz.get("id")):
                continue                        # card on file (preserved trial): no "upgrade" nag
            ends_at = biz.get("trial_ends_at", "")
            if not email or not ends_at:
                continue
            try:
                exp = datetime.fromisoformat(ends_at.replace("Z", "+00:00"))
            except Exception:
                continue

            days_left = (exp - now).days
            if days_left < 0:
                kind = "trial_expired"
            elif days_left in (1, 3, 7):
                kind = f"trial_warn_{days_left}"
            else:
                continue

            # At most one email per business, kind and trial period (the period key is the
            # trial end, so a new trial starts fresh). Claim BEFORE sending; if the send did
            # not happen, release the claim so the next run retries instead of losing it.
            from crud.notification_ledger import claim, release
            from services.email_service import _is_opted_out
            from services.email_verification_service import is_restricted
            if is_restricted(biz.get("id")):
                unverified += 1                 # address not confirmed yet: no trial email, no claim kept
                continue
            if kind != "trial_expired" and _is_opted_out(biz.get("id")):
                opted_out += 1                  # marketing opt-out: a skip, not a failure; no claim kept
                continue
            if not claim(biz["id"], kind, ends_at):
                already += 1
                continue
            try:
                if kind == "trial_expired":
                    delivered = send_trial_expired(email, name)
                else:
                    delivered = send_trial_expiry_warning(email, name, days_left, business_id=biz.get("id"))
            except Exception:
                release(biz["id"], kind, ends_at)
                raise
            if delivered is False:
                release(biz["id"], kind, ends_at)
                errors += 1
            else:
                sent += 1
        except Exception as exc:
            log.warning("trial-warnings: biz=%s err=%s", biz.get("id"), type(exc).__name__)
            errors += 1

    log.info("trial-warnings: sent=%d already_sent=%d opted_out=%d unverified=%d errors=%d",
             sent, already, opted_out, unverified, errors)
    _out = {"ok": True, "sent": sent, "already_sent": already, "opted_out": opted_out,
            "unverified_skipped": unverified, "errors": errors}
    _jr.record_result("trial_warnings", _jr_started, _out)
    return _out



@router.post("/billing/cleanup-carts")
def cleanup_orphaned_carts(request: Request):
    """
    Housekeeping endpoint — delete carts with business_id=0 (orphaned shared-
    number routing carts) that are older than 24 hours.
    Protected by CRON_SECRET. Safe to run daily.
    """
    secret = os.getenv("CRON_SECRET", "")
    # Fixed: previously "if secret and ..." meant an UNSET secret skipped
    # this check entirely, leaving the endpoint wide open to anyone who
    # discovered the URL. Unlike the WhatsApp webhook (where failing closed
    # would block live customer messaging), this endpoint only runs a daily
    # background job — failing closed here costs a delayed cron run, not
    # broken customer-facing functionality, so there's no reason not to
    # require the secret unconditionally.
    if not secret:
        log.error("🚨 CRON_SECRET not configured — refusing to run this endpoint unauthenticated")
        raise HTTPException(503, "Cron endpoint not configured")
    if not _cron_secret_ok(request.headers.get("x-cron-secret", ""), secret):
        raise HTTPException(403, "Forbidden")

    from core.db import supabase
    from datetime import datetime, timezone, timedelta

    cutoff = (datetime.now(timezone.utc) - timedelta(hours=24)).isoformat()
    try:
        res = (
            supabase.table("carts")
            .delete()
            .eq("business_id", 0)
            .lt("updated_at", cutoff)
            .execute()
        )
        deleted = len(res.data or [])
        log.info("cart-cleanup: deleted %d orphaned carts", deleted)
        return {"ok": True, "deleted": deleted}
    except Exception as exc:
        log.error("cart-cleanup error: %s", exc)
        raise HTTPException(500, "Cart cleanup failed")


@router.post("/billing/purge-deleted-accounts")
def purge_deleted_accounts(request: Request):
    """
    Scheduled endpoint — permanently purge accounts whose 90-day deletion
    grace period (services/account_deletion.py) has passed: removes the
    stored backup file and hard-deletes the business row. Call daily from
    Render cron or an external scheduler. Protected by CRON_SECRET, same
    fail-closed reasoning as the other scheduled endpoints in this file —
    a delayed run just means purge happens a bit later, so there's no
    reason to allow an unauthenticated fallback.
    """
    secret = os.getenv("CRON_SECRET", "")
    if not secret:
        log.error("🚨 CRON_SECRET not configured — refusing to run this endpoint unauthenticated")
        raise HTTPException(503, "Cron endpoint not configured")
    if not _cron_secret_ok(request.headers.get("x-cron-secret", ""), secret):
        raise HTTPException(403, "Forbidden")

    from services.account_deletion import purge_due_accounts
    from services.job_runs import run_tracked
    result = run_tracked("account_purge", purge_due_accounts)
    log.info("account-purge: checked=%d purged=%d errors=%d",
              result["checked"], result["purged"], result["errors"])
    return {"ok": True, **result}


@router.post("/billing/webhook")
async def stripe_webhook(request: Request):
    """
    Stripe webhook endpoint — receives events from Stripe.
    Signature is verified inside handle_stripe_webhook() using STRIPE_WEBHOOK_SECRET.
    This endpoint MUST receive the raw request body (not parsed JSON).
    """
    from services.security import read_body_capped
    payload    = await read_body_capped(request)
    sig_header = request.headers.get("stripe-signature", "")

    from billing.stripe_service import handle_stripe_webhook
    result = handle_stripe_webhook(payload, sig_header)

    if result.get("status") == 400 or "error" in result:
        raise HTTPException(result.get("status", 400), result.get("error", "Webhook error"))
    return {"received": True}


@router.get("/billing/success")
def billing_success(session_id: str = ""):
    """
    Landing page after successful Stripe checkout.
    Returns JSON — the frontend dashboard should redirect here and show a success toast.
    """
    # Visiting this URL proves nothing — access is granted only after Stripe's
    # verified webhook is processed, so never claim the upgrade has happened.
    return {
        "ok":      True,
        "message": "Payment received. Your plan updates as soon as Stripe confirms it "
                   "(usually within a minute) — check Billing for your current status.",
    }


@router.get("/billing/cancel-page")
def billing_cancel_page():
    """Landing page after user cancels out of Stripe checkout."""
    return {"ok": False, "message": "Checkout cancelled. Your plan was not changed."}
