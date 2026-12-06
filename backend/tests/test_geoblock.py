"""Country block: US, JP and CN are refused, safely, and only when Cloudflare vouches for the country."""
from __future__ import annotations

import pytest
from fastapi.testclient import TestClient

import services.geoblock as geoblock
import services.security_events as events
from test_security_containment import _bearer

SECRET = "edge-secret-for-tests"


@pytest.fixture
def client(monkeypatch):
    from main import app
    import services.security as sec
    import core.auth as auth
    monkeypatch.setattr(auth, "is_token_revoked", lambda jti: False)
    monkeypatch.setenv("EDGE_SHARED_SECRET", SECRET)
    for name in ("GEO_BLOCKING", "GEO_BLOCK_COUNTRIES", "GEO_BLOCK_TOR", "GEO_BLOCK_ALLOW_IPS",
                 "GEO_BLOCK_REQUIRE_EDGE"):
        monkeypatch.delenv(name, raising=False)
    geoblock._last_event.clear()
    sec._rate_store.clear()
    yield TestClient(app)
    sec._rate_store.clear()


def _from(country, secret=SECRET, **extra):
    headers = {"CF-IPCountry": country, **extra}
    if secret is not None:
        headers["X-WZ-Edge"] = secret
    return headers


def _queued():
    return [e["fields"] for e in events._pending.values() if e["fields"]["event_type"] == "geo_blocked_request"]


@pytest.mark.parametrize("country", ["US", "JP", "CN", "us", "T1"])
def test_api_and_pages_are_refused(client, country):
    r = client.post("/auth/login", json={"username": "a", "password": "b"}, headers=_from(country))
    assert r.status_code == 403 and r.json()["detail"] == geoblock.MESSAGE
    page = client.get("/dashboard", headers=_from(country, Accept="text/html"))
    assert page.status_code == 403 and "Not available in your country" in page.text


@pytest.mark.parametrize("country", ["ZW", "GB", "DE", "XX", ""])
def test_other_countries_pass(client, country):
    r = client.post("/auth/login", json={"username": "a", "password": "b"}, headers=_from(country))
    assert r.status_code != 403 or r.json().get("detail") != geoblock.MESSAGE


def test_webhooks_health_and_information_pages_stay_open(client):
    for method, path in (("get", "/webhook"), ("post", "/webhook"), ("post", "/billing/webhook"),
                         ("post", "/payment/webhook"), ("post", "/payments/paypal/webhook"),
                         ("get", "/healthz"), ("get", "/pricing"), ("get", "/"), ("get", "/robots.txt"),
                         ("get", "/sitemap.xml"), ("get", "/static/fonts/syne-dm-mono.css")):
        r = getattr(client, method)(path, headers=_from("US"))
        assert r.status_code != 403 or r.json().get("detail") != geoblock.MESSAGE, path
    # the exemption is for reading only
    assert client.post("/pricing", headers=_from("US")).status_code == 403


def test_the_country_is_not_believed_without_the_edge_secret(client):
    for secret in (None, "forged", ""):
        r = client.post("/auth/login", json={"username": "a", "password": "b"}, headers=_from("US", secret))
        assert r.status_code != 403 or r.json().get("detail") != geoblock.MESSAGE
    # and with no secret configured at all nothing is blocked
    import os
    os.environ.pop("EDGE_SHARED_SECRET")
    r = client.post("/auth/login", json={"username": "a", "password": "b"}, headers=_from("US"))
    assert r.status_code != 403 or r.json().get("detail") != geoblock.MESSAGE


def test_direct_requests_can_be_refused_too(client, monkeypatch):
    monkeypatch.setenv("GEO_BLOCK_REQUIRE_EDGE", "1")
    r = client.post("/auth/login", json={"username": "a", "password": "b"}, headers=_from("ZW", None))
    assert r.status_code == 403
    assert client.get("/healthz").status_code != 403                      # webhooks and health stay open
    assert client.post("/auth/login", json={"username": "a", "password": "b"},
                       headers=_from("ZW")).status_code != 403            # through Cloudflare is fine


def test_super_admin_and_allowed_addresses_pass(client, monkeypatch):
    def scope(headers):
        return {"type": "http", "path": "/admin/saas/security/overview", "method": "GET",
                "headers": [(k.lower().encode(), v.encode()) for k, v in headers.items()]}

    assert geoblock.refusal(scope(_from("US"))) == "US"
    assert geoblock.refusal(scope({**_bearer(), **_from("US")})) is None   # the Super Admin passes
    r = client.get("/me", headers={**_bearer("business", business_id=7), **_from("US")})
    assert r.status_code == 403                                           # an owner is refused
    monkeypatch.setenv("GEO_BLOCK_ALLOW_IPS", "93.184.216.34")
    r = client.post("/auth/login", json={"username": "a", "password": "b"},
                    headers=_from("US", **{"CF-Connecting-IP": "93.184.216.34"}))
    assert r.status_code != 403 or r.json().get("detail") != geoblock.MESSAGE


def test_the_list_and_the_switch_are_settings(client, monkeypatch):
    monkeypatch.setenv("GEO_BLOCK_COUNTRIES", "ZW, fr ,bad,")
    assert client.post("/auth/login", json={}, headers=_from("ZW")).status_code == 403
    assert client.post("/auth/login", json={}, headers=_from("US")).status_code != 403
    monkeypatch.setenv("GEO_BLOCK_TOR", "0")
    assert client.post("/auth/login", json={}, headers=_from("T1")).status_code != 403
    monkeypatch.setenv("GEO_BLOCKING", "0")
    assert client.post("/auth/login", json={}, headers=_from("ZW")).status_code != 403


def test_refusals_are_recorded_once_a_minute_without_address_or_path(client):
    for _ in range(5):
        client.post("/auth/login", json={}, headers=_from("US", **{"CF-Connecting-IP": "1.2.3.4"}))
    queued = _queued()
    assert len(queued) == 1 and queued[0]["rule"] == "US" and not queued[0]["ip"] and not queued[0]["endpoint"]


def test_a_blocked_websocket_is_closed(client):
    from starlette.websockets import WebSocketDisconnect
    with pytest.raises(WebSocketDisconnect) as exc:
        with client.websocket_connect("/ws/chat/7", headers=_from("US")):
            pass
    assert exc.value.code == 4003


def test_a_failure_in_the_check_lets_the_request_through(monkeypatch):
    monkeypatch.setattr(geoblock, "enabled", lambda: (_ for _ in ()).throw(RuntimeError("boom")))
    assert geoblock.refusal({"type": "http", "path": "/me", "method": "GET", "headers": []}) is None
