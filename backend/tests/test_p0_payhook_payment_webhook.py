"""PAYHOOK: /payment/webhook tenant isolation, authentication, amount/currency and replay behaviour.
Runs the real claim_order_paid filter against an in-memory orders table; no network, no real provider."""
import types

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient

import crud
import crud.orders as orders_mod
import routes.webhook_routes as wr
import workflows.order_lifecycle as lifecycle

A, B = 1, 2
SECRET = "synthetic-secret"


class _Query:
    def __init__(self, rows):
        self.rows, self.filters, self.patch, self.claim = rows, {}, None, False

    def update(self, patch):
        self.patch = patch
        return self

    def eq(self, col, val):
        self.filters[col] = val
        return self

    def or_(self, _expr):
        self.claim = True
        return self

    def execute(self):
        hit = [r for r in self.rows if all(r.get(k) == v for k, v in self.filters.items())]
        if self.claim:
            hit = [r for r in hit if r.get("payment_status") not in ("paid", "refunded", "cancelled")]
        for r in hit:
            r.update(self.patch or {})
        return types.SimpleNamespace(data=[dict(r) for r in hit])


def _order(oid, biz, total, **kw):
    return {"id": oid, "business_id": biz, "total_price": total, "currency": "USD",
            "payment_status": "pending", "status": "pending", "customer_phone": "", **kw}


@pytest.fixture
def env(monkeypatch):
    for k in ("PAYMENT_WEBHOOK_BUSINESS_IDS", "PAYMENT_WEBHOOK_REQUIRE_BUSINESS_ID",
              "PAYMENT_WEBHOOK_REQUIRE_CURRENCY"):
        monkeypatch.delenv(k, raising=False)
    monkeypatch.setenv("PAYMENT_WEBHOOK_SECRET", SECRET)
    rows = [_order(10, A, 5.0), _order(20, B, 9.0)]
    monkeypatch.setattr(orders_mod, "supabase", types.SimpleNamespace(table=lambda _n: _Query(rows)))
    monkeypatch.setattr(lifecycle, "_has_col", lambda _c: True)
    monkeypatch.setattr(wr, "get_order", lambda oid: next((dict(r) for r in rows if r["id"] == oid), None))
    monkeypatch.setattr(wr, "update_order_status_supabase", lambda *a, **k: {})
    app = FastAPI()
    app.include_router(wr.router)
    client = TestClient(app)

    def post(body, secret=SECRET):
        headers = {} if secret is None else {"X-Payment-Webhook-Secret": secret}
        return client.post("/payment/webhook", json=body, headers=headers)

    return types.SimpleNamespace(post=post, rows={r["id"]: r for r in rows}, mp=monkeypatch)


def _unpaid(env, *ids):
    return all(env.rows[i]["payment_status"] == "pending" for i in ids)


@pytest.mark.parametrize("secret", [None, "", "wrong"])
def test_bad_or_missing_secret_changes_nothing(env, secret):
    assert env.post({"reference": "ORDER-20", "amount": 9}, secret).status_code == 403
    assert _unpaid(env, 10, 20)


def test_unset_secret_fails_closed(env):
    env.mp.setenv("PAYMENT_WEBHOOK_SECRET", "  ")
    assert env.post({"reference": "ORDER-20", "amount": 9}, "").status_code == 503
    assert _unpaid(env, 10, 20)


def test_existing_two_field_caller_still_works_and_only_touches_its_order(env):
    assert env.post({"reference": "ORDER-10", "amount": 5}).json()["success"] is True
    assert env.rows[10]["payment_status"] == "paid" and _unpaid(env, 20)


def test_business_a_payment_amount_cannot_settle_business_b_order(env):
    assert env.post({"reference": "ORDER-20", "amount": 5}).status_code == 400
    assert _unpaid(env, 10, 20)


def test_payload_business_a_cannot_settle_business_b_order(env):
    r = env.post({"reference": "ORDER-20", "amount": 9, "business_id": A})
    missing = env.post({"reference": "ORDER-999", "amount": 9, "business_id": A})
    assert r.status_code == missing.status_code == 404
    assert _unpaid(env, 10, 20)


def test_allowlist_blocks_other_tenants_without_revealing_the_total(env):
    env.mp.setenv("PAYMENT_WEBHOOK_BUSINESS_IDS", str(A))
    r = env.post({"reference": "ORDER-20", "amount": 1})
    assert r.status_code == 404 and "9" not in r.json()["detail"]
    assert env.post({"reference": "ORDER-10", "amount": 5}).status_code == 200
    assert _unpaid(env, 20)


def test_malformed_allowlist_fails_closed(env):
    env.mp.setenv("PAYMENT_WEBHOOK_BUSINESS_IDS", "1;2")
    assert env.post({"reference": "ORDER-10", "amount": 5}).status_code == 503
    assert _unpaid(env, 10, 20)


@pytest.mark.parametrize("flag", ["PAYMENT_WEBHOOK_REQUIRE_BUSINESS_ID", "PAYMENT_WEBHOOK_REQUIRE_CURRENCY"])
def test_strict_flags_reject_the_missing_field(env, flag):
    env.mp.setenv(flag, "1")
    assert env.post({"reference": "ORDER-10", "amount": 5}).status_code == 400
    assert _unpaid(env, 10)
    assert env.post({"reference": "ORDER-10", "amount": 5, "business_id": A, "currency": "usd"}).status_code == 200


def test_wrong_currency_is_rejected(env):
    assert env.post({"reference": "ORDER-10", "amount": 5, "currency": "ZAR"}).status_code == 400
    assert _unpaid(env, 10)


@pytest.mark.parametrize("amount", [0, -5, "nan", "inf"])
def test_unusable_amounts_are_rejected(env, amount):
    env.rows[10]["total_price"] = None
    assert env.post({"reference": "ORDER-10", "amount": amount}).status_code == 400
    assert _unpaid(env, 10)


@pytest.mark.parametrize("ref", ["ORDER-10-" + "x" * 100, "ORDER-10\n*Send money here*"])
def test_oversized_or_control_character_references_are_rejected(env, ref):
    assert env.post({"reference": ref, "amount": 5}).status_code == 400
    assert _unpaid(env, 10)


def test_replay_runs_side_effects_once_and_cannot_revive_a_refund(env):
    claims = []
    real = crud.claim_order_paid
    env.mp.setattr(crud, "claim_order_paid", lambda *a: claims.append(real(*a)) or claims[-1])
    body = {"reference": "ORDER-10", "amount": 5}
    assert env.post(body).status_code == 200
    assert env.post(body).status_code == 200
    assert claims == [True]
    env.rows[10]["payment_status"] = "refunded"
    env.mp.setattr(crud, "alert_owner_payment_on_closed_order", lambda *a: None)
    assert env.post(body).json()["success"] is False
    assert env.rows[10]["payment_status"] == "refunded"
