"""Lifecycle restriction (BILLING_RESTRICT_LAPSED_SUBSCRIPTIONS): every state, flag off and on."""
from datetime import datetime, timedelta, timezone

import pytest
from fastapi import HTTPException

from core import plan_guard as pg

FLAG = "BILLING_RESTRICT_LAPSED_SUBSCRIPTIONS"


def _iso(days):
    return (datetime.now(timezone.utc) + timedelta(days=days)).isoformat()


def _row(status, tier="growth", trial=None, failed=None):
    return {"billing_status": status, "subscription_tier": tier,
            "trial_ends_at": trial, "payment_failed_at": failed}


# name -> (row, restricted with flag off, restricted with flag on, premium (GROWTH) entitled)
STATES = {
    "trial_active":          (lambda: _row("trialing", "free", _iso(5)), False, False, True),
    "trial_in_24h_grace":    (lambda: _row("trialing", "free", _iso(-0.5)), False, False, False),
    "trial_expired":         (lambda: _row("trialing", "free", _iso(-3)), True, True, False),
    "active":                (lambda: _row("active"), False, False, True),
    "cancel_scheduled":      (lambda: _row("active"), False, False, True),
    "cancelled_ended":       (lambda: _row("cancelled", "free"), False, True, False),
    "past_due_in_grace":     (lambda: _row("past_due", failed=_iso(-1)), False, False, True),
    "past_due_beyond_grace": (lambda: _row("past_due", failed=_iso(-4)), False, True, False),
    "unpaid":                (lambda: _row("unpaid"), False, True, False),
    "paused":                (lambda: _row("paused"), False, True, False),
}


@pytest.fixture(autouse=True)
def _clean(monkeypatch):
    monkeypatch.delenv(FLAG, raising=False)
    monkeypatch.delenv("BILLING_PAST_DUE_GRACE_DAYS", raising=False)
    pg._LAST_GOOD_PLAN.clear()
    yield
    pg._LAST_GOOD_PLAN.clear()


def use(monkeypatch, name, flag):
    row = STATES[name][0]()
    monkeypatch.setattr(pg, "_read_plan_row", lambda bid: row)
    if flag:
        monkeypatch.setenv(FLAG, "1")


@pytest.mark.parametrize("flag", [False, True])
@pytest.mark.parametrize("name", list(STATES))
def test_state_matrix(monkeypatch, name, flag):
    _, off, on, premium = STATES[name]
    use(monkeypatch, name, flag)
    assert pg.get_access_status(1)["restricted"] is (on if flag else off)
    assert pg.automation_restricted(1) is (flag and on)
    assert pg.feature_access("bookings", 1)["allowed"] is premium
    monkeypatch.setattr("crud.ai_usage.count_recent_ai_requests", lambda *a, **k: 0, raising=False)
    quota = pg.check_ai_usage_limit(1)
    assert bool(quota and quota.get("restricted")) is (flag and on)


def test_flag_off_makes_no_extra_read(monkeypatch):
    monkeypatch.setattr(pg, "_read_plan_row", lambda bid: pytest.fail("read with flag off"))
    assert pg.automation_restricted(1) is False


def test_outage_never_restricts(monkeypatch):
    monkeypatch.setenv(FLAG, "1")
    monkeypatch.setattr(pg, "_read_plan_row", lambda bid: (_ for _ in ()).throw(RuntimeError("db")))
    assert pg.automation_restricted(1) is False


@pytest.mark.parametrize("before,after,expected", [
    ("trial_active", "trial_expired", True),
    ("active", "past_due_in_grace", False),
    ("past_due_in_grace", "past_due_beyond_grace", True),
    ("past_due_beyond_grace", "active", False),
    ("cancel_scheduled", "cancelled_ended", True),
    ("cancelled_ended", "active", False),
    ("trial_expired", "active", False),
])
def test_transitions(monkeypatch, before, after, expected):
    use(monkeypatch, before, True)
    pg.get_access_status(1)
    use(monkeypatch, after, True)
    assert pg.automation_restricted(1) is expected


def test_lapsed_403_wording_does_not_claim_a_trial(monkeypatch):
    use(monkeypatch, "unpaid", True)
    with pytest.raises(HTTPException) as e:
        pg.require_not_restricted()({"business_id": 1})
    assert e.value.detail["error"] == "trial_restricted"
    assert "subscription" in e.value.detail["message"]


@pytest.mark.parametrize("name,status", [("unpaid", "lapsed"), ("trial_expired", "lapsed"),
                                         ("active", "ok"), ("past_due_in_grace", "ok")])
@pytest.mark.parametrize("flag", [False, True])
def test_scheduled_campaign_send_check(monkeypatch, name, status, flag):
    from routes.growth_routes import _campaign_entitlement
    use(monkeypatch, name, flag)
    assert _campaign_entitlement(1) == status


# ── WhatsApp conversation hook ──────────────────────────────────────────────

@pytest.fixture
def bot(monkeypatch):
    from services import ai, _ai_state
    state = {"state": "browsing", "handoff": False, "core": 0}
    ai._LAPSE_NOTICE_SENT.clear()
    monkeypatch.setattr(ai, "_get_state", lambda p, b: state["state"])
    monkeypatch.setattr(_ai_state, "is_in_human_handoff", lambda p, b: state["handoff"])
    monkeypatch.setattr("core.platform_controls.is_paused", lambda f: False)
    monkeypatch.setattr("services.restrictions.feature_blocked", lambda b, f: False)
    monkeypatch.setattr("services._ai_lifecycle.expire_stale", lambda p, b: None)
    monkeypatch.setattr(ai, "_get_session", lambda p, b: {})

    def core(**kw):
        state["core"] += 1
        return "core reply"
    monkeypatch.setattr(ai, "_generate_reply_core", core)

    def say(text="2 sadza", **kw):
        return ai.generate_reply(text, "263700000000", 1, "Biz", [], **kw)
    state["say"] = say
    return state


@pytest.mark.parametrize("flag", [False, True])
@pytest.mark.parametrize("name", list(STATES))
def test_whatsapp_reply(monkeypatch, bot, name, flag):
    use(monkeypatch, name, flag)
    reply = bot["say"]()
    if flag and STATES[name][2]:
        assert reply == pg.CUSTOMER_PAUSE_MESSAGE and bot["core"] == 0
        for word in ("subscription", "trial", "payment", "plan"):
            assert word not in reply.lower()
        assert bot["say"]() == "" and bot["core"] == 0        # once per 30 minutes, no engine
    else:
        assert reply == "core reply"


@pytest.mark.parametrize("state", ["awaiting_payment", "awaiting_proof", "awaiting_fulfillment",
                                   "awaiting_address", "awaiting_cancel_confirm", "reschedule_confirm"])
def test_in_flight_orders_can_complete(monkeypatch, bot, state):
    use(monkeypatch, "unpaid", True)
    bot["state"] = state
    assert bot["say"]("paid") == "core reply"


@pytest.mark.parametrize("state", ["browsing", "confirm_order", "checkout", "checkout_booking_confirm",
                                   "booking_confirm", "awaiting_booking_date", "price_changed_confirm",
                                   "order_preview"])
def test_nothing_new_is_started(monkeypatch, bot, state):
    use(monkeypatch, "cancelled_ended", True)
    bot["state"] = state
    assert bot["say"]("yes") == pg.CUSTOMER_PAUSE_MESSAGE and bot["core"] == 0


def test_cancel_handoff_and_agent_echo(monkeypatch, bot):
    use(monkeypatch, "unpaid", True)
    assert bot["say"]("cancel my order") == "core reply"
    bot["handoff"] = True
    assert bot["say"]("hello") == ""                           # never talks over a human
    bot["handoff"] = False
    assert bot["say"]("x", message_is_from_agent=True) == "core reply"


@pytest.mark.parametrize("flag", [False, True])
def test_public_product_checkout(monkeypatch, flag):
    from routes_saas import billing_routes as br
    use(monkeypatch, "unpaid", flag)
    monkeypatch.setattr("services.security.check", lambda *a, **k: None)

    class Reached(Exception):
        pass

    def priced(*a):
        raise Reached
    monkeypatch.setattr(br, "_server_priced_items", priced)
    body = type("B", (), {"business_id": 1, "items": []})()
    if flag:
        with pytest.raises(HTTPException) as e:
            br.billing_product_checkout(body, request=None)
        assert e.value.status_code == 409 and e.value.detail == pg.CUSTOMER_PAUSE_MESSAGE
    else:
        with pytest.raises(Reached):
            br.billing_product_checkout(body, request=None)
