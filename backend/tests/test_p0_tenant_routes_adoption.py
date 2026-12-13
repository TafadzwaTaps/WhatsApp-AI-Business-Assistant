"""P0 TENANT ADOPTION: regressions for the handlers that now take tenant identity from
core.tenant.require_business_id. Own tenant keeps working; another tenant's row is 404 and unchanged.
Reuses the in-memory fake database and synthetic two-tenant data of test_p0_tenant_isolation.py."""
import ast
import asyncio
import copy
import pathlib
import re

import pytest
from fastapi import HTTPException

from test_p0_tenant_isolation import A, B, USER_A, _row, db  # noqa: F401  (db is a fixture)

NO_TENANT = {"username": "root", "role": "superadmin", "business_id": None}


def _expect(status, fn, *args):
    with pytest.raises(HTTPException) as e:
        out = fn(*args)
        if asyncio.iscoroutine(out):
            asyncio.run(out)
    assert e.value.status_code == status
    return e.value


def _other_tenant_rows(db):
    return copy.deepcopy({t: [r for r in rows if r.get("business_id") == B] for t, rows in db.t.items()})


# ── static guard: every tenant route takes identity through require_business_id ──

@pytest.mark.parametrize("module", ["business_routes", "chat_routes", "ux_routes", "expansion_routes",
                                    "marketing_routes"])
def test_route_handlers_do_not_read_business_id_directly(module):
    source = (pathlib.Path(__file__).parent.parent / "routes" / f"{module}.py").read_text(encoding="utf-8")
    # /analytics/{business_id} allows superadmin by design; trial/referral/marketing copy are not migrated, and
    # onboarding/health deliberately tolerate a session with no business.
    offenders = []
    for node in ast.parse(source).body:
        if not isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef)) or not node.decorator_list:
            continue
        body = ast.get_source_segment(source, node)
        if node.name not in ("get_analytics", "onboarding_status", "platform_health") and not re.search("trial|referral|launch_copy|marketing_copy", node.name) and ('user["business_id"]' in body or "user['business_id']" in body):
            offenders.append(node.name)
    assert offenders == []


def test_session_without_business_is_403_and_changes_nothing(db):
    import routes.business_routes as br
    import routes.chat_routes as cr
    import routes.expansion_routes as ex
    import routes.ux_routes as ux
    before = copy.deepcopy(db.t)
    for fn, args in [
        (br.get_products, ()), (br.get_orders, ()), (br.update_product, (1, {"name": "x"})),
        (br.delete_product, (1,)), (cr.chat_messages, (10, 50, 0)), (cr.mark_read, (10,)),
        (cr.clear_conversation, (10,)), (cr.delete_conversation, (10,)), (ux.get_agent_notes, (10,)),
    ]:
        _expect(403, fn, *args, NO_TENANT)
    _expect(403, ex.update_booking_status, 1, "cancelled", NO_TENANT, None)
    assert db.t == before


# ── conversations / customers ────────────────────────────────────────────────

def test_own_conversation_read_mark_and_delete(db):
    import routes.chat_routes as cr
    other = _other_tenant_rows(db)
    assert [m["text"] for m in cr.chat_messages(10, 50, 0, USER_A)["messages"]] == ["a"]
    assert cr.mark_read(10, USER_A) == {"ok": True, "customer_id": 10}
    assert asyncio.run(cr.delete_conversation(10, USER_A))["ok"] is True
    assert not [m for m in db.t["messages"] if m["customer_id"] == 10]
    assert _other_tenant_rows(db) == other


def test_clear_own_conversation_and_delete_own_message(db):
    import routes.chat_routes as cr
    other = _other_tenant_rows(db)
    assert cr.delete_single_message(1, USER_A) == {"ok": True, "deleted_id": 1}
    assert cr.clear_conversation(10, USER_A)["ok"] is True
    assert _other_tenant_rows(db) == other


def test_chat_customer_list_and_close_info_are_tenant_scoped(db):
    import routes.chat_routes as cr
    assert {c["id"] for c in cr.chat_customers(None, USER_A)} == {10}
    assert cr.close_info(10, USER_A)["customer_id"] == 10
    _expect(404, cr.close_info, 20, USER_A)


def test_own_agent_notes_work(db):
    import routes.ux_routes as ux
    other = _other_tenant_rows(db)
    assert ux.get_agent_notes(10, USER_A)["notes"] == []
    assert _other_tenant_rows(db) == other


# ── orders / products / bookings ─────────────────────────────────────────────

def test_order_and_product_lists_contain_only_own_rows(db):
    import routes.business_routes as br
    assert {o["id"] for o in br.get_orders(USER_A)} == {100}
    assert {p["id"] for p in br.get_products(USER_A)} == {1}


def test_own_product_update_and_delete(db):
    import routes.business_routes as br
    other = _other_tenant_rows(db)
    br.update_product(1, {"name": "renamed"}, USER_A)
    assert _row(db, "products", 1)["name"] == "renamed"
    br.delete_product(1, USER_A)
    assert [p["id"] for p in db.t["products"]] == [2]
    assert _other_tenant_rows(db) == other


def test_own_booking_status_change_and_other_tenant_404(db):
    import routes.expansion_routes as ex
    other = _other_tenant_rows(db)
    assert ex.update_booking_status(1, "confirmed", USER_A, None)["booking"]["status"] == "confirmed"
    err = _expect(404, ex.update_booking_status, 2, "cancelled", USER_A, None)
    assert err.detail == "Booking not found"
    assert _other_tenant_rows(db) == other


def test_booking_status_error_does_not_leak_exception_text(monkeypatch):
    import core.db as core_db
    import routes.expansion_routes as ex

    class Boom:
        def table(self, _name):
            raise RuntimeError("secret-internal-detail")

    monkeypatch.setattr(core_db, "supabase", Boom())
    err = _expect(500, ex.update_booking_status, 1, "confirmed", USER_A, None)
    assert err.detail == "Internal server error"


def test_marketing_analytics_use_only_the_session_business(monkeypatch):
    import routes.marketing_routes as mk
    import services.acquisition_service as svc
    seen = []
    monkeypatch.setattr(svc, "get_acquisition_stats", lambda bid: seen.append(bid) or {})
    mk.get_acquisition_analytics(USER_A)
    _expect(403, mk.get_acquisition_analytics, NO_TENANT)
    assert seen == [A]
