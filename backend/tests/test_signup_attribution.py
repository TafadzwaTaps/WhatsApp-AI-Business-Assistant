"""ENG-REQ-002: sign-up attribution (sanitising, storage on sign-up, superadmin summary)."""
from datetime import datetime, timedelta, timezone

import pytest
from fastapi.testclient import TestClient

import main
from core.auth import require_superadmin
from routes import admin_outreach_routes as aor
from services import attribution as at


# -- a small fake Supabase client --------------------------------------------------------------
class _R:
    def __init__(self, data): self.data = data


class _Q:
    def __init__(self, db, name):
        self.db, self.name, self.op, self.payload, self.flt = db, name, "select", None, []

    def select(self, *a, **k): return self
    def limit(self, *a, **k): return self
    def gte(self, *a, **k): return self
    def in_(self, *a, **k): return self
    def eq(self, k, v): self.flt.append((k, v)); return self
    def update(self, row): self.op, self.payload = "update", row; return self

    def execute(self):
        self.db.calls.append((self.name, self.op))
        if self.name in self.db.fail_tables:
            raise RuntimeError("db down")
        rows = self.db.tables.setdefault(self.name, [])
        hits = [r for r in rows if all(r.get(k) == v for k, v in self.flt)]
        if self.op == "update":
            for r in hits: r.update(self.payload)
        return _R([dict(r) for r in hits])


class _DB:
    def __init__(self): self.tables, self.fail_tables, self.calls = {}, set(), []
    def table(self, name): return _Q(self, name)


@pytest.fixture
def db(monkeypatch):
    import core.db as coredb
    d = _DB()
    monkeypatch.setattr(coredb, "supabase", d)
    return d


# -- sanitising ----------------------------------------------------------------------------------
def test_clean_values_are_kept():
    today = datetime.now(timezone.utc).date().isoformat()
    raw = {"utm_source": "instagram", "utm_medium": "social", "utm_campaign": "dec-launch_2026",
           "utm_content": "reel-1", "utm_term": "whatsapp_bot", "landing_path": "/pricing?tier=growth#faq",
           "referrer_host": "l.instagram.com", "first_seen": today + "T10:00:00Z"}
    assert at.sanitize(raw) == {
        "utm_source": "instagram", "utm_medium": "social", "utm_campaign": "dec-launch_2026",
        "utm_content": "reel-1", "utm_term": "whatsapp_bot", "landing_path": "/pricing",
        "referrer_host": "l.instagram.com", "first_seen": today}


def test_utm_values_are_trimmed_and_lowercased():
    assert at.sanitize({"utm_source": "  Instagram "}) == {"utm_source": "instagram"}


@pytest.mark.parametrize("key,value", [
    ("utm_source", "jo@example.com"),            # email
    ("utm_campaign", "call-263771234567"),       # phone-like
    ("utm_content", "x" * 65),                   # too long
    ("utm_term", "has space"),                   # bad characters
    ("utm_medium", "<script>"),
    ("utm_source", ""),
    ("landing_path", "pricing"),                 # must start with /
    ("landing_path", "//evil.example/x"),        # protocol-relative
    ("landing_path", "/" + "a" * 128),           # too long
    ("landing_path", "/u/jo%40example.com"),     # encoded email
    ("landing_path", "/order/123456789"),        # long number
    ("landing_path", "/a b"),
    ("referrer_host", "https://google.com/search?q=x"),   # not a bare host
    ("referrer_host", "google.com:443"),
    ("referrer_host", "user@google.com"),
    ("referrer_host", ("a" * 60 + ".") * 5 + "com"),     # > 253 chars
    ("first_seen", "yesterday"),
    ("first_seen", "2019-12-31"),
    ("first_seen", (datetime.now(timezone.utc) + timedelta(days=5)).date().isoformat()),
])
def test_dirty_values_are_dropped(key, value):
    assert at.sanitize({key: value}) == {}


def test_unknown_keys_and_non_strings_are_dropped():
    raw = {"email": "a@b.com", "phone": "+263771234567", "utm_id": "abc", "gclid": "abc",
           "utm_source": 123, "utm_medium": ["social"], "utm_campaign": {"a": 1}, "utm_term": None}
    assert at.sanitize(raw) == {}


@pytest.mark.parametrize("raw", [None, "utm_source=x", 7, ["utm_source"], {}])
def test_non_dict_input_gives_nothing(raw):
    assert at.sanitize(raw) == {}


# -- storage -------------------------------------------------------------------------------------
def test_store_merges_into_existing_features(db):
    db.tables["businesses"] = [{"id": 5, "features_json": {"payment_toggles": {"cash": True}}}]
    assert at.store_signup_attribution(5, {"utm_source": "linkedin", "email": "a@b.com"}) is True
    fj = db.tables["businesses"][0]["features_json"]
    assert fj["payment_toggles"] == {"cash": True}
    assert fj["signup_attribution"]["utm_source"] == "linkedin"
    assert set(fj["signup_attribution"]) == {"utm_source", "captured_at"}
    datetime.fromisoformat(fj["signup_attribution"]["captured_at"])


def test_store_does_no_db_work_when_nothing_is_clean(db):
    db.tables["businesses"] = [{"id": 5, "features_json": None}]
    assert at.store_signup_attribution(5, {"utm_source": "BAD VALUE!"}) is False
    assert db.calls == []


def test_store_never_raises(db):
    db.fail_tables.add("businesses")
    assert at.store_signup_attribution(5, {"utm_source": "instagram"}) is False


# -- sign-up -------------------------------------------------------------------------------------
_BODY = {"business_name": "New Shop", "username": "newshop", "password": "Sup3rSecret!x",
         "email": "new@example.com", "age_confirmed": True}


@pytest.fixture
def signup(monkeypatch, db):
    import routes.auth_routes as ar
    import crud
    import services.email_service as es
    import services.email_verification_service as ev
    import services.growth_service as gs
    for name in ("check_signup_abuse", "check_signup_success_limit", "record_signup_success"):
        monkeypatch.setattr(ar, name, lambda *a, **k: None)
    monkeypatch.setattr(ar, "_rate_check", lambda *a, **k: None)
    monkeypatch.setattr(ar, "is_disposable_email", lambda e: False)
    monkeypatch.setattr(crud, "get_business_by_username", lambda u: None)

    def _create(p):
        row = {"id": 5, "name": p.name, "owner_username": p.owner_username, "features_json": None}
        db.tables.setdefault("businesses", []).append(row)
        return dict(row)
    monkeypatch.setattr(crud, "create_business", _create)
    monkeypatch.setattr(gs, "start_trial", lambda b: None)
    monkeypatch.setattr(es, "send_welcome_email", lambda **kw: True)
    monkeypatch.setattr(ev, "columns_ready", lambda: False)
    db.tables["businesses"] = []
    return TestClient(main.app)


def test_signup_without_attribution_is_unchanged(signup, db):
    r = signup.post("/auth/signup", json=_BODY)
    assert r.status_code == 200, r.text
    body = r.json()
    assert body["business_id"] == 5 and body["access_token"] and body["role"] == "business"
    assert "attribution" not in body
    assert db.tables["businesses"][0]["features_json"] is None
    assert [c for c in db.calls if c[0] == "businesses"] == []   # no extra attribution DB work


def test_signup_with_clean_attribution_is_stored(signup, db):
    attr = {"utm_source": "instagram", "utm_medium": "social", "utm_campaign": "dec-launch",
            "landing_path": "/pricing?x=1", "referrer_host": "instagram.com"}
    r = signup.post("/auth/signup", json={**_BODY, "attribution": attr})
    assert r.status_code == 200, r.text
    stored = db.tables["businesses"][0]["features_json"]["signup_attribution"]
    assert {k: v for k, v in stored.items() if k != "captured_at"} == {
        "utm_source": "instagram", "utm_medium": "social", "utm_campaign": "dec-launch",
        "landing_path": "/pricing", "referrer_host": "instagram.com"}


def test_signup_with_dirty_attribution_keeps_only_clean_fields(signup, db):
    attr = {"utm_source": "Instagram", "utm_medium": "jo@example.com", "utm_campaign": "x" * 200,
            "utm_term": "263771234567", "phone": "+263771234567", "landing_path": "/ok"}
    r = signup.post("/auth/signup", json={**_BODY, "attribution": attr})
    assert r.status_code == 200, r.text
    stored = db.tables["businesses"][0]["features_json"]["signup_attribution"]
    assert set(stored) == {"utm_source", "landing_path", "captured_at"}
    assert stored["utm_source"] == "instagram"


@pytest.mark.parametrize("attr", ["utm_source=x", 123, ["a"], None, {}])
def test_signup_with_malformed_attribution_still_succeeds(signup, db, attr):
    r = signup.post("/auth/signup", json={**_BODY, "attribution": attr})
    assert r.status_code == 200, r.text
    assert db.tables["businesses"][0]["features_json"] is None


def test_storage_failure_does_not_fail_signup(signup, db, monkeypatch):
    monkeypatch.setattr(at, "store_signup_attribution",
                        lambda *a, **k: (_ for _ in ()).throw(RuntimeError("boom")))
    r = signup.post("/auth/signup", json={**_BODY, "attribution": {"utm_source": "instagram"}})
    assert r.status_code == 200 and r.json()["access_token"]


def test_db_failure_while_storing_does_not_fail_signup(signup, db):
    real_table = db.table

    def table(name):
        q = real_table(name)
        if name == "businesses":
            q.execute = lambda: (_ for _ in ()).throw(RuntimeError("db down"))
        return q
    db.table = table
    r = signup.post("/auth/signup", json={**_BODY, "attribution": {"utm_source": "instagram"}})
    assert r.status_code == 200 and r.json()["access_token"]


# -- superadmin summary --------------------------------------------------------------------------
def _iso(days_ago):
    return (datetime.now(timezone.utc) - timedelta(days=days_ago)).isoformat()


@pytest.fixture
def admin(db):
    main.app.dependency_overrides[require_superadmin] = lambda: {"username": "root", "role": "superadmin"}
    yield TestClient(main.app)
    main.app.dependency_overrides.pop(require_superadmin, None)


def _seed(db, monkeypatch):
    db.tables["businesses"] = [
        {"id": 1, "name": "Alpha", "owner_email": "a@x.com", "created_at": _iso(3), "billing_status": "active",
         "signup_attribution": {"utm_source": "instagram", "utm_medium": "social", "utm_campaign": "dec"}},
        {"id": 2, "name": "Beta", "owner_email": "b@x.com", "created_at": _iso(10), "billing_status": "trialing",
         "signup_attribution": {"utm_source": "instagram", "utm_medium": "social"}},
        {"id": 3, "name": "Gamma", "created_at": _iso(20), "billing_status": "trialing",
         "signup_attribution": None},
        {"id": 4, "name": "Delta", "created_at": _iso(5), "billing_status": "trialing",
         "signup_attribution": {"utm_source": "owner@leak.com"}},          # hand-edited junk
        {"id": 5, "name": "Old", "created_at": _iso(400), "billing_status": "active",
         "signup_attribution": {"utm_source": "linkedin"}},                # outside the window
    ]
    db.tables["orders"] = [{"business_id": 1}]
    db.tables["customers"] = [{"business_id": 2}]
    monkeypatch.setattr(aor, "_db", lambda: db)


def test_summary_requires_superadmin(db):
    c = TestClient(main.app)
    assert c.get("/admin/attribution/summary").status_code in (401, 403)


def test_summary_rejects_business_tokens(db):
    from core.auth import create_access_token
    tok = create_access_token({"sub": "shop", "role": "business", "business_id": 1})
    r = TestClient(main.app).get("/admin/attribution/summary", headers={"Authorization": "Bearer " + tok})
    assert r.status_code in (401, 403)


def test_summary_returns_aggregates_only(admin, db, monkeypatch):
    _seed(db, monkeypatch)
    r = admin.get("/admin/attribution/summary?days=90")
    assert r.status_code == 200, r.text
    body = r.json()
    assert body["days"] == 90
    assert body["totals"] == {"signups": 4, "activated": 2, "paying": 1}
    assert body["with_attribution"] == 2
    src = {row["value"]: row for row in body["by_source"]}
    assert src["instagram"] == {"value": "instagram", "signups": 2, "activated": 2, "paying": 1}
    assert src["direct/unknown"] == {"value": "direct/unknown", "signups": 2, "activated": 0, "paying": 0}
    camp = {row["value"]: row["signups"] for row in body["by_campaign"]}
    assert camp == {"dec": 1, "direct/unknown": 3}
    text = r.text
    for leak in ("Alpha", "Beta", "a@x.com", "leak.com", "linkedin", '"id"'):
        assert leak not in text


def test_summary_validates_days(admin, db, monkeypatch):
    _seed(db, monkeypatch)
    assert admin.get("/admin/attribution/summary?days=0").status_code == 422
    assert admin.get("/admin/attribution/summary?days=5000").status_code == 422


def test_summary_with_no_signups(admin, db, monkeypatch):
    db.tables["businesses"] = []
    monkeypatch.setattr(aor, "_db", lambda: db)
    body = admin.get("/admin/attribution/summary").json()
    assert body["totals"] == {"signups": 0, "activated": 0, "paying": 0} and body["by_source"] == []
