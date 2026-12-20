"""A database error during PayPal order lookup or event claim answers 503 (PayPal redelivers) and the
redelivery settles the order exactly once. A missing order keeps its normal 200 answer."""
import pytest

import crud.orders as orders
import workflows.order_lifecycle as ol

from test_phase3_payments import hook, _event, cr, ledger   # noqa: F401  (hook is a fixture)
from test_phase3_payments_extra import _paid                 # noqa: F401

URL = "/payments/paypal/webhook"


def _flaky(monkeypatch, obj, name, after=False):
    """Make obj.name raise once (after=True: the write lands, then the reply is lost)."""
    real, left = getattr(obj, name), [1]

    def fn(*a, **k):
        if left:
            left.pop()
            if after:
                real(*a, **k)
            raise RuntimeError("database unavailable")
        return real(*a, **k)
    monkeypatch.setattr(obj, name, fn)


@pytest.mark.parametrize("target,after", [("lookup", False), ("claim", False), ("claim", True)])
def test_capture_is_retried_after_503_and_paid_once(hook, monkeypatch, target, after):
    c, st = hook
    obj, name = (cr.crud, "get_order_by_paypal_id") if target == "lookup" else (ledger, "claim")
    _flaky(monkeypatch, obj, name, after)
    assert c.post(URL, json=_event()).status_code == 503
    assert st["claims"] == [] and st["notes"] == []
    assert c.post(URL, json=_event()).json()["paid"] is True
    assert c.post(URL, json=_event()).json()["detail"] == "duplicate_event"
    assert len(st["claims"]) == 1 and len(st["notes"]) == 1


def test_fallback_lookup_by_custom_id_failing_is_503(hook, monkeypatch):
    c, st = hook
    monkeypatch.setattr(cr.crud, "get_order_by_paypal_id", lambda t: None)
    _flaky(monkeypatch, ol, "get_order")
    assert c.post(URL, json=_event()).status_code == 503
    assert c.post(URL, json=_event()).json()["paid"] is True


def test_failed_reread_after_a_lost_claim_race_releases_the_event(hook, monkeypatch):
    c, st = hook
    monkeypatch.setattr(cr.crud, "claim_order_paid", lambda *a: False)
    _flaky(monkeypatch, ol, "get_order")
    assert c.post(URL, json=_event()).status_code == 503
    assert c.post(URL, json=_event()).json()["detail"] == "already_paid"


@pytest.mark.parametrize("target,after", [("lookup", False), ("claim", False), ("claim", True)])
def test_refund_is_retried_after_503_and_recorded_once(hook, monkeypatch, target, after):
    c, st = hook
    _paid(st)
    obj, name = (cr.crud, "get_order_by_paypal_id") if target == "lookup" else (ledger, "claim")
    _flaky(monkeypatch, obj, name, after)
    event = _event("PAYMENT.CAPTURE.REFUNDED", "EV-R", "10.00")
    assert c.post(URL, json=event).status_code == 503
    assert st["payments"] == []
    assert c.post(URL, json=event).json()["refunded"] is True
    assert len(st["payments"]) == 1


def test_a_missing_order_keeps_its_answers(hook, monkeypatch):
    c, _ = hook
    monkeypatch.setattr(cr.crud, "get_order_by_paypal_id", lambda t: None)
    monkeypatch.setattr(ol, "get_order", lambda oid: None)
    done = c.post(URL, json=_event())
    assert done.status_code == 200 and done.json() == {"status": "error", "detail": "Order not found"}
    refund = c.post(URL, json=_event("PAYMENT.CAPTURE.REFUNDED", "EV-R"))
    assert refund.status_code == 200 and refund.json() == {"status": "ok", "detail": "order_not_found"}


def test_lookup_raises_on_database_error_and_returns_none_when_absent(monkeypatch):
    class Q:
        def __init__(self, fail): self.fail, self.data = fail, []
        def table(self, *a): return self
        select = eq = limit = table

        def execute(self):
            if self.fail:
                raise RuntimeError("database unavailable")
            return self
    monkeypatch.setattr(orders, "supabase", Q(False))
    assert orders.get_order_by_paypal_id("PP-1") is None
    monkeypatch.setattr(orders, "supabase", Q(True))
    with pytest.raises(RuntimeError):
        orders.get_order_by_paypal_id("PP-1")
