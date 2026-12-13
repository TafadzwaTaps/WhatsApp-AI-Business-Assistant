"""P0: PAYMENT.CAPTURE.DENIED must belong to the order's stored PayPal order and never reopen a
cancelled or refunded order. Reuses the webhook fixture of test_phase3_payments_pending.py."""
import pytest

from test_phase3_payments_pending import _ord, hook  # noqa: F401  (hook is a fixture)


def _denied(client, pp_order_id=None, event_id="EV-P0"):
    resource = {"custom_id": "9"}
    if pp_order_id:
        resource["supplementary_data"] = {"related_ids": {"order_id": pp_order_id}}
    return client.post("/payments/paypal/webhook", json={
        "id": event_id, "event_type": "PAYMENT.CAPTURE.DENIED", "resource": resource})


def test_denied_for_a_different_paypal_order_changes_nothing(hook):
    c, st = hook
    st["order"] = _ord(payment_status="awaiting_payment", paypal_order_id="PP-MINE")
    out = _denied(c, "PP-OTHER")
    assert out.status_code == 200 and out.json()["status"] == "error"
    assert st["payments"] == [] and st["notes"] == []


def test_denied_for_the_stored_paypal_order_still_marks_it_failed(hook):
    c, st = hook
    st["order"] = _ord(payment_status="awaiting_payment", paypal_order_id="PP-MINE")
    assert _denied(c, "PP-MINE").json() == {"status": "ok"}
    assert st["payments"] == [(9, 1, {"payment_status": "payment_failed"})] and len(st["notes"]) == 1


@pytest.mark.parametrize("closed", [{"status": "cancelled", "payment_status": "awaiting_payment"},
                                    {"status": "pending", "payment_status": "cancelled"}])
def test_denied_never_overwrites_a_cancelled_order(hook, closed):
    c, st = hook
    st["order"] = _ord(paypal_order_id="PP-MINE", **closed)
    assert _denied(c, "PP-MINE").json() == {"status": "ok"}
    assert st["payments"] == [] and st["notes"] == []
