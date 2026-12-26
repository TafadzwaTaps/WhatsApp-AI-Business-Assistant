"""Customer profile and history: composition, tenant isolation, paging and partial failures."""
import types

import pytest
from fastapi import HTTPException

import crud
from crud import crm, customer_notes
from routes import crm_routes as routes
from services import crm_profile

OWNER_A = {"username": "a", "role": "business", "business_id": 1}
OWNER_B = {"username": "b", "role": "business", "business_id": 2}


class _Query:
    def __init__(self, db, name):
        self.db, self.name, self.tests, self.key, self.desc, self.n, self.span = db, name, [], None, False, None, None

    def select(self, *a):
        return self

    def eq(self, col, val):
        col = col.split("->>")
        self.tests.append(lambda r: (r.get(col[0]) or {}).get(col[1]) == val if len(col) == 2 else r.get(col[0]) == val)
        return self

    def in_(self, col, values):
        self.tests.append(lambda r: r.get(col) in values)
        return self

    def lt(self, col, val):
        self.tests.append(lambda r: r.get(col) < val)
        return self

    def order(self, col, desc=False):
        self.key, self.desc = col, desc
        return self

    def limit(self, n):
        self.n = n
        return self

    def range(self, start, end):
        self.span = (start, end)
        return self

    def execute(self):
        if self.name in self.db.broken:
            raise RuntimeError("secret database detail")
        rows = [r for r in self.db.tables.get(self.name, []) if all(t(r) for t in self.tests)]
        if self.key:
            rows.sort(key=lambda r: r.get(self.key) or "", reverse=self.desc)
        if self.span:
            rows = rows[self.span[0]: self.span[1] + 1]
        return types.SimpleNamespace(data=rows[: self.n])


class _Db:
    def __init__(self):
        self.broken = set()
        phone = "263771000111"
        self.tables = {
            "orders": [
                {"id": 1, "business_id": 1, "customer_phone": phone, "product_name": "Bread", "quantity": 2,
                 "total_price": 3, "status": "delivered", "payment_status": "paid", "payment_reference": "PRIVATE"},
                {"id": 2, "business_id": 1, "customer_phone": "+" + phone, "total_price": 10, "status": "pending",
                 "payment_status": "pending", "items": [{"name": "Cake", "qty": 1, "price": 10}]},
                {"id": 3, "business_id": 1, "customer_phone": phone, "total_price": 50, "status": "cancelled",
                 "payment_status": "paid"},
                {"id": 4, "business_id": 2, "customer_phone": phone, "total_price": 999, "status": "delivered",
                 "payment_status": "paid"},
            ],
            "whatsapp_marketing_consent_current": [{"business_id": 1, "phone": "263771000111", "status": "opted_in"}],
            "bookings": [
                {"id": 7, "business_id": 1, "customer_phone": phone, "booking_date": "2026-12-01"},
                {"id": 8, "business_id": 2, "customer_phone": phone, "booking_date": "2026-12-02"},
            ],
            "acquisition_events": [
                {"business_id": 1, "event_type": "conversation_started", "metadata": {"phone": phone},
                 "created_at": "2026-11-01T09:00:00+00:00"},
            ],
        }

    def table(self, name):
        return _Query(self, name)


@pytest.fixture
def db(monkeypatch):
    fake = _Db()
    monkeypatch.setattr(crm, "supabase", fake)
    monkeypatch.setattr(crm_profile, "supabase", fake)
    owners = {11: 1, 21: 2}
    monkeypatch.setattr(crud, "get_customer_by_id",
                        lambda cid, bid: {"id": cid, "phone": "263771000111"} if owners.get(cid) == bid else None)
    monkeypatch.setattr(crud, "get_user_memory",
                        lambda phone, bid: {"customer_name": f"Name in business {bid}", "order_count": 2})
    monkeypatch.setattr(customer_notes, "list_notes", lambda cid, bid, limit=100: [{}, {}])
    monkeypatch.setattr(routes, "_has_bookings_plan", lambda user: True)
    return fake


def test_profile_composes_every_source(db):
    out = routes.customer_profile(11, user=OWNER_A)
    assert out["customer"]["name"] == "Name in business 1"
    # order 2 is stored with "+" and is unpaid, order 3 is cancelled, order 4 is another business
    assert out["stats"] == {"order_count": 3, "paid_order_count": 1, "paid_total": 3.0}
    assert out["booking_count"] == 1
    assert out["segment"] == "regular"
    assert out["marketing_consent"] == "opted_in"
    assert out["notes_count"] == 2
    assert out["first_contact_at"] == "2026-11-01T09:00:00+00:00"
    assert out["partial"] == []


@pytest.mark.parametrize("endpoint", [routes.customer_profile, routes.customer_orders, routes.customer_bookings])
def test_another_business_gets_404(db, endpoint):
    with pytest.raises(HTTPException) as err:
        endpoint(11, user=OWNER_B)
    assert err.value.status_code == 404


def test_history_only_holds_this_business_and_no_payment_reference(db):
    out = routes.customer_orders(11, limit=25, before=None, user=OWNER_A)
    assert [o["id"] for o in out["items"]] == [3, 2, 1]
    assert "PRIVATE" not in str(out)
    assert out["items"][2]["items"] == [{"name": "Bread", "quantity": 2, "price": None}]
    assert [b["id"] for b in routes.customer_bookings(11, limit=50, user=OWNER_A)["items"]] == [7]


def test_orders_are_paged(db):
    first = routes.customer_orders(11, limit=2, before=None, user=OWNER_A)
    assert [o["id"] for o in first["items"]] == [3, 2] and first["next_before"] == 2
    last = routes.customer_orders(11, limit=2, before=2, user=OWNER_A)
    assert [o["id"] for o in last["items"]] == [1] and last["next_before"] is None


def test_a_failed_source_is_named_instead_of_shown_as_zero(db):
    db.broken.add("orders")
    out = routes.customer_profile(11, user=OWNER_A)
    assert out["stats"] is None and out["partial"] == ["orders"]
    with pytest.raises(HTTPException) as err:
        routes.customer_orders(11, limit=25, before=None, user=OWNER_A)
    assert err.value.status_code == 500 and "secret" not in err.value.detail


def test_without_the_bookings_plan_no_booking_count(db, monkeypatch):
    monkeypatch.setattr(routes, "_has_bookings_plan", lambda user: False)
    assert routes.customer_profile(11, user=OWNER_A)["booking_count"] is None


def test_segment_rows_carry_the_customer_id(db, monkeypatch):
    from routes import business_routes
    db.tables["customers"] = [{"id": 11, "business_id": 1, "phone": "+263771000111"},
                              {"id": 21, "business_id": 2, "phone": "263771000111"}]
    monkeypatch.setattr(business_routes.crud, "get_customers_by_segment",
                        lambda bid, seg: [{"phone": "263771000111"}, {"phone": "263000"}])
    rows = business_routes.crm_segment_customers("all", user=OWNER_A)
    assert [r["customer_id"] for r in rows] == [11, None]


def test_checkout_orders_store_items_as_a_json_string(db):
    db.tables["orders"] = [{"id": 9, "business_id": 1, "customer_phone": "263771000111", "product_name": "Bread, Cake",
                            "quantity": 3, "items": '[{"name": "Bread", "qty": 2, "price": 1.5}, {"name": "Cake", "qty": 1, "price": 10}]'}]
    items = routes.customer_orders(11, limit=25, before=None, user=OWNER_A)["items"][0]["items"]
    assert [(i["name"], i["quantity"], i["price"]) for i in items] == [("Bread", 2, 1.5), ("Cake", 1, 10)]


def test_a_consent_outage_is_not_shown_as_not_recorded(db):
    db.broken.add("whatsapp_marketing_consent_current")
    out = routes.customer_profile(11, user=OWNER_A)
    assert out["marketing_consent"] is None and out["partial"] == ["consent"]
