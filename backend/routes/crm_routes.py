"""
Customer profile and history (read-only). Customers are addressed by numeric id, so phone
numbers do not appear in these URLs.
"""
import logging
from typing import Optional

from fastapi import APIRouter, Depends, HTTPException, Query

import crud
from core.auth import require_business
from core.plan_guard import require_plan
from core.tenant import require_business_id
from crud import crm
from services import crm_profile

log = logging.getLogger("wazibot.crm")
router = APIRouter(tags=["crm"])


def _customer(customer_id: int, business_id: int) -> dict:
    customer = crud.get_customer_by_id(customer_id, business_id)
    if not customer:
        raise HTTPException(404, "Customer not found")
    return customer


def _has_bookings_plan(user: dict) -> bool:
    try:
        require_plan("GROWTH")(user)
        return True
    except HTTPException:
        return False


def _failed(what: str, exc: Exception) -> HTTPException:
    log.error("crm %s failed: %s", what, type(exc).__name__)
    return HTTPException(500, f"Could not load {what}. Please try again.")


@router.get("/crm/customers/{customer_id}/profile")
def customer_profile(customer_id: int, user=Depends(require_business)):
    bid = require_business_id(user)
    customer = _customer(customer_id, bid)
    return crm_profile.build(customer, bid, include_bookings=_has_bookings_plan(user))


@router.get("/crm/customers/{customer_id}/orders")
def customer_orders(
    customer_id: int,
    limit: int = Query(25, ge=1, le=100),
    before: Optional[int] = None,
    user=Depends(require_business),
):
    bid = require_business_id(user)
    customer = _customer(customer_id, bid)
    try:
        rows = crm.orders_page(bid, customer.get("phone") or "", limit + 1, before)
    except Exception as exc:
        raise _failed("orders", exc)
    page = rows[:limit]
    return {"items": [crm_profile.order_view(r) for r in page],
            "next_before": page[-1]["id"] if len(rows) > limit else None}


@router.get("/crm/customers/{customer_id}/bookings")
def customer_bookings(
    customer_id: int,
    limit: int = Query(50, ge=1, le=100),
    user=Depends(require_business),
    _plan=Depends(require_plan("GROWTH")),
):
    bid = require_business_id(user)
    customer = _customer(customer_id, bid)
    try:
        rows = crm.bookings(bid, customer.get("phone") or "", limit)
    except Exception as exc:
        raise _failed("bookings", exc)
    return {"items": [crm_profile.booking_view(r) for r in rows]}
