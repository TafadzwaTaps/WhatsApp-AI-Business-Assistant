"""P0 WORKERS: job-slot claims, monthly-report catch-up/fresh-flag, campaign claim idempotency,
and rate-limiter degraded mode. Synthetic data only; a fake database stands in for Supabase."""
import threading
import types
from datetime import datetime, timezone

import pytest

from crud import notification_ledger as ledger
from services import job_runs as jr


class _Q:
    def __init__(self, db, t):
        self.db, self.t, self.f, self.op, self.payload = db, t, [], "select", None

    def select(self, *a, **k): self.op = "select"; return self
    def insert(self, row): self.op, self.payload = "insert", row; return self
    def delete(self): self.op = "delete"; return self
    def update(self, row): self.op, self.payload = "update", row; return self
    def eq(self, c, v): self.f.append(lambda r: r.get(c) == v); return self
    def is_(self, c, v): self.f.append(lambda r: (r.get(c) is None) == (v == "null")); return self
    def lte(self, c, v): self.f.append(lambda r: r.get(c) is not None and r[c] <= v); return self
    def lt(self, c, v): self.f.append(lambda r: r.get(c) is not None and r[c] < v); return self
    def like(self, c, v): self.f.append(lambda r: str(r.get(c, "")).startswith(v.rstrip("%"))); return self
    def limit(self, n): return self
    @property
    def not_(self):
        outer = self

        class _N:
            def is_(s, c, v): outer.f.append(lambda r: (r.get(c) is None) != (v == "null")); return outer
        return _N()

    def execute(self):
        if self.t in self.db.missing:
            raise Exception({"code": "42P01", "message": "does not exist"})
        if self.db.fail:
            raise Exception("connection reset")
        rows = self.db.tables.setdefault(self.t, [])
        with self.db.lock:
            if self.op == "insert":
                if self.t == "notification_log" and any(
                        r["business_id"] == self.payload["business_id"] and r["kind"] == self.payload["kind"]
                        and r["period_key"] == self.payload["period_key"] for r in rows):
                    raise Exception({"code": "23505", "message": "duplicate key"})
                rows.append(dict(self.payload))
                return types.SimpleNamespace(data=[dict(self.payload)])
            hit = [r for r in rows if all(f(r) for f in self.f)]
            if self.op == "delete":
                for r in hit:
                    rows.remove(r)
            elif self.op == "update":
                for r in hit:
                    r.update(self.payload)
            return types.SimpleNamespace(data=[dict(r) for r in hit])


class _DB:
    def __init__(self, **tables):
        self.tables, self.lock, self.missing, self.fail = tables, threading.RLock(), set(), False

    def table(self, name): return _Q(self, name)


@pytest.fixture
def db(monkeypatch):
    d = _DB(notification_log=[], businesses=[], scheduled_campaigns=[])
    monkeypatch.setattr(ledger, "supabase", d)
    import core.db as coredb
    monkeypatch.setattr(coredb, "supabase", d)
    ledger._reset_probe_for_tests()
    jr._reset_for_tests()
    yield d
    ledger._reset_probe_for_tests()
    jr._reset_for_tests()


# ── job-slot claim ────────────────────────────────────────────────────────────
def test_claim_run_only_one_instance_wins_a_slot(db):
    wins = []
    ts = [threading.Thread(target=lambda: wins.append(jr.claim_run("booking_reminders", 100))) for _ in range(8)]
    [t.start() for t in ts]; [t.join() for t in ts]
    assert wins.count(True) == 1
    assert jr.claim_run("booking_reminders", 101) is True        # next slot is free
    assert jr.claim_run("monthly_report", 100) is True           # other job, same slot key


def test_claim_run_fails_open_without_table_or_on_error(db):
    db.missing = {"notification_log"}
    assert jr.claim_run("booking_reminders", 1) is True and jr.claim_run("booking_reminders", 1) is True
    db.missing = set(); ledger._reset_probe_for_tests(); db.fail = True
    assert jr.claim_run("booking_reminders", 2) is True          # unexpected error: still sweep (per-unit claims guard)


def test_claim_run_prunes_only_old_job_claims(db):
    old = {"business_id": 0, "kind": "job:x", "period_key": "1", "created_at": "2000-01-01T00:00:00+00:00"}
    keep_old_other = {"business_id": 5, "kind": "trial_warn_1", "period_key": "z", "created_at": "2000-01-01T00:00:00+00:00"}
    db.tables["notification_log"] += [old, keep_old_other]
    assert jr.claim_run("booking_reminders", 7) is True
    kinds = [(r["business_id"], r["kind"]) for r in db.tables["notification_log"]]
    assert (0, "job:x") not in kinds and (5, "trial_warn_1") in kinds


# ── monthly report ────────────────────────────────────────────────────────────
def test_catch_up_window():
    from services.weekly_report_service import catch_up_needed as c
    utc = timezone.utc
    assert c(datetime(2026, 12, 1, 7, 59, tzinfo=utc)) is False   # before the normal 08:00 run
    assert c(datetime(2026, 12, 1, 9, 0, tzinfo=utc)) is True
    assert c(datetime(2026, 12, 3, 23, 0, tzinfo=utc)) is True
    assert c(datetime(2026, 12, 4, 9, 0, tzinfo=utc)) is False


def test_report_fresh_flag_and_merge_keeps_concurrent_settings(db):
    import services.weekly_report_service as w
    db.tables["businesses"].append({"id": 1, "features_json": {"last_monthly_report": "2026-11", "x": 1}})
    assert w._sent_flag_fresh(1, "2026-11") is True and w._sent_flag_fresh(1, "2026-10") is False
    # a setting saved after the run began must survive the send marker
    db.tables["businesses"][0]["features_json"]["new_setting"] = "kept"
    w._mark_sent(1, "2026-12", stale_fj={"x": 1})
    fj = db.tables["businesses"][0]["features_json"]
    assert fj["last_monthly_report"] == "2026-12" and fj["new_setting"] == "kept"


def test_report_fresh_flag_read_failure_does_not_block(db):
    import services.weekly_report_service as w
    db.fail = True
    assert w._sent_flag_fresh(1, "2026-11") is False


# ── scheduled campaign claim ─────────────────────────────────────────────────
def test_campaign_claim_is_atomic_and_stalled_is_not_resent(db):
    from routes import growth_routes as g
    db.tables["scheduled_campaigns"].append({"id": 9, "status": "pending", "sent_at": None})
    res = []
    ts = [threading.Thread(target=lambda: res.append(g._claim_scheduled_campaign(db, 9))) for _ in range(8)]
    [t.start() for t in ts]; [t.join() for t in ts]
    assert res.count(True) == 1
    assert g._claim_scheduled_campaign(db, 9) is False
    db.tables["scheduled_campaigns"][0]["sent_at"] = "2000-01-01T00:00:00+00:00"   # claimed long ago, crashed
    assert g._fail_stalled_campaigns(db) == 1
    assert db.tables["scheduled_campaigns"][0]["status"] == "failed"
    assert g._claim_scheduled_campaign(db, 9) is False                              # never re-sent


def test_campaign_claim_db_error_does_not_send(db):
    from routes import growth_routes as g
    db.fail = True
    assert g._claim_scheduled_campaign(db, 1) is False


# ── rate limiter degraded mode ───────────────────────────────────────────────
def _req(xff="", host="9.9.9.9"):
    h = {"x-forwarded-for": xff} if xff else {}
    return types.SimpleNamespace(headers=h, client=types.SimpleNamespace(host=host))


@pytest.fixture
def sec(monkeypatch):
    import services.security as s
    s._rate_store.clear(); s._shared_down_until = 0.0
    monkeypatch.delenv("EDGE_SHARED_SECRET", raising=False)
    yield s
    s._rate_store.clear(); s._shared_down_until = 0.0


@pytest.mark.parametrize("bad", ["abc", "0", "-3", "", "999"])
def test_bad_proxy_depth_never_disables_limiting(sec, monkeypatch, bad):
    monkeypatch.setenv("TRUSTED_PROXY_DEPTH", bad)
    r = _req("1.1.1.1, 2.2.2.2")
    assert sec.get_client_ip(r)                                   # no exception
    sec.rate_limit("p0t", r, 2, 60); sec.rate_limit("p0t", r, 2, 60)
    with pytest.raises(sec.RateLimitExceeded):
        sec.rate_limit("p0t", r, 2, 60)


def test_forged_leading_xff_value_does_not_change_bucket(sec, monkeypatch):
    monkeypatch.setenv("TRUSTED_PROXY_DEPTH", "1")
    assert sec.get_client_ip(_req("6.6.6.6, 3.3.3.3")) == sec.get_client_ip(_req("7.7.7.7, 3.3.3.3")) == "3.3.3.3"


@pytest.mark.parametrize("data", [None, "garbage", []])
def test_shared_rpc_bad_reply_degrades_to_memory(sec, monkeypatch, data):
    import sys
    class Rpc:
        def rpc(self, *a, **k): return self
        def execute(self): return types.SimpleNamespace(data=data)
    monkeypatch.setenv("RATE_LIMIT_BACKEND", "supabase")
    monkeypatch.setattr(sys.modules["core.db"], "supabase", Rpc(), raising=False)
    r = _req()
    sec.rate_limit("p0s", r, 1, 60)
    with pytest.raises(sec.RateLimitExceeded):
        sec.rate_limit("p0s", r, 1, 60)                           # still limited, in memory


def test_per_business_write_limit_is_keyed_by_business(sec, monkeypatch):
    monkeypatch.setenv("USER_WRITE_LIMIT_PER_MIN", "2")
    sec.check_account_write("business", 1); sec.check_account_write("business", 1)
    with pytest.raises(sec.RateLimitExceeded):
        sec.check_account_write("business", 1)
    sec.check_account_write("business", 2)                         # another tenant is unaffected


# ── send-time campaign entitlement + fail-closed LLM quota ───────────────────
def _plan(monkeypatch, **info):
    import core.plan_guard as pg
    base = {"tier": "growth", "billing_status": "active", "trial_ends_at": None}
    base.update(info)
    monkeypatch.setattr(pg, "_get_business_plan", lambda b: dict(base))
    monkeypatch.setattr(pg, "get_access_status", lambda b: {"restricted": False, "lookup_failed": base.get("lookup_failed", False)})


def test_entitlement_ok_for_active_growth(monkeypatch):
    from routes import growth_routes as g
    _plan(monkeypatch)
    assert g._campaign_entitlement(1) == "ok"


@pytest.mark.parametrize("info", [
    {"tier": "growth", "billing_status": "canceled"},
    {"tier": "growth", "billing_status": "unpaid"},
    {"tier": "free", "billing_status": "trialing", "trial_ends_at": "2000-01-01T00:00:00+00:00"},
    {"tier": "starter", "billing_status": "active"},
])
def test_entitlement_lapsed(monkeypatch, info):
    from routes import growth_routes as g
    _plan(monkeypatch, **info)
    assert g._campaign_entitlement(1) == "lapsed"


def test_entitlement_lookup_failure_retries_never_sends(monkeypatch):
    from routes import growth_routes as g
    _plan(monkeypatch, tier="free", billing_status="free", lookup_failed=True)
    assert g._campaign_entitlement(1) == "retry"
    import core.plan_guard as pg
    monkeypatch.setattr(pg, "_get_business_plan", lambda b: (_ for _ in ()).throw(RuntimeError("db")))
    assert g._campaign_entitlement(1) == "retry"


def test_lapsed_campaign_stays_pending_then_expires_when_stale(db):
    from routes import growth_routes as g
    fresh = {"id": 1, "business_id": 1, "status": "pending", "sent_at": None,
             "scheduled_at": datetime.now(timezone.utc).isoformat()}
    stale = {"id": 2, "business_id": 1, "status": "pending", "sent_at": None, "scheduled_at": "2000-01-01T00:00:00+00:00"}
    db.tables["scheduled_campaigns"] += [dict(fresh), dict(stale)]
    g._expire_lapsed_campaign(db, fresh); g._expire_lapsed_campaign(db, stale)
    st = {r["id"]: r["status"] for r in db.tables["scheduled_campaigns"]}
    assert st == {1: "pending", 2: "failed"}                        # never deleted


def test_business_llm_quota_fails_closed(monkeypatch):
    import core.plan_guard as pg
    from services import ai_usage_tracker as t
    monkeypatch.setattr(pg, "check_ai_usage_limit", lambda b: (_ for _ in ()).throw(RuntimeError("db")))
    assert t.business_llm_quota_ok(1) is False
    monkeypatch.setattr(pg, "check_ai_usage_limit", lambda b: None)
    assert t.business_llm_quota_ok(1) is True
