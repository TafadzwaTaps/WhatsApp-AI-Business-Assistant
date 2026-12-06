"""Country block: WaziBot is not offered in some countries (default: US, JP, CN).

How the country is known: Cloudflare adds a CF-IPCountry header. The header is believed only when the
request also carries our edge secret (X-WZ-Edge = EDGE_SHARED_SECRET, stamped by the Cloudflare Worker),
the same proof get_client_ip already uses. A request that did not come through Cloudflare, or has no
country, is never blocked here (set GEO_BLOCK_REQUIRE_EDGE=1 to refuse direct hits as well, but only
after checking that Meta, Stripe and PayPal reach the app through Cloudflare, or they are exempted below).

What is never blocked: payment/WhatsApp webhooks and health checks (Meta and Stripe call from the US),
the public information pages and files (so search engines can still read them), the Super Admin, and
any address listed in GEO_BLOCK_ALLOW_IPS.

Settings (all optional):
  GEO_BLOCKING=0              switch the whole thing off
  GEO_BLOCK_COUNTRIES=US,JP,CN  two-letter codes, comma separated
  GEO_BLOCK_TOR=0             do not refuse Tor exit nodes (Cloudflare marks them T1; refused by default)
  GEO_BLOCK_ALLOW_IPS=a,b     addresses that always pass (for example your own, when travelling)
  GEO_BLOCK_REQUIRE_EDGE=1    also refuse requests that did not come through Cloudflare

This cannot stop someone using a VPN that exits in another country.
"""
from __future__ import annotations

import hmac
import logging
import os
import time
from typing import Optional

from starlette.requests import HTTPConnection
from starlette.responses import HTMLResponse, JSONResponse

log = logging.getLogger("wazibot.geoblock")

DEFAULT_COUNTRIES = "US,JP,CN"
TOR = "T1"
EXEMPT_PATHS = frozenset({"/webhook", "/payment/webhook", "/payments/paypal/webhook", "/billing/webhook",
                          "/healthz"})
# Public pages and files that stay readable (GET/HEAD only), including for search-engine crawlers.
INFO_PATHS = frozenset({
    "/", "/privacy", "/terms", "/dmca", "/what-is-wazibot", "/about", "/faq", "/contact", "/features",
    "/whatsapp-ai", "/whatsapp-order-management", "/whatsapp-customer-support",
    "/whatsapp-business-automation", "/whatsapp-marketing", "/inventory-management", "/solutions",
    "/solutions/restaurants", "/solutions/retail", "/solutions/beauty", "/pricing",
    "/robots.txt", "/sitemap.xml"})
MESSAGE = "WaziBot is not available in your country."
PAGE = ("<!doctype html><html lang=\"en\"><head><meta charset=\"utf-8\">"
        "<meta name=\"viewport\" content=\"width=device-width,initial-scale=1\">"
        "<meta name=\"robots\" content=\"noindex\"><title>Not available</title></head>"
        "<body style=\"font-family:system-ui,sans-serif;max-width:32rem;margin:15vh auto;padding:0 1rem;"
        "text-align:center\"><h1>Not available in your country</h1>"
        "<p>WaziBot is not offered where you are connecting from.</p></body></html>")
_EVENT_EVERY = 60.0
_last_event: dict = {}


def enabled() -> bool:
    return os.getenv("GEO_BLOCKING", "1").strip().lower() not in ("0", "false", "no", "off")


def blocked_countries() -> frozenset:
    raw = os.getenv("GEO_BLOCK_COUNTRIES", DEFAULT_COUNTRIES)
    codes = {c.strip().upper() for c in raw.split(",") if len(c.strip()) == 2 and c.strip().isalpha()}
    if os.getenv("GEO_BLOCK_TOR", "1").strip().lower() not in ("0", "false", "no", "off"):
        codes.add(TOR)
    return frozenset(codes)


def _allowed_addresses() -> frozenset:
    return frozenset(a.strip() for a in os.getenv("GEO_BLOCK_ALLOW_IPS", "").split(",") if a.strip())


def _via_cloudflare(connection: HTTPConnection) -> bool:
    secret = os.getenv("EDGE_SHARED_SECRET", "")
    sent = connection.headers.get("x-wz-edge", "")
    return bool(secret and sent and hmac.compare_digest(sent.encode(), secret.encode()))


def country_of(connection: HTTPConnection) -> Optional[str]:
    """The visitor's country, or None when it cannot be trusted or is unknown."""
    if not _via_cloudflare(connection):
        return None
    code = connection.headers.get("cf-ipcountry", "").strip().upper()
    return code if len(code) == 2 and code.isalnum() and code != "XX" else None


def _exempt(scope) -> bool:
    raw = scope.get("path", "")
    path = raw.rstrip("/") or "/"
    if path in EXEMPT_PATHS:
        return True
    return scope.get("method") in ("GET", "HEAD") and (path in INFO_PATHS or raw.startswith("/static/"))


def refusal(scope) -> Optional[str]:
    """The country code to refuse this request for, or None to let it through. Never raises."""
    try:
        if not enabled() or _exempt(scope):
            return None
        connection = HTTPConnection(scope)
        from services.security import get_client_ip
        if get_client_ip(connection) in _allowed_addresses():
            return None
        country = country_of(connection)
        if country is None:
            if os.getenv("GEO_BLOCK_REQUIRE_EDGE", "0").strip().lower() in ("1", "true", "yes", "on") \
                    and not _via_cloudflare(connection) and os.getenv("EDGE_SHARED_SECRET"):
                country = "direct"
            else:
                return None
        elif country not in blocked_countries():
            return None
        from services.restrictions import _is_super_admin
        if _is_super_admin(connection):
            return None
        return country
    except Exception as exc:
        log.warning("geoblock: check failed (%s)", type(exc).__name__)
        return None


def _record(country: str) -> None:
    """One event per country a minute: no address or path, so a flood cannot crowd out other events."""
    now = time.monotonic()
    if now - _last_event.get(country, -_EVENT_EVERY) < _EVENT_EVERY:
        return
    _last_event[country] = now
    from services.security_events import emit
    emit("geo_blocked_request", rule=country)


class GeoBlockMiddleware:
    """Refuses requests and sockets from blocked countries; everything else passes untouched."""

    def __init__(self, app):
        self.app = app

    async def __call__(self, scope, receive, send):
        country = refusal(scope) if scope["type"] in ("http", "websocket") else None
        if country is None:
            await self.app(scope, receive, send)
            return
        _record(country)
        if scope["type"] == "websocket":
            await send({"type": "websocket.close", "code": 4003})
            return
        wants_page = scope.get("method") in ("GET", "HEAD") and b"text/html" in dict(
            scope.get("headers") or []).get(b"accept", b"")
        response = HTMLResponse(PAGE, status_code=403) if wants_page else JSONResponse(
            {"detail": MESSAGE}, status_code=403)
        await response(scope, receive, send)
