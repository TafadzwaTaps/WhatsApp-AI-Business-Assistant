"""Super Admin can extend a business's free trial: logged, bounded, and kept in step with Stripe."""
from __future__ import annotations

import datetime as dt
import types

import pytest

import services.trials as trials
from test_security_containment import _bearer, app_client, db  # noqa: F401  (fixtures)

URL = "/admin/saas/tenants/{}/extend-trial"
# Only for seeding rows. It is read at import time, so never compare "today + N days" results against it:
# a long suite run puts minutes between import and test. Use _utcnow() around the call instead.
NOW = dt.datetime.now(dt.timezone.utc)


def _utcnow():
    return dt.datetime.now(dt.timezone.utc)


def _row(db, business_id=7):
    return next(r for r in db.rows("businesses") if r["id"] == business_id)


def _extend(client, business_id=7, days=14, reason="customer needs more time", headers=None):
    return client.post(URL.format(business_id), json={"days": days, "reason": reason},
                       headers=headers if headers is not None else _bearer())


def _end(db, business_id=7):
    return dt.datetime.fromisoformat(_row(db, business_id)["trial_ends_at"])


def test_an_active_trial_is_extended_from_its_current_end(app_client, db):
    _row(db).update(billing_status="trialing", trial_ends_at=(NOW + dt.timedelta(days=5)).isoformat())
    r = _extend(app_client, days=14)
    assert r.status_code == 200, r.text
    assert _end(db) == NOW + dt.timedelta(days=19)          # current end + 14, independent of the clock
    assert r.json()["stripe_synced"] is False
    audit, = [a for a in db.rows("admin_audit_logs") if a["action"] == "business.trial_extended"]
    assert audit["reason"] == "customer needs more time" and audit["business_id"] == 7
    assert audit["metadata"]["days"] == 14


def test_an_expired_trial_restarts_from_today(app_client, db):
    _row(db).update(billing_status="expired", trial_ends_at=(NOW - dt.timedelta(days=40)).isoformat())
    before = _utcnow()
    assert _extend(app_client, days=7).status_code == 200
    after = _utcnow()
    assert before + dt.timedelta(days=7) <= _end(db) <= after + dt.timedelta(days=7)
    assert _row(db)["billing_status"] == "trialing"


def test_a_missing_trial_gets_a_start_date(app_client, db):
    assert _extend(app_client, days=30).status_code == 200
    assert _row(db)["trial_started_at"] and _row(db)["billing_status"] == "trialing"


def test_a_paying_business_is_refused(app_client, db):
    _row(db).update(billing_status="active", trial_ends_at=None)
    r = _extend(app_client)
    assert r.status_code == 409 and _row(db)["billing_status"] == "active" and not _row(db)["trial_ends_at"]


@pytest.mark.parametrize("days,reason", [(0, "ok reason"), (91, "ok reason"), (14, ""), (14, "  ")])
def test_bad_requests_change_nothing(app_client, db, days, reason):
    assert _extend(app_client, days=days, reason=reason).status_code == 422
    assert "trial_ends_at" not in _row(db) or not _row(db)["trial_ends_at"]


@pytest.mark.parametrize("headers", [
    {}, _bearer("business", business_id=7), _bearer("business", business_id=7, impersonated_by="root")])
def test_only_the_super_admin_may_extend(app_client, db, headers):
    assert _extend(app_client, headers=headers).status_code in (401, 403)
    assert not _row(db).get("trial_ends_at")


def test_unknown_business(app_client, db):
    assert _extend(app_client, business_id=999).status_code == 404


class _FakeStripe:
    def __init__(self, status="trialing", fail=False):
        self.calls, self.status, self.fail = [], status, fail
        self.Subscription = types.SimpleNamespace(modify=self.modify)

    def modify(self, sub_id, **kw):
        if self.fail:
            raise RuntimeError("stripe down")
        self.calls.append((sub_id, kw))


def _with_stripe(monkeypatch, db, fake):
    from billing import stripe_service
    _row(db).update(billing_status="trialing", stripe_subscription_id="sub_1",
                    trial_ends_at=(NOW + dt.timedelta(days=2)).isoformat())
    monkeypatch.setattr(stripe_service, "_stripe", lambda: fake)
    monkeypatch.setattr(stripe_service, "_owned_subscription",
                        lambda _s, _b: ({"status": fake.status}, None, None))


def test_a_stripe_trial_is_moved_too(app_client, db, monkeypatch):
    fake = _FakeStripe()
    _with_stripe(monkeypatch, db, fake)
    r = _extend(app_client, days=10)
    assert r.status_code == 200 and r.json()["stripe_synced"] is True
    (sub_id, kw), = fake.calls
    assert sub_id == "sub_1" and kw["proration_behavior"] == "none"
    assert kw["trial_end"] == int(_end(db).timestamp())


def test_if_stripe_refuses_nothing_changes(app_client, db, monkeypatch):
    _with_stripe(monkeypatch, db, _FakeStripe(fail=True))
    before = _row(db)["trial_ends_at"]
    r = _extend(app_client)
    assert r.status_code == 409 and "Nothing was changed" in r.json()["detail"]
    assert _row(db)["trial_ends_at"] == before


def test_a_stripe_subscription_past_its_trial_is_left_alone(app_client, db, monkeypatch):
    fake = _FakeStripe(status="canceled")
    _with_stripe(monkeypatch, db, fake)
    r = _extend(app_client)
    assert r.status_code == 200 and r.json()["stripe_synced"] is False and fake.calls == []


def test_the_service_refuses_out_of_range_days_directly(db):
    with pytest.raises(trials.TrialError):
        trials.extend_trial(7, 0)


@pytest.mark.parametrize("status", ["past_due", "cancelled", "canceled", "incomplete"])
def test_billing_problems_are_not_hidden_by_a_trial(app_client, db, status):
    _row(db).update(billing_status=status, trial_ends_at=None)
    r = _extend(app_client)
    assert r.status_code == 409 and _row(db)["billing_status"] == status and not _row(db)["trial_ends_at"]
