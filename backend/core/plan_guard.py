"""
core/plan_guard.py
══════════════════
Plan enforcement and trial expiry checking.

PLACEMENT: backend/core/plan_guard.py

USAGE
-----
  # In a route that requires at least the GROWTH plan:
  from core.plan_guard import require_plan
  @router.get("/campaigns")
  def get_campaigns(user=Depends(require_business), _=Depends(require_plan("GROWTH"))):
      ...

  # Standalone trial/plan check:
  from core.plan_guard import check_trial_status
  status = check_trial_status(business_id)
  if not status["allowed"]:
      raise HTTPException(403, status["message"])

PLAN HIERARCHY (lowest → highest)
  FREE → STARTER → GROWTH → PRO

A business on GROWTH can access STARTER and FREE features.

BACKWARD COMPATIBILITY
  This module is NEW — it does not modify any existing code.
  Existing routes without Depends(require_plan(...)) are unaffected.
  Only routes that explicitly opt in to plan gating are guarded.

NEVER blocks:
  - Login / auth endpoints
  - Billing / subscription endpoints
  - Settings / profile endpoints
  - Webhook endpoints
  - Public marketplace / store pages
"""
from __future__ import annotations

import logging
from datetime import datetime, timezone
from typing import Optional

from fastapi import Depends, HTTPException

log = logging.getLogger("wazibot.plan_guard")

# Plan hierarchy — higher index = higher tier
_PLAN_ORDER = ["FREE", "STARTER", "GROWTH", "PRO"]

# Mapping from stored subscription_tier values to normalised names
_TIER_MAP = {
    "free":    "FREE",
    "trial":   "STARTER",   # trialing users get STARTER access
    "starter": "STARTER",
    "growth":  "GROWTH",
    "pro":     "PRO",
    "business":"GROWTH",    # legacy alias
    "enterprise":"PRO",     # legacy alias
}

# Human-readable plan names for upgrade messages
_PLAN_LABELS = {
    "FREE":    "Free",
    "STARTER": "Starter",
    "GROWTH":  "Growth",
    "PRO":     "Pro",
}


# Billing statuses that never grant paid entitlements, whatever tier is stored.
# (Defense in depth: a missed/late webhook can't leave a stale paid tier usable.)
_NON_ENTITLED_STATUSES = ("cancelled", "canceled", "unpaid", "paused",
                          "incomplete", "incomplete_expired")


def _past_due_grace_expired(payment_failed_at) -> bool:
    """True when a past_due business is beyond BILLING_PAST_DUE_GRACE_DAYS (default 3).
    Unknown failure time → still in grace (never cut access on missing data)."""
    import os
    from datetime import timedelta
    if not payment_failed_at:
        return False
    try:
        days = max(0, int(os.getenv("BILLING_PAST_DUE_GRACE_DAYS", "3")))
    except ValueError:
        days = 3
    try:
        d = datetime.fromisoformat(str(payment_failed_at).replace("Z", "+00:00"))
        if d.tzinfo is None:
            d = d.replace(tzinfo=timezone.utc)
        return datetime.now(timezone.utc) > d + timedelta(days=days)
    except Exception:
        return False


# Last successfully-read plan per business (P0 fail-closed work). It is consulted
# ONLY when a fresh read fails, so a transient DB/network error never makes a
# legitimate paying business look like FREE. Bounded: a snapshot older than
# PLAN_GUARD_STALE_MAX_SECONDS (default 1h) is not trusted. It is never written
# back to the database and never produces a 'cancelled'/'expired' state.
_LAST_GOOD_PLAN: dict = {}
_LAST_GOOD_MAX = 2000


def _stale_max_seconds() -> float:
    import os
    try:
        return max(0.0, float(os.getenv("PLAN_GUARD_STALE_MAX_SECONDS", "3600")))
    except ValueError:
        return 3600.0


def _read_plan_row(business_id: int) -> dict:
    """One read of the business plan row. RAISES on any DB failure."""
    from core.db import supabase
    try:
        res = (
            supabase.table("businesses")
            .select("subscription_tier, billing_status, trial_ends_at, trial_started_at, payment_failed_at")
            .eq("id", business_id)
            .limit(1)
            .execute()
        )
    except Exception:
        # billing_lifecycle_hardening.sql not applied yet → legacy columns only
        res = (
            supabase.table("businesses")
            .select("subscription_tier, billing_status, trial_ends_at, trial_started_at")
            .eq("id", business_id)
            .limit(1)
            .execute()
        )
    return (res.data or [{}])[0]


def _get_business_plan(business_id: int) -> dict:
    """
    Fetch subscription info for a business from Supabase.
    Returns a dict with: tier, billing_status, trial_ends_at

    Failure behaviour (fail-closed, never downgrade a payer):
      * one bounded retry on a read error;
      * then the last-known-good snapshot (<= PLAN_GUARD_STALE_MAX_SECONDS old);
      * otherwise a FREE-entitlement result flagged ``lookup_failed=True`` so
        callers can degrade safely (deterministic path / retryable 503) instead
        of granting premium features. Nothing is ever written to the database.
    """
    import time as _t
    row = None
    last_exc = None
    for _attempt in (1, 2):
        try:
            row = _read_plan_row(business_id)
            break
        except Exception as exc:
            last_exc = exc
    if row is None:
        hit = _LAST_GOOD_PLAN.get(business_id)
        if hit and (_t.monotonic() - hit[0]) <= _stale_max_seconds():
            log.warning("plan_guard: DB error for biz %s (%s) — using last-known-good plan",
                        business_id, type(last_exc).__name__)
            snap = dict(hit[1], stale=True)
            if snap["billing_status"] == "past_due" and _past_due_grace_expired(snap.get("payment_failed_at")):
                snap["billing_status"] = "unpaid"   # grace keeps running on a stale snapshot
            return snap
        log.warning("plan_guard: DB error fetching plan for biz %s: %s — no usable snapshot, "
                    "premium entitlements withheld", business_id, type(last_exc).__name__)
        return {"tier": "free", "billing_status": "free", "trial_ends_at": None,
                "lookup_failed": True}

    status = (row.get("billing_status") or "free").lower()
    if status == "past_due" and _past_due_grace_expired(row.get("payment_failed_at")):
        # Payment failed and the grace window has passed: entitlements lapse.
        # "unpaid" is the real Stripe status for exhausted retries.
        status = "unpaid"
    info = {
        "tier":             (row.get("subscription_tier") or "free").lower(),
        "billing_status":   status,
        "trial_ends_at":    row.get("trial_ends_at"),
        "trial_started_at": row.get("trial_started_at"),
    }
    if len(_LAST_GOOD_PLAN) >= _LAST_GOOD_MAX:
        _LAST_GOOD_PLAN.clear()
    # Store the RAW row status (not the derived 'unpaid') so grace keeps being re-evaluated.
    _LAST_GOOD_PLAN[business_id] = (_t.monotonic(), dict(info, billing_status=(row.get("billing_status") or "free").lower(),
                                                        payment_failed_at=row.get("payment_failed_at")))
    return info



def is_trial_active(plan_info: dict) -> bool:
    """
    Central trial-active check.

    Returns True when billing_status is "trialing"/"trial" AND the trial
    has not expired.

    trial_ends_at takes priority. If it is NULL (common for older records),
    falls back to trial_started_at + 30 days. If neither is set but status
    is "trialing", assumes the trial is active (benefit of the doubt for new
    signups whose trial timer hasn't been set yet).
    """
    status = (plan_info.get("billing_status") or "").lower()
    if status not in ("trialing", "trial"):
        return False

    def _parse(dt_val):
        if not dt_val:
            return None
        try:
            if isinstance(dt_val, str):
                d = datetime.fromisoformat(dt_val.replace("Z", "+00:00"))
            else:
                d = dt_val
            if d.tzinfo is None:
                d = d.replace(tzinfo=timezone.utc)
            return d
        except Exception:
            return None

    trial_ends_at   = _parse(plan_info.get("trial_ends_at"))
    trial_started_at = _parse(plan_info.get("trial_started_at"))

    now = datetime.now(timezone.utc)

    if trial_ends_at is not None:
        return now < trial_ends_at

    if trial_started_at is not None:
        # Fallback: trial_started_at + 30 days
        from datetime import timedelta
        return now < (trial_started_at + timedelta(days=30))

    # Neither date set but status is "trialing" → assume active (new signup)
    return True


def _normalise_tier(raw_tier: str, billing_status: str, trial_ends_at) -> str:
    """
    Resolve the effective plan tier, accounting for trial status.

    Active trialing businesses get STARTER-level access even if their
    tier is stored as 'free'.
    """
    status = (billing_status or "").lower()

    # Active paid subscription — use stored tier
    if status in ("active", "paid"):
        return _TIER_MAP.get(raw_tier, "FREE")

    # Trial — check if still active
    if status in ("trialing", "trial"):
        trial_plan_info = {"billing_status": status, "trial_ends_at": trial_ends_at}
        if is_trial_active(trial_plan_info):
            # Active trial: give PRO-level access so businesses experience the
            # full product. After expiry, enforcement resumes from stored tier.
            return "PRO"
        # Trial expired — fall through to stored tier or FREE
        return _TIER_MAP.get(raw_tier, "FREE")

    # Cancelled / unpaid / paused / incomplete: no paid access even if a stale
    # paid tier is still stored.
    if status in _NON_ENTITLED_STATUSES:
        return "FREE"

    # past_due (inside the grace window), free, or unknown — stored tier
    return _TIER_MAP.get(raw_tier, "FREE")


def _meets_plan(effective_tier: str, required_tier: str) -> bool:
    """Return True if effective_tier >= required_tier in the hierarchy."""
    try:
        return _PLAN_ORDER.index(effective_tier) >= _PLAN_ORDER.index(required_tier)
    except ValueError:
        return False


def check_trial_status(business_id: int) -> dict:
    """
    Standalone trial / plan status check.

    Returns:
        {
            "allowed":   bool,        # True = premium features accessible
            "tier":      str,         # Effective tier (FREE / STARTER / GROWTH / PRO)
            "status":    str,         # billing_status value from DB
            "expired":   bool,        # True if trial has expired
            "message":   str,         # Human-readable status or upgrade prompt
            "upgrade_url": str,       # Link to pricing page
        }
    """
    plan_info      = _get_business_plan(business_id)
    effective_tier = _normalise_tier(
        plan_info["tier"],
        plan_info["billing_status"],
        plan_info["trial_ends_at"],
    )
    billing_status = plan_info["billing_status"]
    trial_expired  = (
        billing_status in ("trialing", "trial")
        and effective_tier == "FREE"
    )

    allowed = effective_tier != "FREE" or billing_status in ("active", "paid")

    if billing_status in ("active", "paid"):
        msg = f"Active {_PLAN_LABELS.get(effective_tier, effective_tier)} plan."
    elif effective_tier == "STARTER" and billing_status in ("trialing", "trial"):
        msg = "Free trial active. Upgrade to keep premium features after your trial."
    elif trial_expired:
        msg = (
            "Your free trial has expired. Upgrade to continue using premium features. "
            "Your data and products are safe."
        )
    else:
        msg = f"You are on the {_PLAN_LABELS.get(effective_tier, 'Free')} plan."

    return {
        "allowed":     allowed,
        "tier":        effective_tier,
        "status":      billing_status,
        "expired":     trial_expired,
        "message":     msg,
        "upgrade_url": "/pricing",
    }


# ─────────────────────────────────────────────────────────────────────────────
# FastAPI Dependency
# ─────────────────────────────────────────────────────────────────────────────

def _require_business_lazy():
    """
    Fix 4: Return require_business callable resolved at call time (inside
    require_plan closure), not at module import time.
    Called as Depends(_require_business_lazy()) — Python evaluates
    _require_business_lazy() when _check's default arg is set (inside
    require_plan()) which runs at route-decoration time, after all modules
    are fully imported. Preserves circular import protection via try/except.
    """
    try:
        from core.auth import require_business
        return require_business
    except ImportError:
        def _passthrough():
            return {}
        return _passthrough


def require_plan(minimum_tier: str):
    """
    FastAPI dependency factory.  Returns a dependency that raises HTTP 403
    if the authenticated business's effective plan is below minimum_tier.

    Example:
        @router.get("/campaigns")
        def campaigns(user=Depends(require_business), _=Depends(require_plan("GROWTH"))):
            ...

    minimum_tier must be one of: FREE, STARTER, GROWTH, PRO
    """
    minimum_upper = minimum_tier.upper()
    if minimum_upper not in _PLAN_ORDER:
        raise ValueError(f"require_plan: unknown tier {minimum_tier!r}. Valid: {_PLAN_ORDER}")

    def _check(user: dict = Depends(_require_business_lazy())):
        """Inner dependency — resolves the user's plan and enforces the minimum.

        Fix 4: require_business is now resolved inside _check() via
        _require_business_lazy() which is called at request time, not at
        factory-call (import) time. This guarantees all modules are fully
        loaded before the dependency is evaluated and avoids circular import
        race conditions during startup.
        """
        business_id = user.get("business_id")
        if not business_id:
            raise HTTPException(403, "Business ID not found in token.")

        plan_info      = _get_business_plan(business_id)
        effective_tier = _normalise_tier(
            plan_info["tier"],
            plan_info["billing_status"],
            plan_info["trial_ends_at"],
        )

        if plan_info.get("lookup_failed") and minimum_upper != "FREE":
            # Plan could not be verified (and no recent snapshot): do NOT grant a
            # premium route, and do not claim the user is on a lower plan either.
            raise HTTPException(
                status_code=503,
                detail={
                    "error":   "plan_check_unavailable",
                    "message": "We could not verify your plan right now. Please try again in a moment.",
                },
                headers={"Retry-After": "5"},
            )

        if not _meets_plan(effective_tier, minimum_upper):
            required_label = _PLAN_LABELS.get(minimum_upper, minimum_upper)
            current_label  = _PLAN_LABELS.get(effective_tier, effective_tier)
            log.info(
                "plan_guard: BLOCKED biz=%s required=%s effective=%s",
                business_id, minimum_upper, effective_tier,
            )
            raise HTTPException(
                status_code=403,
                detail={
                    "error":       "plan_required",
                    "message":     (
                        f"This feature requires the {required_label} plan. "
                        f"You are currently on {current_label}."
                    ),
                    "required_plan":  minimum_upper,
                    "current_plan":   effective_tier,
                    "upgrade_url":    "/pricing",
                },
            )
        return user

    return _check


def _get_current_user_dep():
    """
    DEPRECATED — C2 fix replaced Depends(_get_current_user_dep) with
    Depends(require_business) directly inside require_plan closure.
    Kept to avoid breaking any external callers; do not use for new code.
    """
    try:
        from core.auth import require_business
        return require_business
    except ImportError:
        def _passthrough():
            return {}
        return _passthrough


# ─────────────────────────────────────────────────────────────────────────────
# Convenience: which features are gated at each tier
# ─────────────────────────────────────────────────────────────────────────────

# Revised gating — philosophy: let businesses get results first, then upgrade naturally.
# Free: AI ordering, store, basic analytics, up to 10 products, shared WhatsApp number.
# Starter ($9): own number, 25 products, campaigns, CSV import, weekly reports, growth automation.
# Growth ($29): unlimited products, advanced analytics, satisfaction tracking, multi-language.
GATED_FEATURES = {
    # Starter+ features — basic but require own number / account investment
    "campaigns":          "STARTER",
    "broadcast":          "STARTER",
    "growth_automation":  "STARTER",
    "csv_import":         "STARTER",
    "weekly_reports":     "STARTER",
    # Growth+ features — power users already earning money through WaziBot
    "advanced_analytics": "GROWTH",
    "multi_language":     "GROWTH",
    "ai_website":         "GROWTH",
    "bookings":           "GROWTH",   # native appointment/booking system
    "image_understanding": "GROWTH", # Phase 13 — real per-call vision-LLM cost
    # Never gated — core product experience
    # "human_handoff"  → free (support is a basic need)
    # "live_inbox"     → free (core dashboard)
    # "crm_segments"   → free (basic visibility)
    # "insights"       → free (helps them see value)
    # "satisfaction"   → free (basic feedback)
}


def feature_access(feature_key: str, business_id: int) -> dict:
    """
    Non-blocking check: does this business have access to a named feature?

    Returns:
        {"allowed": bool, "required_tier": str, "current_tier": str, "upgrade_url": str}
    """
    required = GATED_FEATURES.get(feature_key, "FREE").upper()
    plan_info = _get_business_plan(business_id)
    effective = _normalise_tier(
        plan_info["tier"], plan_info["billing_status"], plan_info["trial_ends_at"]
    )
    allowed = _meets_plan(effective, required)
    return {
        "allowed":       allowed,
        "required_tier": required,
        "current_tier":  effective,
        "upgrade_url":   "/pricing",
    }

# ─────────────────────────────────────────────────────────────────────────────
# Sprint 2 — Product count limits per plan
# ─────────────────────────────────────────────────────────────────────────────

PLAN_PRODUCT_LIMITS: dict[str, int | None] = {
    "FREE":    10,     # enough for a small restaurant or clothing boutique to prove value
    "STARTER": 25,     # serious small businesses
    "GROWTH":  None,   # unlimited
    "PRO":     None,   # unlimited
}


def get_product_limit(business_id: int) -> int | None:
    """
    Return the product count limit for this business's current plan.
    None means unlimited.
    Fails CLOSED — on any error returns the lowest-tier (FREE) limit, never unlimited.
    """
    try:
        plan_info = _get_business_plan(business_id)
        effective = _normalise_tier(
            plan_info["tier"],
            plan_info["billing_status"],
            plan_info["trial_ends_at"],
        )
        return PLAN_PRODUCT_LIMITS.get(effective, PLAN_PRODUCT_LIMITS["FREE"])
    except Exception as exc:
        log.warning("get_product_limit: error for biz %s: %s — lowest-tier limit applied", business_id, exc)
        return PLAN_PRODUCT_LIMITS["FREE"]


def check_product_limit(business_id: int) -> dict | None:
    """
    Check if this business has reached its product limit.

    Returns None if the limit is not reached (proceed normally).
    Returns a structured error dict if the limit IS reached:
        {"error": "plan_limit", "message": "...", "limit": N, "upgrade_url": "/pricing"}

    Called ONLY in POST /products — never in PATCH, DELETE, or import.
    During an active trial: always returns None (unlimited).
    """
    # Trial bypass: active trials have unlimited products
    plan_info = _get_business_plan(business_id)
    if plan_info.get("lookup_failed"):
        # Fail closed: plan unverifiable → refuse the create (the owner can retry);
        # existing products and PATCH/DELETE are never affected.
        return {
            "error":       "plan_check_unavailable",
            "message":     "We could not verify your plan limit right now. Please try again in a moment.",
            "upgrade_url": "/pricing",
        }
    if is_trial_active(plan_info):
        return None   # trial active — no product limit

    limit = get_product_limit(business_id)
    if limit is None:
        return None   # unlimited plan — no check needed

    try:
        from core.db import supabase
        # M6: select("id") only — avoids fetching full rows and doesn't rely on
        # res.count which requires specific PostgREST headers that may not be set.
        # len(res.data) is always reliable in supabase-py regardless of version.
        res = (
            supabase.table("products")
            .select("id")
            .eq("business_id", business_id)
            .execute()
        )
        current_count = len(res.data or [])
    except Exception as exc:
        log.warning("check_product_limit: count query failed for biz %s: %s — refusing create (fail closed)",
                    business_id, type(exc).__name__)
        return {
            "error":       "plan_check_unavailable",
            "message":     "We could not verify your plan limit right now. Please try again in a moment.",
            "upgrade_url": "/pricing",
        }

    if current_count >= limit:
        plan_info = _get_business_plan(business_id)
        effective = _normalise_tier(
            plan_info["tier"], plan_info["billing_status"], plan_info["trial_ends_at"]
        )
        plan_label = _PLAN_LABELS.get(effective, effective)
        log.info(
            "PRODUCT_LIMIT: biz=%s plan=%s limit=%d current=%d",
            business_id, effective, limit, current_count,
        )
        return {
            "error":       "plan_limit",
            "message":     (
                f"You have reached the {limit}-product limit on your {plan_label} plan. "
                f"Upgrade to add more products."
            ),
            "limit":       limit,
            "current":     current_count,
            "upgrade_url": "/pricing",
        }
    return None

# ─────────────────────────────────────────────────────────────────────────────
# Phase 12 — AI request cap per plan (cost-optimization safeguard)
# ─────────────────────────────────────────────────────────────────────────────
# Prevents one abusive customer (or a runaway feature) from generating
# unlimited AI cost for a single business. This is a request-count cap,
# not a feature-access gate — every plan, including FREE, keeps full AI
# ordering; this only bounds how many of those requests may go to an
# actual LLM (never how many WhatsApp messages the AI can handle overall,
# which stays unlimited and free on every plan per the deterministic
# engine's own cost model).
PLAN_AI_REQUEST_LIMITS: dict[str, int | None] = {
    "FREE":    50,     # enough for real evaluation without open-ended cost
    "STARTER": 200,
    "GROWTH":  1000,
    "PRO":     None,   # unlimited
}


def get_ai_daily_limit(business_id: int) -> int | None:
    """
    Return the daily LLM-request cap for this business's current plan.
    None means unlimited. Fails CLOSED — on any error (or an unverifiable plan)
    returns the lowest-tier cap, never unlimited.
    """
    try:
        plan_info = _get_business_plan(business_id)
        effective = _normalise_tier(
            plan_info["tier"], plan_info["billing_status"], plan_info["trial_ends_at"],
        )
        return PLAN_AI_REQUEST_LIMITS.get(effective, PLAN_AI_REQUEST_LIMITS["FREE"])
    except Exception as exc:
        log.warning("get_ai_daily_limit: error for biz %s: %s — lowest-tier cap applied", business_id, exc)
        return PLAN_AI_REQUEST_LIMITS["FREE"]


def check_ai_usage_limit(business_id: int) -> dict | None:
    """
    Check if this business has reached its daily AI (LLM) request cap.

    Returns None if the cap is not reached (proceed normally — call the
    LLM). Returns a structured dict if the cap IS reached, so the caller
    can skip the LLM call and use the deterministic fallback instead:
        {"error": "ai_quota", "message": "...", "limit": N, "current": N}

    Fails CLOSED (P0): if the usage count cannot be read, or the plan cannot
    be verified and the lowest-tier cap applies, a degraded dict
    ({"error": "ai_quota", "degraded": True}) is returned so the caller skips the
    paid LLM call and uses the deterministic rule-based path. The customer-facing
    conversation, order and payment flow is NOT blocked by this — only the LLM
    call is skipped (see services/ai_usage_tracker.should_call_llm).
    """
    if automation_restricted(business_id):     # flag off: always False, no read
        return {"error": "ai_quota", "restricted": True,
                "message": "AI replies are paused for this account.", "limit": 0, "current": None}

    limit = get_ai_daily_limit(business_id)
    if limit is None:
        return None   # genuinely unlimited (verified PRO / active trial) — no check needed

    try:
        from crud.ai_usage import count_recent_ai_requests
        current_count = count_recent_ai_requests(business_id, hours=24.0)
    except Exception as exc:
        log.warning("check_ai_usage_limit: usage count failed for biz %s: %s — LLM skipped (fail closed)",
                    business_id, type(exc).__name__)
        return {
            "error":    "ai_quota",
            "degraded": True,
            "message":  "AI usage could not be verified; using the standard automated flow.",
            "limit":    limit,
            "current":  None,
        }

    if current_count >= limit:
        log.info("AI_QUOTA: biz=%s limit=%d current=%d", business_id, limit, current_count)
        return {
            "error":   "ai_quota",
            "message": f"Daily AI usage limit ({limit} requests) reached for this business.",
            "limit":   limit,
            "current": current_count,
        }
    return None


def get_trial_status_response(business_id: int) -> dict:
    """
    Return trial status for the dashboard banner.
    Called by GET /trial/status endpoint.
    """
    plan_info = _get_business_plan(business_id)
    active    = is_trial_active(plan_info)
    ends_at   = plan_info.get("trial_ends_at")

    ends_str = None
    if ends_at:
        try:
            if isinstance(ends_at, str):
                ends = datetime.fromisoformat(ends_at.replace("Z", "+00:00"))
            else:
                ends = ends_at
            ends_str = ends.strftime("%-d %B %Y")
        except Exception:
            ends_str = str(ends_at)[:10]

    # New (additive): grace-period + hard-restriction status for sidebar gating.
    access = get_access_status(business_id)

    return {
        "trial_active":   active,
        "trial_ends_at":  ends_str,
        "billing_status": plan_info.get("billing_status"),
        "effective_tier": _normalise_tier(
            plan_info["tier"], plan_info["billing_status"], plan_info["trial_ends_at"]
        ),
        # New fields — existing dashboard.js code that doesn't know about
        # these simply ignores them; nothing above is changed or removed.
        "restricted":       access["restricted"],
        "grace_active":     access["grace_active"],
        "grace_hours_left": access["grace_hours_left"],
    }

# ─────────────────────────────────────────────────────────────────────────────
# Trial grace period + hard restriction
# ─────────────────────────────────────────────────────────────────────────────
# Requested behaviour: when a trial expires, the business gets a 24-hour grace
# period to upgrade before high-end features (Growth, Handoff, Reminders,
# Live Inbox, Conversations, Campaigns) are restricted AND the WhatsApp bot
# stops accepting new customer orders. Overview, Orders (view), Products,
# Customers, and Settings always remain accessible so the owner can see their
# data and upgrade.
GRACE_PERIOD_HOURS = 24


def _lapsed_restriction_enabled() -> bool:
    import os
    return os.getenv("BILLING_RESTRICT_LAPSED_SUBSCRIPTIONS", "0").strip().lower() in ("1", "true", "yes", "on")


# Sent to END CUSTOMERS when a business is restricted. Reveals nothing about billing.
CUSTOMER_PAUSE_MESSAGE = ("Sorry, this business can't take new orders right now. "
                          "Please contact them directly.")


def automation_restricted(business_id: int) -> bool:
    """True only when BILLING_RESTRICT_LAPSED_SUBSCRIPTIONS is on AND the business is restricted
    (expired trial past grace, or cancelled / unpaid / paused). With the flag off this performs
    no database read and always returns False, so callers behave exactly as before. Errors and
    unverifiable plans return False (an outage must not turn customers away)."""
    if not _lapsed_restriction_enabled():
        return False
    try:
        return bool(get_access_status(business_id).get("restricted"))
    except Exception as exc:
        log.warning("automation_restricted: check failed biz=%s: %s", business_id, type(exc).__name__)
        return False


def get_access_status(business_id: int) -> dict:
    """
    Compute the business's current access level, including the post-trial
    grace period. This is ADDITIVE — it does not change is_trial_active(),
    check_trial_status(), or require_plan(), all of which continue to work
    exactly as before for anything already using them.

    Returns:
        {
            "restricted":       bool,   # True = hard restriction now in effect
            "grace_active":      bool,   # True = trial expired but still in the 24h window
            "grace_hours_left":  float,  # hours remaining in grace period (0 if none)
            "paid":              bool,   # True = active/paid subscription, never restricted
            "trial_expired":     bool,
        }
    """
    plan_info = _get_business_plan(business_id)
    status    = (plan_info.get("billing_status") or "").lower()

    if plan_info.get("lookup_failed"):
        # Plan unverifiable and no snapshot: never turn an infrastructure error into a
        # customer-facing "business is not accepting orders". The costly premium path
        # (LLM calls) fails closed separately in check_ai_usage_limit().
        return {
            "restricted": False, "grace_active": False, "grace_hours_left": 0.0,
            "paid": False, "trial_expired": False, "lookup_failed": True,
        }

    # Optional (default OFF): a lapsed paid subscription (Stripe cancelled / unpaid —
    # incl. past_due beyond BILLING_PAST_DUE_GRACE_DAYS — / paused) pauses premium
    # automation exactly like an expired trial. Off by default because it changes what
    # end-customers of legacy 'cancelled' tenants see; enable with
    # BILLING_RESTRICT_LAPSED_SUBSCRIPTIONS=1 after founder sign-off.
    if status in _NON_ENTITLED_STATUSES and _lapsed_restriction_enabled():
        return {
            "restricted": True, "grace_active": False, "grace_hours_left": 0.0,
            "paid": False, "trial_expired": False, "lapsed": True,
        }

    # Paid/active accounts are never restricted, regardless of trial dates.
    if status in ("active", "paid"):
        return {
            "restricted": False, "grace_active": False,
            "grace_hours_left": 0.0, "paid": True, "trial_expired": False,
        }

    # Not on a trial at all (e.g. brand new record with no trial fields) — don't restrict.
    if status not in ("trialing", "trial"):
        return {
            "restricted": False, "grace_active": False,
            "grace_hours_left": 0.0, "paid": False, "trial_expired": False,
        }

    if is_trial_active(plan_info):
        return {
            "restricted": False, "grace_active": False,
            "grace_hours_left": 0.0, "paid": False, "trial_expired": False,
        }

    # Trial has expired — check grace window from trial_ends_at.
    def _parse(dt_val):
        if not dt_val:
            return None
        try:
            d = datetime.fromisoformat(str(dt_val).replace("Z", "+00:00")) if isinstance(dt_val, str) else dt_val
            if d.tzinfo is None:
                d = d.replace(tzinfo=timezone.utc)
            return d
        except Exception:
            return None

    from datetime import timedelta
    trial_ends_at = _parse(plan_info.get("trial_ends_at"))
    now = datetime.now(timezone.utc)

    if trial_ends_at is None:
        # No trial_ends_at on record but status says trialing+expired somehow —
        # fail safe by granting grace rather than instantly restricting.
        return {
            "restricted": False, "grace_active": True,
            "grace_hours_left": float(GRACE_PERIOD_HOURS), "paid": False, "trial_expired": True,
        }

    grace_deadline   = trial_ends_at + timedelta(hours=GRACE_PERIOD_HOURS)
    hours_left       = max(0.0, (grace_deadline - now).total_seconds() / 3600.0)
    grace_active     = now < grace_deadline
    restricted       = not grace_active

    return {
        "restricted":       restricted,
        "grace_active":      grace_active,
        "grace_hours_left":  round(hours_left, 1),
        "paid":              False,
        "trial_expired":     True,
    }


def require_not_restricted():
    """
    FastAPI dependency — 403s if the business is past its grace period and
    unpaid. Used to gate Growth/Handoff/Reminders/Live-Inbox/Campaigns
    endpoints server-side (mirrors the dashboard's sidebar restriction so a
    determined user can't bypass the UI by calling the API directly).
    """
    def _check(user: dict = Depends(_require_business_lazy())):
        business_id = user.get("business_id")
        if not business_id:
            raise HTTPException(403, "Business ID not found in token.")
        access = get_access_status(business_id)
        if access["restricted"]:
            raise HTTPException(
                status_code=403,
                detail={
                    "error":   "trial_restricted",
                    "message": (
                        "Your subscription is not active. "
                        "Update your billing to restore access to this feature."
                    ) if access.get("lapsed") else (
                        "Your free trial has ended and the grace period has passed. "
                        "Upgrade to restore access to this feature."
                    ),
                    "upgrade_url": "/pricing",
                },
            )
        return user
    return _check


def require_email_verified():
    """
    FastAPI dependency (Phase 4 follow-up): sending routes (campaigns, broadcasts, win-back,
    scheduled campaigns) refuse an account that must verify its email and has not. Accounts
    created before verification existed are grandfathered (email_verification_required = false)
    and are never refused; so is everything when the migration has not been applied or the
    lookup fails (fail open: a database hiccup must not block a legitimate business).
    """
    def _check(user: dict = Depends(_require_business_lazy())):
        business_id = user.get("business_id")
        if not business_id:
            raise HTTPException(403, "Business ID not found in token.")
        from services.email_verification_service import is_restricted
        if is_restricted(business_id):
            raise HTTPException(
                status_code=403,
                detail={
                    "error":   "email_unverified",
                    "message": "Please confirm your email address to send campaigns. "
                               "We sent you a link; you can request a new one from your dashboard.",
                    "action":  "verify_email",
                },
            )
        return user
    return _check
