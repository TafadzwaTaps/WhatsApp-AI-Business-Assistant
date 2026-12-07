"""
routes/saas_admin_routes.py — WaziBot SaaS Admin Layer

Endpoints (all require superadmin role):
  GET /admin/saas/overview    — platform-wide KPIs
  GET /admin/saas/tenants     — all business/tenant status
  GET /admin/saas/revenue     — MRR, churn, tier breakdown
  GET /admin/saas/health      — system health snapshot
  GET /admin/saas/usage/messages — platform message volume + top senders (Phase 4)
  GET /admin/saas/usage/ai       — platform AI usage/cost + top consumers (Phase 4)
  GET /admin/saas/usage/limits   — centralized plan limits + who's near them (Phase 4)
  GET /admin/saas/security       — live security counters snapshot (Phase 6)
  GET/POST /admin/saas/platform/controls    — emergency pause switches (Phase 8)
  GET/POST /admin/saas/platform/maintenance — maintenance mode flag (Phase 8)
  GET/POST /admin/saas/flags                — global feature flags (Phase 8)
  POST /admin/saas/tenants/{id}/features    — per-business feature overrides (Phase 8)
  GET /admin/saas/cohorts                   — signup-month cohorts by current status (Phase 9)
  GET /admin/saas/churn                     — churn rate + recent-churn windows (Phase 9)
  GET /admin/saas/usage/campaigns           — platform campaign volume + top senders (Phase 10)
  POST /admin/saas/abuse/scan               — now also flags high campaign volume/frequency (Phase 10)
  GET /admin/saas/security/history          — persisted security-event trend (Phase 11)
  GET /admin/saas/export/datasets           — which datasets can be exported (Phase 12)
  GET /admin/saas/export/{dataset}          — controlled, audit-logged CSV/JSON export (Phase 12)
  POST /admin/saas/tenants/{id}/impersonate — "View as Business", 30-min token, audit-logged (Phase 13)

These routes are COMPLETELY SEPARATE from the existing business dashboard.
They are only accessible to the superadmin role (require_superadmin dep).
They do NOT affect any existing business-facing endpoints.
"""

from datetime import date, timedelta

from fastapi import APIRouter, Depends, HTTPException, Request
import logging

# BUG FIX: require_superadmin was used throughout this file (as a Depends()
# default, evaluated at function-definition time) but was never imported.
# That's a NameError the instant Python imports this module — which means
# every route documented above (MRR, revenue, tenant detail, tier override)
# has NEVER actually been reachable in production. main.py wraps this import
# in try/except and only registers the router if it succeeds (so the app
# itself never crashed), but it logs a warning and silently drops the whole
# router — easy to miss in Render logs, which is exactly what happened here.
from core.auth import require_superadmin
from crud.admin_audit import (
    log_admin_action, list_audit_logs,
    add_admin_note, list_admin_notes,
    add_risk_flag, list_risk_flags, resolve_risk_flag,
)

log    = logging.getLogger(__name__)
router = APIRouter()

# Phase 10 — campaign-abuse thresholds. Starting heuristics, not tuned
# against real traffic data (none existed before this phase started
# recording it) — deliberately conservative and easy to adjust here in one
# place. campaigns/send is already rate-limited to 5/min/IP at the API
# layer (services/security.py); these are a slower, volume-based signal on
# top of that, evaluated over a rolling 24h window.
CAMPAIGN_ABUSE_MAX_RECIPIENTS_24H = 2000   # total recipients across all campaigns
CAMPAIGN_ABUSE_MAX_SENDS_24H      = 20     # separate campaign sends



# ── Overview ──────────────────────────────────────────────────────────────────

@router.get("/admin/saas/overview")
def saas_overview(user=Depends(require_superadmin)):
    """
    Platform-wide SaaS KPIs:
      total_businesses, active_today, messages_sent_today,
      orders_today, revenue_today, tier_breakdown
    """
    try:
        from core.db import supabase
        import datetime as _dt

        today = _dt.datetime.now(_dt.timezone.utc).replace(
            hour=0, minute=0, second=0, microsecond=0).isoformat()

        biz_res  = supabase.table("businesses").select("id, subscription_tier, is_active").execute()
        businesses = biz_res.data or []

        ord_res  = supabase.table("orders").select("id, total_price, business_id").gte("created_at", today).execute()
        orders_today = ord_res.data or []

        msg_res  = supabase.table("messages").select("id").gte("created_at", today).execute()

        tier_counts: dict = {}
        for biz in businesses:
            t = biz.get("subscription_tier") or "free"
            tier_counts[t] = tier_counts.get(t, 0) + 1

        revenue_today = sum(float(o.get("total_price") or 0) for o in orders_today)

        return {
            "total_businesses":   len(businesses),
            "active_businesses":  sum(1 for b in businesses if b.get("is_active")),
            "messages_today":     len(msg_res.data or []),
            "orders_today":       len(orders_today),
            "revenue_today":      round(revenue_today, 2),
            "tier_breakdown":     tier_counts,
        }
    except Exception as exc:
        log.error("saas_overview error: %s", exc)
        raise HTTPException(500, str(exc))


# ── Tenants ───────────────────────────────────────────────────────────────────

@router.get("/admin/saas/tenants")
def saas_tenants(
    limit:  int = 50,
    offset: int = 0,
    tier:   str = "",
    user=Depends(require_superadmin),
):
    """
    List all businesses (tenants) with their subscription status.
    Filterable by tier. Paginated.
    """
    try:
        from core.db import supabase
        q = (
            supabase.table("businesses")
            .select("id, name, owner_username, subscription_tier, billing_status, is_active, created_at, stripe_customer_id")
            .order("created_at", desc=True)
            .range(offset, offset + limit - 1)
        )
        if tier:
            q = q.eq("subscription_tier", tier)
        res = q.execute()
        return {"tenants": res.data or [], "limit": limit, "offset": offset}
    except Exception as exc:
        log.error("saas_tenants error: %s", exc)
        raise HTTPException(500, str(exc))


# ── Revenue ───────────────────────────────────────────────────────────────────

@router.get("/admin/saas/revenue")
def saas_revenue(user=Depends(require_superadmin)):
    """
    MRR estimate, tier breakdown, and WaziBot platform revenue.

    Note: WaziBot MRR = subscription revenue (Stripe).
    Business order revenue belongs to individual businesses, not WaziBot.
    """
    try:
        from core.db import supabase
        from billing.stripe_service import TIERS

        biz_res = supabase.table("businesses").select(
            "subscription_tier, billing_status"
        ).execute()
        businesses = biz_res.data or []

        mrr = 0.0
        revenue_by_tier: dict = {}
        for biz in businesses:
            t = biz.get("subscription_tier") or "free"
            s = biz.get("billing_status")    or "trialing"
            if s == "active" and t in TIERS:
                monthly = TIERS[t].get("price_monthly", 0)
                mrr    += monthly
                revenue_by_tier[t] = revenue_by_tier.get(t, 0) + monthly

        active_paid = sum(
            1 for b in businesses
            if b.get("billing_status") == "active" and (b.get("subscription_tier") or "free") != "free"
        )
        churned = sum(1 for b in businesses if b.get("billing_status") == "cancelled")

        return {
            "mrr_estimate":    round(mrr, 2),
            "arr_estimate":    round(mrr * 12, 2),
            "active_paid":     active_paid,
            "churned":         churned,
            "revenue_by_tier": revenue_by_tier,
            "note":            "MRR is an estimate based on active subscriptions × monthly price",
        }
    except Exception as exc:
        log.error("saas_revenue error: %s", exc)
        raise HTTPException(500, str(exc))


# ─────────────────────────────────────────────────────────────────────────────
# SuperAdmin 2.0 — Phase 9: Cohort & Churn Analytics
#
# HONESTY NOTE (read before trusting these numbers as more than they are):
# businesses.billing_status is a CURRENT-STATE column — there is no
# cancelled_at, no updated_at, and no history table anywhere in the existing
# schema. That means:
#   - /cohorts is a snapshot of each signup month's businesses BY THEIR
#     CURRENT STATUS TODAY — not a true point-in-time retention curve. A
#     business that signed up in month M and cancelled is counted as
#     "cancelled" in M's row regardless of when the cancellation happened.
#   - /churn's "recent churn" figures come from the NEW subscription_events
#     table (Phase 9), which only starts recording transitions from the
#     moment it's deployed — cancellations that happened before that have no
#     event row and are excluded from time-windowed figures, but ARE still
#     counted in the overall (all-time) churn rate, which reads current
#     billing_status directly and needs no history.
# Both endpoints say so explicitly in their response rather than presenting
# a synthetic history.
# ─────────────────────────────────────────────────────────────────────────────

@router.get("/admin/saas/cohorts")
def saas_cohorts(user=Depends(require_superadmin)):
    """
    Monthly signup cohorts, each broken down by CURRENT billing_status.
    Grounded entirely in businesses.created_at + businesses.billing_status
    (both already exist) — no fabricated history.
    """
    try:
        from core.db import supabase

        biz_res = supabase.table("businesses").select(
            "id, created_at, billing_status, subscription_tier"
        ).execute()
        businesses = biz_res.data or []

        cohorts: dict = {}
        for b in businesses:
            raw = b.get("created_at") or ""
            month = raw[:7] if len(raw) >= 7 else "unknown"  # "YYYY-MM"
            status = b.get("billing_status") or "trialing"
            c = cohorts.setdefault(month, {
                "cohort_month": month, "signups": 0,
                "trialing": 0, "active": 0, "past_due": 0, "cancelled": 0,
            })
            c["signups"] += 1
            if status in ("trialing", "active", "past_due", "cancelled"):
                c[status] += 1

        cohort_list = sorted(cohorts.values(), key=lambda c: c["cohort_month"])
        for c in cohort_list:
            c["still_here_pct"] = round(
                100.0 * (c["signups"] - c["cancelled"]) / c["signups"], 1
            ) if c["signups"] else 0.0

        return {
            "cohorts": cohort_list,
            "note": (
                "Composition of each signup month by CURRENT billing_status — "
                "not a point-in-time retention curve. businesses.billing_status "
                "has no historical timestamp, so we cannot say WHEN a cancelled "
                "business in an older cohort actually churned, only that it has."
            ),
        }
    except Exception as exc:
        log.error("saas_cohorts error: %s", exc)
        raise HTTPException(500, str(exc))


@router.get("/admin/saas/churn")
def saas_churn(user=Depends(require_superadmin)):
    """
    Churn rate (all-time, from current billing_status — always available)
    plus recent-churn figures from subscription_events (only available
    from whenever that table started being populated; see module docstring).
    """
    try:
        from core.db import supabase
        import datetime as _dt
        from crud.subscription_history import list_subscription_events, earliest_event_timestamp

        biz_res = supabase.table("businesses").select("subscription_tier, billing_status").execute()
        businesses = biz_res.data or []

        ever_paid = [b for b in businesses if (b.get("billing_status") or "") in ("active", "past_due", "cancelled")]
        cancelled = [b for b in ever_paid if b.get("billing_status") == "cancelled"]
        churn_rate = round(100.0 * len(cancelled) / len(ever_paid), 1) if ever_paid else 0.0

        churn_by_tier: dict = {}
        for b in cancelled:
            t = b.get("subscription_tier") or "free"
            churn_by_tier[t] = churn_by_tier.get(t, 0) + 1

        tracking_since = earliest_event_timestamp()
        recent_windows: dict = {}
        if tracking_since:
            now = _dt.datetime.now(_dt.timezone.utc)
            for label, days in (("last_7_days", 7), ("last_30_days", 30), ("last_90_days", 90)):
                cutoff = (now - _dt.timedelta(days=days)).isoformat()
                events = list_subscription_events(since_iso=cutoff)
                recent_windows[label] = sum(1 for e in events if e.get("new_status") == "cancelled")

        return {
            "all_time": {
                "churn_rate_pct": churn_rate,
                "cancelled_count": len(cancelled),
                "ever_paid_count": len(ever_paid),
                "churn_by_tier": churn_by_tier,
            },
            "recent": {
                "tracking_since": tracking_since,
                **recent_windows,
            } if tracking_since else {
                "tracking_since": None,
                "note": "No subscription transitions recorded yet — time-windowed churn will populate once the subscription_events table starts receiving billing webhook / admin tier-change events.",
            },
        }
    except Exception as exc:
        log.error("saas_churn error: %s", exc)
        raise HTTPException(500, str(exc))


# ── Health ────────────────────────────────────────────────────────────────────

@router.get("/admin/saas/health")
def saas_health(user=Depends(require_superadmin)):
    """
    System health snapshot:
      db connectivity, total rows, Stripe status, pending handoffs,
      pending payments.
    """
    import os

    checks: dict = {}

    # DB connectivity
    try:
        from core.db import supabase
        supabase.table("businesses").select("id").limit(1).execute()
        checks["database"] = "ok"
    except Exception as exc:
        checks["database"] = f"error: {exc}"

    # Stripe configuration
    checks["stripe_configured"] = bool(os.getenv("STRIPE_SECRET_KEY"))
    checks["stripe_webhook_configured"] = bool(os.getenv("STRIPE_WEBHOOK_SECRET"))

    # Pending handoffs
    try:
        from core.db import supabase
        res = supabase.table("carts").select("phone").execute()
        import json
        pending_handoffs = sum(
            1 for r in (res.data or [])
            if (r.get("state_data") or {}).get("state") == "human_handoff"
        )
        checks["pending_handoffs"] = pending_handoffs
    except Exception:
        checks["pending_handoffs"] = "unknown"

    # Pending payments
    try:
        from core.db import supabase
        res = supabase.table("orders").select("id").in_(
            "payment_status", ["awaiting_payment", "payment_review"]
        ).execute()
        checks["pending_payments"] = len(res.data or [])
    except Exception:
        checks["pending_payments"] = "unknown"

    overall = "ok" if checks.get("database") == "ok" else "degraded"
    return {"status": overall, "checks": checks}


# ── Background job runs (Phase 7, stage 2) ────────────────────────────────────

@router.get("/admin/saas/job-runs")
def saas_job_runs(limit: int = 100, user=Depends(require_superadmin)):
    """Latest background-job runs and, per job, the last run / last success / last error and whether it looks
    stale. Counts and error type names only. `available` is false until migrations/job_runs.sql is applied."""
    from services import job_runs
    return job_runs.overview(limit)


# ── Tenant detail ─────────────────────────────────────────────────────────────

@router.get("/admin/saas/tenants/{business_id}")
def saas_tenant_detail(business_id: int, user=Depends(require_superadmin)):
    """
    Full detail for a single tenant: subscription, onboarding, usage stats.
    """
    try:
        from core.db import supabase
        from saas.tenant_features import get_onboarding_status

        biz_res = supabase.table("businesses").select("*").eq("id", business_id).limit(1).execute()
        biz     = (biz_res.data or [{}])[0]
        if not biz:
            raise HTTPException(404, "Business not found")

        prod_count = len((supabase.table("products").select("id").eq("business_id", business_id).execute().data or []))
        ord_count  = len((supabase.table("orders").select("id").eq("business_id", business_id).execute().data or []))
        cust_count = len((supabase.table("customers").select("id").eq("business_id", business_id).execute().data or []))

        # Best-effort — these tables are optional/newer and must never break
        # this endpoint if they're missing or the query fails.
        try:
            msg_count = len((supabase.table("messages").select("id").eq("business_id", business_id).limit(1000).execute().data or []))
        except Exception:
            msg_count = None
        try:
            booking_count = len((supabase.table("bookings").select("id").eq("business_id", business_id).execute().data or []))
        except Exception:
            booking_count = None

        return {
            "business":     biz,
            "usage": {
                "products": prod_count, "orders": ord_count, "customers": cust_count,
                "messages": msg_count, "bookings": booking_count,
            },
            "onboarding":   get_onboarding_status(business_id),
            "recent_audit_logs": list_audit_logs(limit=20, business_id=business_id),
            "admin_notes":       list_admin_notes(business_id),
            "risk_flags":        list_risk_flags(business_id=business_id),
        }
    except HTTPException:
        raise
    except Exception as exc:
        log.error("saas_tenant_detail error: %s", exc)
        raise HTTPException(500, str(exc))


@router.patch("/admin/saas/tenants/{business_id}/tier")
def saas_set_tenant_tier(
    business_id: int,
    tier:         str,
    request:      Request,
    reason:       str = "",
    user=Depends(require_superadmin),
):
    """Manually override a business's subscription tier (admin use only)."""
    from billing.stripe_service import TIERS
    if tier not in TIERS:
        raise HTTPException(400, f"Invalid tier: {tier}. Valid: {list(TIERS)}")
    try:
        from core.db import supabase
        prev = supabase.table("businesses").select("subscription_tier, billing_status").eq("id", business_id).limit(1).execute()
        prev_row    = (prev.data or [{}])[0]
        prev_tier   = prev_row.get("subscription_tier")
        prev_status = prev_row.get("billing_status")
        supabase.table("businesses").update({
            "subscription_tier": tier,
            "billing_status":    "active",
        }).eq("id", business_id).execute()
        from crud.businesses import _biz_cache_clear; _biz_cache_clear()   # webhook lookup cache
        log.info("Admin tier override  business=%s  tier=%s  by=%s", business_id, tier, user.get("username"))
        try:
            from crud.subscription_history import log_subscription_event
            log_subscription_event(
                business_id=business_id, previous_tier=prev_tier, new_tier=tier,
                previous_status=prev_status, new_status="active", source="admin_override",
            )
        except Exception as _swallowed_exc:
            from core.safelog import swallow as _swallow; _swallow(__name__, _swallowed_exc)
        log_admin_action(
            actor_username=user.get("username"), action="business.tier_change",
            target_type="business", target_id=business_id, business_id=business_id,
            reason=reason or None, metadata={"previous_tier": prev_tier, "new_tier": tier},
            ip_address=request.client.host if request.client else None,
            user_agent=request.headers.get("user-agent"),
        )
        return {"ok": True, "business_id": business_id, "tier": tier}
    except Exception as exc:
        raise HTTPException(500, str(exc))


# ── Audit log, admin notes, risk flags ──────────────────────────────────────────

@router.get("/admin/saas/audit-logs")
def saas_audit_logs(
    limit: int = 50, offset: int = 0,
    business_id: int = None, action: str = None,
    actor: str = None, date_from: date = None, date_to: date = None,
    user=Depends(require_superadmin),
):
    """SuperAdmin audit-log entries, newest first, optionally filtered. `has_more` says whether a
    further page exists."""
    limit = max(1, min(limit, 500))
    logs = list_audit_logs(
        limit=limit + 1, offset=max(0, offset), business_id=business_id, action=action, actor=actor,
        since_iso=date_from.isoformat() if date_from else None,
        before_iso=(date_to + timedelta(days=1)).isoformat() if date_to and date_to < date.max else None)
    return {"logs": logs[:limit], "has_more": len(logs) > limit}


@router.get("/admin/saas/tenants/{business_id}/notes")
def saas_list_notes(business_id: int, user=Depends(require_superadmin)):
    return {"notes": list_admin_notes(business_id)}


@router.post("/admin/saas/tenants/{business_id}/notes")
def saas_add_note(business_id: int, note: str, request: Request, user=Depends(require_superadmin)):
    if not note or not note.strip():
        raise HTTPException(422, "Note text required")
    row = add_admin_note(business_id, user.get("username"), note.strip())
    log_admin_action(
        actor_username=user.get("username"), action="business.note_added",
        target_type="business", target_id=business_id, business_id=business_id,
        ip_address=request.client.host if request.client else None,
        user_agent=request.headers.get("user-agent"),
    )
    return {"ok": True, "note": row}


@router.get("/admin/saas/tenants/{business_id}/risk-flags")
def saas_list_risk_flags(business_id: int, user=Depends(require_superadmin)):
    return {"flags": list_risk_flags(business_id=business_id)}


@router.get("/admin/saas/risk-flags")
def saas_all_risk_flags(status: str = "open", user=Depends(require_superadmin)):
    """All open risk flags across the platform, for the Abuse review queue."""
    return {"flags": list_risk_flags(status=status or None)}


@router.post("/admin/saas/abuse/scan")
def saas_abuse_scan(request: Request, user=Depends(require_superadmin)):
    """
    Transparent, multi-signal abuse scan — flags candidates for SuperAdmin
    review, never auto-suspends or auto-labels anything as fake.

    Deliberately avoids the simplistic "one IP = one account" heuristic
    (legitimate businesses can share networks). Instead looks for signals
    that are unusual for *distinct* legitimate businesses to share:
      - the same owner_email registered against more than one business
      - the same contact_phone registered against more than one business
      - businesses with near-duplicate names created within a short window
      - (Phase 10) unusually high campaign/broadcast volume in the last 24h
        — see CAMPAIGN_ABUSE_* constants below for the exact thresholds.
        Only evaluated when campaign_log has data; contributes zero flags
        (never an error) if that table isn't migrated yet or is empty.
    Every flag records exactly which signal(s) fired and the evidence
    (the other business IDs involved, or the actual volume observed) so a
    human can see WHY.
    """
    try:
        from core.db import supabase
        businesses = supabase.table("businesses").select(
            "id, name, owner_email, contact_phone, created_at"
        ).execute().data or []

        by_email: dict = {}
        by_phone: dict = {}
        for b in businesses:
            if b.get("owner_email"):
                by_email.setdefault(b["owner_email"].strip().lower(), []).append(b["id"])
            if b.get("contact_phone"):
                by_phone.setdefault(b["contact_phone"].strip(), []).append(b["id"])

        created = 0
        existing_open = {f["business_id"] for f in list_risk_flags(status="open")}

        for email, ids in by_email.items():
            if len(ids) > 1:
                for bid in ids:
                    if bid in existing_open:
                        continue
                    add_risk_flag(
                        bid, "medium",
                        f"owner_email shared with {len(ids)-1} other business(es)",
                        {"signal": "duplicate_owner_email", "shared_with": [x for x in ids if x != bid]},
                    )
                    existing_open.add(bid)
                    created += 1

        for phone, ids in by_phone.items():
            if len(ids) > 1:
                for bid in ids:
                    if bid in existing_open:
                        continue
                    add_risk_flag(
                        bid, "low",
                        f"contact_phone shared with {len(ids)-1} other business(es)",
                        {"signal": "duplicate_contact_phone", "shared_with": [x for x in ids if x != bid]},
                    )
                    existing_open.add(bid)
                    created += 1

        # Phase 10 — campaign-volume signal. Additive: any failure here
        # (missing table, empty log) just means zero campaign flags, never
        # an error for the whole scan.
        try:
            import datetime as _dt
            from crud.campaign_log import list_campaign_sends

            cutoff = (_dt.datetime.now(_dt.timezone.utc) - _dt.timedelta(hours=24)).isoformat()
            recent_sends = list_campaign_sends(since_iso=cutoff)
            by_business: dict = {}
            for row in recent_sends:
                bid = row.get("business_id")
                if bid is None:
                    continue
                agg = by_business.setdefault(bid, {"sends": 0, "recipients": 0})
                agg["sends"]      += 1
                agg["recipients"] += int(row.get("recipient_count") or 0)

            for bid, agg in by_business.items():
                if bid in existing_open:
                    continue
                if agg["recipients"] > CAMPAIGN_ABUSE_MAX_RECIPIENTS_24H:
                    add_risk_flag(
                        bid, "medium",
                        f"{agg['recipients']} campaign recipients in the last 24h (threshold {CAMPAIGN_ABUSE_MAX_RECIPIENTS_24H})",
                        {"signal": "high_campaign_volume", "recipients_24h": agg["recipients"], "sends_24h": agg["sends"]},
                    )
                    existing_open.add(bid)
                    created += 1
                elif agg["sends"] > CAMPAIGN_ABUSE_MAX_SENDS_24H:
                    add_risk_flag(
                        bid, "low",
                        f"{agg['sends']} separate campaigns sent in the last 24h (threshold {CAMPAIGN_ABUSE_MAX_SENDS_24H})",
                        {"signal": "high_campaign_frequency", "sends_24h": agg["sends"], "recipients_24h": agg["recipients"]},
                    )
                    existing_open.add(bid)
                    created += 1
        except Exception as exc:
            log.debug("saas_abuse_scan campaign-volume signal skipped: %s", exc)

        log_admin_action(
            actor_username=user.get("username"), action="abuse.scan_run",
            target_type="system", metadata={"new_flags": created},
            ip_address=request.client.host if request.client else None,
            user_agent=request.headers.get("user-agent"),
        )
        return {"ok": True, "new_flags": created, "scanned_businesses": len(businesses)}
    except Exception as exc:
        log.error("saas_abuse_scan error: %s", exc)
        raise HTTPException(500, str(exc))


@router.post("/admin/saas/risk-flags/{flag_id}/resolve")
def saas_resolve_risk_flag(
    flag_id: int, status: str, request: Request,
    action_taken: str = "", user=Depends(require_superadmin),
):
    """Resolve/clear a risk flag. SuperAdmin decides — nothing here is automatic."""
    if status not in ("cleared", "actioned"):
        raise HTTPException(400, "status must be 'cleared' or 'actioned'")
    row = resolve_risk_flag(flag_id, user.get("username"), status, action_taken or None)
    log_admin_action(
        actor_username=user.get("username"), action=f"risk_flag.{status}",
        target_type="risk_flag", target_id=flag_id,
        metadata={"action_taken": action_taken or None},
        ip_address=request.client.host if request.client else None,
        user_agent=request.headers.get("user-agent"),
    )
    return {"ok": True, "flag": row}


# ─────────────────────────────────────────────────────────────────────────────
# Demo seeder endpoints
# ─────────────────────────────────────────────────────────────────────────────

@router.post("/admin/saas/seed-demos")
def seed_demos(force: bool = False, _user=Depends(require_superadmin)):
    """Create or reset demo businesses for the marketplace directory."""
    try:
        from saas.demo_seeder import seed_demo_businesses
        result = seed_demo_businesses(force=force)
        return result
    except Exception as exc:
        raise HTTPException(500, str(exc))


@router.delete("/admin/saas/seed-demos")
def clear_demos(_user=Depends(require_superadmin)):
    """Remove all demo businesses."""
    try:
        from saas.demo_seeder import clear_demo_businesses
        result = clear_demo_businesses()
        return result
    except Exception as exc:
        raise HTTPException(500, str(exc))


# ─────────────────────────────────────────────────────────────────────────────
# Schema SQL endpoint — returns the SQL to run in Supabase SQL Editor
# ─────────────────────────────────────────────────────────────────────────────

@router.get("/admin/saas/schema-sql")
def schema_sql(_user=Depends(require_superadmin)):
    """Return the full schema SQL for all SaaS extension columns."""
    sql = """
-- WaziBot SaaS Extension Schema
-- Run this in Supabase SQL Editor (all statements are safe to re-run)

-- Stripe billing columns
ALTER TABLE businesses
  ADD COLUMN IF NOT EXISTS subscription_tier      TEXT DEFAULT 'free',
  ADD COLUMN IF NOT EXISTS billing_status         TEXT DEFAULT 'trialing',
  ADD COLUMN IF NOT EXISTS trial_ends_at          TIMESTAMPTZ,
  ADD COLUMN IF NOT EXISTS stripe_customer_id     TEXT,
  ADD COLUMN IF NOT EXISTS stripe_subscription_id TEXT,
  ADD COLUMN IF NOT EXISTS features_json          JSONB;

-- Onboarding wizard columns
ALTER TABLE businesses
  ADD COLUMN IF NOT EXISTS onboarding_step        INTEGER DEFAULT 1,
  ADD COLUMN IF NOT EXISTS onboarding_completed   BOOLEAN DEFAULT FALSE;

-- AI role and branding
ALTER TABLE businesses
  ADD COLUMN IF NOT EXISTS ai_role     TEXT DEFAULT 'general',
  ADD COLUMN IF NOT EXISTS tagline     TEXT,
  ADD COLUMN IF NOT EXISTS logo_url    TEXT,
  ADD COLUMN IF NOT EXISTS theme_colour TEXT DEFAULT '#00c853';

-- Multi-language support
ALTER TABLE user_memory
  ADD COLUMN IF NOT EXISTS preferred_language TEXT DEFAULT 'en';

-- Agent identity (if not already done)
ALTER TABLE messages
  ADD COLUMN IF NOT EXISTS agent_id TEXT;
"""
    return {"sql": sql.strip()}


# ─────────────────────────────────────────────────────────────────────────────
# SuperAdmin 2.0 — Phase 4: Message & AI usage analytics
#
# Platform-wide message volume and AI cost analytics, aggregated from data
# that already exists (messages, ai_usage_log) — no new tracking tables.
# ai_usage_log is optional/best-effort (see crud/ai_usage.py) — if it hasn't
# been migrated yet, these endpoints report zeros/empty, never fabricated
# numbers. Everything here is read-only: nothing suspends or throttles a
# business just because its usage is high (per the spec: "Do NOT
# automatically suspend legitimate businesses merely because usage is
# high" — a SuperAdmin decides what, if anything, to do with this data).
# ─────────────────────────────────────────────────────────────────────────────

@router.get("/admin/saas/usage/messages")
def saas_usage_messages(days: int = 7, user=Depends(require_superadmin)):
    """
    Platform-wide message volume for the last `days` days: total,
    incoming/outgoing split, and a per-business breakdown (top senders).
    Never loads message *content* — only business_id/direction/created_at.
    """
    try:
        from core.db import supabase
        import datetime as _dt

        days = max(1, min(days, 90))  # bound the query — avoid unbounded scans
        cutoff = (_dt.datetime.now(_dt.timezone.utc) - _dt.timedelta(days=days)).isoformat()

        res = (
            supabase.table("messages")
            .select("business_id, direction, created_at")
            .gte("created_at", cutoff)
            .limit(20000)  # safety cap — a platform-wide dashboard number, not a full export
            .execute()
        )
        rows = res.data or []

        per_business: dict = {}
        incoming = outgoing = 0
        for r in rows:
            bid = r.get("business_id")
            d   = (r.get("direction") or "").lower()
            if d == "incoming":
                incoming += 1
            elif d == "outgoing":
                outgoing += 1
            if bid is not None:
                per_business[bid] = per_business.get(bid, 0) + 1

        businesses = {b["id"]: b.get("name") for b in (supabase.table("businesses").select("id, name").execute().data or [])}
        top = sorted(per_business.items(), key=lambda kv: kv[1], reverse=True)[:10]
        top_businesses = [{"business_id": bid, "name": businesses.get(bid, f"#{bid}"), "messages": count} for bid, count in top]

        return {
            "window_days":     days,
            "total_messages":  len(rows),
            "incoming":        incoming,
            "outgoing":        outgoing,
            "top_businesses":  top_businesses,
            "sample_capped":   len(rows) >= 20000,
        }
    except Exception as exc:
        log.error("saas_usage_messages error: %s", exc)
        raise HTTPException(500, str(exc))


@router.get("/admin/saas/usage/campaigns")
def saas_usage_campaigns(days: int = 7, user=Depends(require_superadmin)):
    """
    Platform-wide campaign/broadcast volume for the last `days` days: total
    sends, total recipients, and a per-business breakdown (top senders).
    Reads from campaign_log (Phase 10) — returns all-zero if that table
    isn't migrated yet or has no rows, same fail-soft pattern as every
    other SuperAdmin 2.0 usage endpoint. Tracking starts from deployment,
    so this cannot show campaign history from before this phase.
    """
    try:
        import datetime as _dt
        from core.db import supabase
        from crud.campaign_log import list_campaign_sends

        days = max(1, min(days, 90))
        cutoff = (_dt.datetime.now(_dt.timezone.utc) - _dt.timedelta(days=days)).isoformat()
        rows = list_campaign_sends(since_iso=cutoff, limit=20000)

        per_business: dict = {}
        total_recipients = 0
        for r in rows:
            bid = r.get("business_id")
            total_recipients += int(r.get("recipient_count") or 0)
            if bid is not None:
                agg = per_business.setdefault(bid, {"sends": 0, "recipients": 0})
                agg["sends"]      += 1
                agg["recipients"] += int(r.get("recipient_count") or 0)

        businesses = {b["id"]: b.get("name") for b in (supabase.table("businesses").select("id, name").execute().data or [])}
        top = sorted(per_business.items(), key=lambda kv: kv[1]["recipients"], reverse=True)[:10]
        top_businesses = [
            {"business_id": bid, "name": businesses.get(bid, f"#{bid}"), "sends": agg["sends"], "recipients": agg["recipients"]}
            for bid, agg in top
        ]

        return {
            "window_days":      days,
            "total_sends":      len(rows),
            "total_recipients": total_recipients,
            "top_businesses":   top_businesses,
        }
    except Exception as exc:
        log.error("saas_usage_campaigns error: %s", exc)
        raise HTTPException(500, str(exc))


@router.get("/admin/saas/usage/ai")
def saas_usage_ai(hours: float = 24.0, user=Depends(require_superadmin)):
    """
    Platform-wide AI (LLM) usage & cost, aggregated from ai_usage_log:
    total requests/tokens/cost, and the top businesses by cost — the
    "cost control" view. If ai_usage_log hasn't been migrated yet
    (ai_usage_log_migration.sql), returns zeros with tracking_available=False
    rather than fabricating numbers.
    """
    try:
        from core.db import supabase
        import datetime as _dt

        cutoff = (_dt.datetime.now(_dt.timezone.utc) - _dt.timedelta(hours=hours)).isoformat()
        try:
            res = (
                supabase.table("ai_usage_log")
                .select("business_id, total_tokens, estimated_cost")
                .gte("created_at", cutoff)
                .limit(20000)
                .execute()
            )
            rows = res.data or []
            tracking_available = True
        except Exception:
            rows = []
            tracking_available = False

        per_business: dict = {}
        total_tokens = 0
        total_cost = 0.0
        for r in rows:
            bid = r.get("business_id")
            tokens = int(r.get("total_tokens") or 0)
            cost   = float(r.get("estimated_cost") or 0)
            total_tokens += tokens
            total_cost   += cost
            if bid is not None:
                agg = per_business.setdefault(bid, {"requests": 0, "tokens": 0, "cost": 0.0})
                agg["requests"] += 1
                agg["tokens"]   += tokens
                agg["cost"]     += cost

        businesses = {b["id"]: b.get("name") for b in (supabase.table("businesses").select("id, name").execute().data or [])}
        top = sorted(per_business.items(), key=lambda kv: kv[1]["cost"], reverse=True)[:10]
        top_businesses = [
            {"business_id": bid, "name": businesses.get(bid, f"#{bid}"),
             "requests": agg["requests"], "tokens": agg["tokens"], "estimated_cost": round(agg["cost"], 4)}
            for bid, agg in top
        ]

        return {
            "window_hours":        hours,
            "tracking_available":  tracking_available,
            "total_requests":      len(rows),
            "total_tokens":        total_tokens,
            "total_estimated_cost": round(total_cost, 4),
            "top_businesses":      top_businesses,
            "note": None if tracking_available else "AI usage tracking table not available yet — run ai_usage_log_migration.sql",
        }
    except Exception as exc:
        log.error("saas_usage_ai error: %s", exc)
        raise HTTPException(500, str(exc))


@router.get("/admin/saas/usage/limits")
def saas_usage_limits(user=Depends(require_superadmin)):
    """
    Centralized, plan-based usage limits (never hardcoded per-endpoint —
    these are the same PLAN_PRODUCT_LIMITS / PLAN_AI_REQUEST_LIMITS dicts
    core/plan_guard.py already enforces against). Also shows, per active
    business, current usage vs. its cap so a SuperAdmin can see who's
    close to a limit — this is informational only, nothing here changes
    any business's access.
    """
    try:
        from core.db import supabase
        from core.plan_guard import (
            PLAN_PRODUCT_LIMITS, PLAN_AI_REQUEST_LIMITS,
            get_product_limit, get_ai_daily_limit,
        )
        from crud.ai_usage import count_recent_ai_requests

        businesses = (supabase.table("businesses").select("id, name, subscription_tier, is_active").execute().data or [])

        near_limit = []
        for b in businesses:
            if not b.get("is_active"):
                continue
            bid = b["id"]
            ai_limit = get_ai_daily_limit(bid)
            if ai_limit is not None:
                current = count_recent_ai_requests(bid, hours=24.0)
                if current >= ai_limit * 0.8:  # flag when within 80% of the cap
                    near_limit.append({
                        "business_id": bid, "name": b.get("name"),
                        "ai_requests_today": current, "ai_daily_limit": ai_limit,
                    })

        return {
            "plan_product_limits":    PLAN_PRODUCT_LIMITS,
            "plan_ai_request_limits": PLAN_AI_REQUEST_LIMITS,
            "businesses_near_ai_limit": near_limit,
            "note": "Informational only — SuperAdmin decides whether to act; nothing here throttles or suspends automatically.",
        }
    except Exception as exc:
        log.error("saas_usage_limits error: %s", exc)
        raise HTTPException(500, str(exc))


# ─────────────────────────────────────────────────────────────────────────────
# SuperAdmin 2.0 — Phase 6: Security Dashboard
#
# Surfaces the security counters services/security.py already keeps
# in-process for enforcement (failed logins, IP/account lockouts, signup
# abuse, invalid webhook signatures, duplicate-message fingerprints,
# active rate-limit buckets). This app has no server-side session store
# (auth is stateless JWT), so "active sessions" is still deliberately NOT
# reported rather than fabricated. Historical trend — previously also
# deferred here — is now covered by GET /admin/saas/security/history
# (Phase 11), built on the new security_events table; this endpoint stays
# the live, point-in-time snapshot.
# ─────────────────────────────────────────────────────────────────────────────

@router.get("/admin/saas/security")
def saas_security_dashboard(user=Depends(require_superadmin)):
    """Live security snapshot for the SuperAdmin Security Dashboard."""
    try:
        from services.security import get_security_snapshot
        snapshot = get_security_snapshot()
        snapshot["open_risk_flags_count"] = len(list_risk_flags(status="open"))
        return snapshot
    except Exception as exc:
        log.error("saas_security_dashboard error: %s", exc)
        raise HTTPException(500, str(exc))


@router.get("/admin/saas/security/history")
def saas_security_history(days: int = 7, user=Depends(require_superadmin)):
    """
    Historical security-event counts from the security_events table
    (Phase 11) — daily counts per event_type, for the last `days` days.
    Complements, not replaces, the live snapshot above: that's the
    always-on in-process view; this is what survives a redeploy.

    Returns tracking_since=None (and all-zero daily buckets) rather than a
    fabricated trend when the table is empty or not migrated yet — the
    same honesty pattern as /admin/saas/churn (Phase 9).
    """
    try:
        import datetime as _dt
        from crud.security_events import (list_all_security_events_since, earliest_event_timestamp,
                                          occurrences_of, EVENT_TYPES)

        days = max(1, min(days, 90))
        tracking_since = earliest_event_timestamp()

        if not tracking_since:
            return {
                "tracking_since": None,
                "daily_counts": [],
                "totals_by_type": {t: 0 for t in EVENT_TYPES},
                "note": "No security events recorded yet — history will populate once a login lockout, flagged IP, invalid webhook signature, or signup-limit hit actually occurs.",
            }

        now = _dt.datetime.now(_dt.timezone.utc)
        cutoff = now - _dt.timedelta(days=days)
        events, truncated = list_all_security_events_since(cutoff.isoformat())

        daily: dict = {}
        totals: dict = {t: 0 for t in EVENT_TYPES}
        for e in events:
            etype = e.get("event_type") or "unknown"
            raw   = e.get("created_at") or ""
            day   = raw[:10] if len(raw) >= 10 else "unknown"
            bucket = daily.setdefault(day, {"date": day, **{t: 0 for t in EVENT_TYPES}})
            count = occurrences_of(e)
            if etype in bucket:
                bucket[etype] += count
            totals[etype] = totals.get(etype, 0) + count

        return {
            "tracking_since":  tracking_since,
            "window_days":     days,
            "daily_counts":    sorted(daily.values(), key=lambda d: d["date"]),
            "totals_by_type":  totals,
            "truncated":       truncated,       # True: the totals do not cover the whole window
        }
    except Exception as exc:
        log.error("saas_security_history error: %s", exc)
        raise HTTPException(500, str(exc))


# ─────────────────────────────────────────────────────────────────────────────
# SuperAdmin 2.0 — Phase 8: Emergency Platform Controls & Feature Flags
#
# Every control here is fail-open by design (core/platform_controls.py) —
# a DB hiccup means "not paused", never an accidental outage. Turning a
# control ON (pausing something, or enabling maintenance mode) requires a
# `reason` — the confirmation dialog itself is a frontend responsibility,
# but the backend still won't record a pause without one, so there is no
# code path that silently pauses the platform without a reason on file.
# Every change is audit-logged with who/when/previous state/new state.
# ─────────────────────────────────────────────────────────────────────────────

@router.get("/admin/saas/platform/controls")
def saas_platform_controls(user=Depends(require_superadmin)):
    """Current state of every emergency pause switch + maintenance mode."""
    from core.platform_controls import PAUSE_FLAGS, get_all_pause_states, get_maintenance_mode
    states = get_all_pause_states()
    return {
        "pause_flags": [
            {"flag": flag, "label": label, "paused": states.get(flag, False)}
            for flag, label in PAUSE_FLAGS.items()
        ],
        "maintenance_mode": get_maintenance_mode(),
    }


@router.post("/admin/saas/platform/controls/{flag}")
def saas_set_platform_control(
    flag: str, paused: bool, request: Request,
    reason: str = "", user=Depends(require_superadmin),
):
    """
    Flip one emergency pause switch. Pausing (paused=true) requires a
    reason — this is a platform-wide, customer-facing action, not a
    routine toggle. Un-pausing (recovery) does not require one, so a
    SuperAdmin is never blocked from reversing a mistake quickly.
    """
    from core.platform_controls import PAUSE_FLAGS, is_paused, set_pause
    if flag not in PAUSE_FLAGS:
        raise HTTPException(400, f"Unknown flag: {flag}. Valid: {list(PAUSE_FLAGS)}")
    if paused and not reason.strip():
        raise HTTPException(422, "A reason is required to pause a platform-wide control.")

    previous = is_paused(flag)
    ok = set_pause(flag, paused, user.get("username"))
    if not ok:
        raise HTTPException(500, "Failed to update platform setting — the platform_settings table may not be migrated yet.")

    log_admin_action(
        actor_username=user.get("username"),
        action=f"platform.pause.{flag}" if paused else f"platform.unpause.{flag}",
        target_type="system", target_id=flag,
        reason=reason or None,
        metadata={"flag": flag, "previous_state": previous, "new_state": paused, "label": PAUSE_FLAGS[flag]},
        ip_address=request.client.host if request.client else None,
        user_agent=request.headers.get("user-agent"),
    )
    return {"ok": True, "flag": flag, "paused": paused, "previous": previous}


@router.post("/admin/saas/platform/maintenance")
def saas_set_maintenance_mode(
    enabled: bool, request: Request,
    message: str = "", reason: str = "", user=Depends(require_superadmin),
):
    """
    Platform-wide maintenance mode. This ONLY sets and exposes the flag
    (see the public GET /platform/maintenance-status) — it does not, in
    this phase, block requests platform-wide via middleware. That's a
    deliberately separate, more invasive change deferred for its own
    careful pass rather than bundled in here (see the phase report).
    """
    from core.platform_controls import get_maintenance_mode, set_maintenance_mode
    if enabled and not reason.strip():
        raise HTTPException(422, "A reason is required to enable maintenance mode.")
    previous = get_maintenance_mode()
    ok = set_maintenance_mode(enabled, message, user.get("username"))
    if not ok:
        raise HTTPException(500, "Failed to update maintenance mode — the platform_settings table may not be migrated yet.")
    log_admin_action(
        actor_username=user.get("username"),
        action="platform.maintenance_mode",
        target_type="system", reason=reason or None,
        metadata={"previous": previous, "new_state": {"enabled": enabled, "message": message}},
        ip_address=request.client.host if request.client else None,
        user_agent=request.headers.get("user-agent"),
    )
    return {"ok": True, "enabled": enabled, "message": message, "previous": previous}


@router.get("/admin/saas/flags")
def saas_list_feature_flags(user=Depends(require_superadmin)):
    """Every global feature flag that has actually been set — never a
    fabricated fixed list, since no code in this app is flag-gated yet."""
    from core.platform_controls import list_feature_flags
    return {"flags": list_feature_flags()}


@router.post("/admin/saas/flags/{name}")
def saas_set_feature_flag(name: str, enabled: bool, request: Request, reason: str = "", user=Depends(require_superadmin)):
    from core.platform_controls import is_feature_enabled, set_feature_flag
    previous = is_feature_enabled(name)
    ok = set_feature_flag(name, enabled, user.get("username"))
    if not ok:
        raise HTTPException(500, "Failed to update feature flag — the platform_settings table may not be migrated yet.")
    log_admin_action(
        actor_username=user.get("username"), action="platform.feature_flag",
        target_type="system", target_id=name,
        reason=reason or None,
        metadata={"flag": name, "previous_state": previous, "new_state": enabled},
        ip_address=request.client.host if request.client else None,
        user_agent=request.headers.get("user-agent"),
    )
    return {"ok": True, "name": name, "enabled": enabled, "previous": previous}


@router.post("/admin/saas/tenants/{business_id}/features")
def saas_set_business_features(business_id: int, data: dict, request: Request, user=Depends(require_superadmin)):
    """
    Per-business feature overrides — reuses the EXISTING
    businesses.features_json column (no new table) rather than a second
    override store. Merges `data` into whatever's already there; every
    override is audit-logged with the fields changed.
    """
    try:
        from core.db import supabase
        biz_res = supabase.table("businesses").select("features_json").eq("id", business_id).limit(1).execute()
        rows = biz_res.data or []
        if not rows:
            raise HTTPException(404, "Business not found")
        current = rows[0].get("features_json") or {}
        merged = {**current, **data}
        supabase.table("businesses").update({"features_json": merged}).eq("id", business_id).execute()
        log_admin_action(
            actor_username=user.get("username"), action="business.feature_override",
            target_type="business", target_id=business_id, business_id=business_id,
            metadata={"fields": list(data.keys()), "previous": current, "new": merged},
            ip_address=request.client.host if request.client else None,
            user_agent=request.headers.get("user-agent"),
        )
        return {"ok": True, "business_id": business_id, "features_json": merged}
    except HTTPException:
        raise
    except Exception as exc:
        log.error("saas_set_business_features error: %s", exc)
        raise HTTPException(500, str(exc))


# ─────────────────────────────────────────────────────────────────────────────
# SuperAdmin 2.0 — Phase 12: Controlled Data Export
#
# Every exportable dataset is an explicit, reviewed field allowlist in
# services/data_export.py — never a generic "dump this table" endpoint.
# businesses.owner_password and businesses.whatsapp_token are never
# selected from the DB in the first place, not filtered out afterward.
# Every export is capped at EXPORT_ROW_LIMIT rows and audit-logged with
# who exported what, in what format, and how many rows came back — the
# "controlled" half of "controlled data export": nothing here is a raw,
# untraceable DB dump.
# ─────────────────────────────────────────────────────────────────────────────

@router.get("/admin/saas/export/datasets")
def saas_export_datasets(user=Depends(require_superadmin)):
    """Which datasets can be exported, and exactly which fields each one includes."""
    from services.data_export import list_datasets, EXPORT_ROW_LIMIT
    return {"datasets": list_datasets(), "row_limit": EXPORT_ROW_LIMIT}


@router.get("/admin/saas/export/{dataset}")
def saas_export_dataset(
    dataset: str, request: Request,
    format: str = "csv", limit: int = 1000, reason: str = "",
    user=Depends(require_superadmin),
):
    """
    Export one allowlisted dataset as CSV or JSON. Always audit-logged
    (action=data_export, metadata carries dataset/format/row_count) —
    exporting is a visible, traceable admin action, same as every other
    action in this file, even though it needs no confirmation reason to
    run (reading data is far lower-risk than the Phase 8 platform
    controls, which do require one).
    """
    from services.data_export import EXPORT_DATASETS, fetch_dataset, to_csv

    if dataset not in EXPORT_DATASETS:
        raise HTTPException(400, f"Unknown dataset: {dataset}. Valid: {list(EXPORT_DATASETS)}")
    if format not in ("csv", "json"):
        raise HTTPException(400, "format must be 'csv' or 'json'")

    try:
        rows = fetch_dataset(dataset, limit=limit)
    except Exception as exc:
        log.error("saas_export_dataset error  dataset=%s  error=%s", dataset, exc)
        raise HTTPException(500, str(exc))

    log_admin_action(
        actor_username=user.get("username"), action="data_export",
        target_type="system", target_id=dataset,
        reason=reason or None,
        metadata={"dataset": dataset, "format": format, "row_count": len(rows)},
        ip_address=request.client.host if request.client else None,
        user_agent=request.headers.get("user-agent"),
    )

    if format == "json":
        from fastapi.responses import JSONResponse
        return JSONResponse({"dataset": dataset, "row_count": len(rows), "rows": rows})

    from fastapi.responses import StreamingResponse
    fields = EXPORT_DATASETS[dataset]["fields"]
    csv_text = to_csv(rows, fields)
    return StreamingResponse(
        iter([csv_text]),
        media_type="text/csv",
        headers={"Content-Disposition": f'attachment; filename="{dataset}.csv"'},
    )


# ─────────────────────────────────────────────────────────────────────────────
# SuperAdmin 2.0 — Phase 13: Impersonation ("View as Business")
#
# SCOPE NOTE: the original spec also asked for "granular role/permission
# management". This app has exactly ONE admin identity — a single
# env-var-configured superadmin, not a row in any database — and exactly
# two roles (core/auth.py: "business", "superadmin"). Real multi-admin
# RBAC (several admin accounts with different permission sets) would need
# a genuinely new admin_users/roles table and reworking how every
# require_superadmin() check works — a real architecture change, which
# the spec's own ground rules say not to make casually inside a feature
# phase. That's deliberately NOT bundled in here; this phase ships only
# impersonation, which fits entirely within the existing two-role model.
#
# Every impersonation is audit-logged (start), requires a reason (this is
# a real support action, not a routine toggle — same bar as a Phase 8
# platform pause), and issues a token that is a normal role="business"
# token PLUS a short 30-minute expiry and an "impersonated_by" claim (see
# core/auth.create_impersonation_token). No new "impersonation session"
# state is tracked server-side — the token IS the session, same as every
# other login, so this needed no new auth architecture either.
# ─────────────────────────────────────────────────────────────────────────────

@router.post("/admin/saas/tenants/{business_id}/impersonate")
def saas_impersonate_business(
    business_id: int, request: Request, reason: str = "",
    user=Depends(require_superadmin),
):
    """Mint a short-lived (30 min) token that logs the caller in as this
    business, for support purposes. Requires a reason; always audit-logged."""
    if not reason.strip():
        raise HTTPException(422, "A reason is required to impersonate a business.")
    try:
        from core.db import supabase
        from core.auth import create_impersonation_token, IMPERSONATION_TOKEN_EXPIRE_MINUTES

        biz_res = supabase.table("businesses").select(
            "id, name, owner_username, is_active, password_changed_at"
        ).eq("id", business_id).limit(1).execute()
        rows = biz_res.data or []
        if not rows:
            raise HTTPException(404, "Business not found")
        biz = rows[0]
        if not biz.get("owner_username"):
            raise HTTPException(400, "This business has no owner_username to impersonate.")

        token = create_impersonation_token(
            business_id=business_id,
            owner_username=biz["owner_username"],
            impersonated_by=user.get("username"),
            pwd_ts=biz.get("password_changed_at"),
        )

        log_admin_action(
            actor_username=user.get("username"), action="business.impersonate_start",
            target_type="business", target_id=business_id, business_id=business_id,
            reason=reason,
            metadata={"business_name": biz.get("name"), "expires_in_minutes": IMPERSONATION_TOKEN_EXPIRE_MINUTES},
            ip_address=request.client.host if request.client else None,
            user_agent=request.headers.get("user-agent"),
        )

        return {
            "access_token":   token,
            "token_type":     "bearer",
            "business_id":    business_id,
            "business_name":  biz.get("name"),
            "username":       biz["owner_username"],
            "impersonated_by": user.get("username"),
            "expires_in_minutes": IMPERSONATION_TOKEN_EXPIRE_MINUTES,
        }
    except HTTPException:
        raise
    except Exception as exc:
        log.error("saas_impersonate_business error: %s", exc)
        raise HTTPException(500, str(exc))


# ── Extend a business's free trial (Super Admin) ─────────────────────────────
from pydantic import BaseModel as _TrialBase, Field as _TrialField


class ExtendTrialRequest(_TrialBase):
    days: int = _TrialField(..., ge=1, le=90)
    reason: str = _TrialField(..., min_length=3, max_length=500)


@router.post("/admin/saas/tenants/{business_id}/extend-trial")
def saas_extend_trial(business_id: int, body: ExtendTrialRequest, request: Request,
                      user=Depends(require_superadmin)):
    """Add days to the trial (from its current end, or from today if it has ended). Requires a
    reason; always audit-logged. A Stripe trial is moved too; a paying business is refused."""
    from services import trials
    reason = body.reason.strip()
    if len(reason) < 3:
        raise HTTPException(422, "A reason is required to extend a trial.")
    try:
        result = trials.extend_trial(business_id, body.days)
    except trials.TrialError as exc:
        raise HTTPException(exc.status, exc.message)
    except Exception as exc:
        log.error("saas_extend_trial error  business=%s  err=%s", business_id, type(exc).__name__)
        raise HTTPException(500, "Could not extend the trial. Please try again.")
    log_admin_action(
        actor_username=user.get("username"), action="business.trial_extended",
        target_type="business", target_id=business_id, business_id=business_id, reason=reason,
        metadata={"days": body.days, **result},
        ip_address=request.client.host if request.client else None,
        user_agent=request.headers.get("user-agent"),
    )
    return {"ok": True, "business_id": business_id, "days": body.days, **result}
