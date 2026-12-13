"""PAYHOOK: a PayPal event for business A's PayPal order can never settle business B's order."""
import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient

import crud
import routes.chat_routes as cr
import services.payment_service as ps
import workflows.order_lifecycle as lifecycle


def _order(oid, biz, pp):
    return {"id": oid, "business_id": biz, "total_price": 5.0, "currency": "USD",
            "payment_status": "pending", "status": "pending", "paypal_order_id": pp}


@pytest.fixture
def hook(monkeypatch):
    orders = {10: _order(10, 1, "PP-A"), 20: _order(20, 2, "PP-B")}
    claims = []
    monkeypatch.setenv("PAYPAL_WEBHOOK_ID", "synthetic")
    monkeypatch.setattr(ps, "verify_paypal_webhook_signature", lambda **k: True)
    monkeypatch.setattr(crud, "get_order_by_paypal_id",
                        lambda pp: next((o for o in orders.values() if o["paypal_order_id"] == pp), None))
    monkeypatch.setattr(lifecycle, "get_order", orders.get)
    monkeypatch.setattr(lifecycle, "update_order_status_supabase", lambda *a, **k: {})
    monkeypatch.setattr(crud, "claim_order_paid", lambda *a: claims.append(a) or True)
    app = FastAPI()
    app.include_router(cr.router)
    client = TestClient(app)

    def post(pp, custom_id):
        return client.post("/payments/paypal/webhook", json={
            "event_type": "PAYMENT.CAPTURE.COMPLETED",
            "resource": {"custom_id": custom_id, "amount": {"value": "5.00", "currency_code": "USD"},
                         "supplementary_data": {"related_ids": {"order_id": pp}}}}).json()

    return post, claims


def test_custom_id_cannot_redirect_a_payment_to_another_business(hook):
    post, claims = hook
    assert post("PP-A", "20")["order_id"] == 10
    assert [c[:2] for c in claims] == [(10, 1)]


def test_unknown_paypal_order_cannot_settle_an_order_bound_to_another(hook):
    post, claims = hook
    assert post("PP-OTHER", "20")["status"] == "error"
    assert claims == []
