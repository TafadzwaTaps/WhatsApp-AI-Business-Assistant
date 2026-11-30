"""
routes/admin_routes.py — Superadmin, debug, order lifecycle, and platform endpoints.

Routes: /debug/*, /admin/*, /orders/{id}/lifecycle, /orders/{id}/approve-payment,
        /orders/{id}/reject-proof, /orders/{id}/cancel, /orders/{id}/refund,
        /orders/{id}/status, /platform/*
"""

import os
from core.wa_version import graph_url
import logging
from typing import Optional

from fastapi import APIRouter, Request, HTTPException, Depends
from pydantic import BaseModel, Field

import crud
from core.auth import (
    require_superadmin, require_business, require_not_impersonated, get_current_user,
)
from core.crypto import TokenDecryptionError
from crud.admin_audit import log_admin_action
from services.order_money import order_amount_text as _order_amount
from workflows.order_lifecycle import (
    update_order_status_supabase, get_order,
    format_order_status, get_progress_bar, next_order_stage,
)

log = logging.getLogger("wazibot")
router = APIRouter()

# Runtime config — injected by main.py
send_whatsapp        = None
WHATSAPP_APP_SECRET  = ""
SHARED_PHONE_NUMBER_ID = ""


# ── Debug endpoints ───────────────────────────────────────────────────────────

def _audit_debug_use(request: Request, user=Depends(require_superadmin)):
    from services.security import get_client_ip
    log_admin_action(
        actor_username=user.get("username"), action="debug.access", target_type="system",
        metadata={"path": request.url.path}, ip_address=get_client_ip(request),
        user_agent=request.headers.get("user-agent"),
    )


_AUDITED = [Depends(_audit_debug_use)]


@router.get("/debug/env", dependencies=_AUDITED)
def debug_env(user=Depends(require_superadmin)):
    fernet_key = os.getenv("FERNET_KEY", "")
    secret_key = os.getenv("SECRET_KEY", "")
    supa_url   = os.getenv("SUPABASE_URL", "")
    supa_key   = os.getenv("SUPABASE_KEY", "")
    return {
        "FERNET_KEY":   "✅ set" if fernet_key else "❌ NOT SET",
        "SECRET_KEY":   "✅ set" if secret_key else "❌ NOT SET",
        "SUPABASE_URL": "✅ set" if supa_url else "❌ NOT SET",
        "SUPABASE_KEY": "✅ set" if supa_key else "❌ NOT SET",
        "VERIFY_TOKEN": "✅ set" if os.getenv("VERIFY_TOKEN") else "⚠ using default",
    }


@router.get("/debug/security", dependencies=_AUDITED)
def debug_security(user=Depends(require_superadmin)):
    return {
        "webhook_signature_verification": "enabled" if WHATSAPP_APP_SECRET else "DISABLED - WHATSAPP_APP_SECRET not set: webhooks are rejected (fail closed) unless ALLOW_UNSIGNED_WEBHOOKS=1 (dev only)",
        "rate_limiting":   "enabled",
        "security_headers": "enabled",
        "password_policy": "min 8 chars, letter+digit required",
        "note": "Set WHATSAPP_APP_SECRET in Render env vars to enable webhook signature verification",
    }


@router.get("/debug/supabase", dependencies=_AUDITED)
def debug_supabase(user=Depends(require_superadmin)):
    import re
    url = os.getenv("SUPABASE_URL", "").strip()
    key = os.getenv("SUPABASE_KEY", "").strip()
    issues = []
    if not url: issues.append("SUPABASE_URL is not set")
    elif "xxxx" in url.lower(): issues.append(f"SUPABASE_URL has placeholder: {url!r}")
    elif not url.startswith("https://"): issues.append(f"SUPABASE_URL must start with https://")
    elif not re.search(r"https://[a-z0-9]+\.supabase\.co", url.rstrip("/")): issues.append(f"SUPABASE_URL format invalid")
    if not key: issues.append("SUPABASE_KEY is not set")
    elif not key.startswith("eyJ"): issues.append(f"SUPABASE_KEY doesn't look like a JWT")
    if issues:
        return {"ok": False, "issues": issues,
                "action": "Fix in Render → Environment, then redeploy."}
    try:
        from core.db import supabase as _sb
        res = _sb.table("businesses").select("id").limit(1).execute()
        return {"ok": True, "message": "Supabase connection working ✅",
                "url": url[:50] + "…", "rows": len(res.data)}
    except Exception as exc:
        log.error("debug_supabase: connection check failed: %s", exc)
        return {"ok": False, "error": "Supabase connection check failed (see server logs)", "url": url[:50] + "…",
                "action": "Check Supabase project is active at https://supabase.com/dashboard"}


@router.get("/debug/verify-deploy", dependencies=_AUDITED)
def debug_verify_deploy(user=Depends(require_superadmin)):
    """
    Returns the ACTUAL running source code of functions that have repeatedly
    failed to deploy correctly. Use this immediately after any Render deploy
    to confirm the new code is live — no need to wait for a WhatsApp test.

    Look for:
      - build_business_picker: should contain (biz.get("category") or "")
      - get_active_businesses: should contain "currency_symbol" in the select
    """
    import inspect
    result = {}

    try:
        from services.tenant_router import build_business_picker
        src = inspect.getsource(build_business_picker)
        result["build_business_picker"] = {
            "source": src,
            "has_null_safe_category_fix": '(biz.get("category") or "")' in src,
        }
    except Exception as exc:
        log.error("debug_verify_deploy: build_business_picker: %s", exc)
        result["build_business_picker"] = {"error": "inspection failed (see server logs)"}

    try:
        import crud
        src = inspect.getsource(crud.get_active_businesses)
        result["get_active_businesses"] = {
            "source": src,
            "has_currency_symbol_fix": "currency_symbol" in src,
        }
    except Exception as exc:
        log.error("debug_verify_deploy: get_active_businesses: %s", exc)
        result["get_active_businesses"] = {"error": "inspection failed (see server logs)"}

    # File modification timestamps — helps spot stale builds
    try:
        import os
        tr_path = inspect.getsourcefile(build_business_picker) if "build_business_picker" in dir() else None
        result["file_info"] = {}
        for name, mod in [("tenant_router", "services.tenant_router"), ("crud", "crud")]:
            try:
                m = __import__(mod, fromlist=[""])
                fpath = inspect.getsourcefile(m)
                result["file_info"][name] = {
                    "path": fpath,
                    "modified": os.path.getmtime(fpath) if fpath else None,
                }
            except Exception as e:
                log.error("debug_verify_deploy: file_info %s: %s", name, e)
                result["file_info"][name] = {"error": "inspection failed (see server logs)"}
    except Exception as _swallowed_exc:
        from core.safelog import swallow as _swallow; _swallow(__name__, _swallowed_exc)

    return result


@router.get("/debug/token", dependencies=_AUDITED)
def debug_token(user=Depends(require_superadmin)):
    from core.crypto import encrypt_token, decrypt_token
    from fastapi.responses import JSONResponse
    test = "wazibot-test-12345"
    try:
        ct = encrypt_token(test)
        pt = decrypt_token(ct)
        ok = pt == test
        return {"ok": ok, "ciphertext_prefix": "set" if ct else "unset",
                "round_trip": "✅ PASS" if ok else "❌ FAIL"}
    except Exception as exc:
        log.error("debug_token: encrypt/decrypt round trip failed: %s", exc)
        return JSONResponse(status_code=500, content={"ok": False, "error": "Token encryption check failed (see server logs)"})


@router.get("/debug/webhook")
def debug_webhook(request: Request, user=Depends(require_business)):
    import requests as http_requests
    from services.security import rate_limit as _rl     # Phase 4: it makes an outbound Graph API call
    bid      = user["business_id"]
    _rl("debug_webhook", request, 6, 60, key_suffix=str(bid))
    business = crud.get_business_by_id(bid)
    if not business:
        return {"ok": False, "step": 1, "error": "Business not found"}
    steps = {
        "business_id": bid, "business_name": business.get("name"),
        "whatsapp_phone_id": business.get("whatsapp_phone_id"),
        "has_phone_id": bool(business.get("whatsapp_phone_id")),
        "has_token_stored": bool(business.get("whatsapp_token")),
    }
    token = ""
    try:
        token = crud.get_decrypted_token(business)
        steps["token_decrypts"] = bool(token)
        steps["token_tail"]     = "set" if token else "empty"
    except Exception as exc:
        steps["token_decrypts"] = False
        log.error("debug_webhook: token decrypt failed biz=%s: %s", bid, exc)
        steps["token_error"]    = "Token could not be decrypted (see server logs)"
    try:
        products = crud.get_products(bid)
        steps["products_count"] = len(products)
    except Exception as exc:
        steps["products_count"] = 0
        log.error("debug_webhook: products fetch failed biz=%s: %s", bid, exc)
        steps["products_error"] = "Products could not be loaded (see server logs)"
    if token and business.get("whatsapp_phone_id"):
        try:
            resp = http_requests.get(
                graph_url(f"{business['whatsapp_phone_id']}"),
                headers={"Authorization": f"Bearer {token}"}, timeout=5,
            )
            steps["whatsapp_api_status"] = resp.status_code
            steps["whatsapp_api_ok"]     = resp.status_code == 200
        except Exception as exc:
            steps["whatsapp_api_ok"]    = False
            log.error("debug_webhook: WhatsApp API check failed biz=%s: %s", bid, exc)
            steps["whatsapp_api_error"] = "WhatsApp API request failed (see server logs)"
    steps["overall"] = "✅ ALL GOOD" if all([
        steps["has_phone_id"], steps.get("token_decrypts"),
        steps.get("products_count", 0) > 0, steps.get("whatsapp_api_ok"),
    ]) else "❌ FIX ISSUES ABOVE"
    return steps


@router.get("/debug/schema", dependencies=_AUDITED)
def debug_schema(user=Depends(require_superadmin)):   # Phase 4: lists DB columns, clears a cache shared by all tenants
    from workflows.order_lifecycle import _get_orders_columns, _invalidate_column_cache
    _invalidate_column_cache()
    cols     = _get_orders_columns()
    optional = ["items", "payment_status", "payment_reference"]
    return {
        "all_columns":      sorted(cols),
        "optional_columns": {c: (c in cols) for c in optional},
        "migration_needed": not all(c in cols for c in optional),
        "action": "✅ Schema up to date" if all(c in cols for c in optional) else "⚠️ Run MIGRATION.sql",
    }


# ── Superadmin ────────────────────────────────────────────────────────────────

@router.get("/admin/businesses")
def list_businesses(_=Depends(require_superadmin)):
    return crud.get_all_businesses()


@router.patch("/admin/businesses/{business_id}")
def admin_update_business(business_id: int, data: dict, request: Request, _=Depends(require_superadmin)):
    class _D:
        def dict(self, **_): return data
    b = crud.update_business(business_id, _D())
    if not b: raise HTTPException(404, "Business not found")
    if "password_changed_at" in data or ("is_active" in data and data["is_active"] is not True):
        from services.containment import close_live_sessions
        close_live_sessions(business_id)
    log_admin_action(
        actor_username=_.get("username"), action="business.update",
        target_type="business", target_id=business_id, business_id=business_id,
        metadata={"fields": list(data.keys())},
        ip_address=request.client.host if request.client else None,
        user_agent=request.headers.get("user-agent"),
    )
    return b


@router.delete("/admin/businesses/{business_id}")
def admin_delete_business(business_id: int, request: Request, _=Depends(require_superadmin)):
    b = crud.delete_business(business_id)
    if not b: raise HTTPException(404, "Business not found")
    from services.containment import close_live_sessions
    close_live_sessions(business_id)
    log_admin_action(
        actor_username=_.get("username"), action="business.delete",
        target_type="business", target_id=business_id, business_id=business_id,
        metadata={"name": b.get("name")},
        ip_address=request.client.host if request.client else None,
        user_agent=request.headers.get("user-agent"),
    )
    return {"deleted": business_id}


@router.get("/admin/stats")
def admin_stats(_=Depends(require_superadmin)):
    return crud.get_admin_stats()


# ── Order lifecycle ───────────────────────────────────────────────────────────

_LIFECYCLE_MESSAGES = {
    "preparing": "👨‍🍳 *Your order is being prepared!*\n\n📦 Order: *{ref}*\n\nWe're working on it now. Estimated: *{eta}*\n\n_Ask *where is my order* any time to check progress. 😊_",
    "ready": "🎉 *Your order is ready!*\n\n📦 Order: *{ref}*\n\nReady for pickup or dispatch. 🙌",
    "out_for_delivery": "🛵 *Your order is on the way!*\n\n📦 Order: *{ref}*\n\n{eta}\n_Please be available to receive your order. 😊_",
    "delivered": "✅ *Order delivered!*\n\n📦 Order: *{ref}*\n\nThank you for ordering from *{biz}*! 🙏\n\n_Type *menu* to order again._",
    "completed": "✅ *Order completed!*\n\n📦 Order: *{ref}*\n\nThank you from *{biz}*! 🙏\n\n_Type *menu* to order again._",
}


class OrderLifecycleUpdate(BaseModel):
    order_id:          int
    status:            str
    message:           Optional[str] = None
    estimated_minutes: Optional[int] = None


@router.post("/orders/{order_id}/lifecycle")
async def push_lifecycle_update(
    order_id: int,
    data: OrderLifecycleUpdate,
    user=Depends(require_business),
):
    bid   = user["business_id"]
    order = get_order(order_id)
    if not order: raise HTTPException(404, f"Order {order_id} not found")
    if order.get("business_id") != bid: raise HTTPException(403, "Access denied")

    new_status = data.status.lower().strip()
    valid = {"preparing", "ready", "out_for_delivery", "delivered", "completed"}
    if new_status not in valid:
        raise HTTPException(422, f"Invalid status. Valid: {sorted(valid)}")
    if crud.payment_blocked(order):
        raise HTTPException(409, f"Order {order_id} is {order.get('status') or order.get('payment_status')}: "
                                 "it cannot be moved forward or marked as paid")

    # Moving an order through fulfilment never changes its payment state: "paid" comes only from a verified
    # payment (webhook / PayPal / Stripe) or an authorised manual confirmation (POST /orders/{id}/payment,
    # /payments/manual/confirm, /orders/{id}/approve-payment).

    # Store the REAL fulfilment state (preparing / ready / out_for_delivery / delivered / completed), the same as
    # PUT /orders/{id}/status does, so the dashboard, customer tracking and notifications all agree. An order that
    # has not been confirmed yet is confirmed first (exactly what the old flattening did), then moved on.
    try:
        try:
            update_order_status_supabase(order_id, new_status, business_id=bid)
        except ValueError:
            if str(order.get("status") or "pending") in ("pending", "awaiting_payment", "payment_review"):
                update_order_status_supabase(order_id, "confirmed", business_id=bid)
                update_order_status_supabase(order_id, new_status, business_id=bid)
            else:
                raise
    except Exception as exc: log.warning("lifecycle: db update failed: %s", exc)

    ref      = f"ORDER-{order_id}"
    biz_name = ""
    try:
        biz_row  = crud.get_business_by_id(bid)
        biz_name = biz_row.get("name", "") if biz_row else ""
    except Exception as _swallowed_exc: from core.safelog import swallow as _swallow; _swallow(__name__, _swallowed_exc)

    if data.message:
        customer_msg = data.message
    else:
        template = _LIFECYCLE_MESSAGES.get(new_status, "📦 Order *{ref}* status updated.")
        eta_text = f"*{data.estimated_minutes} minutes*" if data.estimated_minutes and new_status == "preparing" else ("*shortly*" if new_status == "preparing" else (f"Estimated: *{data.estimated_minutes} min* ⏱\n" if data.estimated_minutes else ""))
        customer_msg = template.format(ref=ref, biz=biz_name, eta=eta_text)

    phone     = order.get("customer_phone", "")
    notified  = False
    notif     = {"outcome": "skipped_no_phone", "reason": "no_phone", "notified": False}
    if phone:
        try:
            from services.order_notifications import notify_order_status
            notif = notify_order_status(order, new_status, source="lifecycle", text_override=customer_msg,
                                        sender=send_whatsapp)
            notified = bool(notif.get("notified"))
        except Exception as exc:
            log.error("admin order notify failed biz=%s: %s", bid, type(exc).__name__)

    if new_status in ("delivered", "completed") and phone:
        try:
            from services._ai_state import _set_survey_state
            _set_survey_state(phone, bid)
        except Exception as exc:
            log.warning("lifecycle: survey trigger failed: %s", exc)

    return {"ok": True, "order_id": order_id, "new_status": new_status,
            "customer_notified": notified, "notification": notif,
            "message_sent": customer_msg[:80] + "..." if len(customer_msg) > 80 else customer_msg}


class RestockItem(BaseModel):
    product_id: int
    qty: int = Field(ge=1, le=100000)


class OrderAdminAction(BaseModel):
    note: Optional[str] = None
    # Refunds only. A refund NEVER puts stock back by itself: the owner says the goods were
    # actually returned. restock=True returns every item that was deducted; restock_items
    # returns only the listed products (partial return). Cancellations always restore.
    restock: bool = False
    restock_items: Optional[list[RestockItem]] = None


async def _notify_customer_payment(order: dict, message: str) -> None:
    if not order: return
    biz_id = order.get("business_id")
    phone  = order.get("customer_phone", "")
    if not biz_id or not phone: return
    try:
        business = crud.get_business_by_id(biz_id)
        if not business: return
        token    = crud.get_decrypted_token(business)
        phone_id = business.get("whatsapp_phone_id")
        if token and phone_id:
            send_whatsapp(phone_id, token, phone, message)
    except Exception as exc:
        log.error("_notify_customer_payment error: %s", exc)


def _order_currency_sym(order: dict, bid: int) -> str:
    """Currency symbol for customer messages: the order's own, else the business's, else "$"."""
    sym = (order.get("currency_symbol") or "").strip()
    if not sym:
        try:
            sym = ((crud.get_business_by_id(bid) or {}).get("currency_symbol") or "").strip()
        except Exception:
            return "$"
    return sym or "$"


@router.post("/orders/{order_id}/approve-payment")
async def admin_approve_payment(order_id: int, data: OrderAdminAction, user=Depends(require_not_impersonated)):
    bid   = user["business_id"]
    order = get_order(order_id)
    if not order or order.get("business_id") != bid:
        raise HTTPException(404, f"Order {order_id} not found")
    if crud.payment_blocked(order):
        raise HTTPException(409, f"Order {order_id} is {order.get('status') or order.get('payment_status')} "
                                 "and cannot be marked as paid")

    crud.update_order_payment(order_id, bid, {"payment_status": "paid"})
    try: update_order_status_supabase(order_id, "confirmed", business_id=bid)
    except Exception as exc: log.warning("approve_payment: status update failed: %s", exc)

    ref   = f"ORDER-{order_id}"
    total = float(order.get("total_price") or 0)
    note_line = f"\n_Note: {data.note}_" if data.note else ""
    await _notify_customer_payment(order,
        f"✅ *Payment Confirmed!*\n\nYour payment for *{ref}* has been verified.\n\n"
        f"💰 Amount: {_order_amount(order, total)}\n📍 Status: *CONFIRMED*{note_line}\n\nWe're now preparing your order! 🙌"
    )
    phone = order.get("customer_phone", "")
    if phone and not order.get("fulfillment_method"):
        try:
            from services._ai_state import _set_awaiting_fulfillment, _get_state
            if _get_state(phone, bid) == "browsing":
                _set_awaiting_fulfillment(phone, bid, order_id=order_id, reference=ref)
                biz      = crud.get_business_by_id(bid)
                token    = crud.get_decrypted_token(biz) if biz else ""
                phone_id = biz.get("whatsapp_phone_id", "") if biz else ""
                if token and phone_id:
                    send_whatsapp(phone_id, token, phone,
                        f"🚚 *One more step!*\n\nHow would you like to receive *{ref}*?\n\n"
                        f"  1️⃣  *Delivery* — we bring it to you\n  2️⃣  *Pickup* — collect from us\n\n"
                        f"_Reply *1* or *delivery* / *2* or *pickup*_"
                    )
        except Exception as exc:
            log.warning("approve_payment: fulfillment trigger failed: %s", exc)

    return {"ok": True, "order_id": order_id, "status": "confirmed",
            "message": f"Payment for {ref} approved and customer notified."}


class OrderPaymentToggle(BaseModel):
    paid: bool
    # Marking paid is quiet by default (the owner may be recording a cash payment while standing next to the
    # customer). Set notify=True to also send the usual "Payment Confirmed" message.
    notify: bool = False


@router.post("/orders/{order_id}/payment")
async def set_order_payment_state(order_id: int, data: OrderPaymentToggle, user=Depends(require_not_impersonated)):
    """Dashboard "Mark as paid" / "Mark as unpaid" for one order of THIS business.

    paid=True : atomic once-only paid claim (same guard as every payment path), order moved forward when it was
                still waiting, customer memory refreshed. Cancelled/refunded orders are refused (409).
    paid=False: puts a paid order back to waiting for payment (awaiting_payment, or pending_cash for cash orders).
                Order status is not touched. Cancelled/refunded orders are refused (409).
    Both are idempotent."""
    bid   = user["business_id"]
    order = get_order(order_id)
    if not order or order.get("business_id") != bid:
        raise HTTPException(404, f"Order {order_id} not found")
    if crud.payment_blocked(order):
        raise HTTPException(409, f"Order {order_id} is {order.get('status') or order.get('payment_status')} "
                                 "and its payment cannot be changed")
    ref = f"ORDER-{order_id}"
    current = str(order.get("payment_status") or "").lower()
    is_paid = current in ("paid", "confirmed")

    if data.paid:
        if is_paid:
            return {"ok": True, "order_id": order_id, "payment_status": current, "changed": False}
        try:
            claimed = crud.claim_order_paid(order_id, bid, {"payment_reference": ref})
        except Exception:
            raise HTTPException(503, "Temporary error - please retry")
        if not claimed:                                   # lost a race: already paid, or closed in the meantime
            again = get_order(order_id) or order
            if crud.payment_blocked(again):
                raise HTTPException(409, f"Order {order_id} is {again.get('status')} and its payment cannot be changed")
            return {"ok": True, "order_id": order_id, "payment_status": "paid", "changed": False}
        if str(order.get("status") or "").lower() in ("pending", "awaiting_payment", "payment_review", "awaiting_confirmation"):
            try: update_order_status_supabase(order_id, "confirmed", business_id=bid)
            except Exception as exc: log.warning("mark paid: status update failed order=%s: %s", order_id, type(exc).__name__)
        phone = order.get("customer_phone", "")
        if phone:
            try:
                from workflows.order_lifecycle import _sync_user_memory_after_order
                _sync_user_memory_after_order(bid, phone)
            except Exception as exc:
                log.debug("mark paid: memory sync skipped: %s", type(exc).__name__)
        if data.notify:
            total = float(order.get("total_price") or 0)
            await _notify_customer_payment(order,
                f"\u2705 *Payment Confirmed!*\n\nYour payment for *{ref}* has been recorded.\n\n"
                f"\U0001F4B0 Amount: {_order_amount(order, total)}\n\nThank you! \U0001F64F")
        log.info("order payment marked PAID order=%s biz=%s notify=%s", order_id, bid, data.notify)
        return {"ok": True, "order_id": order_id, "payment_status": "paid", "changed": True}

    if not is_paid:
        return {"ok": True, "order_id": order_id, "payment_status": current or "pending", "changed": False}
    back_to = "pending_cash" if str(order.get("payment_method") or "").lower() == "cash" else "awaiting_payment"
    updated = crud.update_order_payment(order_id, bid, {"payment_status": back_to})
    if not updated:
        raise HTTPException(500, "Could not update the payment status")
    phone = order.get("customer_phone", "")
    if phone:
        try:
            from workflows.order_lifecycle import _sync_user_memory_after_order
            _sync_user_memory_after_order(bid, phone)
        except Exception as exc:
            log.debug("mark unpaid: memory sync skipped: %s", type(exc).__name__)
    log.info("order payment marked UNPAID order=%s biz=%s", order_id, bid)
    return {"ok": True, "order_id": order_id, "payment_status": back_to, "changed": True}


@router.post("/orders/{order_id}/reject-proof")
async def admin_reject_proof(order_id: int, data: OrderAdminAction, user=Depends(require_business)):
    bid   = user["business_id"]
    order = get_order(order_id)
    if not order or order.get("business_id") != bid:
        raise HTTPException(404, f"Order {order_id} not found")
    crud.update_order_payment(order_id, bid, {"payment_status": "awaiting_payment"})
    ref    = f"ORDER-{order_id}"
    reason = data.note or "The proof was unclear or did not match the order amount."
    await _notify_customer_payment(order,
        f"⚠️ *Payment Proof Not Accepted*\n\nWe could not verify your payment for *{ref}*.\n\n"
        f"Reason: _{reason}_\n\nPlease send a clearer screenshot or the correct transaction ID.\n"
        f"_Reply *paid* to submit new proof._"
    )
    return {"ok": True, "order_id": order_id, "message": "Proof rejected, customer notified."}


@router.post("/orders/{order_id}/cancel")
async def admin_cancel_order(order_id: int, data: OrderAdminAction, user=Depends(require_not_impersonated)):
    bid   = user["business_id"]
    order = get_order(order_id)
    if not order or order.get("business_id") != bid:
        raise HTTPException(404, f"Order {order_id} not found")
    try: _cancelled = update_order_status_supabase(order_id, "cancelled", business_id=bid)
    except Exception as exc:
        log.warning("admin_cancel_order: status update rejected order=%s: %s", order_id, exc)
        raise HTTPException(422, "Order cannot be cancelled from its current status")
    if not (_cancelled or {}).get("_transitioned", True):
        # Already cancelled (a repeat or a lost race): no second customer message. A stock
        # restore retry may have run (reported below); the ledger keeps it once-only.
        return {"ok": True, "order_id": order_id, "message": f"ORDER-{order_id} was already cancelled.",
                "stock": (_cancelled or {}).get("_stock_restore")}
    crud.update_order_payment(order_id, bid, {"payment_status": "cancelled"})
    ref    = f"ORDER-{order_id}"
    reason = data.note or "Your order has been cancelled."
    await _notify_customer_payment(order,
        f"❌ *Order Cancelled*\n\n*{ref}* has been cancelled.\n\n_{reason}_\n\nType *menu* to place a new order. 😊"
    )
    return {"ok": True, "order_id": order_id, "message": f"{ref} cancelled.",
            "stock": (_cancelled or {}).get("_stock_restore")}


@router.post("/orders/{order_id}/refund")
async def admin_refund_order(order_id: int, data: OrderAdminAction, user=Depends(require_not_impersonated)):
    bid   = user["business_id"]
    order = get_order(order_id)
    if not order or order.get("business_id") != bid:
        raise HTTPException(404, f"Order {order_id} not found")
    _prev_status = order.get("status")
    if _prev_status == "refunded":
        # A refund happens once. Repeating it must not notify the customer again or restock again.
        raise HTTPException(409, "This order has already been refunded")
    try: _refunded = update_order_status_supabase(order_id, "refunded", business_id=bid)
    except Exception as exc:
        log.warning("admin_refund_order: status update rejected order=%s: %s", order_id, exc)
        raise HTTPException(422, "Order cannot be refunded from its current status")
    if not (_refunded or {}).get("_transitioned", True):
        # Our earlier read was stale: another request refunded this order first. Do nothing more.
        raise HTTPException(409, "This order has already been refunded")
    crud.update_order_payment(order_id, bid, {"payment_status": "refunded"})
    # Stock goes back only if the owner explicitly said the goods were returned.
    _stock = None
    if data.restock or data.restock_items:
        from services.stock_restore import restore_order_stock
        _only = [{"product_id": i.product_id, "qty": i.qty} for i in data.restock_items] if data.restock_items else None
        # A full restock after an order that was already cancelled was restored at cancellation.
        _stock = restore_order_stock(
            order, reason="refund", only=_only,
            transition_won=(_only is None and _prev_status != "cancelled"))
    ref   = f"ORDER-{order_id}"
    note  = data.note or "Your refund has been processed."
    total = float(order.get("total_price") or 0)
    await _notify_customer_payment(order,
        f"💳 *Refund Processed*\n\n*{ref}* — {_order_amount(order, total)}\n\n_{note}_\n\nPlease allow 3–5 business days. 🙏"
    )
    return {"ok": True, "order_id": order_id, "message": f"{ref} marked refunded.", "stock": _stock}


@router.get("/orders/{order_id}/status")
def get_order_status(order_id: int, user=Depends(require_business)):
    bid   = user["business_id"]
    order = get_order(order_id)
    if not order or order.get("business_id") != bid:
        raise HTTPException(404, f"Order {order_id} not found")
    status  = order.get("status", "pending")
    payment = order.get("payment_status", "pending")
    return {
        "order_id": order_id, "status": status,
        "status_label": format_order_status(status),
        "payment_status": payment, "payment_label": format_order_status(payment),
        "progress_bar": get_progress_bar(status), "next_stage": next_order_stage(status),
        "fulfillment_method": order.get("fulfillment_method", ""),
        "delivery_address": order.get("delivery_address", ""),
        "total_price": float(order.get("total_price") or 0),
        "customer_phone": order.get("customer_phone", ""),
        "created_at": order.get("created_at", ""),
    }


# ── Platform ──────────────────────────────────────────────────────────────────

@router.get("/platform/businesses")
def platform_list_businesses(user=Depends(require_superadmin)):
    businesses = crud.get_all_businesses()
    return {"count": len(businesses), "businesses": businesses}


@router.get("/platform/businesses/active")
def platform_active_businesses(user=Depends(require_superadmin)):
    businesses = crud.get_active_businesses()
    return [{"id": b["id"], "name": b["name"], "category": b.get("category", "")}
            for b in businesses]


@router.get("/platform/maintenance-status")
def platform_maintenance_status():
    """
    Public, unauthenticated — lets the marketing site / storefront pages
    show a maintenance banner without needing superadmin auth. Read-only;
    setting it is superadmin-only (POST /admin/saas/platform/maintenance).
    Fails open (disabled) on any error, same as every other platform
    control in core/platform_controls.py.
    """
    from core.platform_controls import get_maintenance_mode
    return get_maintenance_mode()


class BusinessStatusUpdate(BaseModel):
    is_active:         Optional[bool] = None
    use_shared_number: Optional[bool] = None
    display_order:     Optional[int]  = None
    category:          Optional[str]  = None


@router.patch("/platform/businesses/{business_id}")
def platform_update_business(business_id: int, data: BusinessStatusUpdate, request: Request, user=Depends(require_superadmin)):
    biz = crud.get_business_by_id(business_id)
    if not biz: raise HTTPException(404, f"Business {business_id} not found")
    updates: dict = {}
    if data.is_active is not None: updates["is_active"] = data.is_active
    if data.use_shared_number is not None: updates["use_shared_number"] = data.use_shared_number
    if data.display_order is not None: updates["display_order"] = data.display_order
    if data.category is not None: updates["category"] = data.category.strip()
    if not updates: raise HTTPException(422, "No fields to update")
    class _D:
        def dict(self, **_): return updates
    crud.update_business(business_id, _D())
    if data.is_active is False:
        from services.containment import close_live_sessions
        close_live_sessions(business_id)
    log_admin_action(
        actor_username=user.get("username"), action="business.update",
        target_type="business", target_id=business_id, business_id=business_id,
        metadata={"updates": updates},
        ip_address=request.client.host if request.client else None,
        user_agent=request.headers.get("user-agent"),
    )
    return {"ok": True, "business_id": business_id, "updates": updates}


@router.post("/platform/businesses/{business_id}/suspend")
def platform_suspend_business(business_id: int, request: Request, reason: str = "", user=Depends(require_superadmin)):
    biz = crud.get_business_by_id(business_id)
    if not biz: raise HTTPException(404, f"Business {business_id} not found")
    class _D:
        def dict(self, **_): return {"is_active": False}
    crud.update_business(business_id, _D())
    from services.containment import close_live_sessions
    close_live_sessions(business_id)
    log_admin_action(
        actor_username=user.get("username"), action="business.suspend",
        target_type="business", target_id=business_id, business_id=business_id,
        reason=reason or None, metadata={"previous_is_active": biz.get("is_active")},
        ip_address=request.client.host if request.client else None,
        user_agent=request.headers.get("user-agent"),
    )
    return {"ok": True, "message": f"Business {business_id} suspended."}


@router.post("/platform/businesses/{business_id}/activate")
def platform_activate_business(business_id: int, request: Request, reason: str = "",
                               user=Depends(require_superadmin)):
    biz = crud.get_business_by_id(business_id)
    if not biz: raise HTTPException(404, f"Business {business_id} not found")
    class _D:
        def dict(self, **_): return {"is_active": True}
    crud.update_business(business_id, _D())
    # This doubles as "restore a self-deleted account" — if that business
    # had a pending 90-day deletion queued (services/account_deletion.py),
    # take it out of the purge queue so it isn't hard-deleted later despite
    # being reactivated. Best-effort: a business with no pending deletion
    # is the overwhelmingly common case, and this must never block a plain
    # suspend/reactivate that has nothing to do with self-deletion.
    try:
        import crud.account_deletions as _deletions
        _deletions.mark_reactivated(business_id)
    except Exception as exc:
        log.debug("activate: mark_reactivated skipped (non-fatal): %s", exc)
    log_admin_action(
        actor_username=user.get("username"), action="business.activate",
        target_type="business", target_id=business_id, business_id=business_id,
        reason=reason or None, metadata={"previous_is_active": biz.get("is_active")},
        ip_address=request.client.host if request.client else None,
        user_agent=request.headers.get("user-agent"),
    )
    return {"ok": True, "message": f"Business {business_id} activated."}


@router.get("/platform/stats")
def platform_stats(user=Depends(require_superadmin)):
    try:
        from core.db import supabase as _sb
        businesses  = crud.get_all_businesses()
        active_biz  = [b for b in businesses if b.get("is_active")]
        orders_res  = _sb.table("orders").select("id,total_price,status,payment_status,business_id").execute()
        orders      = orders_res.data or []
        revenue     = sum(float(o.get("total_price") or 0) for o in orders if o.get("payment_status") == "paid")
        customers_r = _sb.table("customers").select("id").execute()
        return {
            "total_businesses":  len(businesses),
            "active_businesses": len(active_biz),
            "total_orders":      len(orders),
            "total_revenue":     round(revenue, 2),
            "total_customers":   len(customers_r.data or []),
            "shared_number_id":  SHARED_PHONE_NUMBER_ID or "not configured",
        }
    except Exception as exc:
        log.error("platform stats error: %s", exc)
        raise HTTPException(500, "Internal server error")


@router.get("/platform/customer/{phone}/session")
def platform_customer_session(phone: str, user=Depends(require_superadmin)):
    from services.tenant_router import get_selected_business_id, get_selected_business_name
    return {
        "phone": phone,
        "selected_business_id":   get_selected_business_id(phone),
        "selected_business_name": get_selected_business_name(phone),
        "has_selection": get_selected_business_id(phone) is not None,
    }


@router.delete("/platform/customer/{phone}/session")
def platform_clear_customer_session(phone: str, user=Depends(require_superadmin)):
    from services.tenant_router import clear_selected_business
    clear_selected_business(phone)
    return {"ok": True, "phone": phone, "message": "Session cleared."}
