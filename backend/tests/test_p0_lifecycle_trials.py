"""Trial reuse (TRIAL_REUSE_CHECK) and preserving trial days at checkout (STRIPE_PRESERVE_TRIAL_DAYS).
Stripe and Supabase are fakes; no network."""
from datetime import datetime, timedelta, timezone

import pytest

from billing import stripe_service as svc
from billing import trial_policy as tp
from test_billing_lifecycle import env  # noqa: F401  (fake Stripe + DB fixture)


class _Q:
    def __init__(self, db, name):
        self.db, self.name, self.op, self.payload, self.f = db, name, "select", None, {}

    def select(self, *a, **k): return self
    def insert(self, row): self.op, self.payload = "insert", row; return self
    def update(self, row): self.op, self.payload = "update", row; return self
    def eq(self, c, v): self.f[c] = v; return self
    def ilike(self, c, v): return self
    def limit(self, n): return self

    def execute(self):
        res = type("R", (), {"data": []})()
        if self.name == "trial_claims":
            if self.db.no_table:
                raise RuntimeError("relation trial_claims does not exist")
            key = (self.payload["identity_type"], self.payload["identity_hash"])
            if key in self.db.claims:
                raise RuntimeError("23505 duplicate key value")
            self.db.claims.add(key)
        elif self.op == "update":
            self.db.updates.append((self.f.get("id"), self.payload))
        elif self.op == "select":
            res.data = self.db.rows
        return res


class DB:
    def __init__(self, rows=(), no_table=False):
        self.rows, self.no_table, self.claims, self.updates = list(rows), no_table, set(), []

    def table(self, name): return _Q(self, name)


@pytest.fixture
def db(monkeypatch):
    d = DB()
    import core.db as coredb
    monkeypatch.setattr(coredb, "supabase", d, raising=False)
    monkeypatch.setattr(svc, "_log_subscription_event", lambda *a, **k: None)
    monkeypatch.setenv("TRIAL_REUSE_CHECK", "1")
    return d


def test_normalisation():
    assert tp.normalise_email("J.Do+x@GoogleMail.com") == "jdo@gmail.com"
    assert tp.normalise_email("j.do+x@shop.co") == "j.do@shop.co"
    assert tp.normalise_email("nonsense") == ""
    assert tp.normalise_phone("00 263 (77) 123-4567") == "263771234567"
    assert tp.normalise_phone("123") == ""


def test_off_by_default_touches_nothing(db, monkeypatch):
    monkeypatch.delenv("TRIAL_REUSE_CHECK")
    assert tp.apply_at_signup(1, "a@b.com", "111", None) is False
    assert not db.claims and not db.updates


@pytest.mark.parametrize("second", [("j.doe+2@gmail.com", None), ("new@b.com", "PHONE1")])
def test_reused_identity_gets_no_new_trial(db, second):
    assert tp.apply_at_signup(1, "jdoe@gmail.com", "PHONE1", None) is False
    assert tp.apply_at_signup(2, second[0], second[1], None) is True
    bid, patch = db.updates[-1]
    assert bid == 2 and patch["billing_status"] == "trialing"
    assert datetime.fromisoformat(patch["trial_ends_at"]) <= datetime.now(timezone.utc)


def test_shared_contact_phone_is_review_only(db):
    tp.apply_at_signup(1, "a@b.com", None, "+263771234567")
    assert tp.apply_at_signup(2, "c@d.com", None, "263 77 123 4567") is False
    assert not db.updates


def test_live_account_match_without_claims_table(db):
    db.no_table = True
    db.rows = [{"id": 1, "owner_email": "j.doe@gmail.com"}]
    assert tp.apply_at_signup(2, "jdoe+new@gmail.com", None, None) is True
    db.rows = [{"id": 2, "owner_email": "fresh@b.com"}]      # only itself
    assert tp.apply_at_signup(2, "fresh@b.com", "PHONE1", None) is False


def test_errors_fail_open(monkeypatch, db):
    monkeypatch.setattr(db, "table", lambda n: (_ for _ in ()).throw(RuntimeError("down")))
    assert tp.apply_at_signup(1, "a@b.com", "P", "263771234567") is False


# ── Upgrade during trial ────────────────────────────────────────────────────

def _set_trial(env, days, status="trialing"):
    end = datetime.now(timezone.utc) + timedelta(days=days)
    env.db.biz(1).update(billing_status=status, trial_ends_at=end.isoformat())
    return int(end.timestamp())


def _checkout(env):
    r = svc.create_checkout_session(1, "starter", "monthly")
    return r, env.fs.sessions[-1]["subscription_data"]


def test_checkout_unchanged_when_flag_off(env, monkeypatch):
    monkeypatch.delenv("STRIPE_PRESERVE_TRIAL_DAYS", raising=False)
    _set_trial(env, 10)
    r, sd = _checkout(env)
    assert "trial_end" not in sd and set(r) == {"url", "session_id"}


def test_remaining_days_are_preserved_and_never_extended(env, monkeypatch):
    monkeypatch.setenv("STRIPE_PRESERVE_TRIAL_DAYS", "1")
    ts = _set_trial(env, 10)
    r, sd = _checkout(env)
    assert sd["trial_end"] == ts and r["trial_preserved"] is True
    assert r["first_billing_date"].startswith(datetime.fromtimestamp(ts, timezone.utc).date().isoformat())
    assert _checkout(env)[1]["trial_end"] == ts                 # repeat: same date


@pytest.mark.parametrize("days,status", [(1.5, "trialing"), (-1, "trialing"), (10, "cancelled"),
                                         (10, "free"), (3650, "trialing")])
def test_not_preserved(env, monkeypatch, days, status):
    monkeypatch.setenv("STRIPE_PRESERVE_TRIAL_DAYS", "1")
    _set_trial(env, days, status)
    r, sd = _checkout(env)
    assert "trial_end" not in sd and r["trial_preserved"] is False and r["first_billing_date"] is None


def test_existing_subscription_still_blocks_checkout(env, monkeypatch):
    monkeypatch.setenv("STRIPE_PRESERVE_TRIAL_DAYS", "1")
    from test_billing_lifecycle import make_sub
    env.fs.subs["sub_t"] = make_sub("sub_t", "cus_1", 1, "price_sm", status="trialing")
    _set_trial(env, 10)
    assert svc.create_checkout_session(1, "growth", "monthly")["code"] == "already_subscribed"
    assert env.fs.sessions == []
