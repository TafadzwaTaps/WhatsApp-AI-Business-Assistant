"""Public booking page: blocked for a restricted business, without leaking billing detail."""
import pytest
from fastapi import HTTPException

from core import plan_guard
from routes import booking_routes as br


class _Stop(Exception):
    pass


def _call(monkeypatch, restricted, reached=None):
    monkeypatch.setattr("services.security.check", lambda *a, **k: None)
    monkeypatch.setattr(br, "_resolve_booking_business", lambda slug: ({"id": 7, "is_service_business": True}, None))
    monkeypatch.setattr(plan_guard, "automation_restricted", lambda bid: restricted)

    def _reached(*a, **k):
        if reached is not None:
            reached.append(True)
        raise _Stop()

    monkeypatch.setattr("services.booking_service.get_bookings_for_customer", _reached)
    monkeypatch.setattr("services.booking_service.create_booking", _reached)
    data = br.PublicBookingCreate.model_construct(service_name="Cut", customer_name="Ada", customer_phone="263700000001", customer_email="",
                                                  notes="", duration_hrs=1.0, booking_date="2030-01-01", start_time="10:00")
    br.public_booking_create("shop", data, object())


def test_restricted_business_takes_no_public_booking(monkeypatch):
    with pytest.raises(HTTPException) as err:
        _call(monkeypatch, True)
    assert err.value.status_code == 409
    assert err.value.detail == plan_guard.CUSTOMER_PAUSE_MESSAGE
    assert not any(w in err.value.detail.lower() for w in ("subscription", "trial", "payment", "plan"))


def test_unrestricted_business_is_not_blocked_by_the_gate(monkeypatch):
    reached = []
    try:
        _call(monkeypatch, False, reached)
    except (_Stop, HTTPException) as err:     # the route may wrap the stubbed booking failure
        assert getattr(err, "detail", "") != plan_guard.CUSTOMER_PAUSE_MESSAGE
    assert reached, "the request never got past the gate to the booking service"
