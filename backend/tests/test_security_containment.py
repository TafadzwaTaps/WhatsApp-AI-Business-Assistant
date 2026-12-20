"""Security audit Stage 4d: temporary restrictions, session revocation and their enforcement."""
from __future__ import annotations

import datetime as dt
import pathlib
import re
import shutil
import subprocess
import sys

import pytest
from fastapi.testclient import TestClient
from starlette.websockets import WebSocketDisconnect

import core.auth as auth
import crud.admin_audit as admin_audit
import crud.businesses as businesses
import crud.security_events as store
import services.restrictions as restrictions
import services.security_events as events
from test_security_cases import _DB
from _routes_util import iter_routes

STATIC = pathlib.Path(__file__).resolve().parents[2] / "static"
HERE = pathlib.Path(__file__).resolve().parent
BASE = "/admin/saas/security"
BAD, GOOD, ADMIN = "93.184.216.34", "93.184.216.99", "151.101.1.69"


class _Store(_DB):
    """The shared fake plus gt() and a real newest/oldest-first order(), which the list depends on."""

    def table(self, name):
        query = super().table(name)
        keys = []
        query.gt = lambda column, value: (query.tests.append(
            lambda r: r.get(column) is not None and str(r.get(column)) > str(value)), query)[1]
        query.order = lambda column, desc=False, **_: (keys.append((column, desc)), query)[1]
        query.lte = lambda column, value: (query.tests.append(
            lambda r: r.get(column) is not None and str(r.get(column)) <= str(value)), query)[1]
        run = query.execute

        def execute():
            span, query.span = query.span, None
            result = run()
            for column, desc in reversed(keys):
                result.data.sort(key=lambda r: (r.get(column) is not None, str(r.get(column))), reverse=desc)
            if span:
                result.data = result.data[span[0]:span[1] + 1]
            return result

        query.execute = execute
        return query


@pytest.fixture
def db(monkeypatch):
    fake = _Store()
    for module in (store, admin_audit, businesses, sys.modules["core.db"]):
        monkeypatch.setattr(module, "supabase", fake)
    fake.rows("businesses").extend([
        {"id": 7, "name": "Shop", "owner_username": "shop", "is_active": True, "password_changed_at": None},
        {"id": 8, "name": "Other", "owner_username": "other", "is_active": True, "password_changed_at": None}])
    auth._pwd_ts_cache.clear()
    auth._active_cache.clear()
    businesses._biz_cache_clear()
    yield fake
    auth._pwd_ts_cache.clear()
    auth._active_cache.clear()
    businesses._biz_cache_clear()


@pytest.fixture
def app_client(monkeypatch):
    from main import app
    import services.security as sec
    monkeypatch.setattr(auth, "is_token_revoked", lambda jti: False)
    monkeypatch.delenv("SECURITY_IP_BLOCKING", raising=False)
    monkeypatch.delenv("EDGE_SHARED_SECRET", raising=False)
    monkeypatch.delenv("TRUSTED_PROXY_DEPTH", raising=False)
    sec._rate_store.clear()
    yield TestClient(app)
    sec._rate_store.clear()


def _bearer(role="superadmin", **extra):
    return {"Authorization": "Bearer " + auth.create_access_token({"sub": "root", "role": role, **extra})}


def _admin(**headers):
    return {**_bearer(), "X-Forwarded-For": ADMIN, **headers}


def _from(ip, **headers):
    return {"X-Forwarded-For": ip, **headers}


def _create(client, **body):
    payload = {"kind": "ip", "target": BAD, "minutes": 60, "reason": "attack", "confirm": True, **body}
    return client.post(f"{BASE}/restrictions", json=payload, headers=_admin())


def _restrict(client, feature, business=7, **extra):
    r = _create(client, kind="feature", target=str(business), feature=feature, **extra)
    assert r.status_code == 201, r.text
    return r.json()


def _queued(event_type):
    return [e["fields"] for e in events._pending.values() if e["fields"]["event_type"] == event_type]


def _past():
    return (dt.datetime.now(dt.timezone.utc) - dt.timedelta(minutes=1)).isoformat()


# ── Access and validation ────────────────────────────────────────────────────

def _routes():
    from routes.security_containment_routes import router
    return [(m, re.sub(r"\{[^}]+\}", "7", r.path)) for r in router.routes for m in r.methods]


@pytest.mark.parametrize("method,path", _routes())
def test_only_the_super_admin_may_use_containment(app_client, db, method, path):
    for headers in ({}, _bearer("business", business_id=7),
                    _bearer("business", business_id=7, impersonated_by="root")):
        assert app_client.request(method, path, headers=headers, json={}).status_code in (401, 403)
    assert not db.rows("security_restrictions") and db.rows("businesses")[0]["password_changed_at"] is None


@pytest.mark.parametrize("change", [
    {"confirm": False}, {"confirm": None}, {"reason": "  "}, {"minutes": 4}, {"minutes": 43201},
    {"kind": "account"}, {"feature": "storefront", "kind": "feature"}, {"created_by": "x"}])
def test_a_reason_confirmation_and_sensible_duration_are_required(app_client, db, change):
    assert _create(app_client, **change).status_code == 422
    assert not db.rows("security_restrictions")


@pytest.mark.parametrize("target", [
    "10.0.0.5", "192.168.1.1", "127.0.0.1", "169.254.1.1", "::1", "fe80::1", "224.0.0.1", "0.0.0.0",
    "104.16.1.1", "172.68.0.1", "2606:4700::1", "::ffff:104.16.1.1", "::ffff:10.0.0.1",
    ADMIN, "::ffff:" + ADMIN, "93.184.216.0/24", "example.com", "1.2.3.4,5.6.7.8"])
def test_dangerous_or_invalid_addresses_cannot_be_blocked(app_client, db, target):
    r = _create(app_client, target=target)
    assert r.status_code == 422, (target, r.text)
    assert not db.rows("security_restrictions")


def test_unknown_business_incident_and_duplicates_are_refused(app_client, db):
    assert _create(app_client, kind="feature", target="99", feature="uploads").status_code == 404
    assert _create(app_client, kind="feature", target="shop", feature="uploads").status_code == 422
    assert _create(app_client, incident_id=5).status_code == 404
    assert _create(app_client).status_code == 201
    assert _create(app_client).status_code == 409
    db.rows("security_restrictions")[0]["expires_at"] = _past()      # an expired one does not block a new one
    assert _create(app_client).status_code == 201


def test_every_action_is_audited_and_added_to_the_incident(app_client, db):
    db.rows("security_incidents").append({"id": 1, "status": "detected"})
    made = _create(app_client, incident_id=1).json()
    assert made["warnings"] == [] and made["restriction"]["created_by"] == "root"
    r = app_client.post(f"{BASE}/restrictions/1/revoke", json={"reason": "false alarm"}, headers=_admin())
    assert r.status_code == 200
    again = app_client.post(f"{BASE}/restrictions/1/revoke", json={"reason": "x"}, headers=_admin())
    assert again.status_code == 404
    actions = [(a["action"], a["reason"]) for a in db.rows("admin_audit_logs")]
    assert actions == [("restriction.create", "attack"), ("restriction.revoke", "false alarm")]
    assert [n["kind"] for n in db.rows("security_incident_notes")] == ["containment", "containment"]
    row = db.rows("security_restrictions")[0]
    assert row["revoked_by"] == "root" and row["revoke_reason"] == "false alarm"


# ── Address blocking ─────────────────────────────────────────────────────────

def test_a_blocked_address_is_refused_and_released(app_client, db):
    assert app_client.get("/config/public", headers=_from(BAD)).status_code == 200
    _create(app_client)
    refused = app_client.get("/config/public", headers=_from(BAD))
    assert refused.status_code == 403 and "temporarily restricted" in refused.json()["detail"]
    assert refused.headers["x-content-type-options"] == "nosniff"
    assert app_client.get("/config/public", headers=_from("::ffff:" + BAD)).status_code == 403
    assert app_client.get("/config/public", headers=_from(GOOD)).status_code == 200
    # a forged first hop does not help or harm: the proxy-added last hop is what counts
    assert app_client.get("/config/public", headers=_from(f"{BAD}, {GOOD}")).status_code == 200
    assert _queued("ip_blocked_request")[0]["ip"] == BAD
    app_client.post(f"{BASE}/restrictions/1/revoke", json={"reason": "done"}, headers=_admin())
    assert app_client.get("/config/public", headers=_from(BAD)).status_code == 200


@pytest.mark.parametrize("method,path", [
    ("GET", "/healthz"), ("GET", "/webhook"), ("POST", "/webhook"), ("POST", "/payment/webhook"),
    ("POST", "/payments/paypal/webhook"), ("POST", "/billing/webhook")])
def test_payment_and_whatsapp_webhooks_and_health_are_never_blocked(app_client, db, method, path):
    _create(app_client)
    r = app_client.request(method, path, headers=_from(BAD), content=b"{}")
    assert "temporarily restricted" not in r.text
    assert not _queued("ip_blocked_request")


def test_the_exempt_paths_are_real_routes():
    from main import app
    paths = {getattr(r, "path", "") for r in iter_routes(app.routes)}
    assert restrictions.EXEMPT_PATHS <= paths, restrictions.EXEMPT_PATHS - paths


def test_super_admin_token_and_off_switch_pass_a_block(app_client, db, monkeypatch):
    _create(app_client)
    assert app_client.get(f"{BASE}/restrictions", headers={**_bearer(), **_from(BAD)}).status_code == 200
    assert app_client.get("/config/public", headers={**_bearer("business", business_id=7), **_from(BAD)}).status_code == 403
    assert app_client.get("/config/public", headers={"Authorization": "Bearer junk", **_from(BAD)}).status_code == 403
    monkeypatch.setenv("SECURITY_IP_BLOCKING", "0")
    assert app_client.get("/config/public", headers=_from(BAD)).status_code == 200
    body = app_client.get(f"{BASE}/restrictions", headers=_admin()).json()
    assert body["ip_blocking_enabled"] is False and body["your_address"] == ADMIN
    other = _create(app_client, target=GOOD).json()
    assert "switched off" in other["warnings"][0]


def test_expiry_applies_without_waiting_for_a_reload(app_client, db):
    _create(app_client)
    restrictions._snapshot["ips"][BAD] = dt.datetime.now(dt.timezone.utc) - dt.timedelta(seconds=1)
    assert app_client.get("/config/public", headers=_from(BAD)).status_code == 200


def test_blocked_address_cannot_open_the_live_socket(app_client, db):
    _create(app_client)
    with pytest.raises(WebSocketDisconnect) as refused:
        with app_client.websocket_connect("/ws/chat/7", headers=_from(BAD)) as ws:
            ws.receive_text()
    assert refused.value.code == 4003


def test_rows_that_could_restrict_forever_are_ignored(db):
    db.rows("security_restrictions").extend([
        {"kind": "ip", "target": BAD, "expires_at": None, "revoked_at": None},
        {"kind": "ip", "target": GOOD, "expires_at": "soon", "revoked_at": None},
        {"kind": "ip", "target": "nonsense", "expires_at": "2999-01-01T00:00:00+00:00", "revoked_at": None}])
    assert restrictions.refresh() and restrictions._snapshot["ips"] == {}


def test_unreadable_list_keeps_the_last_copy_then_fails_open(app_client, db, monkeypatch):
    _create(app_client)
    clock = [1000.0]
    monkeypatch.setattr(restrictions.time, "monotonic", lambda: clock[0])
    db.fail.add("security_restrictions")
    assert restrictions.refresh() is False
    assert app_client.get("/config/public", headers=_from(BAD)).status_code == 403   # last good copy
    clock[0] += restrictions.STALE_SECONDS + 1
    assert restrictions.refresh() is False
    assert app_client.get("/config/public", headers=_from(BAD)).status_code == 200   # open, and says so
    assert _queued("restriction_check_failed")
    db.fail.clear()
    assert restrictions.refresh()
    assert app_client.get("/config/public", headers=_from(BAD)).status_code == 403


def test_nothing_is_restricted_before_the_database_change(app_client, db):
    db.fail, db.code = {"security_restrictions"}, "42P01"
    assert restrictions.refresh() is True
    assert app_client.get("/config/public", headers=_from(BAD)).status_code == 200
    assert not _queued("restriction_check_failed")
    listing = app_client.get(f"{BASE}/restrictions", headers=_admin()).json()
    assert listing["available"] is False and "database change" in listing["problem"]


def test_a_broken_check_never_blocks(app_client, db, monkeypatch):
    _create(app_client)
    monkeypatch.setattr(restrictions, "_current", lambda: 1 / 0)
    assert app_client.get("/config/public", headers=_from(BAD)).status_code == 200
    assert restrictions.feature_blocked(7, "uploads") is False


def test_checks_do_not_read_the_database_on_the_request(monkeypatch):
    started = []
    monkeypatch.setattr(restrictions, "_refresh_in_background", lambda: started.append(1))
    monkeypatch.setattr(restrictions, "refresh", lambda: pytest.fail("read during a request"))
    restrictions._first_read.set()              # the start-up read has happened
    for _ in range(5):
        restrictions.feature_blocked(7, "uploads")
    assert started == [1]                       # once per CACHE_SECONDS


# ── Feature restrictions ─────────────────────────────────────────────────────

def test_campaign_sending_is_refused_for_that_business_only(app_client, db, monkeypatch):
    import crud
    from services.campaign_service import CampaignService
    _restrict(app_client, "campaigns")
    asked = []
    monkeypatch.setattr(crud, "get_business_by_id", lambda b: asked.append(b))
    refused = CampaignService.run(7, "all", "hello there")
    assert refused["ok"] is False and "restricted" in refused["error"] and refused["sent"] == 0 and not asked
    CampaignService.run(7, "all", "hello there", dry_run=True)       # previews still work
    CampaignService.run(8, "all", "hello there")
    assert asked == [7, 8]
    assert _queued("restricted_feature_blocked")[0]["rule"] == "campaigns"


def test_broadcast_is_refused(app_client, db, monkeypatch):
    import core.plan_guard as plan_guard
    from routes import business_routes
    _restrict(app_client, "campaigns")
    route = next(r for r in business_routes.router.routes if r.path == "/broadcast")
    for dependency in route.dependant.dependencies:
        if dependency.name != "user":
            app_client.app.dependency_overrides[dependency.call] = lambda: None
    try:
        r = app_client.post("/broadcast", json={"message": "hello"}, headers=_bearer("business", business_id=7))
    finally:
        app_client.app.dependency_overrides.clear()
    assert r.status_code == 403 and "restricted" in r.json()["detail"], r.text


def test_uploads_are_refused(app_client, db):
    from services.content_moderation import screen_upload
    _restrict(app_client, "uploads")
    common = dict(data=b"x", content_type="image/png", filename="a.png", username="u", ip=None, endpoint="/x")
    ok, message = screen_upload(business_id=7, **common)
    assert ok is False and "restricted" in message
    assert "restricted" not in screen_upload(business_id=8, **common)[1]


def test_ai_replies_stop_for_that_business(app_client, db, monkeypatch):
    import core.platform_controls as controls
    import services._ai_state as state
    from services.ai import generate_reply
    _restrict(app_client, "ai_replies")
    monkeypatch.setattr(controls, "is_paused", lambda _f: False)
    monkeypatch.setattr(state, "is_in_human_handoff", lambda *_: False)
    reply = generate_reply("hi", "+441234", 7, "Shop", [])
    assert "temporarily paused" in reply
    assert generate_reply("hi", "+441234", 7, "Shop", [], message_is_from_agent=True) == ""


# ── Signing out and restoring ────────────────────────────────────────────────

def test_sign_out_ends_existing_sessions_without_changing_the_password(app_client, db):
    owner = {"sub": "shop", "role": "business", "business_id": 7}
    access = {"Authorization": "Bearer " + auth.create_access_token(owner)}
    refresh = auth.create_refresh_token(owner)
    assert app_client.get("/chat/customers", headers=access).status_code == 200
    before = dict(db.rows("businesses")[0])
    url = f"{BASE}/businesses/7/sign-out"
    assert app_client.post(url, json={"reason": "stolen phone"}, headers=_admin()).status_code == 422
    r = app_client.post(url, json={"reason": "stolen phone", "confirm": True}, headers=_admin())
    assert r.status_code == 200 and r.json()["warnings"] == []
    assert app_client.get("/chat/customers", headers=access).status_code == 401       # at once
    assert app_client.post("/auth/refresh", json={"refresh_token": refresh}).status_code == 401
    after = db.rows("businesses")[0]
    assert {k for k in after if after[k] != before.get(k)} == {"password_changed_at"}
    assert db.rows("businesses")[1]["password_changed_at"] is None
    assert db.rows("admin_audit_logs")[-1]["action"] == "business.sessions_revoked"
    assert app_client.post(f"{BASE}/businesses/99/sign-out", json={"reason": "r", "confirm": True},
                           headers=_admin()).status_code == 404


def test_restoring_records_the_reason(app_client, db, monkeypatch):
    import crud
    import routes.admin_routes as admin_routes
    seen = []
    monkeypatch.setattr(crud, "update_business", lambda *a: None)
    monkeypatch.setattr(admin_routes, "log_admin_action", lambda **kw: seen.append(kw))
    r = app_client.post("/platform/businesses/7/activate?reason=cleared", headers=_admin())
    assert r.status_code == 200 and seen[0]["reason"] == "cleared"


# ── Dashboard ────────────────────────────────────────────────────────────────

def test_containment_screen_is_wired():
    html = (STATIC / "dashboard.html").read_text(encoding="utf-8")
    script = (STATIC / "security_containment.js").read_text(encoding="utf-8")
    assert html.index("/static/security_center.js") < html.index("/static/security_containment.js")
    wanted = set(re.findall(r"'(sc-[a-z]+(?:-[a-z]+)*)'", script))
    missing = sorted(i for i in wanted if f'id="{i}"' not in html)
    assert wanted and not missing, missing
    ids = re.findall(r'\bid="(sc-[^"]+)"', html)
    assert len(ids) == len(set(ids)), "duplicate ids"
    assert not re.search(r"\son[a-z]+\s*=\s*[\"']", script)
    offered = set(re.findall(r'<option value="([a-z_]+)">[^<]+</option>',
                             html.split('id="sc-c-feature">')[1].split("</select>")[0]))
    assert offered == set(restrictions.FEATURES)


@pytest.mark.skipif(shutil.which("node") is None, reason="node not installed")
def test_containment_script_behaviour_in_node():
    result = subprocess.run(["node", str(HERE / "security_containment_check.js"), str(STATIC)],
                            capture_output=True, text=True, timeout=60)
    assert result.returncode == 0, result.stderr or result.stdout
    assert "security containment OK" in result.stdout


# ── Findings of the independent review (F1 to F9) ────────────────────────────

def _age(row, hours=2):
    """Make a stored restriction one that was created earlier and has since run out."""
    now = dt.datetime.now(dt.timezone.utc)
    row.update(created_at=(now - dt.timedelta(hours=hours)).isoformat(),
               expires_at=(now - dt.timedelta(hours=hours - 1)).isoformat())


@pytest.mark.parametrize("kind", ["ip", "feature"])
def test_a_target_can_be_restricted_again_after_an_earlier_one_ran_out(app_client, db, kind):
    body = {} if kind == "ip" else {"kind": "feature", "target": "7", "feature": "ai_replies"}
    assert _create(app_client, **body).status_code == 201
    _age(db.rows("security_restrictions")[0])
    assert _create(app_client, **body).status_code == 201
    if kind == "ip":
        assert app_client.get("/config/public", headers=_from(BAD)).status_code == 403
    else:
        assert restrictions.feature_blocked(7, "ai_replies")


def test_the_longest_running_row_wins_in_any_order():
    soon, late = "2999-01-01T00:00:00+00:00", "2999-06-01T00:00:00+00:00"
    rows = [{"kind": "ip", "target": BAD, "expires_at": e} for e in (late, soon)]
    rows += [{"kind": "feature", "target": "7", "feature": "uploads", "expires_at": e} for e in (soon, None, late)]
    for ordered in (rows, rows[::-1]):
        built = restrictions._build(ordered)
        assert built["ips"][BAD] == restrictions.expiry_of(late)
        assert built["features"][("7", "uploads")] is None


def test_ended_rows_do_not_crowd_out_a_running_one(app_client, db):
    _restrict(app_client, "uploads", minutes=43200)
    db.rows("security_restrictions")[0]["created_at"] = "2000-01-01T00:00:00+00:00"
    for n in range(1005):
        row = {"id": n + 10, "kind": "ip", "target": f"8.8.{n // 250}.{n % 250}", "revoked_at": None}
        _age(row)
        db.rows("security_restrictions").append(row)
    assert restrictions.refresh() and restrictions.feature_blocked(7, "uploads")


def test_the_first_check_after_a_restart_is_enforced(app_client, db):
    _restrict(app_client, "campaigns")
    restrictions._reset_for_tests()
    assert restrictions.feature_blocked(7, "campaigns") is True


def test_the_list_is_read_at_start_up():
    from main import app
    assert any(f.__module__ == "services.restrictions" for f in app.router.on_startup)


def test_a_database_that_does_not_answer_delays_only_once(monkeypatch):
    import threading
    release = threading.Event()
    waits = []
    monkeypatch.setattr(restrictions, "FIRST_READ_SECONDS", 0.05)
    monkeypatch.setattr(restrictions, "refresh", lambda: release.wait(5))
    restrictions._reset_for_tests()
    real_wait = restrictions._first_read.wait
    monkeypatch.setattr(restrictions._first_read, "wait", lambda t: (waits.append(t), real_wait(t))[1])
    assert restrictions.feature_blocked(7, "uploads") is False
    assert restrictions.feature_blocked(7, "uploads") is False
    release.set()
    assert waits == [0.05]


# Address blocking (F3, F6, F8)

@pytest.mark.parametrize("seen", [BAD + ":5555", "[::ffff:" + BAD + "]:443"])
def test_an_address_with_a_port_is_still_matched(app_client, db, seen):
    _create(app_client)
    assert app_client.get("/config/public", headers=_from(seen)).status_code == 403


def test_a_proxy_style_own_address_is_pointed_out(app_client, db):
    assert _create(app_client).json()["warnings"] == []
    for own in ("10.1.2.3", "172.68.1.1", "junk"):
        listing = app_client.get(f"{BASE}/restrictions", headers=_admin(**{"X-Forwarded-For": own})).json()
        assert "may not work" in listing["address_warning"]
    r = app_client.post(f"{BASE}/restrictions", headers=_admin(**{"X-Forwarded-For": "10.1.2.3"}),
                        json={"kind": "ip", "target": GOOD, "minutes": 60, "reason": "r", "confirm": True})
    assert r.status_code == 201 and "may not work" in r.json()["warnings"][0]


def test_a_blocked_address_creates_one_event_however_many_paths_it_tries(app_client, db):
    _create(app_client)
    for n in range(25):
        app_client.get(f"/nothing/{n}", headers=_from(BAD))
    queued = _queued("ip_blocked_request")
    assert len(queued) == 1 and queued[0]["endpoint"] is None


@pytest.mark.parametrize("path", ["/", "/dashboard", "/static/dashboard.js", "/static/dashboard.css"])
def test_a_blocked_address_can_still_load_the_sign_in_page(app_client, db, path):
    _create(app_client)
    assert app_client.get(path, headers=_from(BAD)).status_code == 200
    assert app_client.post(path, headers=_from(BAD)).status_code == 403


def test_the_open_paths_are_real_routes():
    from main import app
    paths = {getattr(r, "path", "") for r in iter_routes(app.routes)}
    assert (restrictions.PAGE_PATHS | restrictions.SIGN_IN_PATHS) <= paths


@pytest.fixture
def sign_in(app_client, db, monkeypatch):
    import routes.auth_routes as auth_routes
    import services.security as sec
    monkeypatch.setattr(auth_routes, "SUPER_ADMIN_LOGIN_DISABLED", False)
    monkeypatch.setattr(auth_routes, "verify_password", lambda given, _stored: given == "right-one")
    for store_ in (sec._failed_logins, sec._ip_login_fails, sec._account_login_fails):
        store_.clear()
    _create(app_client)

    def post(username, password="right-one", ip=BAD):
        sec._rate_store.clear()
        return app_client.post("/auth/login", json={"username": username, "password": password}, headers=_from(ip))

    yield post
    for store_ in (sec._failed_logins, sec._ip_login_fails, sec._account_login_fails):
        store_.clear()


def test_only_the_super_admin_can_sign_in_from_a_blocked_address(sign_in):
    from routes.auth_routes import SUPER_ADMIN_USERNAME
    for name in ("shop", "someone"):
        r = sign_in(name)
        assert r.status_code == 403 and "temporarily restricted" in r.json()["detail"]
    r = sign_in(SUPER_ADMIN_USERNAME)
    assert r.status_code == 200 and r.json()["access_token"]


def test_sign_in_from_a_blocked_address_is_tightly_limited_and_cannot_lock_the_account(sign_in):
    import services.security as sec
    from routes.auth_routes import SUPER_ADMIN_USERNAME
    codes = [sign_in(SUPER_ADMIN_USERNAME, "wrong").status_code
             for _ in range(restrictions.BLOCKED_SIGN_IN_ATTEMPTS + 3)]
    assert codes == [403] * len(codes)                       # reads like any other refusal
    assert sign_in(SUPER_ADMIN_USERNAME).status_code == 403  # the allowance is used up
    assert len(sec._failed_logins[f"{BAD}:{SUPER_ADMIN_USERNAME.lower()}"]) == restrictions.BLOCKED_SIGN_IN_ATTEMPTS
    assert not any(sec._account_login_fails.values())
    assert sign_in(SUPER_ADMIN_USERNAME, ip=GOOD).status_code == 200


def test_renewing_a_session_from_a_blocked_address(app_client, db, monkeypatch):
    from jose import jwt
    import routes.auth_routes as auth_routes
    monkeypatch.setattr(auth_routes, "SUPER_ADMIN_LOGIN_DISABLED", False)
    monkeypatch.setattr(auth_routes, "is_token_revoked", lambda _j: False)
    monkeypatch.setattr(auth_routes, "revoke_token", lambda _t: True, raising=False)
    _create(app_client)
    owner = auth.create_refresh_token({"sub": "shop", "role": "business", "business_id": 7})
    assert app_client.post("/auth/refresh", json={"refresh_token": owner}, headers=_from(BAD)).status_code == 403
    admin = auth.create_refresh_token({"sub": "root", "role": "superadmin"})
    assert app_client.post("/auth/refresh", json={"refresh_token": admin}, headers=_from(BAD)).status_code == 200
    # an expired Super Admin access token is told to renew (401), anyone else's stays refused
    for role, expected in (("superadmin", 401), ("business", 403)):
        stale = jwt.encode({"sub": "x", "role": role, "type": "access", "exp": 1}, auth.SECRET_KEY,
                           algorithm=auth.ALGORITHM)
        headers = {"Authorization": "Bearer " + stale, **_from(BAD)}
        assert app_client.get(f"{BASE}/restrictions", headers=headers).status_code == expected


# Open live connections (F2)

class _Socket:
    """A live-inbox connection that signs in, then sends what the test queues."""

    def __init__(self, token):
        self.token, self.sent, self.closed, self.headers, self.cookies = token, [], None, {}, {}
        self.query_params = {"token": token}
        self.incoming = []

    async def accept(self):
        pass

    async def close(self, code=1000):
        self.closed = code

    async def send_text(self, text):
        self.sent.append(text)

    async def receive_text(self):
        if self.incoming:
            step = self.incoming.pop(0)
            return step() if callable(step) else step
        raise WebSocketDisconnect(1000)


def test_sign_out_closes_the_open_live_inbox(app_client, db, monkeypatch):
    import anyio
    import routes.webhook_routes as webhook_routes
    import services.containment as containment
    from main import ConnectionManager
    live = ConnectionManager()
    monkeypatch.setattr(webhook_routes, "manager", live)
    mine, other = _Socket("a"), _Socket("b")

    async def scenario():
        await live.connect(mine, 7)
        await live.connect(other, 8)
        done = await anyio.to_thread.run_sync(containment.close_live_sessions, 7)
        await live.broadcast(7, {"event": "new_message"})
        return done

    assert anyio.run(scenario) is True
    assert mine.closed == 4001 and not mine.sent and live.count(7) == 0
    assert other.closed is None and live.count(8) == 1


def test_a_failed_close_is_reported(app_client, db, monkeypatch):
    import routes.webhook_routes as webhook_routes
    monkeypatch.setattr(webhook_routes, "manager", None)
    r = app_client.post(f"{BASE}/businesses/7/sign-out", json={"reason": "r", "confirm": True}, headers=_admin())
    assert r.status_code == 200 and "Restart the service" in r.json()["warnings"][0]


def test_a_ping_after_the_session_ended_closes_the_connection(db, monkeypatch):
    import asyncio
    import routes.webhook_routes as webhook_routes
    from main import ConnectionManager
    monkeypatch.setattr(webhook_routes, "manager", ConnectionManager())
    monkeypatch.setattr(auth, "is_token_revoked", lambda _j: False)
    socket = _Socket(auth.create_access_token({"sub": "shop", "role": "business", "business_id": 7}))

    def sign_out_then_ping():
        db.rows("businesses")[0]["password_changed_at"] = dt.datetime.now(dt.timezone.utc).isoformat()
        auth._pwd_ts_cache.clear()
        return '{"type":"ping"}'

    socket.incoming = ['{"type":"ping"}', sign_out_then_ping, '{"type":"ping"}']
    asyncio.run(webhook_routes.websocket_chat(socket, 7))
    assert socket.closed == 4001 and len(socket.sent) == 1


# Campaigns and broadcasts (F4, F9)

def test_a_due_campaign_waits_while_restricted(app_client, db, monkeypatch):
    import services.email_verification_service as verification
    from services.campaign_service import CampaignService
    monkeypatch.setenv("CRON_SECRET", "cron-test")
    monkeypatch.setattr(verification, "is_restricted", lambda _b: False)
    monkeypatch.setattr(CampaignService, "run", lambda **_: pytest.fail("sent while restricted"))
    db.rows("scheduled_campaigns").append({"id": 1, "business_id": 7, "audience": "all", "message": "hello",
                                           "status": "pending", "scheduled_at": "2000-01-01T00:00:00+00:00"})
    _restrict(app_client, "campaigns")
    r = app_client.post("/campaigns/scheduled/run", headers={"X-Cron-Secret": "cron-test"})
    assert r.status_code == 200 and r.json()["skipped_restricted"] == 1 and r.json()["results"] == []
    row = db.rows("scheduled_campaigns")[0]
    assert row["status"] == "pending" and not row.get("sent_at")


def _recipients(n):
    return [f"+4477009000{i:02d}" for i in range(n)]


def test_a_campaign_already_sending_is_stopped(app_client, db, monkeypatch):
    import crud
    import main
    import services.campaign_service as campaigns
    import services.wa_outbound as outbound
    sent = []

    def send(_pid, _token, phone, _message):
        sent.append(phone)
        if len(sent) == 2:
            _restrict(app_client, "campaigns")
        return {"messages": [{"id": "x"}]}

    monkeypatch.setattr(main, "send_whatsapp", send)
    monkeypatch.setattr(crud, "get_business_by_id", lambda _b: {"id": 7, "name": "Shop", "whatsapp_phone_id": "p"})
    monkeypatch.setattr(crud, "get_decrypted_token", lambda _b: "t")
    monkeypatch.setattr(campaigns, "resolve_audience", lambda *_: [{"phone": p} for p in _recipients(5)])
    monkeypatch.setattr(campaigns, "_on_cooldown", lambda *_: False)
    monkeypatch.setattr(campaigns, "_mark_sent", lambda *_: None)
    monkeypatch.setattr(outbound, "plan_marketing",
                        lambda _b, phones: {"opted_out": set(), "no_consent": set(), "closed": set()})
    result = campaigns.CampaignService.run(7, "all", "hello there")
    assert len(sent) == 2 and result["sent"] == 2 and result["stopped_restricted"] == 3
    assert "restricted" in result["restriction_note"]
    outcome = campaigns.outcome_from_result(result)
    assert (outcome["outcome"], outcome["failure_code"], outcome["skipped_count"]) == ("partial", "restricted", 3)


def test_a_refused_campaign_is_recorded_as_restricted():
    from services.campaign_service import outcome_from_result
    outcome = outcome_from_result({"ok": False, "restricted": True})
    assert (outcome["outcome"], outcome["failure_code"]) == ("failed", "restricted")


def test_a_broadcast_already_sending_is_stopped(app_client, db, monkeypatch):
    import crud
    import services.wa_outbound as outbound
    from routes import business_routes
    sent = []

    def send(_pid, _token, phone, _message):
        sent.append(phone)
        _restrict(app_client, "campaigns")
        return {"messages": [{"id": "x"}]}

    phones = _recipients(4)
    monkeypatch.setattr(business_routes, "send_whatsapp", send)
    monkeypatch.setattr(crud, "get_business_by_id", lambda _b: {"id": 7, "name": "Shop", "whatsapp_phone_id": "p"})
    monkeypatch.setattr(crud, "get_decrypted_token", lambda _b: "t")
    monkeypatch.setattr(crud, "get_all_customer_phones", lambda _b: phones)
    monkeypatch.setattr(crud, "log_message", lambda *a, **k: None)
    monkeypatch.setattr(outbound, "plan_marketing", lambda _b, p: {
        "opted_out": set(), "no_consent": set(), "closed": set(), "allowed": set(p)})
    route = next(r for r in business_routes.router.routes if r.path == "/broadcast")
    for dependency in route.dependant.dependencies:
        if dependency.name != "user":
            app_client.app.dependency_overrides[dependency.call] = lambda: None
    try:
        r = app_client.post("/broadcast", json={"message": "hello"}, headers=_bearer("business", business_id=7))
    finally:
        app_client.app.dependency_overrides.clear()
    body = r.json()
    assert r.status_code == 200, r.text
    assert sent == phones[:1] and body["sent"] == 1 and body["stopped_restricted_numbers"] == phones[1:]


# AI replies (F5)

@pytest.mark.parametrize("message", [
    {"type": "audio", "audio": {"id": "m1"}},
    {"type": "text", "text": {"body": "translate to french"}}])
def test_only_the_pause_notice_goes_out_while_ai_replies_are_restricted(app_client, db, monkeypatch, message):
    import asyncio
    import crud
    import core.platform_controls as controls
    import routes.webhook_routes as webhook_routes
    import services._ai_state as state
    import services.whatsapp_service as whatsapp
    _restrict(app_client, "ai_replies")
    sent = []

    async def transcribe(**_):
        pytest.fail("paid transcription while restricted")

    monkeypatch.setattr(whatsapp, "transcribe_whatsapp_voice_note", transcribe)
    monkeypatch.setattr(webhook_routes, "send_whatsapp", lambda _p, _t, _to, text, **_k: sent.append(text) or {})
    monkeypatch.setattr(webhook_routes, "is_shared_number", lambda _p: False, raising=False)
    monkeypatch.setattr(controls, "is_paused", lambda _f: False)
    monkeypatch.setattr(state, "is_in_human_handoff", lambda *_: False)
    monkeypatch.setattr(crud, "message_exists", lambda *_: False)
    monkeypatch.setattr(crud, "get_business_by_phone_id", lambda *_: {
        "id": 7, "name": "Shop", "is_active": True, "whatsapp_phone_id": "PID"})
    monkeypatch.setattr(crud, "get_decrypted_token", lambda *_: "t")
    monkeypatch.setattr(crud, "get_or_create_customer", lambda *_: {"id": 1})
    for name in ("create_message", "log_message"):
        monkeypatch.setattr(crud, name, lambda *a, **k: {"id": 1})
    monkeypatch.setattr(crud, "get_products", lambda *_: [])
    # A number of its own for each case: the pause notice goes out once per customer per half hour.
    phone = "447700900111" if message["type"] == "audio" else "447700900222"
    payload = {"from": phone, "id": "wamid." + message["type"], **message}
    asyncio.run(webhook_routes._handle_one_message(
        {"entry": [{"changes": [{"value": {"metadata": {"phone_number_id": "PID"}, "messages": [payload]}}]}]}))
    assert len(sent) == 1 and "temporarily paused" in sent[0], sent


def test_dashboard_voice_transcription_is_refused_while_restricted(app_client, db, monkeypatch):
    import crud
    monkeypatch.setenv("OPENAI_API_KEY", "test-only")
    monkeypatch.setattr(crud, "get_customer_by_id", lambda *_: {"id": 1})
    _restrict(app_client, "ai_replies")
    r = app_client.post("/voice/transcribe", headers=_bearer("business", business_id=7),
                        json={"customer_id": 1, "phone": "+447700900111",
                              "audio_url": "https://lookaside.fbsbx.com/x"})
    assert r.status_code == 200, r.text
    assert r.json()["ok"] is False and "restricted" in r.json()["reply"]


def test_a_message_arriving_after_a_server_side_close_ends_quietly(db, monkeypatch):
    import asyncio
    from starlette.websockets import WebSocketState
    import routes.webhook_routes as webhook_routes
    from main import ConnectionManager
    live = ConnectionManager()
    monkeypatch.setattr(webhook_routes, "manager", live)
    monkeypatch.setattr(auth, "is_token_revoked", lambda _j: False)
    socket = _Socket(auth.create_access_token({"sub": "shop", "role": "business", "business_id": 7}))

    def closed_while_a_ping_was_on_its_way():
        socket.application_state = WebSocketState.DISCONNECTED
        return "not a ping"

    socket.incoming = [closed_while_a_ping_was_on_its_way,
                       lambda: pytest.fail("read from a closed connection")]
    asyncio.run(webhook_routes.websocket_chat(socket, 7))
    assert live.count(7) == 0


# ── Re-check findings (R1 to R8) ─────────────────────────────────────────────

def test_suspending_applies_to_a_reconnect_at_once(app_client, db, monkeypatch):
    import crud
    import routes.admin_routes as admin_routes
    import routes.webhook_routes as webhook_routes
    from main import ConnectionManager
    monkeypatch.setattr(webhook_routes, "manager", ConnectionManager())
    monkeypatch.setattr(admin_routes, "log_admin_action", lambda **_: None)
    monkeypatch.setattr(crud, "update_business", lambda *_: db.rows("businesses")[0].update(is_active=False))
    payload = {"role": "business", "business_id": 7}
    assert webhook_routes._ws_session_current(payload, 7)             # remembered as active
    assert app_client.post("/platform/businesses/7/suspend", headers=_admin()).status_code == 200
    assert not webhook_routes._ws_session_current(payload, 7)


def test_silent_clients_do_not_delay_closing_or_receive_anything_more(monkeypatch):
    import asyncio
    from main import ConnectionManager

    class Silent:
        def __init__(self):
            self.sent, self.close_started = [], False

        async def accept(self):
            pass

        async def close(self, code=1000):
            self.close_started = True
            await asyncio.sleep(60)

        async def send_text(self, text):
            self.sent.append(text)

    live = ConnectionManager()
    monkeypatch.setattr(ConnectionManager, "CLOSE_WAIT_SECONDS", 0.05)
    sockets = [Silent() for _ in range(5)]

    async def scenario():
        for socket in sockets:
            await live.connect(socket, 7)
        closing = asyncio.ensure_future(live.close_business(7))
        await asyncio.sleep(0)
        await live.broadcast(7, {"event": "new_message"})
        await asyncio.wait_for(closing, 2)
        assert all(s.close_started for s in sockets)

    asyncio.run(scenario())
    assert not any(s.sent for s in sockets) and live.count(7) == 0


def test_overlapping_campaign_runs_message_each_customer_once(db, monkeypatch):
    import threading
    import time
    import crud
    import main
    import services.campaign_service as campaigns
    import services.wa_outbound as outbound
    sent = []

    def send(_pid, _token, phone, _message):
        sent.append(phone)
        time.sleep(0.05)
        return {"messages": [{"id": "x"}]}

    monkeypatch.setattr(main, "send_whatsapp", send)
    monkeypatch.setattr(crud, "get_business_by_id", lambda _b: {"id": 7, "name": "Shop", "whatsapp_phone_id": "p"})
    monkeypatch.setattr(crud, "get_decrypted_token", lambda _b: "t")
    monkeypatch.setattr(campaigns, "resolve_audience", lambda *_: [{"phone": p} for p in _recipients(3)])
    monkeypatch.setattr(outbound, "plan_marketing",
                        lambda _b, phones: {"opted_out": set(), "no_consent": set(), "closed": set()})
    campaigns._campaign_sent.clear()
    campaigns._claims.clear()
    runs = [threading.Thread(target=campaigns.CampaignService.run, args=(7, "all", "hello there")) for _ in range(3)]
    for run in runs:
        run.start()
    for run in runs:
        run.join(10)
    campaigns._campaign_sent.clear()
    assert sorted(sent) == _recipients(3) and not campaigns._claims


def test_a_failed_send_releases_the_customer(db, monkeypatch):
    import services.campaign_service as campaigns
    campaigns._campaign_sent.clear()
    campaigns._claims.clear()
    assert campaigns._claim_recipient(7, "+1") and not campaigns._claim_recipient(7, "+1")
    campaigns._release_recipient(7, "+1")
    assert campaigns._claim_recipient(7, "+1")
    campaigns._claims.clear()


def test_a_campaign_restricted_just_before_sending_goes_back_to_waiting(app_client, db, monkeypatch):
    import routes.growth_routes as growth_routes
    import services.email_verification_service as verification
    from services.campaign_service import CampaignService
    monkeypatch.setenv("CRON_SECRET", "cron-test")
    monkeypatch.setattr(verification, "is_restricted", lambda _b: False)
    monkeypatch.setattr(growth_routes, "_fail_stalled_campaigns", lambda _s: 0)
    monkeypatch.setattr(growth_routes, "_campaign_entitlement", lambda _b: "ok")
    monkeypatch.setattr(CampaignService, "run", lambda **_: {"ok": False, "restricted": True, "sent": 0})
    db.rows("scheduled_campaigns").append({"id": 1, "business_id": 7, "audience": "all", "message": "hello",
                                           "status": "pending", "scheduled_at": "2000-01-01T00:00:00+00:00"})
    r = app_client.post("/campaigns/scheduled/run", headers={"X-Cron-Secret": "cron-test"})
    assert r.status_code == 200 and r.json()["skipped_restricted"] == 1 and r.json()["results"] == []
    row = db.rows("scheduled_campaigns")[0]
    assert row["status"] == "pending" and row["sent_at"] is None


def test_refused_names_do_not_use_up_the_operators_sign_in_allowance(app_client, db, monkeypatch):
    import routes.auth_routes as auth_routes
    import services.security as sec
    monkeypatch.setattr(auth_routes, "SUPER_ADMIN_LOGIN_DISABLED", False)
    monkeypatch.setattr(auth_routes, "verify_password", lambda given, _stored: given == "right-one")
    _create(app_client)
    sec._rate_store.clear()
    sec._ip_login_fails.clear()

    def post(name):
        return app_client.post("/auth/login", json={"username": name, "password": "right-one"}, headers=_from(BAD))

    for n in range(8):
        assert post(f"stranger{n}").status_code == 403
    assert post(auth_routes.SUPER_ADMIN_USERNAME).status_code == 200


def test_signing_out_from_a_blocked_address_with_an_expired_token(app_client, db):
    from jose import jwt
    _create(app_client)
    for role, passes in (("superadmin", True), ("business", False)):
        stale = jwt.encode({"sub": "x", "role": role, "type": "access", "exp": 1}, auth.SECRET_KEY,
                           algorithm=auth.ALGORITHM)
        r = app_client.post("/auth/logout", json={}, headers={"Authorization": "Bearer " + stale, **_from(BAD)})
        assert ("temporarily restricted" not in r.text) is passes
