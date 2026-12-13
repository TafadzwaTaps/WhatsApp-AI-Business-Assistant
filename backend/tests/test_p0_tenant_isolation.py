"""P0 TENANT: business A's authenticated context must not read, update or delete business B's
customers, orders, products, bookings, messages, campaigns or agent notes, even when A supplies B's
row id. Route handlers are called directly with a user dict (what get_current_user returns), against
a shared in-memory fake database (synthetic data only). Extends tests/test_phase2_tenant_isolation.py."""
import asyncio
import sys

import pytest
from fastapi import HTTPException

from test_phase2_tenant_isolation import _Db  # same in-memory PostgREST fake

import core.db as core_db
import crud.customers as customers_mod
import crud.messages as messages_mod
import crud.orders as orders_mod
import crud.products as products_mod
import crud.businesses as businesses_mod

A, B = 1, 2
USER_A = {"username": "owner-a", "role": "business", "business_id": A}


@pytest.fixture
def db(monkeypatch):
    tables = {
        "customers": [{"id": 10, "business_id": A, "phone": "111", "unread_count": 1},
                      {"id": 20, "business_id": B, "phone": "222", "unread_count": 5}],
        "messages": [{"id": 1, "business_id": A, "customer_id": 10, "text": "a", "direction": "incoming", "created_at": "1"},
                     {"id": 2, "business_id": B, "customer_id": 20, "text": "b-secret", "direction": "incoming", "created_at": "2"}],
        "orders": [{"id": 100, "business_id": A, "status": "pending", "payment_status": "pending", "total_price": 5, "customer_phone": "111"},
                   {"id": 200, "business_id": B, "status": "pending", "payment_status": "awaiting_payment", "total_price": 9, "customer_phone": "222"}],
        "products": [{"id": 1, "business_id": A, "name": "A-prod", "price": 1},
                     {"id": 2, "business_id": B, "name": "B-prod", "price": 2}],
        "bookings": [{"id": 1, "business_id": A, "status": "pending", "customer_phone": "111"},
                     {"id": 2, "business_id": B, "status": "pending", "customer_phone": "222", "order_id": 200}],
        "scheduled_campaigns": [{"id": 7, "business_id": A, "status": "pending"},
                                {"id": 8, "business_id": B, "status": "pending"}],
        "user_memory": [{"id": 1, "business_id": A, "phone": "111", "agent_notes": []},
                        {"id": 2, "business_id": B, "phone": "222", "agent_notes": [{"text": "b-private-note"}]}],
        "carts": [], "chat_messages": [], "businesses": [{"id": A, "name": "A"}, {"id": B, "name": "B"}], "_none": [],
    }
    fake = _Db(tables)
    for mod in (customers_mod, messages_mod, orders_mod, products_mod, businesses_mod):
        if hasattr(mod, "supabase"):
            monkeypatch.setattr(mod, "supabase", fake)
    monkeypatch.setattr(core_db, "supabase", fake, raising=False)
    import workflows.order_lifecycle as ol
    monkeypatch.setattr(ol, "supabase", fake, raising=False)
    monkeypatch.setattr(ol, "_has_col", lambda c: True)
    import services.booking_service as bs
    monkeypatch.setattr(bs, "supabase", fake, raising=False)
    monkeypatch.delenv("ALLOW_SHARED_NUMBER_CROSS_TENANT_REPLY", raising=False)
    return fake


def _row(db, table, rid):
    return next(r for r in db.t[table] if r["id"] == rid)


# ── messages / customers ──────────────────────────────────────────────────────

def test_read_messages_of_other_tenants_customer_is_404(db):
    import routes.chat_routes as cr
    with pytest.raises(HTTPException) as e:
        cr.chat_messages(20, 50, 0, USER_A)
    assert e.value.status_code == 404


def test_get_messages_by_customer_business_filter_hides_other_tenant(db):
    assert messages_mod.get_messages_by_customer(20, business_id=A) == []
    assert [m["text"] for m in messages_mod.get_messages_by_customer(20, business_id=B)] == ["b-secret"]
    assert len(messages_mod.get_messages_by_customer(10)) == 1       # legacy call shape still works


def test_mark_read_and_clear_other_tenants_conversation_is_404(db):
    import routes.chat_routes as cr
    for fn in (cr.mark_read, cr.clear_conversation):
        with pytest.raises(HTTPException) as e:
            fn(20, USER_A)
        assert e.value.status_code == 404
    with pytest.raises(HTTPException) as e:
        asyncio.run(cr.delete_conversation(20, USER_A))
    assert e.value.status_code == 404
    assert _row(db, "customers", 20)["unread_count"] == 5 and _row(db, "messages", 2)


def test_delete_single_message_of_other_tenant_is_refused(db):
    import routes.chat_routes as cr
    with pytest.raises(HTTPException) as e:
        cr.delete_single_message(2, USER_A)
    assert e.value.status_code == 404
    assert _row(db, "messages", 2)["text"] == "b-secret"


def test_chat_send_to_other_tenants_customer_is_404_and_logs_nothing(db):
    import routes.chat_routes as cr
    before = len(db.t["messages"])
    with pytest.raises(HTTPException) as e:
        asyncio.run(cr.chat_send(cr.ChatSendRequest(customer_id=20, text="hi"), USER_A))
    assert e.value.status_code == 404
    assert len(db.t["messages"]) == before


def test_handoff_notes_of_other_tenant_unreadable_and_unwritable(db):
    import routes.ux_routes as ux
    with pytest.raises(HTTPException) as e:
        ux.get_agent_notes(20, USER_A)
    assert e.value.status_code == 404
    with pytest.raises(HTTPException) as e:
        ux.add_agent_note(20, "injected", USER_A)
    assert e.value.status_code == 404
    with pytest.raises(HTTPException) as e:
        ux.handoff_summary(20, USER_A)
    assert e.value.status_code == 404
    assert _row(db, "user_memory", 2)["agent_notes"] == [{"text": "b-private-note"}]


def test_cross_tenant_reply_fallback_is_off_by_default(db):
    import routes.chat_routes as cr
    assert cr._cross_tenant_reply_enabled() is False


# ── orders ────────────────────────────────────────────────────────────────────

def test_other_tenants_order_cannot_be_read_updated_or_invoiced(db):
    import routes.business_routes as br
    from fastapi import HTTPException as H
    with pytest.raises(H) as e:
        br.get_invoice_text(200, USER_A)
    assert e.value.status_code == 404
    with pytest.raises(H) as e:
        br.update_order_status_api(200, br.OrderStatusUpdate(status="confirmed"), USER_A)
    assert e.value.status_code == 404
    assert _row(db, "orders", 200)["status"] == "pending"


def test_payment_reminder_routes_refuse_other_tenants_order(db):
    import routes.business_routes as br
    with pytest.raises(HTTPException) as e:
        asyncio.run(br.reminder_nudge(200, False, USER_A))
    assert e.value.status_code == 404
    with pytest.raises(HTTPException) as e:
        br.reminder_preview(200, USER_A)
    assert e.value.status_code == 404


def test_manual_payment_confirm_refuses_other_tenants_order(db):
    import routes.chat_routes as cr

    class Req:
        async def json(self): return {"order_id": 200, "amount": 9}
    with pytest.raises(HTTPException) as e:
        asyncio.run(cr.manual_payment_confirm(Req(), USER_A))
    assert e.value.status_code == 403
    assert _row(db, "orders", 200)["payment_status"] == "awaiting_payment"


def test_order_crud_scoped(db):
    assert orders_mod.get_order_by_id(200, A) is None
    assert orders_mod.update_order_status(200, A, "cancelled") is None
    assert _row(db, "orders", 200)["status"] == "pending"


# ── products ──────────────────────────────────────────────────────────────────

def test_product_update_delete_and_customers_of_other_tenant_refused(db):
    import routes.business_routes as br
    with pytest.raises(HTTPException) as e:
        br.update_product(2, {"name": "pwned"}, USER_A)
    assert e.value.status_code == 404
    with pytest.raises(HTTPException) as e:
        br.delete_product(2, USER_A)
    assert e.value.status_code == 404
    with pytest.raises(HTTPException) as e:
        br.get_customers_for_product_route(2, USER_A)
    assert e.value.status_code == 404
    assert _row(db, "products", 2)["name"] == "B-prod"


def test_product_patch_cannot_reassign_tenant(db):
    import routes.business_routes as br
    br.update_product(1, {"name": "renamed", "business_id": B}, USER_A)
    assert _row(db, "products", 1)["business_id"] == A


# ── bookings ──────────────────────────────────────────────────────────────────

def test_booking_routes_refuse_other_tenants_booking(db):
    import routes.expansion_routes as ex
    with pytest.raises(HTTPException) as e:
        ex.get_booking_detail(2, USER_A, None)
    assert e.value.status_code == 404
    with pytest.raises(HTTPException) as e:
        ex.update_booking_status(2, "cancelled", USER_A, None)
    assert e.value.status_code == 404
    with pytest.raises(HTTPException) as e:
        ex.cancel_booking_api(2, USER_A, None)
    assert e.value.status_code == 404
    with pytest.raises(HTTPException) as e:
        ex.update_booking_api(2, ex.BookingUpdate(notes="x"), USER_A, None)
    assert e.value.status_code in (404, 409)
    assert _row(db, "bookings", 2)["status"] == "pending"
    assert _row(db, "orders", 200)["status"] == "pending"      # linked order untouched


# ── campaigns ─────────────────────────────────────────────────────────────────

def test_cancel_other_tenants_scheduled_campaign_is_404(db):
    import routes.growth_routes as gr
    with pytest.raises(HTTPException) as e:
        gr.cancel_scheduled_campaign(8, USER_A)
    assert e.value.status_code == 404
    assert _row(db, "scheduled_campaigns", 8)["status"] == "pending"


# ── analytics path parameter ──────────────────────────────────────────────────

def test_analytics_path_business_id_must_match_token(db):
    import routes.business_routes as br
    with pytest.raises(HTTPException) as e:
        br.get_analytics(B, USER_A)
    assert e.value.status_code == 403


# ── core.tenant helpers ───────────────────────────────────────────────────────

def test_require_business_id_only_from_auth_context():
    from core.tenant import require_business_id
    assert require_business_id(USER_A) == A
    for bad in (None, {}, {"business_id": None}, {"business_id": "1"}, {"business_id": 0}, {"business_id": True}):
        with pytest.raises(HTTPException) as e:
            require_business_id(bad)
        assert e.value.status_code == 403


def test_tenant_helpers_scope_get_update_delete(db):
    from core.tenant import get_owned_row, scoped_update, scoped_delete
    assert get_owned_row(db, "products", 1, A)["name"] == "A-prod"
    for call in (lambda: get_owned_row(db, "products", 2, A),
                 lambda: scoped_update(db, "products", 2, A, {"name": "x"}),
                 lambda: scoped_delete(db, "products", 2, A)):
        with pytest.raises(HTTPException) as e:
            call()
        assert e.value.status_code == 404
    assert _row(db, "products", 2)["name"] == "B-prod"
    out = scoped_update(db, "products", 1, A, {"name": "n", "business_id": B, "id": 99})
    assert out["business_id"] == A and out["id"] == 1 and out["name"] == "n"
    assert scoped_delete(db, "products", 1, A)["id"] == 1


# ── shared-number routing ─────────────────────────────────────────────────────

def test_shared_number_ambiguous_or_tiny_selection_does_not_pick_a_business():
    from services.tenant_router import parse_business_selection
    bizs = [{"id": 1, "name": "Chic Shoes"}, {"id": 2, "name": "Chic Cakes"}, {"id": 3, "name": "Zed Hardware"}]
    assert parse_business_selection("hi", bizs) is None          # ordinary greeting
    assert parse_business_selection("a", bizs) is None
    assert parse_business_selection("chic", bizs) is None        # ambiguous: two businesses
    assert parse_business_selection("hardware", bizs)["id"] == 3  # unique partial still works
    assert parse_business_selection("2", bizs)["id"] == 2
    assert parse_business_selection("Chic Cakes", bizs)["id"] == 2
