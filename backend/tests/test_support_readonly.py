"""Support ("view as business") sessions: full control except the owner's account and money, enforced in
the backend, and audited."""
import pytest
from fastapi import HTTPException
from fastapi.testclient import TestClient

import core.auth as auth


@pytest.fixture
def client():
    import main
    return TestClient(main.app)


@pytest.fixture
def audit(monkeypatch):
    rows = []
    import crud.admin_audit as aa
    monkeypatch.setattr(aa, "log_admin_action", lambda **kw: rows.append(kw))
    auth._support_access_logged.clear()
    monkeypatch.setattr(auth, "_get_current_password_changed_at", lambda b: None)
    monkeypatch.setattr(auth, "_lookup_auth_state", lambda b: None)
    return rows


def _h(**extra):
    claims = {"sub": "shop", "role": "business", "business_id": 5, **extra}
    return {"Authorization": "Bearer " + auth.create_access_token(claims)}


SUPPORT = {"impersonated_by": "root"}


@pytest.mark.parametrize("method,path", [
    ("POST", "/orders/1/refund"), ("POST", "/orders/1/approve-payment"), ("POST", "/orders/1/payment"),
    ("POST", "/me/payment-settings/paypal"), ("POST", "/me/payment-settings"), ("POST", "/billing/cancel"),
    ("POST", "/billing/checkout"), ("POST", "/me/delete-account"), ("POST", "/me/referral/withdraw"),
    ("POST", "/auth/change-password"), ("POST", "/auth/change-username"),
    ("POST", "/me/whatsapp/consent"), ("PATCH", "/platform/businesses/5"),
])
def test_account_and_money_changes_stay_blocked(client, audit, method, path):
    r = client.request(method, path, json={}, headers=_h(**SUPPORT))
    assert r.status_code == 403
    assert r.json()["detail"] == auth.SUPPORT_REFUSAL
    assert audit and audit[-1]["action"] == "support.write_blocked"
    assert audit[-1]["actor_username"] == "root" and audit[-1]["business_id"] == 5
    assert audit[-1]["metadata"]["method"] == method and audit[-1]["metadata"]["path"] == path


def test_every_blocked_attempt_is_audited(client, audit):
    for _ in range(3):
        client.post("/me/delete-account", json={}, headers=_h(**SUPPORT))
    assert [r["action"] for r in audit] == ["support.write_blocked"] * 3


@pytest.mark.parametrize("method,path", [
    ("POST", "/products"), ("PATCH", "/products/1"), ("DELETE", "/products/1"), ("POST", "/broadcast"),
    ("POST", "/campaigns/send"), ("POST", "/chat/send"), ("PATCH", "/me"), ("POST", "/me/upload-avatar"),
    ("POST", "/products/import-csv"), ("POST", "/me/whatsapp/templates"),
])
def test_other_changes_reach_the_route_and_are_audited_with_the_admin(client, audit, method, path):
    r = client.request(method, path, json={}, headers=_h(**SUPPORT))
    assert not (r.status_code == 403 and "viewing as another business" in r.text)
    writes = [row for row in audit if row["action"] == "support.write"]
    assert len(writes) == 1 and writes[0]["actor_username"] == "root" and writes[0]["business_id"] == 5
    assert writes[0]["metadata"] == {"method": method, "path": path}


def test_every_change_is_audited_not_only_the_first(client, audit):
    for _ in range(3):
        client.post("/products", json={}, headers=_h(**SUPPORT))
    assert [r["action"] for r in audit] == ["support.write"] * 3


def test_reads_work_and_are_audited_once_per_window(client, audit, monkeypatch):
    import crud
    monkeypatch.setattr(crud, "get_business_by_id", lambda b: {"id": b, "name": "Shop"})
    assert client.get("/me", headers=_h(**SUPPORT)).status_code == 200
    assert client.get("/me", headers=_h(**SUPPORT)).status_code == 200
    assert [r["action"] for r in audit] == ["support.access"]
    auth._support_access_logged[("root", 5)] -= auth._SUPPORT_ACCESS_LOG_INTERVAL + 1
    client.get("/me", headers=_h(**SUPPORT))
    assert [r["action"] for r in audit] == ["support.access", "support.access"]


def test_access_log_is_per_support_user_and_business(client, audit, monkeypatch):
    import crud
    monkeypatch.setattr(crud, "get_business_by_id", lambda b: {"id": b, "name": "Shop"})
    client.get("/me", headers=_h(impersonated_by="alice"))
    client.get("/me", headers=_h(impersonated_by="bob"))
    assert [r["actor_username"] for r in audit] == ["alice", "bob"]


@pytest.mark.parametrize("path", ["/debug/webhook", "/debug/schema", "/me/test-whatsapp"])
def test_reads_that_reach_outbound_services_are_blocked(client, audit, path):
    assert client.get(path, headers=_h(**SUPPORT)).status_code == 403
    assert audit[-1]["action"] == "support.write_blocked"


def test_dry_run_preview_stays_available(client, audit, monkeypatch):
    r = client.post("/campaigns/preview", json={"audience": "all", "message": "hello there"}, headers=_h(**SUPPORT))
    assert r.status_code != 403


def test_owner_and_superadmin_sessions_are_not_affected(client, audit, monkeypatch):
    import crud
    monkeypatch.setattr(crud, "get_business_by_id", lambda b: {"id": b, "name": "Shop"})
    monkeypatch.setattr(crud, "update_business", lambda b, d: {"id": b, **d.dict()})
    r = client.patch("/me", json={"description": "hello"}, headers=_h())                    # the owner
    assert r.status_code == 200 and audit == []
    root = {"Authorization": "Bearer " + auth.create_access_token({"sub": "root", "role": "superadmin"})}
    assert client.get("/debug/schema", headers=root).status_code == 200                      # admin tooling
    assert audit == []


def test_direct_calls_without_a_request_are_unchanged(audit):
    t = auth.create_access_token({"sub": "shop", "role": "business", "business_id": 5, "impersonated_by": "root"})
    assert auth.get_current_user(t)["impersonated_by"] == "root"


def test_audit_failure_never_breaks_the_block(client, monkeypatch):
    import crud.admin_audit as aa
    monkeypatch.setattr(aa, "log_admin_action", lambda **kw: (_ for _ in ()).throw(RuntimeError("db down")))
    monkeypatch.setattr(auth, "_get_current_password_changed_at", lambda b: None)
    monkeypatch.setattr(auth, "_lookup_auth_state", lambda b: None)
    assert client.post("/me/delete-account", json={}, headers=_h(**SUPPORT)).status_code == 403


def test_the_enforcement_is_in_the_backend_not_the_ui():
    import os
    html = open(os.path.join(os.path.dirname(__file__), "..", "..", "static", "dashboard.html"), encoding="utf8").read()
    assert "support session" in html and "read-only" not in html.split("impersonation-banner-text")[1][:200]
    with pytest.raises(HTTPException):
        class R:
            method, client = "POST", None
            headers = {}
            class url: path = "/me/payment-settings/paypal"
        auth._enforce_support_read_only(R, {"impersonated_by": "root", "business_id": 5})


@pytest.mark.parametrize("path", ["/bookings/export", "/marketing/qr/download", "/billing/connect/status",
                                  "/billing/invoices", "/orders/5/invoice"])
def test_exports_downloads_and_invoices_are_blocked_for_support_sessions(client, audit, path):
    assert client.get(path, headers=_h(**SUPPORT)).status_code == 403
    assert audit[-1]["action"] == "support.write_blocked"


def test_a_failed_audit_write_is_logged_loudly(client, monkeypatch, caplog):
    import crud.admin_audit as aa
    import logging
    monkeypatch.setattr(aa, "log_admin_action", lambda **kw: (_ for _ in ()).throw(RuntimeError("db down")))
    monkeypatch.setattr(auth, "_get_current_password_changed_at", lambda b: None)
    monkeypatch.setattr(auth, "_lookup_auth_state", lambda b: None)
    with caplog.at_level(logging.WARNING, logger="wazibot.auth"):
        assert client.post("/me/delete-account", json={}, headers=_h(**SUPPORT)).status_code == 403
    assert any("SUPPORT AUDIT NOT RECORDED" in r.message for r in caplog.records)


# ── Review fixes: money and credentials through other routes, and audit that fails closed ─────────
@pytest.mark.parametrize("field,value", [
    ("ecocash_number", "0770000000"), ("ecocash_name", "Someone"), ("paypal_email", "x@example.com"),
    ("payment_number", "123"), ("payment_name", "X"), ("whatsapp_token", "tok"), ("whatsapp_phone_id", "999")])
def test_payout_and_whatsapp_details_cannot_be_changed_through_patch_me(client, audit, monkeypatch, field, value):
    import crud
    saved = []
    monkeypatch.setattr(crud, "get_business_by_id", lambda b: {"id": b, field: "stored"})
    monkeypatch.setattr(crud, "update_business", lambda b, d: saved.append(d) or {"id": b})
    r = client.patch("/me", json={field: value}, headers=_h(**SUPPORT))
    assert r.status_code == 403 and saved == []


def test_an_unchanged_value_in_a_round_trip_still_saves(client, audit, monkeypatch):
    import crud
    saved = []
    monkeypatch.setattr(crud, "get_business_by_id", lambda b: {"id": b, "ecocash_number": "0771", "features_json": {}})
    monkeypatch.setattr(crud, "update_business", lambda b, d: saved.append(d.dict(exclude_none=True)) or {"id": b})
    r = client.patch("/me", json={"ecocash_number": "0771", "description": "fixed"}, headers=_h(**SUPPORT))
    assert r.status_code == 200 and saved and saved[0]["description"] == "fixed"


def test_payment_switches_keep_their_stored_value(client, audit, monkeypatch):
    import crud
    saved = []
    stored = {"payment_toggles": {"cash": True}, "growth": 1}
    monkeypatch.setattr(crud, "get_business_by_id", lambda b: {"id": b, "features_json": stored})
    monkeypatch.setattr(crud, "update_business", lambda b, d: saved.append(d.dict(exclude_none=True)) or {"id": b})
    r = client.patch("/me", json={"features_json": {"payment_toggles": {"cash": False}, "growth": 2}},
                     headers=_h(**SUPPORT))
    assert r.status_code == 200
    assert saved[0]["features_json"]["payment_toggles"] == {"cash": True} and saved[0]["features_json"]["growth"] == 2


def test_orders_cannot_be_marked_paid_through_manual_confirm(client, audit):
    assert client.post("/payments/manual/confirm", json={"order_id": 1}, headers=_h(**SUPPORT)).status_code == 403


def test_a_change_that_cannot_be_audited_is_not_made(client, monkeypatch):
    import crud.admin_audit as aa
    monkeypatch.setattr(aa, "log_admin_action", lambda **kw: False)
    monkeypatch.setattr(auth, "_get_current_password_changed_at", lambda b: None)
    monkeypatch.setattr(auth, "_lookup_auth_state", lambda b: None)
    r = client.post("/products", json={}, headers=_h(**SUPPORT))
    assert r.status_code == 503 and "audit" in r.json()["detail"]
    monkeypatch.setattr(aa, "log_admin_action", lambda **kw: (_ for _ in ()).throw(RuntimeError("db down")))
    assert client.post("/products", json={}, headers=_h(**SUPPORT)).status_code == 503
