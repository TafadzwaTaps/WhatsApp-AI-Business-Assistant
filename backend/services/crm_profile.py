"""
One view of a customer, composed from existing records. Nothing is written.

Each block is read on its own: if one source fails, its value is None and its name is listed
in "partial", so the screen can say so instead of showing a false zero.
"""
import json
import logging

import crud
from core.db import supabase
from crud import crm, customer_notes
from crud._helpers import counts_as_revenue
from crud.analytics import get_customer_segment
from services import wa_consent

log = logging.getLogger("wazibot.crm")


def order_view(row: dict) -> dict:
    """Public shape of an order: no payment references or provider ids."""
    items = row.get("items")
    if isinstance(items, str):                      # checkout stores the cart as a JSON string
        try:
            items = json.loads(items)
        except ValueError:
            items = None
    if isinstance(items, dict):
        items = list(items.values())
    lines = [
        {"name": i.get("name") or "Item", "quantity": i.get("qty") or i.get("quantity") or 1, "price": i.get("price")}
        for i in (items or []) if isinstance(i, dict)
    ]
    if not lines and row.get("product_name"):       # older single-item orders
        lines = [{"name": row["product_name"], "quantity": row.get("quantity") or 1, "price": None}]
    return {
        "id": row.get("id"), "created_at": row.get("created_at"), "items": lines,
        "total_price": row.get("total_price"), "status": row.get("status"),
        "payment_status": row.get("payment_status"), "payment_method": row.get("payment_method"),
    }


def booking_view(row: dict) -> dict:
    return {key: row.get(key) for key in
            ("id", "booking_date", "start_time", "service_name", "status", "payment_status", "price")}


def build(customer: dict, business_id: int, include_bookings: bool) -> dict:
    phone = customer.get("phone") or ""
    partial: list[str] = []

    def block(name, read):
        try:
            return read()
        except Exception as exc:
            log.warning("crm profile: %s unavailable biz=%s: %s", name, business_id, type(exc).__name__)
            partial.append(name)
            return None

    def read_memory():
        # The record may be stored with or without "+": take the first form that holds something.
        first = None
        for variant in crm.phone_variants(phone):
            row = crud.get_user_memory(variant, business_id)
            if row.get("customer_name") or row.get("order_count"):
                return row
            first = first or row
        return first

    memory = block("memory", read_memory) or {}

    def order_stats():
        rows = crm.all_orders(business_id, phone)
        paid = [r for r in rows if counts_as_revenue(r)]
        return {"order_count": len(rows), "paid_order_count": len(paid),
                "paid_total": round(sum(float(r.get("total_price") or 0) for r in paid), 2)}

    def booking_count():
        rows = (supabase.table("bookings").select("id").eq("business_id", business_id)
                .in_("customer_phone", crm.phone_variants(phone)).limit(1000).execute().data)
        return len(rows or [])

    def consent():
        # Read directly: wa_consent.statuses() swallows errors, which would show an outage as "not recorded".
        rows = (supabase.table("whatsapp_marketing_consent_current").select("status")
                .eq("business_id", business_id).eq("phone", wa_consent.norm_phone(phone)).limit(1).execute().data)
        status = rows[0]["status"] if rows else None
        return status if status in ("opted_in", "opted_out") else "unknown"

    def notes_count():
        try:
            return len(customer_notes.list_notes(customer["id"], business_id, limit=1000))
        except customer_notes.NotesUnavailable:
            return None

    def first_contact():
        rows = (supabase.table("acquisition_events").select("created_at")
                .eq("business_id", business_id).eq("event_type", "conversation_started")
                .eq("metadata->>phone", phone).order("created_at").limit(1).execute().data)
        return rows[0]["created_at"] if rows else None

    has_memory = bool(memory) and "memory" not in partial
    return {
        "customer": {
            "id": customer["id"], "phone": phone,
            "name": memory.get("customer_name") or "",
            "first_seen": customer.get("created_at"), "last_seen": customer.get("last_seen"),
        },
        "stats": block("orders", order_stats),
        "booking_count": block("bookings", booking_count) if include_bookings else None,
        "segment": get_customer_segment(memory) if has_memory else None,
        "marketing_consent": block("consent", consent),
        "notes_count": block("notes", notes_count),
        "first_contact_at": block("acquisition", first_contact),
        "preferences": {
            "payment_method": memory.get("preferred_payment_method") or None,
            "fulfillment": memory.get("preferred_fulfillment") or None,
        },
        "partial": partial,
    }
