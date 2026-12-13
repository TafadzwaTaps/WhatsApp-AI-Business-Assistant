"""
routes/expansion_routes.py — Business Expansion Endpoints
(Phases 1-9: bookings, calendar, trial, referrals, affiliates, marketing)

All routes are ADDITIVE — no existing endpoints modified.
"""

import logging
import math
from datetime import datetime, timezone
from typing import Optional

from fastapi import APIRouter, HTTPException, Depends, Query, Request
from pydantic import BaseModel, validator

import crud
from core.auth import require_business, require_not_impersonated, require_superadmin
from core.plan_guard import require_plan
from services.security import check as _rate_check
from core.tenant import require_business_id, scope

log = logging.getLogger(__name__)
router = APIRouter()


# ─────────────────────────────────────────────────────────────────────────────
# PHASE 1 — SERVICE BUSINESS MODE
# ─────────────────────────────────────────────────────────────────────────────

class ServiceModeUpdate(BaseModel):
    is_service_business: bool
    default_slot_mins:   int  = 60
    booking_lead_hrs:    int  = 1
    working_hours_start: str  = "08:00"
    working_hours_end:   str  = "17:00"


@router.patch("/me/service-mode")
def update_service_mode(data: ServiceModeUpdate, user=Depends(require_business)):
    """Enable or disable service/booking mode for this business."""
    bid = require_business_id(user)
    class _D:
        def dict(self, **_):
            return {
                "is_service_business": data.is_service_business,
                "default_slot_mins":   data.default_slot_mins,
                "booking_lead_hrs":    data.booking_lead_hrs,
                "working_hours_start": data.working_hours_start,
                "working_hours_end":   data.working_hours_end,
            }
    b = crud.update_business(bid, _D())
    if not b: raise HTTPException(500, "Update failed")
    return {
        "ok": True,
        "is_service_business": b.get("is_service_business"),
        "message": "Service mode enabled ✓" if data.is_service_business else "Service mode disabled",
    }


@router.get("/me/service-mode")
def get_service_mode(user=Depends(require_business)):
    """Return current service mode configuration."""
    b = crud.get_business_by_id(require_business_id(user))
    if not b: raise HTTPException(404, "Business not found")
    return {
        "is_service_business": bool(b.get("is_service_business", False)),
        "default_slot_mins":   b.get("default_slot_mins", 60),
        "booking_lead_hrs":    b.get("booking_lead_hrs", 1),
        "working_hours_start": b.get("working_hours_start", "08:00"),
        "working_hours_end":   b.get("working_hours_end", "17:00"),
    }


# ─────────────────────────────────────────────────────────────────────────────
# PHASES 2-3 — BOOKING MANAGEMENT
# ─────────────────────────────────────────────────────────────────────────────

class BookingCreate(BaseModel):
    customer_phone: str
    booking_date:   str   # YYYY-MM-DD
    start_time:     str   # HH:MM
    duration_hrs:   float = 1.0
    service_name:   str   = ""
    notes:          str   = ""
    # Additive — create_booking() has supported these since the booking-fix
    # pass, but this dashboard-facing model never exposed them, so a
    # manually-created booking always came back with a blank customer name/
    # price/payment_status even though the DB columns and service function
    # both already existed for them.
    customer_name:    Optional[str]   = None
    customer_email:   Optional[str]   = None
    price:             Optional[float] = None
    payment_status:    Optional[str]   = None

    @validator("booking_date")
    def date_valid(cls, v):
        try: datetime.strptime(v, "%Y-%m-%d")
        except: raise ValueError("booking_date must be YYYY-MM-DD")
        return v

    @validator("start_time")
    def time_valid(cls, v):
        parts = v.split(":")
        if len(parts) != 2: raise ValueError("start_time must be HH:MM")
        return v


@router.get("/bookings")
def list_bookings(
    upcoming_only: bool = True,
    date:          Optional[str] = None,   # filter by exact date YYYY-MM-DD (kept for backward compat)
    date_from:     Optional[str] = None,
    date_to:       Optional[str] = None,
    status:        Optional[str] = None,
    service:       Optional[str] = None,
    customer:      Optional[str] = None,
    payment_status: Optional[str] = None,
    user=Depends(require_business),
    _plan=Depends(require_plan("GROWTH")),
):
    """
    List all bookings for this business, with optional server-side filters.

    Bug fix: previously returned `[]` on ANY database error (a missing
    column, a missing table, a transient Supabase hiccup) with a 200 OK
    and no error field at all — completely indistinguishable in the
    dashboard from "this business genuinely has zero bookings". That was
    the actual root cause of bookings silently "not loading" with no
    console/network error visible anywhere. Now a real failure surfaces
    as a proper 500 with a clear message instead of a fake empty list.
    """
    from services.booking_service import get_bookings
    bookings, error = get_bookings(
        require_business_id(user), upcoming_only=upcoming_only,
        date_from=date_from, date_to=date_to, status=status,
        service=service, customer=customer, payment_status=payment_status,
    )
    if error is not None:
        raise HTTPException(500, "Could not load bookings. Please try again.")
    if date:
        bookings = [b for b in bookings if b.get("booking_date") == date]
    return {"count": len(bookings), "bookings": bookings}


@router.get("/bookings/export")
def export_bookings_csv(
    upcoming_only: bool = False,
    date_from:     Optional[str] = None,
    date_to:       Optional[str] = None,
    status:        Optional[str] = None,
    user=Depends(require_business),
    _plan=Depends(require_plan("GROWTH")),
):
    """CSV export of this business's own bookings only — tenant-scoped
    exactly like every other bookings endpoint (require_business supplies
    the business_id; nothing here accepts a caller-supplied business id)."""
    import csv, io
    from fastapi.responses import StreamingResponse
    from services.booking_service import get_bookings

    bookings, error = get_bookings(
        require_business_id(user), upcoming_only=upcoming_only,
        date_from=date_from, date_to=date_to, status=status,
    )
    if error is not None:
        raise HTTPException(500, "Could not export bookings. Please try again.")
    from services.security_events import emit
    emit("data_export", username=user.get("username"), business_id=require_business_id(user), rule="bookings_csv")

    buf = io.StringIO()
    fields = ["id", "booking_date", "start_time", "end_time", "duration_hrs",
              "service_name", "customer_name", "customer_phone", "customer_email",
              "status", "price", "payment_status", "notes", "created_at"]
    writer = csv.DictWriter(buf, fieldnames=fields, extrasaction="ignore")
    writer.writeheader()
    for b in bookings:
        writer.writerow(b)
    buf.seek(0)
    return StreamingResponse(
        iter([buf.getvalue()]),
        media_type="text/csv",
        headers={"Content-Disposition": "attachment; filename=bookings.csv"},
    )


@router.post("/bookings", status_code=201)
def create_booking_api(data: BookingCreate, request: Request, user=Depends(require_business), _plan=Depends(require_plan("GROWTH"))):
    """Manually create a booking from the dashboard."""
    _rate_check("booking", request)
    from services.booking_service import create_booking, check_availability
    bid = require_business_id(user)

    # Quick pre-check for a fast, friendly rejection in the common case —
    # NOT the actual safety mechanism. The real double-booking protection
    # is the atomic check-and-insert inside create_booking() itself
    # (create_booking_atomic Postgres function), which is immune to the
    # race condition this pre-check alone would have.
    avail = check_availability(bid, data.booking_date, data.start_time, data.duration_hrs)
    if not avail["available"]:
        raise HTTPException(409, "Sorry, that time was just booked. Please choose another available time.")

    booking = create_booking(
        business_id=bid, customer_phone=data.customer_phone,
        booking_date=data.booking_date, start_time=data.start_time,
        duration_hrs=data.duration_hrs, service_name=data.service_name,
        notes=data.notes,
        customer_name=data.customer_name, customer_email=data.customer_email,
        price=data.price, payment_status=data.payment_status,
    )
    if not booking:
        # create_booking() returns None both on a genuine DB error AND when
        # the atomic conflict check lost a race after the pre-check above
        # passed — either way, from the customer's perspective the honest
        # message is that the slot is no longer available.
        raise HTTPException(409, "Sorry, that time was just booked. Please choose another available time.")

    return {"ok": True, "booking": booking}


@router.patch("/bookings/{booking_id}/status")
def update_booking_status(
    booking_id: int,
    status:     str,
    user=Depends(require_business),
    _plan=Depends(require_plan("GROWTH")),
):
    """Update booking status: confirmed | completed | cancelled | rescheduled | no_show"""
    # Bug fix: "no_show" was missing from this whitelist even though the
    # dashboard's booking table has always had a "No-show" button that
    # sends exactly this value (see _bkSetStatus in dashboard.js) — every
    # click on it was rejected by this validation before reaching the DB.
    valid = {"confirmed", "completed", "cancelled", "rescheduled", "pending", "no_show"}
    if status not in valid:
        raise HTTPException(400, f"status must be one of {valid}")
    try:
        from core.db import supabase
        res = (
            scope(supabase.table("bookings").update({"status": status}).eq("id", booking_id),
                  require_business_id(user))
            .execute()
        )
        if not res.data: raise HTTPException(404, "Booking not found")
        updated_booking = res.data[0]

        # Sync the linked order when a booking is cancelled or the customer
        # doesn't show up — previously the order stayed however it was
        # (e.g. "confirmed"/"paid"), so cancelling in Bookings had no effect
        # on the Orders page or the revenue total, which still counted a
        # cancelled/no-show appointment as if it had actually happened.
        # order_id is only present on bookings created after this fix
        # (see migration_booking_order_link.sql) — older bookings created
        # before the migration simply have nothing to sync, which is a
        # known, honest limitation rather than a silent failure.
        if status in ("cancelled", "no_show"):
            linked_order_id = updated_booking.get("order_id")
            if linked_order_id:
                try:
                    scope(supabase.table("orders").update({"status": "cancelled"}).eq("id", linked_order_id),
                          require_business_id(user)).execute()
                except Exception as exc_sync:
                    log.warning("update_booking_status: could not sync linked order=%s: %s",
                                linked_order_id, exc_sync)

        # Revenue/overview stats are cached for 60s — drop the cache so a
        # cancelled/no-show amount disappears from the Overview immediately.
        try:
            from crud.analytics import _cache_invalidate_business
            _cache_invalidate_business(require_business_id(user))
        except Exception as exc_cache:
            log.debug("booking update: stats cache invalidation failed: %s", exc_cache)

        return {"ok": True, "booking": updated_booking}
    except HTTPException: raise
    except Exception as exc:
        log.error("update_booking_status failed booking_id=%s: %s", booking_id, exc)
        raise HTTPException(500, "Internal server error")


@router.delete("/bookings/{booking_id}")
def cancel_booking_api(booking_id: int, user=Depends(require_business), _plan=Depends(require_plan("GROWTH"))):
    """Cancel a booking."""
    from services.booking_service import cancel_booking
    result = cancel_booking(booking_id, require_business_id(user))
    if not result: raise HTTPException(404, "Booking not found")
    try:
        from crud.analytics import _cache_invalidate_business
        _cache_invalidate_business(require_business_id(user))
    except Exception as exc_cache:
        log.debug("booking cancel: stats cache invalidation failed: %s", exc_cache)
    return {"ok": True, "cancelled": booking_id}


@router.post("/bookings/reminders/run")
async def run_booking_reminders(user=Depends(require_business), _plan=Depends(require_plan("GROWTH"))):
    """
    Send WhatsApp reminders for upcoming bookings.
    Call from Render cron or dashboard.
    Sends for bookings within next 24h (not already reminded).
    """
    # Phase 7: the actual send logic now lives in
    # services.booking_service.send_reminders_for_business() so this HTTP
    # endpoint and the automatic background scheduler
    # (attach_booking_reminder_scheduler, wired up in main.py) share one
    # implementation instead of two copies drifting apart.
    from services.booking_service import send_reminders_for_business
    bid = require_business_id(user)
    biz = crud.get_business_by_id(bid)
    if not biz: raise HTTPException(404, "Business not found")

    result = send_reminders_for_business(bid, biz)
    if not result.get("ok") and result.get("error") in ("No WhatsApp credentials",):
        return {"ok": False, "error": result["error"]}
    if not result.get("ok") and result.get("error") == "WhatsApp sender not initialised":
        raise HTTPException(503, result["error"])
    return {"ok": result.get("ok", False), "sent": result.get("sent", 0), "skipped": result.get("skipped", 0)}


@router.get("/bookings/availability")
def check_slot_availability(
    request: Request,
    booking_date: str  = Query(..., description="YYYY-MM-DD"),
    start_time:   str  = Query(..., description="HH:MM"),
    duration_hrs: float = 1.0,
    user=Depends(require_business),
    _plan=Depends(require_plan("GROWTH")),
):
    """Check if a slot is available."""
    _rate_check("booking", request)
    from services.booking_service import check_availability
    return check_availability(require_business_id(user), booking_date, start_time, duration_hrs)


# NOTE ON ROUTE ORDER: the three routes below use a `{booking_id}` path
# parameter and are deliberately placed AFTER every literal-path /bookings/*
# route above (export, availability, reminders/run) — FastAPI/Starlette
# matches routes in registration order, and `{booking_id}` (typed as int
# only via the Python parameter, not the path pattern itself) would
# otherwise greedily match a literal segment like "availability" or
# "export" before Starlette ever reached the real, more specific route,
# turning e.g. GET /bookings/availability into a 422 trying to parse
# "availability" as an int. Keep any FUTURE /bookings/<literal> route
# above this comment, not below it.

@router.get("/bookings/{booking_id}")
def get_booking_detail(
    booking_id: int,
    user=Depends(require_business),
    _plan=Depends(require_plan("GROWTH")),
):
    """Single-booking detail view — tenant-scoped (a business can never
    fetch another business's booking, even by guessing its id)."""
    from services.booking_service import get_booking_by_id
    booking = get_booking_by_id(booking_id, require_business_id(user))
    if not booking:
        raise HTTPException(404, "Booking not found")
    return {"ok": True, "booking": booking}


class BookingUpdate(BaseModel):
    customer_phone: Optional[str]   = None
    customer_name:  Optional[str]   = None
    customer_email: Optional[str]   = None
    service_name:   Optional[str]   = None
    booking_date:   Optional[str]   = None
    start_time:     Optional[str]   = None
    duration_hrs:   Optional[float] = None
    notes:          Optional[str]   = None
    price:          Optional[float] = None
    payment_status: Optional[str]   = None


@router.patch("/bookings/{booking_id}")
def update_booking_api(
    booking_id: int,
    data: BookingUpdate,
    user=Depends(require_business),
    _plan=Depends(require_plan("GROWTH")),
):
    """
    General booking edit — customer/service/date/time/duration/notes/
    price/payment_status. Distinct from PATCH /bookings/{id}/status
    (status-only, kept unchanged for backward compatibility) and from
    POST /bookings/{id}/reschedule (date/time only, marks status
    "rescheduled"). Re-validates availability if date/time/duration
    changes, excluding this booking's own current slot.
    """
    from services.booking_service import update_booking
    result = update_booking(booking_id, require_business_id(user), data.dict(exclude_unset=True))
    if not result.get("ok"):
        reason = result.get("reason", "Could not update booking")
        code = 404 if reason == "Booking not found" else 409
        raise HTTPException(code, reason)
    return result


class RescheduleRequest(BaseModel):
    new_date:     str
    new_time:     str
    duration_hrs: Optional[float] = None

    @validator("new_date")
    def date_valid(cls, v):
        try: datetime.strptime(v, "%Y-%m-%d")
        except: raise ValueError("new_date must be YYYY-MM-DD")
        return v


@router.post("/bookings/{booking_id}/reschedule")
def reschedule_booking_api(
    booking_id: int,
    data: RescheduleRequest,
    request: Request,
    user=Depends(require_business),
    _plan=Depends(require_plan("GROWTH")),
):
    """Move an existing booking to a new date/time. Rejects a conflicting
    slot rather than trusting the frontend's own availability display."""
    _rate_check("booking", request)
    from services.booking_service import get_booking_by_id, reschedule_booking

    existing = get_booking_by_id(booking_id, require_business_id(user))
    if not existing:
        raise HTTPException(404, "Booking not found")

    duration = data.duration_hrs or existing.get("duration_hrs") or 1.0
    updated = reschedule_booking(
        booking_id, require_business_id(user), data.new_date, data.new_time,
        duration_hrs=float(duration),
    )
    if not updated:
        raise HTTPException(409, "Sorry, that time is not available. Please choose another.")
    return {"ok": True, "booking": updated}


# ─────────────────────────────────────────────────────────────────────────────
# PHASE 4 — CALENDAR STATUS
# ─────────────────────────────────────────────────────────────────────────────

@router.get("/calendar/status")
def calendar_status(user=Depends(require_business)):
    """Return Google Calendar integration status."""
    from services.calendar_service import gcal_status
    return gcal_status()


# ─────────────────────────────────────────────────────────────────────────────
# PHASE 6 — TRIAL MANAGEMENT
# ─────────────────────────────────────────────────────────────────────────────

@router.get("/me/trial")
def get_trial(user=Depends(require_business)):
    """Return trial status for the current business."""
    from services.growth_service import get_trial_status
    biz = crud.get_business_by_id(user["business_id"])
    if not biz: raise HTTPException(404, "Business not found")
    return get_trial_status(biz)


@router.post("/me/trial/start")
def start_trial_endpoint(user=Depends(require_business)):
    """
    Initialise trial. Called automatically at signup.
    Safe to call multiple times — won't reset an existing trial.
    """
    from services.growth_service import start_trial
    return start_trial(user["business_id"])


@router.post("/admin/trials/reminders")
async def send_trial_reminders(_=Depends(require_superadmin)):
    """
    Send trial expiry reminders. Call from Render cron daily.
    Sends to businesses at 7d, 3d, 1d, and expired milestones.
    """
    from services.growth_service import get_trial_reminders_due
    due = get_trial_reminders_due()

    MESSAGES = {
        "7d":      "📬 Your WaziBot free trial has 7 days remaining! Reply UPGRADE to continue after your trial.",
        "3d":      "⚠️ 3 days left in your WaziBot trial. Upgrade now to keep your business running seamlessly.",
        "1d":      "🔴 Last day of your WaziBot trial! Upgrade today to avoid any interruption.",
        "expired": "⏰ Your WaziBot trial has expired. Upgrade to continue automating your WhatsApp business.",
    }

    sent = 0
    for row in due:
        phone = row.get("contact_phone", "").strip()
        tier  = row.get("reminder_tier", "")
        if not phone or tier not in MESSAGES: continue
        msg = MESSAGES[tier]
        # Best effort — no hard fail
        try:
            import os
            from services.whatsapp_service import send_message
            send_message(phone, msg)
            sent += 1
        except Exception as exc:
            log.warning("trial reminder send failed: %s", exc)

    return {"ok": True, "due": len(due), "sent": sent}


# ─────────────────────────────────────────────────────────────────────────────
# PHASES 7-9 — REFERRAL, AFFILIATE, COMMISSIONS
# ─────────────────────────────────────────────────────────────────────────────

@router.get("/me/referral")
def get_referral(user=Depends(require_business)):
    """Get referral code, link, and stats for this business."""
    from services.growth_service import get_referral_stats
    return get_referral_stats(user["business_id"])


@router.get("/me/referral/qr")
def get_referral_qr(user=Depends(require_business)):
    """
    Branded, downloadable QR code encoding this business's own referral
    link — for sharing on social media/flyers to help drive signups (and
    therefore their referral count), same authenticated-endpoint pattern
    as /marketing/qr.
    """
    from services.growth_service import get_referral_stats
    from services.marketing_service import generate_referral_qr_png
    from fastapi.responses import Response

    stats = get_referral_stats(user["business_id"])
    code  = stats.get("referral_code", "")
    link  = stats.get("referral_link", "")
    if not code or not link:
        raise HTTPException(404, "Referral code not available yet")

    try:
        png_bytes = generate_referral_qr_png(code, link)
    except ImportError as exc:
        log.error("referral QR generation unavailable: %s", exc)
        raise HTTPException(500, "Internal server error")

    return Response(content=png_bytes, media_type="image/png")


# ── Referral credit withdrawal ────────────────────────────────────────────────

class WithdrawRequest(BaseModel):
    paypal_email:  str
    amount:        float  # must be >= 5.00

@router.get("/me/referral/balance")
def get_referral_balance(user=Depends(require_business)):
    """Return current referral credit balance for this business."""
    from services.growth_service import get_referral_stats
    stats = get_referral_stats(user["business_id"])
    return {
        "available_balance":   stats.get("available_balance", 0.0),
        "pending_balance":     stats.get("pending_balance",   0.0),
        "total_withdrawn":     stats.get("total_withdrawn",   0.0),
        "can_withdraw":        stats.get("can_withdraw",      False),
        "min_withdrawal":      5.00,
        "credit_per_referral": 0.20,
    }


_CLAIM_BATCH = 200      # ids per UPDATE, to keep the request URL short


def _cents(value) -> int:
    return int(round(float(value or 0) * 100))


def _release_credits(supabase, bid: int, ids: list) -> None:
    """Return credits this request claimed. A failure leaves them claimed (never paid twice)."""
    try:
        for i in range(0, len(ids), _CLAIM_BATCH):
            supabase.table("referral_credits").update(
                {"status": "available", "withdrawn_at": None}
            ).eq("business_id", bid).eq("status", "withdrawn").in_("id", ids[i:i + _CLAIM_BATCH]).execute()
    except Exception as exc:
        log.error("referral withdrawal: could not release credits  business=%s  ids=%s  error=%s",
                  bid, ids, type(exc).__name__)


def _claim_credits(supabase, bid: int, amount_cents: int, now: str) -> list:
    """Security audit F-19: move enough 'available' credits to 'withdrawn' before any payout
    request exists. The UPDATE only matches rows that are still available, so two concurrent
    requests can never claim the same credit. Raises 409 if another request got there first."""
    rows = (
        supabase.table("referral_credits")
        .select("id, amount")
        .eq("business_id", bid)
        .eq("status", "available")
        .order("created_at", desc=False)
        .execute()
    ).data or []
    wanted, covered = [], 0
    for credit in rows:                      # whole credits, oldest first; integer cents
        if covered >= amount_cents:
            break
        wanted.append(credit["id"])
        covered += _cents(credit.get("amount"))

    claimed: list = []
    if covered >= amount_cents:
        try:
            for i in range(0, len(wanted), _CLAIM_BATCH):
                res = supabase.table("referral_credits").update(
                    {"status": "withdrawn", "withdrawn_at": now}
                ).eq("business_id", bid).eq("status", "available").in_("id", wanted[i:i + _CLAIM_BATCH]).execute()
                claimed += [r["id"] for r in (res.data or [])]
        except Exception:
            _release_credits(supabase, bid, claimed)
            raise
        if len(claimed) == len(wanted):
            return claimed
    _release_credits(supabase, bid, claimed)
    raise HTTPException(409, "Your balance changed while processing this request. "
                             "Check your balance and payout requests before trying again.")


def _withdrawal_exists(supabase, bid: int, requested_at: str) -> Optional[bool]:
    """Did the insert commit even though the call failed? None means it cannot be told."""
    try:
        res = (supabase.table("referral_withdrawals").select("id")
               .eq("business_id", bid).eq("requested_at", requested_at).limit(1).execute())
        return bool(res.data)
    except Exception as exc:
        log.error("referral withdrawal: state unknown, credits kept claimed for manual review  "
                  "business=%s  requested_at=%s  error=%s", bid, requested_at, type(exc).__name__)
        return None


@router.post("/me/referral/withdraw")
def request_referral_withdrawal(body: WithdrawRequest, user=Depends(require_not_impersonated)):
    """
    Request a PayPal payout of referral credits.
    Rules:
      - Minimum withdrawal: $5.00
      - Only available credits (not pending) can be withdrawn
      - Payouts are processed manually within 3-5 business days
    """
    from core.db import supabase
    from services.growth_service import get_referral_stats

    bid = user["business_id"]

    # Validate email
    if not body.paypal_email or "@" not in body.paypal_email:
        raise HTTPException(400, "Valid PayPal email required")

    # Validate amount
    if not math.isfinite(body.amount):
        raise HTTPException(400, "Enter a valid amount")
    amount_cents = _cents(body.amount)
    if amount_cents < 500:
        raise HTTPException(400, f"Minimum withdrawal is $5.00. You requested ${body.amount:.2f}.")

    # Check available balance
    stats = get_referral_stats(bid)
    available = stats.get("available_balance", 0.0)

    if available < 5.00:
        raise HTTPException(400,
            f"Insufficient balance. Available: ${available:.2f}. Minimum: $5.00. "
            f"Keep referring to build your balance — each referral earns you $0.20.")

    if amount_cents > _cents(available):
        raise HTTPException(400,
            f"Requested ${body.amount:.2f} exceeds available balance of ${available:.2f}.")

    try:
        from datetime import datetime, timezone as tz
        now = datetime.now(tz.utc).isoformat()

        # Claim the credits first, then record the payout request
        claimed = _claim_credits(supabase, bid, amount_cents, now)
        try:
            supabase.table("referral_withdrawals").insert({
                "business_id":  bid,
                "amount":       amount_cents / 100,
                "paypal_email": body.paypal_email.strip().lower(),
                "status":       "pending",
                "requested_at": now,
                "admin_note":   None,
            }).execute()
        except Exception:
            recorded = _withdrawal_exists(supabase, bid, now)
            if recorded is False:
                _release_credits(supabase, bid, claimed)
            if not recorded:        # unknown: keep the credits claimed so they cannot be paid twice
                raise

        log.info("Withdrawal requested  business=%s  amount=%.2f", bid, amount_cents / 100)

        return {
            "ok":           True,
            "amount":       round(body.amount, 2),
            "paypal_email": body.paypal_email.strip().lower(),
            "status":       "pending",
            "message":      f"Withdrawal of ${body.amount:.2f} requested. "
                            f"We'll send it to {body.paypal_email} within 3-5 business days.",
        }
    except HTTPException:
        raise
    except Exception as exc:
        log.error("referral withdrawal error  business=%s  error=%s", bid, exc)
        raise HTTPException(500, "Failed to process withdrawal request. Please try again.")


@router.post("/affiliates", status_code=201)
def create_affiliate_endpoint(
    name:           str,
    email:          str,
    affiliate_type: str   = "creator",
    commission_pct: float = 15.0,
    _=Depends(require_superadmin),
):
    """Register a new affiliate (creator, coach, consultant, influencer)."""
    from services.growth_service import create_affiliate
    aff = create_affiliate(name, email, affiliate_type, commission_pct)
    if not aff: raise HTTPException(500, "Failed to create affiliate")
    return {"ok": True, "affiliate": aff}


@router.get("/affiliates/{affiliate_id}/stats")
def affiliate_stats(affiliate_id: int, _=Depends(require_superadmin)):
    """Return performance stats for an affiliate."""
    from services.growth_service import get_affiliate_stats
    return get_affiliate_stats(affiliate_id)


@router.patch("/admin/commissions/{commission_id}")
def update_commission(
    commission_id: int,
    status:        str,
    _=Depends(require_superadmin),
):
    """Approve or mark as paid a commission."""
    from services.growth_service import update_commission_status
    result = update_commission_status(commission_id, status)
    if not result: raise HTTPException(404, f"Commission {commission_id} not found")
    return {"ok": True, "commission": result}


# ─────────────────────────────────────────────────────────────────────────────
# PHASES 10-11 — MARKETING CONTENT
# ─────────────────────────────────────────────────────────────────────────────

@router.get("/marketing/copy")
def get_marketing_copy(
    business_type: str = "general",
    tone:          str = "friendly",
    user=Depends(require_business),
):
    """Get all marketing copy variations for this business type."""
    from services.marketing_service import get_all_copy_variations
    from services.growth_service    import get_referral_stats

    bid      = user["business_id"]
    biz      = crud.get_business_by_id(bid)
    biz_name = biz.get("name", "") if biz else ""
    category = (biz.get("category") or business_type).lower()

    try:
        ref = get_referral_stats(bid)
        referral_code = ref.get("referral_code", "")
        referral_link = ref.get("referral_link", "")
    except Exception:
        referral_code, referral_link = "", ""

    return get_all_copy_variations(
        business_type=category,
        referral_code=referral_code,
        referral_link=referral_link,
        business_name=biz_name,
    )


@router.get("/marketing/launch")
def get_launch_copy(user=Depends(require_business)):
    """Get a launch announcement message for the business to send to their customers."""
    from services.marketing_service import generate_launch_copy
    biz      = crud.get_business_by_id(user["business_id"])
    biz_name = biz.get("name", "Our Business") if biz else "Our Business"
    category = (biz.get("category") or "general").lower() if biz else "general"
    return generate_launch_copy(biz_name, category)


@router.get("/marketing/referral-message")
def get_referral_message(user=Depends(require_business)):
    """Get a ready-to-share referral message for the business owner."""
    from services.marketing_service import generate_referral_copy
    from services.growth_service    import get_referral_stats

    bid   = user["business_id"]
    biz   = crud.get_business_by_id(bid)
    biz_name = biz.get("name", "") if biz else ""
    ref  = get_referral_stats(bid)
    return generate_referral_copy(
        referral_code=ref.get("referral_code", ""),
        referral_link=ref.get("referral_link", ""),
        business_name=biz_name,
    )
