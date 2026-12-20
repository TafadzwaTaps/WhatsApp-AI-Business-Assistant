"""
routes/chat_routes.py — Chat inbox (CRM), human handoff, cart debug, and PayPal routes.

Routes: /chat/*, /cart/*, /payments/paypal/*, /payments/manual/confirm
"""

import json
import logging
from typing import Optional

from fastapi import APIRouter, Request, HTTPException, Depends, Query
from pydantic import BaseModel, validator

import crud
from services.order_money import order_amount_text as _order_amount
from services.money import format_money as _money
from core.auth import require_business, get_current_user, require_not_impersonated
from core.crypto import TokenDecryptionError
from core.tenant import require_business_id, scope

log = logging.getLogger("wazibot")
router = APIRouter()

# Runtime config — set by main.py
send_whatsapp  = None
manager        = None
SHARED_WA_TOKEN        = ""
SHARED_PHONE_NUMBER_ID = ""


def _cross_tenant_reply_enabled() -> bool:
    """Security audit F-01: replying to / closing another tenant's customer through the
    shared-number fallback is OFF unless ALLOW_SHARED_NUMBER_CROSS_TENANT_REPLY=1.
    /chat/conversations is strictly per-tenant, so the inbox never lists such customers;
    the fallback was only reachable by guessing customer ids."""
    import os
    return os.getenv("ALLOW_SHARED_NUMBER_CROSS_TENANT_REPLY", "").strip() == "1"


def _shared_number_customer_lookup(customer_id: int, bid: int):
    """
    Security fix: the "shared number" fallback below exists so agents at
    businesses that share WaziBot's common WhatsApp number can see and
    reply to customers whose rows technically live under a *different*
    business_id (because the inbound webhook can only resolve the shared
    phone_number_id to one business per message, not all of them).

    The previous version of this lookup ran for ANY business as soon as
    SHARED_WA_TOKEN/SHARED_PHONE_NUMBER_ID were configured anywhere on the
    platform, with no check that either business involved was actually a
    shared-number tenant — meaning a business with its own dedicated
    WhatsApp number could read another business's customer by guessing/
    incrementing customer_id, and send WhatsApp messages or close
    conversations on that business's behalf. That's a cross-tenant IDOR,
    not the shared-number feature working as intended.

    Fixed: the fallback now only resolves a customer belonging to another
    business_id when BOTH businesses have use_shared_number=True. A
    business running on its own dedicated number never falls through to
    this lookup, and a shared-number business can only reach customers
    that belong to other shared-number businesses — not a dedicated one.
    """
    if not (SHARED_WA_TOKEN or SHARED_PHONE_NUMBER_ID):
        return None
    caller_biz = crud.get_business_by_id(bid)
    if not caller_biz or not caller_biz.get("use_shared_number", False):
        return None
    try:
        from core.db import supabase as _sb
        res = _sb.table("customers").select("*").eq("id", customer_id).limit(1).execute()
        customer = res.data[0] if res.data else None
    except Exception as exc:
        log.warning("shared-number cross-tenant lookup failed: %s", exc)
        return None
    if not customer:
        return None
    target_biz_id = customer.get("business_id")
    if target_biz_id is None or target_biz_id == bid:
        return None  # not actually cross-tenant — regular lookup already covers this
    target_biz = crud.get_business_by_id(target_biz_id)
    if not target_biz or not target_biz.get("use_shared_number", False):
        return None
    log.info("shared-number cross-tenant lookup  customer_id=%s  customer_biz=%s  agent_biz=%s",
             customer_id, target_biz_id, bid)
    return customer


# ── Chat inbox ────────────────────────────────────────────────────────────────

@router.get("/chat/customers")
def chat_customers(search: Optional[str] = Query(None), user=Depends(get_current_user)):
    return crud.get_customers_for_business(require_business_id(user), search=search)


@router.get("/chat/conversations")
def chat_conversations(unread_only: bool = Query(False), user=Depends(get_current_user)):
    # Strict tenant isolation: each business sees ONLY its own customers.
    # This applies to both dedicated-number and shared-number businesses.
    return crud.get_chat_conversations(require_business_id(user), filter_unread=unread_only)


@router.get("/chat/conversations/{phone:path}")
def chat_messages_by_phone(
    phone: str,
    limit:  int = Query(50, ge=1, le=200),
    offset: int = Query(0, ge=0),
    user=Depends(get_current_user),
):
    from urllib.parse import unquote
    phone = unquote(phone)
    from core.db import supabase as _supa
    customer = (
        _supa.table("customers").select("*")
        .eq("phone", phone).eq("business_id", require_business_id(user)).limit(1).execute().data
    )
    if not customer:
        legacy = crud.get_messages_for_phone(require_business_id(user), phone)
        if not legacy: raise HTTPException(404, f"No conversation found for phone: {phone}")
        return {
            "customer_id": None, "phone": phone,
            "total_fetched": len(legacy), "limit": limit, "offset": offset,
            "messages": [{
                "id": m.get("id"), "text": m.get("message", ""),
                "direction": "outgoing" if m.get("direction") == "out" else "incoming",
                "is_read": True, "status": "sent", "created_at": m.get("created_at"),
            } for m in legacy],
        }
    c    = customer[0]
    msgs = crud.get_messages_by_customer(c["id"], limit=limit, offset=offset, business_id=require_business_id(user))
    return {"customer_id": c["id"], "phone": phone, "total_fetched": len(msgs),
            "limit": limit, "offset": offset, "messages": msgs}


@router.get("/chat/messages/{customer_id}")
def chat_messages(
    customer_id: int,
    limit:  int = Query(50, ge=1, le=200),
    offset: int = Query(0, ge=0),
    user=Depends(get_current_user),
):
    customer = crud.get_customer_by_id(customer_id, require_business_id(user))
    if not customer: raise HTTPException(404, "Customer not found")
    msgs = crud.get_messages_by_customer(customer_id, limit=limit, offset=offset, business_id=require_business_id(user))
    return {"customer_id": customer_id, "phone": customer["phone"],
            "total_fetched": len(msgs), "limit": limit, "offset": offset, "messages": msgs}


@router.post("/chat/read/{customer_id}")
def mark_read(customer_id: int, user=Depends(get_current_user)):
    customer = crud.get_customer_by_id(customer_id, require_business_id(user))
    if not customer: raise HTTPException(404, "Customer not found")
    crud.mark_messages_read(customer_id, require_business_id(user))
    return {"ok": True, "customer_id": customer_id}


# ── Chat send ─────────────────────────────────────────────────────────────────

class ChatSendRequest(BaseModel):
    customer_id: int
    text: str
    @validator("text")
    def text_valid(cls, v):
        v = v.strip()
        if not v:         raise ValueError("Message cannot be empty")
        if len(v) > 4096: raise ValueError("Message too long")
        return v


@router.post("/chat/send")
async def chat_send(body: ChatSendRequest, user=Depends(require_business)):
    bid      = require_business_id(user)
    customer = crud.get_customer_by_id(body.customer_id, bid)
    # Shared number: only resolved when BOTH businesses are shared-number
    # tenants, never for a business on its own dedicated number.
    if not customer and _cross_tenant_reply_enabled():
        customer = _shared_number_customer_lookup(body.customer_id, bid)
    if not customer:
        raise HTTPException(404, "Customer not found")

    business = crud.get_business_by_id(bid)
    try:
        token = crud.get_decrypted_token(business)
    except TokenDecryptionError as exc:
        raise HTTPException(503, "WhatsApp token cannot be decrypted. Re-enter it in Settings.")

    # On shared number, the customer's business_id may differ from the agent's
    customer_biz_id = customer.get("business_id", bid)
    if customer_biz_id != bid:
        business = crud.get_business_by_id(customer_biz_id) or business
        try:
            token = crud.get_decrypted_token(business)
        except Exception:
            token = ""

    has_phone_id = bool(business.get("whatsapp_phone_id"))
    has_token    = bool(token)

    # Use customer's actual business_id for logging — critical for shared number
    # where customer_biz_id (e.g. 5) may differ from the agent's bid (e.g. 4)
    log_biz_id = customer_biz_id

    crud.log_message(log_biz_id, customer["phone"], "out", body.text)
    agent_username = user.get("username", "Agent")
    msg = crud.create_message(
        customer["id"], log_biz_id, body.text, "outgoing",
        sender_type="agent", sender_name=agent_username, agent_id=agent_username,
    )

    wa_result: dict = {}
    if has_token and has_phone_id:
        wa_result = send_whatsapp(business["whatsapp_phone_id"], token, customer["phone"], body.text)
    elif SHARED_WA_TOKEN and SHARED_PHONE_NUMBER_ID:
        wa_result = send_whatsapp(SHARED_PHONE_NUMBER_ID, SHARED_WA_TOKEN, customer["phone"], body.text)
    else:
        missing = [k for k, v in {"phone_number_id": has_phone_id, "token": has_token}.items() if not v]
        wa_result = {"error": f"credentials missing: {missing}"}

    try:
        from workflows.human_handoff import record_agent_reply
        record_agent_reply(customer["phone"], log_biz_id)
    except Exception as exc:
        log.debug("record_agent_reply skipped: %s", exc)

    # Broadcast to both the agent's ws connection and the customer's business ws
    await manager.broadcast(log_biz_id, {
        "event": "new_message", "customer_id": customer["id"],
        "phone": customer["phone"], "message": msg,
    })
    if log_biz_id != bid:
        await manager.broadcast(bid, {
            "event": "new_message", "customer_id": customer["id"],
            "phone": customer["phone"], "message": msg,
        })

    return {"ok": True, "message_id": msg["id"], "whatsapp_result": wa_result}


# ── Human handoff ─────────────────────────────────────────────────────────────

@router.get("/chat/handoff/pending")
def handoff_pending(user=Depends(require_business)):
    from workflows.human_handoff import get_pending_handoffs
    # Strict isolation: only this business's handoffs
    return get_pending_handoffs(require_business_id(user))


@router.get("/chat/unanswered")
def unanswered_messages(minutes: int = Query(60, ge=5, le=240), user=Depends(require_business)):
    """Customer messages from the last `minutes` that never got a reply (lost reply, crash,
    failed send). Scoped to the caller's business; lets the owner follow up by hand."""
    from datetime import datetime, timezone
    rows = crud.messages.get_unanswered_inbound(
        max_age_minutes=minutes, min_age_minutes=3, limit=100, business_id=require_business_id(user))
    now = datetime.now(timezone.utc)
    out = []
    for r in rows:
        try:
            age = int((now - datetime.fromisoformat(str(r["created_at"]).replace("Z", "+00:00"))).total_seconds() // 60)
        except Exception:
            age = None
        out.append({"customer_id": r.get("customer_id"), "message_id": r.get("id"),
                    "text": (r.get("text") or "")[:160], "created_at": r.get("created_at"),
                    "age_minutes": age})
    return {"count": len(out), "items": out}


def _handoff_get_customer(customer_id: int, bid: int, agent_user: dict, action: str) -> dict:
    """
    Tenant-safe customer lookup for handoff endpoints.

    Looks up the customer scoped to the agent's own business_id first.
    If not found, performs a cross-business lookup ONLY to produce a
    clearer error message and a structured security log entry — it never
    returns a customer belonging to a different business_id than the
    requesting agent. This prevents Business A from pausing/resuming AI
    or messaging Business B's customers on a shared WhatsApp number.

    Raises HTTPException(404) if no customer is found or it belongs to a different
    business (the cross-tenant case is only distinguished in the security log).
    """
    customer = crud.get_customer_by_id(customer_id, bid)
    if customer:
        log.info(
            "HANDOFF AUTH SUCCESS  action=%s  user=%s  business_id=%s  customer_id=%s",
            action, agent_user.get("username"), bid, customer_id,
        )
        return customer

    # Not found under this business — check if it exists under another business
    # (shared-number deployments may have the same customer_id space)
    try:
        from core.db import supabase as _sb
        res = _sb.table("customers").select("*").eq("id", customer_id).limit(1).execute()
        other = res.data[0] if res.data else None
    except Exception as exc:
        log.warning("HANDOFF AUTH FAILED  action=%s  user=%s  business_id=%s  customer_id=%s  "
                     "reason=lookup_error  detail=%s",
                     action, agent_user.get("username"), bid, customer_id, exc)
        raise HTTPException(404, "Customer not found")

    if other:
        other_bid = other.get("business_id")
        log.warning(
            "HANDOFF AUTH FAILED  action=%s  user=%s  business_id=%s  customer_id=%s  "
            "reason=cross_tenant  customer_business_id=%s",
            action, agent_user.get("username"), bid, customer_id, other_bid,
        )
        from services.security_events import emit
        emit("cross_tenant_blocked", username=agent_user.get("username"), business_id=bid,
             rule=f"handoff:{action}", metadata={"customer_id": customer_id, "owner_business_id": other_bid})
        # Security audit F-09: same answer as an unknown id, so ids cannot be probed.
        raise HTTPException(404, "Customer not found")

    log.warning(
        "HANDOFF AUTH FAILED  action=%s  user=%s  business_id=%s  customer_id=%s  reason=not_found",
        action, agent_user.get("username"), bid, customer_id,
    )
    raise HTTPException(404, "Customer not found")


@router.post("/chat/handoff/{customer_id}/request")
async def handoff_request(customer_id: int, user=Depends(require_business)):
    bid      = require_business_id(user)
    customer = _handoff_get_customer(customer_id, bid, user, action="request")

    from workflows.human_handoff import notify_dashboard, handoff_acknowledgement
    from services._ai_state import _set_human_handoff

    phone      = customer["phone"]
    actual_bid = bid  # _handoff_get_customer guarantees customer.business_id == bid
    biz        = crud.get_business_by_id(actual_bid)
    biz_name   = biz.get("name", "") if biz else ""
    agent_name = user.get("username", "Agent")

    # Already paused (a repeated click, an Undo toast, two agents)? Update the details but do not message the
    # customer again. "None" (state unreadable) is treated as "do not message" too.
    from services._ai_state import is_in_human_handoff as _is_paused
    from workflows.human_handoff import handoff_notice_seen_recently as _notice_recent
    _already_paused = _is_paused(phone, actual_bid) is not False or _notice_recent(phone, actual_bid)

    _set_human_handoff(phone, actual_bid)

    # Generate a support ticket number for this handoff
    from services.whatsapp_catalog import generate_ticket_number
    ticket = generate_ticket_number(customer_id, actual_bid)

    # Mark this handoff as agent-initiated — restart-intent words ("menu", "hi",
    # "cart" etc.) from the customer will NOT auto-resume the AI while this flag
    # is set. Only the "▶ Resume AI" button (handoff_release) or the timeout
    # safety net can end an agent-initiated handoff.
    try:
        from services._ai_state import _write_state_data
        _write_state_data(phone, actual_bid, {
            "state": "human_handoff",
            "handoff_notice_at": time.time(),
            "session": {"agent_initiated": True, "agent_name": agent_name,
                         "ticket": ticket, "handoff_reason": "Agent took over"},
        })
    except Exception as exc:
        log.debug("handoff_request: agent_initiated flag write failed: %s", exc)

    notify_dashboard(phone, actual_bid, biz_name)

    # Phase 5: notify the customer on WhatsApp that a human has joined
    try:
        token    = crud.get_decrypted_token(biz) if biz else ""
        phone_id = biz.get("whatsapp_phone_id", "") if biz else ""
        ack_msg  = handoff_acknowledgement(biz_name, ticket=ticket, reason="Agent took over", agent_initiated=True)
        if _already_paused:
            pass
        elif token and phone_id:
            send_whatsapp(phone_id, token, phone, ack_msg)
        elif SHARED_WA_TOKEN and SHARED_PHONE_NUMBER_ID:
            send_whatsapp(SHARED_PHONE_NUMBER_ID, SHARED_WA_TOKEN, phone, ack_msg)
    except Exception as exc:
        log.warning("handoff_request: WA notification failed: %s", exc)

    log.info(
        "HANDOFF STARTED  customer_id=%s  business_id=%s  agent_name=%s  phone=%s",
        customer_id, actual_bid, agent_name, phone,
    )

    # Broadcast WebSocket event so the inbox updates in real time
    if manager:
        try:
            await manager.broadcast(actual_bid, {
                "event":       "handoff_requested",
                "customer_id": customer_id,
                "phone":       phone,
                "reason":      "manual",
            })
        except Exception as exc:
            log.debug("handoff ws broadcast failed: %s", exc)

    return {"ok": True, "customer_id": customer_id, "phone": phone, "state": "human_handoff"}


class HandoffReasonRequest(BaseModel):
    reason:   str = ""
    priority: str = "normal"


@router.post("/chat/handoff/{customer_id}/request-with-reason")
async def handoff_request_with_reason(
    customer_id: int,
    body: HandoffReasonRequest,
    user=Depends(require_business),
):
    """
    Same as /chat/handoff/{customer_id}/request, but also stores the agent's
    selected reason and priority in carts.state_data for display in the
    conversation summary and handoff queue.
    """
    bid      = require_business_id(user)
    customer = _handoff_get_customer(customer_id, bid, user, action="request-with-reason")

    from workflows.human_handoff import notify_dashboard, handoff_acknowledgement
    from services._ai_state import _set_human_handoff, _write_state_data

    phone      = customer["phone"]
    actual_bid = bid  # _handoff_get_customer guarantees customer.business_id == bid
    biz        = crud.get_business_by_id(actual_bid)
    biz_name   = biz.get("name", "") if biz else ""
    agent_name = user.get("username", "Agent")

    # Already paused (a repeated click, an Undo toast, two agents)? Update the details but do not message the
    # customer again. "None" (state unreadable) is treated as "do not message" too.
    from services._ai_state import is_in_human_handoff as _is_paused
    from workflows.human_handoff import handoff_notice_seen_recently as _notice_recent
    _already_paused = _is_paused(phone, actual_bid) is not False or _notice_recent(phone, actual_bid)

    _set_human_handoff(phone, actual_bid)

    # Generate a support ticket number for this handoff
    from services.whatsapp_catalog import generate_ticket_number
    ticket       = generate_ticket_number(customer_id, actual_bid)
    reason_label = body.reason or "Agent took over"

    # Store reason + priority alongside the handoff state, and mark this
    # handoff as agent-initiated so customer "menu"/"hi" messages don't
    # silently auto-resume the AI while the agent is handling the chat.
    try:
        _write_state_data(phone, actual_bid, {
            "state": "human_handoff",
            "handoff_notice_at": time.time(),
            "session": {
                "handoff_reason":   body.reason or "",
                "handoff_priority": body.priority or "normal",
                "agent_initiated":  True,
                "agent_name":       agent_name,
                "ticket":           ticket,
            },
        })
    except Exception as exc:
        log.debug("handoff_request_with_reason: state write failed: %s", exc)

    notify_dashboard(phone, actual_bid, biz_name)

    # Notify the customer on WhatsApp
    try:
        token    = crud.get_decrypted_token(biz) if biz else ""
        phone_id = biz.get("whatsapp_phone_id", "") if biz else ""
        ack_msg  = handoff_acknowledgement(biz_name, ticket=ticket, reason=reason_label, agent_initiated=True)
        if _already_paused:
            pass
        elif token and phone_id:
            send_whatsapp(phone_id, token, phone, ack_msg)
        elif SHARED_WA_TOKEN and SHARED_PHONE_NUMBER_ID:
            send_whatsapp(SHARED_PHONE_NUMBER_ID, SHARED_WA_TOKEN, phone, ack_msg)
    except Exception as exc:
        log.warning("handoff_request_with_reason: WA notification failed: %s", exc)

    log.info(
        "HANDOFF STARTED  customer_id=%s  business_id=%s  agent_name=%s  phone=%s  "
        "reason=%r  priority=%s",
        customer_id, actual_bid, agent_name, phone, body.reason, body.priority,
    )

    if manager:
        try:
            await manager.broadcast(actual_bid, {
                "event":       "handoff_requested",
                "customer_id": customer_id,
                "phone":       phone,
                "reason":      body.reason or "manual",
                "priority":    body.priority or "normal",
            })
        except Exception as exc:
            log.debug("handoff ws broadcast failed: %s", exc)

    return {
        "ok": True, "customer_id": customer_id, "phone": phone,
        "state": "human_handoff", "reason": body.reason, "priority": body.priority,
    }


@router.post("/chat/handoff/{customer_id}/release")
async def handoff_release(customer_id: int, user=Depends(require_business)):
    bid      = require_business_id(user)
    customer = _handoff_get_customer(customer_id, bid, user, action="release")

    from workflows.human_handoff import clear_handoff_flag, ai_resumed_message
    from services._ai_state import _reset_state

    phone      = customer["phone"]
    actual_bid = bid  # _handoff_get_customer guarantees customer.business_id == bid
    biz        = crud.get_business_by_id(actual_bid)
    biz_name   = biz.get("name", "") if biz else ""

    from services._ai_state import is_in_human_handoff as _is_paused
    _was_paused = _is_paused(phone, actual_bid) is True       # only a real pause is announced as "resumed"

    _reset_state(phone, actual_bid)
    clear_handoff_flag(phone, actual_bid)

    try:
        token    = crud.get_decrypted_token(biz) if biz else ""
        phone_id = biz.get("whatsapp_phone_id", "") if biz else ""
        # Shared number fallback: business has no dedicated phone_id
        if not _was_paused:
            pass
        elif token and phone_id:
            send_whatsapp(phone_id, token, phone, ai_resumed_message(biz_name))
        elif SHARED_WA_TOKEN and SHARED_PHONE_NUMBER_ID:
            send_whatsapp(SHARED_PHONE_NUMBER_ID, SHARED_WA_TOKEN, phone, ai_resumed_message(biz_name))
    except Exception as exc:
        log.warning("handoff_release: WA notification failed: %s", exc)

    log.info(
        "HANDOFF RESUMED  customer_id=%s  business_id=%s  by=%s",
        customer_id, actual_bid, user.get("username"),
    )
    return {"ok": True, "customer_id": customer_id, "phone": phone, "state": "browsing"}


@router.delete("/chat/conversations/{customer_id}")
async def delete_conversation(customer_id: int, user=Depends(require_business)):
    """
    Delete a single conversation's messages.
    Removes rows from `messages` (by customer_id) and `chat_messages` (by phone —
    chat_messages has no customer_id column, only phone + business_id).
    Does NOT touch orders, CRM, customer memory, or analytics.
    """
    bid      = require_business_id(user)
    customer = crud.get_customer_by_id(customer_id, bid)
    if not customer: raise HTTPException(404, f"Customer {customer_id} not found")
    phone    = customer.get("phone", "")
    try:
        from core.db import supabase as _sb
        scope(_sb.table("messages").delete().eq("customer_id", customer_id), bid).execute()
        # chat_messages has no customer_id column — match by phone + business_id instead
        if phone:
            try:
                scope(_sb.table("chat_messages").delete().eq("phone", phone), bid).execute()
            except Exception as exc:
                log.debug("delete_conversation: chat_messages cleanup failed (non-fatal): %s", exc)
        # Reset unread count on the customer record
        try:
            scope(_sb.table("customers").update({"unread_count": 0}).eq("id", customer_id), bid).execute()
        except Exception as _swallowed_exc:
            from core.safelog import swallow as _swallow; _swallow(__name__, _swallowed_exc)
        return {"ok": True, "customer_id": customer_id, "message": "Conversation deleted"}
    except Exception as exc:
        log.error("delete_conversation error: %s", exc)
        raise HTTPException(500, "Internal server error")


@router.delete("/chat/messages/{message_id}")
def delete_single_message(message_id: int, user=Depends(require_business)):
    deleted = crud.delete_message(message_id, require_business_id(user))
    if not deleted: raise HTTPException(404, "Message not found or access denied")
    return {"ok": True, "deleted_id": message_id}


@router.delete("/chat/clear/{customer_id}")
def clear_conversation(customer_id: int, user=Depends(require_business)):
    customer = crud.get_customer_by_id(customer_id, require_business_id(user))
    if not customer: raise HTTPException(404, "Customer not found")
    count = crud.clear_customer_messages(customer_id, require_business_id(user))
    return {"ok": True, "customer_id": customer_id, "deleted": count}


# ── Cart debug ────────────────────────────────────────────────────────────────

@router.get("/cart/{phone}")
def get_cart(phone: str, user=Depends(require_business)):
    cart  = crud.get_cart(phone, require_business_id(user))
    total = sum(i["qty"] * float(i["price"]) for i in cart)
    return {"phone": phone, "items": cart, "total": round(total, 2), "count": len(cart)}


@router.delete("/cart/{phone}")
def clear_cart(phone: str, user=Depends(require_business)):
    crud.clear_cart(phone, require_business_id(user))
    return {"ok": True, "phone": phone, "message": "Cart cleared"}


# ── PayPal callbacks ──────────────────────────────────────────────────────────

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


_PP_RETURN_HITS: dict = {}
_PP_RETURN_LIMIT = 20          # per client address per minute: this unauthenticated GET captures money


def _paypal_return_rate_ok(request) -> bool:
    import time as _t
    if request is None:                              # direct call without an HTTP request (tests)
        return True
    # Render appends the real client address as the LAST entry; earlier entries are client-supplied.
    fwd = (request.headers.get("x-forwarded-for", "") or "").split(",")[-1].strip()
    ip = fwd or (request.client.host if getattr(request, "client", None) else "?")
    now = _t.monotonic()
    hits = [t for t in _PP_RETURN_HITS.get(ip, []) if now - t < 60.0]
    if len(hits) >= _PP_RETURN_LIMIT:
        _PP_RETURN_HITS[ip] = hits
        return False
    hits.append(now)
    _PP_RETURN_HITS[ip] = hits
    if len(_PP_RETURN_HITS) > 5000:                 # bound memory
        for k in [k for k, v in _PP_RETURN_HITS.items() if not v or now - v[-1] > 60.0]:
            _PP_RETURN_HITS.pop(k, None)
    return True


@router.get("/payments/paypal/success")
async def paypal_success(
    request: Request, token: str = "", PayerID: str = "", reference: str = "",
):
    from services.payment_service import (
        capture_paypal_order, paypal_order_preview, paypal_charge_for, order_currency_code,
        paypal_amount_matches, CurrencyLookupError)
    from workflows.order_lifecycle import get_order
    # The PayPal token and PayerID identify a payment: never log them in full.
    log.info("paypal_success  token=***%s  has_reference=%s", (token or "")[-4:], bool(reference))
    if not token: return {"status": "error", "detail": "Missing PayPal token"}
    if not _paypal_return_rate_ok(request):
        return {"status": "error", "detail": "Too many requests. Please wait a minute and try again."}
    _retry = {"status": "error", "detail": "We could not confirm the payment right now. Please try again in a minute."}
    try:
        # 1) Our own record of this PayPal order (a database error must stop us BEFORE any money moves).
        try:
            known = crud.get_order_by_paypal_id(token)
        except Exception as _exc:
            log.warning("paypal_success: stored-id lookup failed: %s", type(_exc).__name__)
            return _retry
        if known and known.get("payment_status") == "paid":
            return {"status": "ok", "paid": True,
                    "reference": known.get("payment_reference") or f"ORDER-{known['id']}",
                    "message": "Already confirmed."}

        # 2) Look at PayPal's order WITHOUT capturing: what it will charge and which order it is for.
        preview = paypal_order_preview(token)
        if preview.get("error"):
            return _retry
        # The order is identified ONLY from our stored record or PayPal's own data (custom_id /
        # reference_id) - the `reference` query parameter is attacker-controllable and must never
        # pick which order gets marked paid.
        order = known
        if order is None:
            pp_ref = preview.get("reference", "") or ""
            if preview.get("internal_order_id"):
                order = get_order(preview["internal_order_id"])
            elif pp_ref.startswith("ORDER-"):
                try: order = get_order(int(pp_ref.split("-")[1]))
                except (ValueError, IndexError): order = None
        if not order: return {"status": "error", "detail": "Order not found"}
        order_id = order["id"]
        biz_id   = order["business_id"]
        ref      = preview.get("reference") or reference or f"ORDER-{order_id}"
        if order.get("payment_status") == "paid":
            return {"status": "ok", "paid": True, "reference": ref, "message": "Already confirmed."}
        if order.get("payment_status") == "refunded":
            return {"status": "error", "detail": "This order was refunded and can no longer be paid."}
        if crud.payment_blocked(order):
            # Cancelled: refuse BEFORE capturing, so the customer is never charged for it.
            log.warning("paypal_success: order %s is cancelled - NOT captured", order_id)
            return {"status": "error", "detail": "This order was cancelled and can no longer be paid. "
                                                  "You have not been charged."}

        # 3) VALIDATE BEFORE CAPTURING: the PayPal order must belong to this order, in the currency
        #    and for the amount we asked for. Nothing has been charged yet, so a failure here costs
        #    the customer nothing.
        _stored = (order.get("paypal_order_id") or "").strip()
        if (known and preview.get("internal_order_id") not in (None, order_id)) or (_stored and _stored != token):
            log.error("paypal_success: PayPal order does not belong to order %s - NOT captured", order_id)
            return {"status": "error", "detail": "This payment does not match the order. Please contact the business."}
        try:
            _expected_cur = order_currency_code(order)
        except CurrencyLookupError:
            return _retry                                    # could not read the currency: never guess
        _charge = paypal_charge_for(order)
        if str(preview.get("currency") or "").upper() != _expected_cur or \
                _charge is None or _charge[2] <= 0 or not paypal_amount_matches(preview.get("amount") or 0, _charge[2]):
            log.error("paypal_success: PayPal order %s does not match order %s (expected %s %s, PayPal %s %s) - NOT captured",
                      "***" + token[-4:], order_id, _expected_cur, _charge and _charge[2],
                      preview.get("currency"), preview.get("amount"))
            return {"status": "error", "detail": "Payment amount or currency does not match the order. Please contact the business."}

        # 4) Capture only an APPROVED order (a COMPLETED one was already captured, e.g. by the webhook).
        _pending = {"status": "pending",
                    "message": "Your payment is still being processed by PayPal. We will confirm your order "
                               "automatically as soon as it clears."}
        status = preview.get("status")
        if status == "COMPLETED":
            # Already captured (e.g. by the webhook): trust only what was ACTUALLY captured, and only
            # a capture that is itself COMPLETED (an order can be COMPLETED with a pending capture).
            if preview.get("captured_status") != "COMPLETED":
                return _pending
            capture = {"paid": True, "amount": preview.get("captured_amount"),
                       "currency": preview.get("captured_currency")}
        elif status == "APPROVED":
            capture = capture_paypal_order(token)
            if capture.get("pending"):
                return _pending
            if not capture.get("paid"):
                return {"status": "capture_failed", "detail": capture.get("error"),
                        "message": "Payment not completed. Please try again."}
        else:
            return {"status": "error", "detail": "The PayPal payment has not been approved yet."}
        # Defence in depth: what was actually captured must equal what we validated.
        if str(capture.get("currency") or "").upper() != _expected_cur or \
                not paypal_amount_matches(capture.get("amount") or 0, _charge[2]):
            log.error("paypal_success: captured amount differs from the validated order %s: MANUAL REVIEW NEEDED", order_id)
            return {"status": "error", "detail": "Payment received but needs manual confirmation. Please contact the business."}

        # A database error propagates to the handler below (generic "contact the business"
        # reply) instead of being reported as "already confirmed".
        if not crud.claim_order_paid(order_id, biz_id, {"payment_reference": ref, "paypal_order_id": token}):
            _now_order = get_order(order_id) or order
            if crud.payment_blocked(_now_order):
                # Cancelled between the capture and the claim: money was taken for a closed order.
                crud.alert_owner_payment_on_closed_order(_now_order, "paypal_return")
                return {"status": "error", "detail": "Payment received but the order was cancelled. "
                                                      "Please contact the business."}
            return {"status": "ok", "paid": True, "reference": ref, "message": "Already confirmed."}
        await _notify_customer_payment(order,
            f"✅ *PayPal Payment Confirmed!*\n\nThank you! Payment for *{ref}* is complete.\n\n"
            f"💰 Amount: {_money(float(capture['amount']), currency=capture.get('currency'))}\n📦 Your order is being prepared. 🙏"
        )
        return {"status": "ok", "paid": True, "reference": ref,
                "amount": capture["amount"], "message": "Payment confirmed!"}
    except Exception as exc:
        log.exception("paypal_success error: %s", type(exc).__name__)
        return {"status": "error", "detail": "Could not confirm the payment. Please contact the business."}


@router.get("/payments/paypal/cancel")
async def paypal_cancel(reference: str = ""):
    return {"status": "cancelled", "reference": reference,
            "message": "Payment cancelled. Your cart is still saved."}


@router.post("/payments/paypal/webhook")
async def paypal_webhook(request: Request):
    from services.payment_service import verify_paypal_webhook_signature
    from workflows.order_lifecycle import get_order, update_order_status_supabase
    import os

    WEBHOOK_ID = os.getenv("PAYPAL_WEBHOOK_ID", "").strip()
    from services.security import read_body_capped
    raw_body   = await read_body_capped(request)

    if WEBHOOK_ID:
        if not verify_paypal_webhook_signature(headers=dict(request.headers), raw_body=raw_body, webhook_id=WEBHOOK_ID):
            from services.security_events import emit
            emit("webhook_invalid_signature", request=request, rule="paypal")
            raise HTTPException(400, "Invalid PayPal webhook signature")
    elif os.getenv("RENDER") or os.getenv("ALLOW_UNSIGNED_WEBHOOKS", "").strip() != "1":
        # SECURITY: fail closed. Without PAYPAL_WEBHOOK_ID a forged
        # PAYMENT.CAPTURE.COMPLETED could mark an order paid, so an unverified
        # event is rejected unless a developer explicitly opts in with
        # ALLOW_UNSIGNED_WEBHOOKS=1 - and that opt-in is ignored on Render.
        log.error("paypal_webhook: PAYPAL_WEBHOOK_ID not set - rejecting unverified webhook")
        raise HTTPException(503, "PayPal webhook not configured")
    else:
        log.warning("paypal_webhook: ALLOW_UNSIGNED_WEBHOOKS=1 - skipping signature verification (dev only)")

    try:
        event = await request.json()
    except Exception as exc:
        raise HTTPException(400, "Invalid JSON body")

    event_type = event.get("event_type", "")

    if event_type == "PAYMENT.CAPTURE.COMPLETED":
        try:
            resource        = event.get("resource", {})
            supplementary   = resource.get("supplementary_data", {})
            related_ids     = supplementary.get("related_ids", {})
            paypal_order_id = related_ids.get("order_id", "")
            if not paypal_order_id:
                for link in resource.get("links", []):
                    if "orders" in link.get("href", ""):
                        paypal_order_id = link["href"].rstrip("/").split("/")[-1]
                        break
            if not paypal_order_id:
                return {"status": "error", "detail": "Could not extract order ID"}

            amount_obj    = resource.get("amount", {})
            paid_amount   = float(amount_obj.get("value", 0))
            paid_currency = str(amount_obj.get("currency_code", "") or "").upper()

            try:
                order = crud.get_order_by_paypal_id(paypal_order_id)
                if not order:
                    custom_id = resource.get("custom_id", "")
                    if custom_id and custom_id.isdigit(): order = get_order(int(custom_id))
            except Exception as exc:
                log.error("paypal_webhook: order lookup failed: %s", type(exc).__name__)
                raise HTTPException(503, "Temporary error - please retry")
            if not order: return {"status": "error", "detail": "Order not found"}

            order_id = order["id"]
            biz_id   = order["business_id"]
            ref      = order.get("payment_reference") or f"ORDER-{order_id}"

            if order.get("payment_status") == "paid": return {"status": "ok", "detail": "already_paid"}

            # The event's PayPal order must be the one stored for this order (an order found only
            # through custom_id must not be settled by a different PayPal order).
            _stored_pp = (order.get("paypal_order_id") or "").strip()
            if _stored_pp and _stored_pp != paypal_order_id:
                log.error("paypal_webhook: PayPal order does not belong to order %s", order_id)
                return {"status": "error", "detail": "PayPal order does not match this order"}
            # Currency and amount must equal what we asked PayPal to charge (not assumed USD).
            from services.payment_service import (
                paypal_charge_for, order_currency_code, paypal_amount_matches)
            from services.payment_service import CurrencyLookupError
            try:
                _expected_cur = order_currency_code(order)
                _charge = paypal_charge_for(order)          # reads the business currency too
            except CurrencyLookupError:
                raise HTTPException(503, "Temporary error - please retry")      # never guess the currency
            if paid_currency != _expected_cur:
                log.error("paypal_webhook: currency mismatch order=%s expected=%s got=%s",
                          order_id, _expected_cur, paid_currency)
                return {"status": "error", "detail": f"Unexpected currency: {paid_currency}"}
            if _charge is not None and (_charge[2] <= 0 or not paypal_amount_matches(paid_amount, _charge[2])):
                raise HTTPException(400, f"Amount mismatch: expected {_charge[0]} {_charge[2]}, received {paid_currency} {paid_amount:.2f}")

            # Once per PayPal event id (audit + replay guard; claim_order_paid below is the money guard).
            _event_id = str(event.get("id") or "")
            _ev_claimed = False
            if _event_id:
                from crud.notification_ledger import claim as _claim_once
                try:
                    _won = _claim_once(biz_id, "paypal_event", _event_id, table_only=True)
                except Exception as exc:
                    # The insert may have landed with its reply lost: give it back so the retry
                    # is not dropped as a duplicate.
                    log.error("paypal_webhook: event claim failed: %s", type(exc).__name__)
                    from crud.notification_ledger import release as _release_once
                    _release_once(biz_id, "paypal_event", _event_id)
                    raise HTTPException(503, "Temporary error - please retry")
                if not _won:
                    return {"status": "ok", "detail": "duplicate_event"}
                _ev_claimed = True

            if crud.payment_blocked(order):
                # Already captured by PayPal for an order the customer cancelled: do not mark it paid or
                # confirm it. Tell the owner; the event counts as handled (a retry would change nothing).
                crud.alert_owner_payment_on_closed_order(order, "paypal_webhook")
                return {"status": "ok", "detail": "order_closed_manual_review"}
            try:
                _claimed = crud.claim_order_paid(order_id, biz_id, {"payment_reference": ref, "paypal_order_id": paypal_order_id})
            except Exception:
                # Retryable: a non-2xx makes PayPal re-deliver the event (so give the event claim back).
                if _ev_claimed:
                    from crud.notification_ledger import release as _release_once
                    _release_once(biz_id, "paypal_event", _event_id)
                raise HTTPException(503, "Temporary error - please retry")
            if not _claimed:
                try:
                    _now_order = get_order(order_id) or order
                except Exception as exc:
                    log.error("paypal_webhook: order re-read failed: %s", type(exc).__name__)
                    if _ev_claimed:
                        from crud.notification_ledger import release as _release_once
                        _release_once(biz_id, "paypal_event", _event_id)
                    raise HTTPException(503, "Temporary error - please retry")
                if crud.payment_blocked(_now_order):
                    crud.alert_owner_payment_on_closed_order(_now_order, "paypal_webhook")
                    return {"status": "ok", "detail": "order_closed_manual_review"}
                return {"status": "ok", "detail": "already_paid"}
            try: update_order_status_supabase(order_id, "paid", business_id=biz_id)
            except Exception as exc: log.warning("paypal_webhook: status update failed: %s", exc)

            customer_phone = order.get("customer_phone", "")
            if customer_phone:
                try:
                    from services._ai_state import _reset_state
                    _reset_state(customer_phone, biz_id)
                except Exception as _swallowed_exc: from core.safelog import swallow as _swallow; _swallow(__name__, _swallowed_exc)

            await _notify_customer_payment(order,
                f"✅ *Payment Received!*\n\nYour PayPal payment of *{_money(paid_amount, currency=paid_currency)}* has been confirmed.\n\n"
                f"📦 Order : *{ref}*\n📍 Status: *CONFIRMED*\n\nWe're preparing your order! 🙌\n\n_Thank you!_ 🙏"
            )
            return {"status": "ok", "order_id": order_id, "paid": True}
        except HTTPException: raise
        except Exception as exc:
            log.exception("paypal_webhook COMPLETED handler error: %s", exc)
            return {"status": "error", "detail": "Webhook processing failed"}

    elif event_type == "PAYMENT.CAPTURE.DENIED":
        try:
            resource  = event.get("resource", {})
            custom_id = resource.get("custom_id", "")
            order     = get_order(int(custom_id)) if custom_id.isdigit() else None
            if order and order.get("payment_status") in ("paid", "refunded"):
                # A denied capture can never undo a payment we confirmed (only COMPLETED captures
                # are ever marked paid) and must not overwrite a refund: log and leave it.
                log.warning("paypal_webhook: DENIED event for order %s already %s - ignored",
                            order["id"], order.get("payment_status"))
                order = None
            if order:
                # Same binding as the refund branch: the PayPal order must be the one stored on the order.
                related = (resource.get("supplementary_data", {}) or {}).get("related_ids", {}) or {}
                pp_id   = related.get("order_id", "")
                if not pp_id:
                    for link in resource.get("links", []) or []:
                        href = str(link.get("href", ""))
                        if "/v2/checkout/orders/" in href:
                            pp_id = href.rstrip("/").split("/")[-1]
                            break
                _stored_pp = (order.get("paypal_order_id") or "").strip()
                if _stored_pp and pp_id and _stored_pp != pp_id:
                    log.error("paypal_webhook: DENIED event does not belong to order %s", order["id"])
                    return {"status": "error", "detail": "PayPal order does not match this order"}
                if crud.payment_blocked(order):
                    # Cancelled or refunded orders stay closed: no status overwrite, no "try again" message.
                    log.warning("paypal_webhook: DENIED event for closed order %s - ignored", order["id"])
                    order = None
            if order:
                crud.update_order_payment(order["id"], order["business_id"], {"payment_status": "payment_failed"})
                await _notify_customer_payment(order,
                    f"❌ *PayPal payment failed.*\n\nYour payment for *ORDER-{order['id']}* was declined.\n\nPlease try again or choose a different payment method.\nType *checkout* to try again."
                )
        except Exception as exc: log.error("paypal_webhook DENIED handler error: %s", exc)
        return {"status": "ok"}

    elif event_type in ("PAYMENT.CAPTURE.REFUNDED", "PAYMENT.CAPTURE.REVERSED"):
        # The owner refunded in PayPal (or PayPal reversed the payment): the order must stop
        # looking paid. Stock is NOT restored automatically (the owner decides whether goods came
        # back, same rule as refunds in the dashboard). Partial refunds leave the order as it is.
        _ev_claimed, _event_id, biz_id = False, str(event.get("id") or ""), None
        try:
            resource = event.get("resource", {})
            related  = (resource.get("supplementary_data", {}) or {}).get("related_ids", {}) or {}
            pp_id    = related.get("order_id", "")
            if not pp_id:
                for link in resource.get("links", []) or []:
                    href = str(link.get("href", ""))
                    if "/v2/checkout/orders/" in href:          # only a real PayPal order link
                        pp_id = href.rstrip("/").split("/")[-1]
                        break
            order = crud.get_order_by_paypal_id(pp_id) if pp_id else None
            custom_id = str(resource.get("custom_id", "") or "")
            if not order and custom_id.isdigit():
                order = get_order(int(custom_id))
            if not order:
                return {"status": "ok", "detail": "order_not_found"}
            order_id, biz_id = order["id"], order["business_id"]
            # Same binding as a payment event: the PayPal order must be the one stored on the order.
            _stored_pp = (order.get("paypal_order_id") or "").strip()
            if _stored_pp and pp_id and _stored_pp != pp_id:
                log.error("paypal_webhook: refund event does not belong to order %s", order_id)
                return {"status": "error", "detail": "PayPal order does not match this order"}
            if order.get("payment_status") == "refunded":
                return {"status": "ok", "detail": "already_refunded"}
            if order.get("payment_status") != "paid":
                # A refund of something this system never recorded as paid changes nothing.
                log.warning("paypal_webhook: refund event for order %s with payment_status=%s ignored",
                            order_id, order.get("payment_status"))
                return {"status": "ok", "detail": "order_not_paid"}
            from services.payment_service import paypal_charge_for, paypal_amount_matches
            _charge = paypal_charge_for(order)
            _amt = float((resource.get("amount") or {}).get("value", 0) or 0)
            if _charge is None or _amt <= 0:
                log.warning("paypal_webhook: refund event for order %s has no usable amount - ignored", order_id)
                return {"status": "ok", "detail": "refund_amount_unusable"}
            if _amt < _charge[2] and not paypal_amount_matches(_amt, _charge[2]):
                log.warning("paypal_webhook: PARTIAL refund order=%s refunded=%s of %s - order left as is",
                            order_id, _amt, _charge[2])
                return {"status": "ok", "detail": "partial_refund_logged"}
            # Once per event, but only AFTER the cheap checks, and given back if the update fails
            # so PayPal's redelivery can finish the job instead of being dropped as a duplicate.
            if _event_id:
                from crud.notification_ledger import claim as _claim_once
                _ev_claimed = True      # set first: a claim whose reply was lost is released below too
                if not _claim_once(biz_id, "paypal_event", _event_id, table_only=True):
                    return {"status": "ok", "detail": "duplicate_event"}
            if crud.update_order_payment(order_id, biz_id, {"payment_status": "refunded"}) is None:
                # update_order_payment logs and returns None on a database error: that is a FAILURE here
                # (release the event claim and answer 503 so PayPal redelivers), never a success.
                raise RuntimeError("could not record the refund")
            try:
                update_order_status_supabase(order_id, "refunded", business_id=biz_id)
            except Exception as _exc:          # a status that cannot move to refunded stays as it is
                log.warning("paypal_webhook: order %s status left unchanged on refund: %s", order_id, _exc)
            log.warning("paypal_webhook: order %s marked REFUNDED from PayPal (%s)", order_id, event_type)
            return {"status": "ok", "order_id": order_id, "refunded": True}
        except Exception as exc:
            log.exception("paypal_webhook REFUNDED handler error: %s", type(exc).__name__)
            if _ev_claimed:
                from crud.notification_ledger import release as _release_once
                _release_once(biz_id, "paypal_event", _event_id)
            raise HTTPException(503, "Temporary error - please retry")

    return {"status": "ok", "detail": f"event {event_type} not handled"}


@router.post("/payments/manual/confirm")
async def manual_payment_confirm(request: Request, user=Depends(require_not_impersonated)):
    from workflows.order_lifecycle import get_order, update_order_status_supabase
    body      = await request.json()
    try:
        order_id = int(body.get("order_id", 0))
        amount   = float(body.get("amount") or 0)
    except (TypeError, ValueError):
        raise HTTPException(400, "order_id and amount must be numbers")
    if not order_id: raise HTTPException(400, "order_id is required")
    # The reference is free text typed by the dashboard: control characters stripped, length capped.
    reference = "".join(ch for ch in str(body.get("reference") or f"ORDER-{order_id}") if ch.isprintable()).strip()[:80] \
        or f"ORDER-{order_id}"
    order = get_order(order_id)
    if not order: raise HTTPException(404, f"Order {order_id} not found")
    if order.get("business_id") != require_business_id(user): raise HTTPException(403, "Access denied")
    if crud.payment_blocked(order):
        raise HTTPException(409, f"Order {order_id} is {order.get('status') or order.get('payment_status')} "
                                 "and cannot be marked as paid")
    # Amount and currency come from the STORED order, never from the dashboard. A dashboard that still sends
    # them (the inbox does) is only cross-checked: partial payments are not supported, so a different figure
    # means the dashboard is looking at a stale or wrong order and is refused rather than recorded.
    _stored_total = float(order.get("total_price") or 0)
    if amount > 0 and abs(amount - _stored_total) > 0.005:
        raise HTTPException(409, "The amount does not match this order's total. Partial payments cannot be "
                                 "recorded here; refresh the order and try again.")
    _sent_cur = str(body.get("currency") or "").strip().upper()
    if _sent_cur:
        from services.money import resolve_order_currency
        _stored_cur = str(resolve_order_currency(order, crud.get_business_by_id(require_business_id(user)))[0] or "").upper()
        if _stored_cur and _sent_cur != _stored_cur:
            raise HTTPException(409, "The currency does not match this order. Refresh the order and try again.")
    amount = 0.0     # customer text always shows the stored total in the order's own currency
    # Atomic "mark paid once", like the PayPal and payment-webhook paths: a double click (or a
    # retried request) must not re-run the side effects or notify the customer twice.
    try:
        _claimed = crud.claim_order_paid(order_id, require_business_id(user), {"payment_reference": reference})
    except Exception:
        raise HTTPException(503, "Temporary error - please retry")
    if not _claimed:
        # Already paid: no second customer message and no second memory sync, but if an earlier
        # attempt marked the payment and then failed to advance the order status, finish that now.
        try: update_order_status_supabase(order_id, "paid", business_id=require_business_id(user))
        except Exception as _swallowed_exc: from core.safelog import swallow as _swallow; _swallow(__name__, _swallowed_exc)
        return {"ok": True, "order_id": order_id, "reference": reference,
                "message": "Order was already marked as paid."}
    try: update_order_status_supabase(order_id, "paid", business_id=require_business_id(user))
    except Exception as _swallowed_exc: from core.safelog import swallow as _swallow; _swallow(__name__, _swallowed_exc)
    # Sync customer memory — update order_count + total_spent
    try:
        from workflows.order_lifecycle import _sync_user_memory_after_order
        _phone = order.get("customer_phone", "")
        if _phone:
            _sync_user_memory_after_order(require_business_id(user), _phone)
    except Exception as _me:
        log.debug("memory sync on manual confirm: %s", _me)
    await _notify_customer_payment(order,
        f"✅ *Payment Confirmed!*\n\nYour payment for *{reference}* has been manually verified.\n\n"
        f"💰 Amount: {_order_amount(order, amount if amount > 0 else None)}\n📦 Your order is confirmed. Thank you! 🙏"
    )
    return {"ok": True, "order_id": order_id, "reference": reference,
            "message": "Payment confirmed and customer notified."}
class ConversationCloseRequest(BaseModel):
    note: str = ""
    send_closing_message: bool = True


@router.post("/chat/conversations/{customer_id}/close")
async def close_conversation(
    customer_id: int,
    body: ConversationCloseRequest,
    user=Depends(require_business),
):
    """
    #9 — Professional Conversation Closing.

    When an agent clicks "End Conversation":
    1. Sends a professional closing message to the customer via WhatsApp
    2. Resets AI state to browsing (ends any handoff)
    3. Stores closed_by / closed_at / close_note in state_data for audit
    4. Broadcasts websocket event so inbox refreshes

    Does NOT delete messages. Does NOT affect orders.
    """
    bid      = require_business_id(user)
    agent    = user.get("username", "Agent")
    customer = crud.get_customer_by_id(customer_id, bid)
    if not customer and _cross_tenant_reply_enabled():
        customer = _shared_number_customer_lookup(customer_id, bid)
    if not customer:
        raise HTTPException(404, "Customer not found")

    phone      = customer["phone"]
    actual_bid = customer.get("business_id", bid)
    biz        = crud.get_business_by_id(actual_bid)
    biz_name   = biz.get("name", "") if biz else ""

    import datetime as _dt
    closed_at_iso = _dt.datetime.now(_dt.timezone.utc).isoformat()

    # 1. Store close metadata in state_data (non-destructive — state stays browsing)
    from services._ai_state import _write_state_data, _reset_state
    _reset_state(phone, actual_bid)
    try:
        _write_state_data(phone, actual_bid, {
            "state": "browsing",
            "closed_by":   agent,
            "closed_at":   closed_at_iso,
            "close_note":  body.note or "",
        })
    except Exception as exc:
        log.debug("close_conversation: state write failed: %s", exc)

    # 2. Clear any active handoff
    try:
        from workflows.human_handoff import clear_handoff_flag
        clear_handoff_flag(phone, actual_bid)
    except Exception as exc:
        log.debug("close_conversation: clear_handoff_flag failed: %s", exc)

    # 3. Send professional closing message to customer
    if body.send_closing_message:
        closing_msg = _build_closing_message(biz_name, agent)
        try:
            token    = crud.get_decrypted_token(biz) if biz else ""
            phone_id = biz.get("whatsapp_phone_id", "") if biz else ""
            if token and phone_id:
                send_whatsapp(phone_id, token, phone, closing_msg)
            elif SHARED_WA_TOKEN and SHARED_PHONE_NUMBER_ID:
                send_whatsapp(SHARED_PHONE_NUMBER_ID, SHARED_WA_TOKEN, phone, closing_msg)
        except Exception as exc:
            log.warning("close_conversation: WA closing message failed: %s", exc)

        # Log the closing message in conversation history
        try:
            msg = crud.create_message(
                customer_id, actual_bid, closing_msg, "outgoing",
                sender_type="agent", sender_name=agent, agent_id=agent,
            )
        except Exception as exc:
            log.debug("close_conversation: message log failed: %s", exc)

    # 4. Broadcast so inbox refreshes immediately
    if manager:
        try:
            await manager.broadcast(actual_bid, {
                "event":       "conversation_closed",
                "customer_id": customer_id,
                "phone":       phone,
                "closed_by":   agent,
                "closed_at":   closed_at_iso,
            })
        except Exception as exc:
            log.debug("close_conversation: broadcast failed: %s", exc)

    log.info("CONVERSATION CLOSED  customer_id=%s  business_id=%s  by=%s",
             customer_id, actual_bid, agent)
    return {
        "ok": True,
        "customer_id": customer_id,
        "phone": phone,
        "closed_by": agent,
        "closed_at": closed_at_iso,
    }


@router.get("/chat/conversations/{customer_id}/close-info")
def close_info(customer_id: int, user=Depends(require_business)):
    """
    Returns who closed a conversation and when.
    Used by the inbox header to show the 'Closed By / Closed At' badge.
    Returns null fields if the conversation has not been closed.
    """
    bid      = require_business_id(user)
    customer = crud.get_customer_by_id(customer_id, bid)
    if not customer:
        raise HTTPException(404, "Customer not found")
    phone = customer["phone"]
    try:
        from services._ai_state import _read_state_data
        sd = _read_state_data(phone, bid)
        return {
            "customer_id": customer_id,
            "closed_by":   sd.get("closed_by"),
            "closed_at":   sd.get("closed_at"),
            "close_note":  sd.get("close_note", ""),
        }
    except Exception as exc:
        log.debug("close_info: state read failed: %s", exc)
        return {"customer_id": customer_id, "closed_by": None, "closed_at": None, "close_note": ""}


def _build_closing_message(biz_name: str, agent_name: str) -> str:
    """
    Professional WhatsApp closing message sent to the customer when an
    agent ends the conversation.
    """
    return (
        f"😊 *Thank you for reaching out to {biz_name}!*\n\n"
        f"Your query has been attended to by *{agent_name}*.\n\n"
        f"We hope everything was resolved to your satisfaction.\n"
        f"Have a wonderful day! 🌟\n\n"
        f"_To start a new conversation, simply type *hi* or *menu*._"
    )

