"""
P0 PLAN work package — subscription enforcement + fail-closed behaviour.
Synthetic data only; no network, no real DB (plan_guard._read_plan_row is stubbed).
"""
from datetime import datetime, timedelta, timezone

import pytest
from fastapi import HTTPException

import core.plan_guard as pg


def _iso(days):
    return (datetime.now(timezone.utc) + timedelta(days=days)).isoformat()


def _row(tier="free", status="free", ends=None, started=None, failed=None):
    return {"subscription_tier": tier, "billing_status": status, "trial_ends_at": ends,
            "trial_started_at": started, "payment_failed_at": failed}


@pytest.fixture(autouse=True)
def _clean(monkeypatch):
    pg._LAST_GOOD_PLAN.clear()
    monkeypatch.delenv("BILLING_PAST_DUE_GRACE_DAYS", raising=False)
    monkeypatch.delenv("BILLING_RESTRICT_LAPSED_SUBSCRIPTIONS", raising=False)
    monkeypatch.delenv("PLAN_GUARD_STALE_MAX_SECONDS", raising=False)
    yield
    pg._LAST_GOOD_PLAN.clear()


def _serve(monkeypatch, row):
    monkeypatch.setattr(pg, "_read_plan_row", lambda bid: row)


def _down(monkeypatch):
    def boom(bid):
        raise RuntimeError("db down")
    monkeypatch.setattr(pg, "_read_plan_row", boom)


def _eff(bid=1):
    p = pg._get_business_plan(bid)
    return pg._normalise_tier(p["tier"], p["billing_status"], p["trial_ends_at"])


# ── Lifecycle entitlements ───────────────────────────────────────────────────

def test_active_trial_has_full_access(monkeypatch):
    _serve(monkeypatch, _row(status="trialing", ends=_iso(10)))
    assert _eff() == "PRO"
    assert pg.get_access_status(1)["restricted"] is False


def test_expired_trial_loses_premium_after_24h_grace(monkeypatch):
    _serve(monkeypatch, _row(status="trialing", ends=_iso(-0.5)))
    assert _eff() == "FREE"
    assert pg.get_access_status(1)["grace_active"] is True
    _serve(monkeypatch, _row(status="trialing", ends=_iso(-2)))
    assert pg.get_access_status(1)["restricted"] is True


def test_active_paid_uses_stored_tier(monkeypatch):
    _serve(monkeypatch, _row(tier="growth", status="active"))
    assert _eff() == "GROWTH"


def test_cancelled_has_no_paid_entitlement_even_with_stale_tier(monkeypatch):
    _serve(monkeypatch, _row(tier="growth", status="cancelled"))
    assert _eff() == "FREE"


def test_past_due_keeps_access_inside_default_3_day_grace(monkeypatch):
    _serve(monkeypatch, _row(tier="starter", status="past_due", failed=_iso(-2)))
    assert _eff() == "STARTER"


def test_past_due_loses_access_after_3_day_grace(monkeypatch):
    _serve(monkeypatch, _row(tier="starter", status="past_due", failed=_iso(-4)))
    assert pg._get_business_plan(1)["billing_status"] == "unpaid"
    assert _eff() == "FREE"


def test_past_due_grace_is_configurable_and_bounded(monkeypatch):
    monkeypatch.setenv("BILLING_PAST_DUE_GRACE_DAYS", "1")
    _serve(monkeypatch, _row(tier="starter", status="past_due", failed=_iso(-2)))
    assert _eff() == "FREE"
    monkeypatch.setenv("BILLING_PAST_DUE_GRACE_DAYS", "garbage")   # falls back to 3, never unlimited
    assert pg._past_due_grace_expired(_iso(-4)) is True
    assert pg._past_due_grace_expired(_iso(-2)) is False


def test_lapsed_subscription_restriction_is_opt_in(monkeypatch):
    _serve(monkeypatch, _row(tier="free", status="cancelled"))
    assert pg.get_access_status(1)["restricted"] is False           # default: unchanged behaviour
    monkeypatch.setenv("BILLING_RESTRICT_LAPSED_SUBSCRIPTIONS", "1")
    assert pg.get_access_status(1)["restricted"] is True
    _serve(monkeypatch, _row(tier="growth", status="active"))
    assert pg.get_access_status(1)["restricted"] is False           # payers never restricted
    _serve(monkeypatch, _row(tier="free", status="free"))
    assert pg.get_access_status(1)["restricted"] is False           # legacy/grandfathered untouched


# ── require_plan enforcement ─────────────────────────────────────────────────

def _call_dep(minimum):
    dep = pg.require_plan(minimum)
    return dep(user={"business_id": 1})


def test_require_plan_blocks_free_from_starter_route(monkeypatch):
    _serve(monkeypatch, _row(tier="free", status="cancelled"))
    with pytest.raises(HTTPException) as e:
        _call_dep("STARTER")
    assert e.value.status_code == 403 and e.value.detail["error"] == "plan_required"


def test_require_plan_allows_growth_on_growth_route(monkeypatch):
    _serve(monkeypatch, _row(tier="growth", status="active"))
    assert _call_dep("GROWTH") == {"business_id": 1}


def test_require_plan_blocks_starter_from_growth_route(monkeypatch):
    _serve(monkeypatch, _row(tier="starter", status="active"))
    with pytest.raises(HTTPException) as e:
        _call_dep("GROWTH")
    assert e.value.status_code == 403


def test_require_not_restricted_blocks_expired_trial(monkeypatch):
    _serve(monkeypatch, _row(status="trialing", ends=_iso(-3)))
    with pytest.raises(HTTPException) as e:
        pg.require_not_restricted()(user={"business_id": 1})
    assert e.value.status_code == 403 and e.value.detail["error"] == "trial_restricted"


def test_feature_access_gates(monkeypatch):
    _serve(monkeypatch, _row(tier="starter", status="active"))
    assert pg.feature_access("campaigns", 1)["allowed"] is True
    assert pg.feature_access("bookings", 1)["allowed"] is False
    assert pg.feature_access("advanced_analytics", 1)["allowed"] is False


def test_product_limit_enforced_for_free_not_for_growth(monkeypatch):
    import types, sys
    class _Q:
        def __init__(s, n): s.n = n
        def table(s, *_): return s
        def select(s, *_): return s
        def eq(s, *_): return s
        def execute(s): return types.SimpleNamespace(data=[{"id": i} for i in range(s.n)])
    monkeypatch.setattr(sys.modules["core.db"], "supabase", _Q(10), raising=False)
    _serve(monkeypatch, _row(tier="free", status="cancelled"))
    assert pg.check_product_limit(1)["error"] == "plan_limit"
    _serve(monkeypatch, _row(tier="growth", status="active"))
    assert pg.check_product_limit(1) is None


# ── Fail-closed ──────────────────────────────────────────────────────────────

def test_plan_lookup_failure_never_grants_or_downgrades_paid(monkeypatch):
    _serve(monkeypatch, _row(tier="growth", status="active"))
    assert _eff() == "GROWTH"                       # warms last-known-good
    _down(monkeypatch)
    info = pg._get_business_plan(1)
    assert info.get("stale") is True and "lookup_failed" not in info
    assert _eff() == "GROWTH"                       # payer is not downgraded by a read error


def test_stale_snapshot_is_bounded(monkeypatch):
    _serve(monkeypatch, _row(tier="growth", status="active"))
    pg._get_business_plan(1)
    _down(monkeypatch)
    monkeypatch.setenv("PLAN_GUARD_STALE_MAX_SECONDS", "0")
    import time; time.sleep(0.01)
    assert pg._get_business_plan(1).get("lookup_failed") is True


def test_stale_snapshot_still_expires_past_due_grace(monkeypatch):
    _serve(monkeypatch, _row(tier="starter", status="past_due", failed=_iso(-4)))
    pg._get_business_plan(1)
    _down(monkeypatch)
    assert pg._get_business_plan(1)["billing_status"] == "unpaid"


def test_lookup_failure_writes_nothing(monkeypatch):
    import sys
    calls = []
    class _Spy:
        def __getattr__(s, n):
            calls.append(n); raise RuntimeError("down")
    monkeypatch.setattr(sys.modules["core.db"], "supabase", _Spy(), raising=False)
    info = pg._get_business_plan(99)
    assert info["lookup_failed"] is True
    assert not {"update", "insert", "upsert", "delete"} & set(calls)


def test_lookup_failure_retries_once_before_giving_up(monkeypatch):
    n = {"c": 0}
    def flaky(bid):
        n["c"] += 1
        if n["c"] == 1:
            raise RuntimeError("blip")
        return _row(tier="starter", status="active")
    monkeypatch.setattr(pg, "_read_plan_row", flaky)
    assert _eff() == "STARTER" and n["c"] == 2


def test_require_plan_unverifiable_plan_is_503_not_grant(monkeypatch):
    _down(monkeypatch)
    with pytest.raises(HTTPException) as e:
        _call_dep("STARTER")
    assert e.value.status_code == 503 and e.value.detail["error"] == "plan_check_unavailable"
    assert _call_dep("FREE") == {"business_id": 1}   # FREE routes unaffected


def test_feature_access_denied_when_unverifiable(monkeypatch):
    _down(monkeypatch)
    assert pg.feature_access("campaigns", 1)["allowed"] is False


def test_access_status_not_restricted_on_lookup_failure(monkeypatch):
    _down(monkeypatch)
    a = pg.get_access_status(1)
    assert a["restricted"] is False and a["lookup_failed"] is True


def test_ai_limit_fails_closed_to_lowest_tier(monkeypatch):
    _down(monkeypatch)
    assert pg.get_ai_daily_limit(1) == pg.PLAN_AI_REQUEST_LIMITS["FREE"]
    monkeypatch.setattr(pg, "_get_business_plan", lambda b: (_ for _ in ()).throw(RuntimeError("x")))
    assert pg.get_ai_daily_limit(1) == pg.PLAN_AI_REQUEST_LIMITS["FREE"]


def test_ai_usage_count_failure_degrades_to_deterministic_path(monkeypatch):
    _serve(monkeypatch, _row(tier="pro", status="active"))
    assert pg.get_ai_daily_limit(1) is None            # genuinely unlimited when verified
    _serve(monkeypatch, _row(tier="growth", status="active"))
    def boom(b, hours=24.0): raise RuntimeError("table missing")
    monkeypatch.setattr("crud.ai_usage.count_recent_ai_requests", boom)
    r = pg.check_ai_usage_limit(1)
    assert r and r["degraded"] is True
    from services import ai_usage_tracker as t
    assert t.business_llm_quota_ok(1) is False         # LLM skipped, conversation continues


def test_ai_unlimited_never_granted_by_error(monkeypatch):
    _down(monkeypatch)
    monkeypatch.setattr("crud.ai_usage.count_recent_ai_requests", lambda b, hours=24.0: 10**6)
    r = pg.check_ai_usage_limit(1)
    assert r and r["error"] == "ai_quota"


def test_product_limit_fails_closed_when_plan_unverifiable(monkeypatch):
    _down(monkeypatch)
    assert pg.check_product_limit(1)["error"] == "plan_check_unavailable"
    monkeypatch.setattr(pg, "_get_business_plan", lambda b: (_ for _ in ()).throw(RuntimeError("x")))
    assert pg.get_product_limit(1) == pg.PLAN_PRODUCT_LIMITS["FREE"]


def test_product_count_failure_fails_closed(monkeypatch):
    import sys
    class _Bad:
        def table(s, *_): raise RuntimeError("down")
    _serve(monkeypatch, _row(tier="free", status="cancelled"))
    monkeypatch.setattr(sys.modules["core.db"], "supabase", _Bad(), raising=False)
    assert pg.check_product_limit(1)["error"] == "plan_check_unavailable"


# ── Stripe webhook: retry semantics / idempotency ────────────────────────────

class _Stripe:
    class Webhook:
        @staticmethod
        def construct_event(payload, sig, secret):
            return {"type": "invoice.paid", "id": "evt_synthetic_1", "livemode": False,
                    "data": {"object": {"id": "in_1"}}}


def _wire(monkeypatch, claim, handler):
    import billing.stripe_service as ss
    import crud.stripe_webhook_events as ev
    monkeypatch.setenv("STRIPE_WEBHOOK_SECRET", "whsec_synthetic")
    monkeypatch.setenv("STRIPE_SECRET_KEY", "sk_test_synthetic")
    monkeypatch.setattr(ss, "_stripe", lambda: _Stripe)
    state = {"failed": 0, "processed": 0}
    monkeypatch.setattr(ev, "already_processed", lambda e: False)
    monkeypatch.setattr(ev, "claim_event", lambda e, t: claim)
    monkeypatch.setattr(ev, "mark_failed", lambda *a: state.__setitem__("failed", state["failed"] + 1))
    monkeypatch.setattr(ev, "mark_processed", lambda *a: state.__setitem__("processed", state["processed"] + 1))
    monkeypatch.setattr(ss, "_on_invoice_paid", handler)
    return ss, state


def test_webhook_transient_failure_returns_5xx_and_stays_retryable(monkeypatch):
    def boom(obj): raise RuntimeError("db down")
    ss, st = _wire(monkeypatch, "process", boom)
    r = ss.handle_stripe_webhook(b"{}", "sig")
    assert r["status"] == 500 and st == {"failed": 1, "processed": 0}


def test_webhook_duplicate_is_acknowledged_without_reprocessing(monkeypatch):
    ran = []
    ss, st = _wire(monkeypatch, "duplicate", lambda o: ran.append(1))
    r = ss.handle_stripe_webhook(b"{}", "sig")
    assert r.get("duplicate") is True and not ran


def test_webhook_concurrent_delivery_asks_stripe_to_retry(monkeypatch):
    ss, st = _wire(monkeypatch, "in_progress", lambda o: None)
    assert ss.handle_stripe_webhook(b"{}", "sig")["status"] == 409


def test_webhook_success_marks_processed(monkeypatch):
    ss, st = _wire(monkeypatch, "process", lambda o: None)
    assert ss.handle_stripe_webhook(b"{}", "sig")["ok"] is True and st["processed"] == 1


def test_billing_route_maps_error_to_non_2xx(monkeypatch):
    import asyncio, types
    import routes_saas.billing_routes as br
    import billing.stripe_service as ss
    monkeypatch.setattr(ss, "handle_stripe_webhook", lambda p, s: {"error": "x", "status": 500})
    async def _body(req): return b"{}"
    import services.security as sec
    monkeypatch.setattr(sec, "read_body_capped", _body)
    req = types.SimpleNamespace(headers={})
    with pytest.raises(HTTPException) as e:
        asyncio.run(br.stripe_webhook(req))
    assert e.value.status_code == 500
