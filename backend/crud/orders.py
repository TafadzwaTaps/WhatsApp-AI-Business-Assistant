"""
crud/orders.py — Order creation, retrieval, status updates, and dashboard stats.
"""

from __future__ import annotations

import logging
from typing import Optional

from core.db import supabase
from services.money import format_money as _money
from crud._helpers import _now, _one, fetch_all
from crud.products import get_product_price

log = logging.getLogger(__name__)


def create_order(business_id: int, order) -> dict:
    """
    Simple single-item order creation (legacy webhook path).
    For full cart checkout use order_lifecycle.create_order_supabase().
    """
    total = order.quantity * get_product_price(business_id, order.product_name)
    row = {
        "business_id":    business_id,
        "customer_phone": order.customer_phone,
        "product_name":   order.product_name,
        "quantity":       order.quantity,
        "total_price":    round(float(total), 2),
        "status":         "pending",
        "payment_status": "pending",
        "created_at":     _now(),
    }
    res    = supabase.table("orders").insert(row).execute()
    created = _one("orders", res)
    # M1: invalidate analytics cache so dashboard shows fresh stats immediately
    try:
        from crud.analytics import _cache_invalidate_business
        _cache_invalidate_business(business_id)
    except Exception as _swallowed_exc:
        from core.safelog import swallow as _swallow; _swallow(__name__, _swallowed_exc)
    # Sprint 1: Notify business owner — fail silently, never blocks order creation
    try:
        notify_owner_new_order(business_id, created)
    except Exception as _swallowed_exc:
        from core.safelog import swallow as _swallow; _swallow(__name__, _swallowed_exc)
    return created


def get_orders(business_id: int) -> list[dict]:
    res = (
        supabase.table("orders")
        .select("*")
        .eq("business_id", business_id)
        .order("id", desc=True)
        .execute()
    )
    return res.data or []


def get_customers_for_product(business_id: int, product_name: str) -> list[dict]:
    """
    UI/UX audit — Phase 9 recommendation ("Products -> Customers: who bought
    this?"), flagged then as needing a new backend query and left for a
    follow-up. Aggregates the orders table by customer for a single product.

    Matches order.product_name case-insensitively — orders store the product
    name as text, not a product_id foreign key, the same join key the
    existing Products<->Orders cross-links (viewOrdersForProduct /
    viewProductFromOrderDrawer) already use in both directions. Read-only,
    additive — no new table, no schema change, existing get_orders()/
    get_product_by_id() behavior untouched.
    """
    if not product_name:
        return []
    try:
        res = (
            supabase.table("orders")
            .select("customer_phone,total_price,created_at")
            .eq("business_id", business_id)
            .ilike("product_name", product_name)
            .execute()
        )
        rows = res.data or []
    except Exception as exc:
        log.warning("get_customers_for_product query failed: %s", exc)
        return []

    agg: dict[str, dict] = {}
    for r in rows:
        phone = r.get("customer_phone")
        if not phone:
            continue
        entry = agg.setdefault(phone, {
            "phone": phone, "order_count": 0, "total_spent": 0.0, "last_order_at": None,
        })
        entry["order_count"] += 1
        entry["total_spent"] += float(r.get("total_price") or 0)
        created = r.get("created_at")
        if created and (not entry["last_order_at"] or str(created) > str(entry["last_order_at"])):
            entry["last_order_at"] = created

    return sorted(agg.values(), key=lambda x: x["order_count"], reverse=True)


def get_order_by_id(order_id: int, business_id: int) -> Optional[dict]:
    res = (
        supabase.table("orders")
        .select("*")
        .eq("id", order_id)
        .eq("business_id", business_id)
        .limit(1)
        .execute()
    )
    return _one("orders", res)


def update_order_status(order_id: int, business_id: int, status: str) -> Optional[dict]:
    res = (
        supabase.table("orders")
        .update({"status": status})
        .eq("id", order_id)
        .eq("business_id", business_id)
        .execute()
    )
    return _one("orders", res)


def update_order_payment(order_id: int, business_id: int, data: dict) -> Optional[dict]:
    """
    Update payment-related fields on an order.
    Only updates columns that exist in the schema (safe for old deployments).

    Supported keys:
      payment_method, payment_status, payment_reference, payment_url,
      paypal_order_id, fulfillment_method, delivery_address, fulfillment_notes
    """
    from workflows.order_lifecycle import _has_col

    allowed = (
        "payment_method", "payment_status", "payment_reference",
        "payment_url", "paypal_order_id",
        "fulfillment_method", "delivery_address", "fulfillment_notes",
        "total_price", "currency",     # currency: only written if the orders table has the column
    )
    safe: dict = {}
    for col in allowed:
        if col in data and _has_col(col):
            safe[col] = data[col]

    if not safe:
        log.debug("update_order_payment: no valid columns to update  data_keys=%s", list(data.keys()))
        return None

    try:
        res = (
            supabase.table("orders")
            .update(safe)
            .eq("id", order_id)
            .eq("business_id", business_id)
            .execute()
        )
        log.info("update_order_payment  order=%s  fields=%s", order_id, list(safe.keys()))
        return _one("orders", res)
    except Exception as exc:
        log.error("update_order_payment error  order=%s  exc=%s", order_id, exc)
        return None


_CLOSED_STATES = ("cancelled", "refunded")


def payment_blocked(order: Optional[dict]) -> bool:
    """True when an order was cancelled or refunded: no payment may be marked against it. A payment that
    arrives for such an order is a MANUAL REVIEW case (see alert_owner_payment_on_closed_order)."""
    if not order:
        return False
    return (str(order.get("payment_status") or "").lower() in _CLOSED_STATES
            or str(order.get("status") or "").lower() in _CLOSED_STATES)


def alert_owner_payment_on_closed_order(order: dict, source: str) -> None:
    """A payment event arrived for a cancelled/refunded order. Nothing is marked paid and the customer is not
    told 'confirmed'. The owner is told on WhatsApp (best effort) so the money can be refunded or the order
    re-created. Never raises."""
    try:
        biz_id = order.get("business_id")
        oid = order.get("id", "?")
        log.error("PAYMENT ON CLOSED ORDER order=%s biz=%s source=%s status=%s payment_status=%s: MANUAL REVIEW NEEDED",
                  oid, biz_id, source, order.get("status"), order.get("payment_status"))
        biz = supabase.table("businesses").select(
            "contact_phone, whatsapp_phone_id, whatsapp_token"
        ).eq("id", biz_id).limit(1).execute()
        row = (biz.data or [{}])[0]
        owner_phone = (row.get("contact_phone") or "").strip()
        _sw = globals().get("send_whatsapp")
        if not owner_phone or _sw is None:
            return
        phone_id = (row.get("whatsapp_phone_id") or "").strip()
        token = (row.get("whatsapp_token") or "").strip()
        if not phone_id or not token:
            import os as _os
            phone_id, token = _os.getenv("SHARED_PHONE_NUMBER_ID", ""), _os.getenv("SHARED_WA_TOKEN", "")
        if not phone_id or not token:
            return
        _sw(phone_id, token, owner_phone,
            f"⚠️ *Payment received for a cancelled order*\n\n"
            f"Order: *ORDER-{oid}* (status: {order.get('status')})\n"
            "A payment came in after this order was cancelled or refunded. It was NOT marked paid and the customer "
            "was not told it was confirmed. Please check your payment provider and refund or re-create the order.")
    except Exception as exc:
        log.warning("alert_owner_payment_on_closed_order failed: %s", type(exc).__name__)


def claim_order_paid(order_id: int, business_id: int, data: dict) -> bool:
    """Atomically move an order to paid. Returns True only for the caller that actually
    made the transition, so duplicate/concurrent payment notifications (provider retries,
    double-clicked return URLs) run their side effects - customer message, stock/memory
    sync - exactly once. Scoped by business_id like update_order_payment.

    Returns False when the order is already paid, was REFUNDED or CANCELLED (such an order must never be
    flipped to paid by a late event or a customer's "paid" message) or is not this
    business's. A database
    failure RAISES (it must never look like "already paid": the caller should answer
    with a retryable error so the payment provider re-delivers)."""
    from workflows.order_lifecycle import _has_col
    allowed = ("payment_status", "payment_reference", "paypal_order_id")
    safe = {k: v for k, v in data.items() if k in allowed and _has_col(k)}
    safe["payment_status"] = "paid"
    try:
        res = (
            supabase.table("orders")
            .update(safe)
            .eq("id", order_id)
            .eq("business_id", business_id)
            .or_("payment_status.is.null,and(payment_status.neq.paid,payment_status.neq.refunded,payment_status.neq.cancelled)")
            .execute()
        )
        return bool(res.data)
    except Exception as exc:
        log.error("claim_order_paid error  order=%s  exc=%s", order_id, exc)
        raise


def get_order_by_paypal_id(paypal_order_id: str) -> Optional[dict]:
    """
    Look up an internal order by PayPal's order ID.
    Used by the PayPal webhook handler to find which order was paid.
    None means no such order; a database error RAISES so callers can ask for a retry.
    """
    if not paypal_order_id:
        return None
    try:
        res = (
            supabase.table("orders")
            .select("*")
            .eq("paypal_order_id", paypal_order_id)
            .limit(1)
            .execute()
        )
        order = _one("orders", res)
        if order:
            log.debug("get_order_by_paypal_id  paypal_id=%s  order_id=%s",
                      paypal_order_id, order.get("id"))
        return order
    except Exception as exc:
        log.error("get_order_by_paypal_id error  paypal_id=%s  exc=%s", paypal_order_id, exc)
        raise


def get_dashboard_stats(business_id: int) -> dict:
    """
    Returns analytics data for the business dashboard:
    total_revenue, total_orders, total_customers,
    orders_per_day (last 30 days), top_products, recent_orders,
    revenue_per_day, orders_by_status.
    """
    from collections import defaultdict, Counter

    # Narrow columns + paged reads: same numbers as before, smaller payload, and no silent
    # truncation at the row cap for large businesses.
    orders = fetch_all(lambda: (
        supabase.table("orders")
        .select("id,customer_phone,total_price,status,payment_status,created_at,product_name")
        .eq("business_id", business_id)
        .order("id", desc=True)
    ))
    customers = fetch_all(lambda: (
        supabase.table("customers")
        .select("id,created_at")
        .eq("business_id", business_id)
        .order("id")
    ))

    # Revenue = paid orders that were not cancelled or refunded (same rule as /analytics/stats and the monthly
    # report). The previous figure, which also counted unpaid, cancelled and refunded orders, is kept as
    # gross_order_value so nothing that wants it is lost.
    from crud._helpers import counts_as_revenue
    gross_order_value = round(sum(float(o.get("total_price") or 0) for o in orders), 2)
    total_revenue   = round(sum(float(o.get("total_price") or 0) for o in orders if counts_as_revenue(o)), 2)
    total_orders    = len(orders)
    total_customers = len(customers)

    orders_per_day:  dict[str, int]   = defaultdict(int)
    revenue_per_day: dict[str, float] = defaultdict(float)
    product_counter: Counter          = Counter()
    status_counter:  Counter          = Counter()

    for o in orders:
        raw_date = o.get("created_at", "")
        day = raw_date[:10] if raw_date else "unknown"
        orders_per_day[day]  += 1
        if counts_as_revenue(o):
            revenue_per_day[day] += float(o.get("total_price") or 0)
        status_counter[o.get("status", "pending")] += 1

        names = o.get("product_name", "")
        if names:
            for name in [n.strip() for n in names.split(",")]:
                if name:
                    product_counter[name] += 1

    sorted_days    = sorted(orders_per_day.keys())[-30:]
    orders_by_day  = {d: orders_per_day[d] for d in sorted_days}
    revenue_by_day = {d: round(revenue_per_day[d], 2) for d in sorted_days}
    top_products   = product_counter.most_common(8)

    customers_per_day: dict[str, int] = defaultdict(int)
    for c in customers:
        raw = c.get("created_at", "")
        day = raw[:10] if raw else "unknown"
        customers_per_day[day] += 1

    sorted_cust_days = sorted(customers_per_day.keys())[-30:]
    customers_by_day = {d: customers_per_day[d] for d in sorted_cust_days}

    recent_orders = [
        {
            "id":      o.get("id"),
            "phone":   o.get("customer_phone", ""),
            "total":   float(o.get("total_price") or 0),
            "status":  o.get("status", "pending"),
            "payment": o.get("payment_status", "pending"),
            "date":    (o.get("created_at") or "")[:16],
        }
        for o in orders[:10]
    ]

    return {
        "total_revenue":     total_revenue,
        "gross_order_value": gross_order_value,
        "total_orders":      total_orders,
        "total_customers":   total_customers,
        "orders_per_day":    orders_by_day,
        "revenue_per_day":   revenue_by_day,
        "top_products":      top_products,
        "orders_by_status":  dict(status_counter),
        "customers_per_day": customers_by_day,
        "recent_orders":     recent_orders,
    }

def notify_owner_new_order(business_id: int, order: dict) -> None:
    """
    Sprint 1 — Send a WhatsApp notification to the business owner when a
    new order is created.

    Design:
      • Fail silently — any error is logged but never propagates.
      • No duplicate check needed: called once per order insert.
      • Uses existing send_whatsapp() injected at runtime by main.py.
      • Reads contact_phone from the businesses table.
      • Customer order flow and reply are completely unaffected.
    """
    try:
        biz = supabase.table("businesses").select(
            "name, contact_phone, whatsapp_phone_id, whatsapp_token, use_shared_number, currency_symbol"
        ).eq("id", business_id).limit(1).execute()
        biz_row = (biz.data or [{}])[0]

        owner_phone = (biz_row.get("contact_phone") or "").strip()
        if not owner_phone:
            return  # no contact phone configured — skip silently

        order_id   = order.get("id", "?")
        customer   = order.get("customer_phone", "unknown")
        total      = float(order.get("total_price") or 0)
        items      = order.get("items") or []
        item_count = len(items) if isinstance(items, list) else 1
        # Use first item name if available, else product_name field
        first_item = ""
        if isinstance(items, list) and items:
            first_item = items[0].get("name") or items[0].get("product_name") or ""
        if not first_item:
            first_item = order.get("product_name", "")

        msg = (
            f"🔔 *New Order Received!*\n\n"
            f"📦 Order: *ORDER-{order_id}*\n"
            f"👤 Customer: {customer}\n"
            f"🛍️ Items: {item_count}" +
            (f" ({first_item})" if first_item else "") +
            f"\n💰 Total: *{_money(total, symbol=(biz_row.get('currency_symbol') or '').strip() or None)}*\n\n"
            f"_Open your dashboard to manage this order._"
        )

        # Use send_whatsapp injected by main.py at startup.
        # If not injected yet (e.g. during tests or early boot), skip silently.
        # Never fall back to "from main import ..." — that causes a circular import.
        _sw = globals().get("send_whatsapp")
        if _sw is None:
            return  # H1: not yet injected — skip silently, no circular import

        # Determine which phone number ID + token to use
        phone_id = (biz_row.get("whatsapp_phone_id") or "").strip()
        token    = (biz_row.get("whatsapp_token") or "").strip()

        if not phone_id or not token:
            # Try shared number
            import os as _os
            phone_id = _os.getenv("SHARED_PHONE_NUMBER_ID", "")
            token    = _os.getenv("SHARED_WA_TOKEN", "")

        if not phone_id or not token:
            return  # no credentials available

        _sw(phone_id, token, owner_phone, msg)
        import logging as _l
        _l.getLogger("wazibot").info(
            "notify_owner: sent for order=%s biz=%s", order_id, business_id
        )
    except Exception as exc:
        import logging as _l
        _l.getLogger("wazibot").warning(
            "notify_owner_new_order: failed silently biz=%s: %s", business_id, exc
        )


# Runtime injection point — main.py sets this after defining send_whatsapp
send_whatsapp = None
