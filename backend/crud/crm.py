"""
Read-only queries behind the customer profile. Every query is scoped by business_id.

Customers are matched to orders and bookings by phone number. The same person can be stored as
"263771000111" (WhatsApp) or "+263771000111" (typed into the dashboard), so those forms are
all searched. A locally formatted number ("0771...") is not matched.
"""
import re

from core.db import supabase
from crud._helpers import fetch_all


def phone_variants(phone: str) -> list[str]:
    raw = str(phone or "").strip()
    digits = re.sub(r"\D", "", raw)
    return list(dict.fromkeys(v for v in (raw, digits, "+" + digits if digits else "") if v))


def customer_ids_by_phone(business_id: int) -> dict:
    """{phone as stored: customers.id, and digits only: customers.id} for one business.
    Look up the stored form first, so "263..." and "+263..." rows keep their own ids."""
    rows = fetch_all(
        lambda: supabase.table("customers").select("id, phone").eq("business_id", business_id).order("id")
    )
    ids = {re.sub(r"\D", "", str(r["phone"])): r["id"] for r in rows if r.get("phone")}
    ids.update({str(r["phone"]): r["id"] for r in rows if r.get("phone")})
    return ids


def all_orders(business_id: int, phone: str) -> list[dict]:
    variants = phone_variants(phone)
    return fetch_all(
        lambda: supabase.table("orders").select("*").eq("business_id", business_id)
        .in_("customer_phone", variants).order("id", desc=True)
    )


def orders_page(business_id: int, phone: str, limit: int, before: int | None) -> list[dict]:
    q = (supabase.table("orders").select("*").eq("business_id", business_id)
         .in_("customer_phone", phone_variants(phone)))
    if before is not None:
        q = q.lt("id", before)
    return q.order("id", desc=True).limit(limit).execute().data or []


def bookings(business_id: int, phone: str, limit: int) -> list[dict]:
    return (supabase.table("bookings").select("*").eq("business_id", business_id)
            .in_("customer_phone", phone_variants(phone))
            .order("booking_date", desc=True).limit(limit).execute().data) or []
