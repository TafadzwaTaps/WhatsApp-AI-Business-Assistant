"""
main.py — WaziBot SaaS API bootstrap.

This file:
  1. Sets up sys.path
  2. Creates the FastAPI app + middleware
  3. Injects runtime config into route modules
  4. Registers all routers

All route logic lives in routes/. See routes/ for details.
"""

import asyncio
import os
from core.wa_version import graph_url
import json
import logging
from datetime import datetime

import requests as http_requests
from dotenv import load_dotenv
from fastapi import FastAPI, WebSocket, WebSocketDisconnect, Request
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import FileResponse, JSONResponse, RedirectResponse
from fastapi.staticfiles import StaticFiles
from starlette.middleware.base import BaseHTTPMiddleware

# ── sys.path setup ────────────────────────────────────────────────────────────
import sys as _sys, os as _os
_BACKEND = _os.path.dirname(_os.path.abspath(__file__))
if _BACKEND not in _sys.path:
    _sys.path.insert(0, _BACKEND)
_cwd_backend = _os.path.join(_os.getcwd(), "backend")
if _os.path.isdir(_cwd_backend) and _cwd_backend not in _sys.path:
    _sys.path.insert(0, _cwd_backend)

import crud
from core.crypto import TokenDecryptionError
from services.security import RateLimitExceeded, check as _rate_check

load_dotenv()

# ── Logging ───────────────────────────────────────────────────────────────────
logging.basicConfig(
    level=logging.INFO,
    format="%(asctime)s  %(levelname)-8s  %(name)s  %(message)s",
    datefmt="%Y-%m-%d %H:%M:%S",
)
log = logging.getLogger("wazibot")

# ── Sentry error monitoring (Feature 6) ───────────────────────────────────
# Optional — app starts normally if SENTRY_DSN is not set or sentry-sdk
# is not installed. Never raises. Add to requirements.txt: sentry-sdk>=2.0.0
_SENTRY_DSN = os.getenv("SENTRY_DSN", "").strip()
if _SENTRY_DSN:
    try:
        import sentry_sdk
        from sentry_sdk.integrations.fastapi import FastApiIntegration
        from sentry_sdk.integrations.starlette import StarletteIntegration
        sentry_sdk.init(
            dsn=_SENTRY_DSN,
            integrations=[StarletteIntegration(), FastApiIntegration()],
            traces_sample_rate=0.1,   # 10% of requests for performance monitoring
            send_default_pii=False,   # never send PII to Sentry
        )
        log.info("✅ Sentry initialized (DSN configured)")
    except ImportError:
        log.warning("sentry-sdk not installed — add sentry-sdk>=2.0.0 to requirements.txt")
    except Exception as _se:
        log.warning("Sentry init failed (non-fatal): %s", _se)
else:
    log.info("Sentry not configured (SENTRY_DSN not set) — skipping")

# ── Runtime config ────────────────────────────────────────────────────────────
VERIFY_TOKEN           = os.getenv("VERIFY_TOKEN", "myverifytoken123")
if VERIFY_TOKEN == "myverifytoken123":
    # Unlike SECRET_KEY, this can't be safely auto-randomized — it must
    # match the value configured in Meta's App Dashboard for the webhook
    # subscription handshake to work at all, so changing it here would
    # break real setup rather than protect anything. Lower severity than
    # SECRET_KEY/SUPER_ADMIN_PASSWORD too: it only gates Meta's one-time
    # subscription verification handshake, not ongoing message
    # authentication (that's WHATSAPP_APP_SECRET, handled separately) —
    # but it's still a known, public default worth a loud warning.
    log.warning(
        "⚠️  VERIFY_TOKEN is using the default placeholder value. Set VERIFY_TOKEN "
        "in Render env vars to match what's configured in your Meta App Dashboard."
    )
WHATSAPP_APP_SECRET    = os.getenv("WHATSAPP_APP_SECRET", "").strip()
SHARED_PHONE_NUMBER_ID = os.getenv("SHARED_PHONE_NUMBER_ID", "").strip()
SHARED_WA_TOKEN        = os.getenv("SHARED_WA_TOKEN", "").strip()
SHARED_WA_PHONE        = os.getenv("SHARED_WA_PHONE", "WaziBot").strip()

# ── Static / invoice dirs ─────────────────────────────────────────────────────
_BASE = os.path.dirname(os.path.abspath(__file__))
_STATIC_CANDIDATES = [
    os.path.join(_BASE, "static"),
    os.path.join(_BASE, "..", "static"),
    os.path.join(_BASE, "..", "..", "static"),
]
STATIC_DIR = next(
    (os.path.abspath(p) for p in _STATIC_CANDIDATES if os.path.isdir(p)),
    os.path.abspath(os.path.join(_BASE, "static")),
)
os.makedirs(STATIC_DIR, exist_ok=True)
log.info("📁 Static dir: %s", STATIC_DIR)
# Export STATIC_DIR as env var so route files can find it without repeating the search
os.environ["WAZIBOT_STATIC_DIR"] = STATIC_DIR

INVOICES_DIR = os.path.join(_BASE, "invoices")
os.makedirs(INVOICES_DIR, exist_ok=True)

# ── App ───────────────────────────────────────────────────────────────────────
# Phase 4: /openapi.json stays off too (docs/redoc were already disabled); it listed every route.
# app.openapi() still works in-process for tests.
app = FastAPI(title="WaziBot API", docs_url=None, redoc_url=None, openapi_url=None)

# ── CORS ──────────────────────────────────────────────────────────────────
# Previously allow_origins=["*"] — unrestricted. Mobile apps (Flutter) are
# NOT affected by this change: CORS is enforced by browsers, not by native
# HTTP clients, so the mobile API keeps working exactly as before regardless
# of what's listed here. This restricts which BROWSER-based origins may
# make cross-origin requests (e.g. a malicious site embedding a fetch()
# call to steal a logged-in user's data via their browser session).
# ALLOWED_ORIGINS lets ops add more domains without a code change/redeploy
# of this file; the hardcoded defaults cover the known production domains
# and local development so nothing breaks if that env var isn't set yet.
_default_origins = [
    "https://wazibothq.com",
    "https://www.wazibothq.com",
]
if not os.getenv("RENDER"):      # security audit F-12: local dev origins never apply in production
    _default_origins += [
        "http://localhost:3000",
        "http://localhost:5173",
        "http://127.0.0.1:3000",
    ]
_extra_origins = [o.strip() for o in os.getenv("ALLOWED_ORIGINS", "").split(",") if o.strip()]
_cors_origins = list(dict.fromkeys(_default_origins + _extra_origins))  # dedupe, keep order

# Security audit Stage 4d: temporary address blocks. Added first, so it runs inside the CORS and
# security-header layers and a refusal still carries their headers.
from services.restrictions import IPRestrictionMiddleware
app.add_middleware(IPRestrictionMiddleware)

# Countries where WaziBot is not offered (services/geoblock.py). Innermost of the two, so a block
# still carries the CORS and security headers.
from services.geoblock import GeoBlockMiddleware
app.add_middleware(GeoBlockMiddleware)

app.add_middleware(
    CORSMiddleware,
    allow_origins=_cors_origins,
    allow_methods=["GET", "POST", "PATCH", "PUT", "DELETE", "OPTIONS"],
    allow_headers=["Accept", "Accept-Language", "Authorization", "Content-Language",
                   "Content-Type", "X-Auth-Mode", "X-CSRF-Token", "X-Requested-With"],
)


def _ws_origin(request) -> str:
    """The wss:// origin of the host serving this request (the dashboard's own live-chat
    socket), instead of allowing wss: to any host."""
    import re as _re
    host = (request.headers.get("host") or "").strip()
    if not _re.fullmatch(r"[A-Za-z0-9.\-]+(:\d+)?", host):
        return "wss://wazibothq.com"
    return ("ws://" if host.split(":")[0] in ("localhost", "127.0.0.1") else "wss://") + host


class SecurityHeadersMiddleware(BaseHTTPMiddleware):
    async def dispatch(self, request, call_next):
        response = await call_next(request)
        # Marks responses produced by the app itself (even deliberate 503s), so the
        # Cloudflare Worker can tell them apart from a gateway/outage error page.
        response.headers["X-WZ-App"] = "1"
        response.headers["X-Content-Type-Options"]  = "nosniff"
        response.headers["X-Frame-Options"]          = "SAMEORIGIN"
        response.headers["Referrer-Policy"]           = "strict-origin-when-cross-origin"
        response.headers["Permissions-Policy"]        = "camera=(), microphone=(), geolocation=()"
        response.headers["X-XSS-Protection"]          = "1; mode=block"
        response.headers["Strict-Transport-Security"] = "max-age=31536000; includeSubDomains"
        response.headers["Content-Security-Policy"] = (
            "default-src 'self'; "
            "script-src 'self' 'unsafe-inline'; "
            "style-src 'self' 'unsafe-inline' https://fonts.googleapis.com; "
            "font-src 'self' https://fonts.gstatic.com data:; "
            "img-src 'self' data: blob: https:; "
            "connect-src 'self' https://wazibothq.com wss://wazibothq.com wss://www.wazibothq.com " + _ws_origin(request) + "; "
            # Allows the optional embedded Google Map on business storefronts
            # (Settings → Store → Show Map). Without an explicit frame-src,
            # iframes fall back to default-src 'self' and get silently
            # blocked by the browser (ERR_BLOCKED_BY_CSP) — nothing else on
            # the site uses iframes, so this only opens the door for Maps.
            "frame-src https://www.google.com; "
            "frame-ancestors 'self'; "
            "object-src 'none'; "
            "base-uri 'self'; "
            "form-action 'self'; "
            # Never mix http subresources into https pages; skipped for local http dev.
            + ("" if request.headers.get("host", "").split(":")[0] in ("localhost", "127.0.0.1") else "upgrade-insecure-requests; ")
        )
        # Phase 5: the STRICT policy, sent in Report-Only mode next to the enforced one above. It drops
        # 'unsafe-inline' from script-src and bans inline event handlers (script-src-attr); style-src keeps
        # 'unsafe-inline' for now (about 1,300 inline style attributes, a separate later step). Browsers POST
        # a report to /csp-report for every inline script or handler that WOULD be blocked, so the
        # migration is driven by real data. It changes nothing for users. Switch off with CSP_REPORT_ONLY=0.
        if os.getenv("CSP_REPORT_ONLY", "1").strip().lower() not in ("0", "false", "no", "off")                 and response.headers.get("content-type", "").startswith("text/html"):
            response.headers["Content-Security-Policy-Report-Only"] = (
                "default-src 'self'; "
                "script-src 'self'; "
                "script-src-attr 'none'; "
                "style-src 'self' 'unsafe-inline' https://fonts.googleapis.com; "
                "font-src 'self' https://fonts.gstatic.com data:; "
                "img-src 'self' data: blob: https:; "
                "connect-src 'self' https://wazibothq.com wss://wazibothq.com wss://www.wazibothq.com " + _ws_origin(request) + "; "
                "frame-src https://www.google.com; "
                "frame-ancestors 'self'; object-src 'none'; base-uri 'self'; form-action 'self'; "
                "report-uri /csp-report"
            )
        # Authenticated API responses must not be stored by browsers or shared caches.
        if ("authorization" in request.headers
                and "cache-control" not in response.headers
                and response.headers.get("content-type", "").startswith("application/json")):
            response.headers["Cache-Control"] = "no-store"
        return response


app.add_middleware(SecurityHeadersMiddleware)


# SECURITY: many routes do `raise HTTPException(500, str(exc))`, which sends raw
# database / library error text to the client. Log the real detail server-side
# and return a generic message for any 5xx except 503. 4xx and 503 (intentional
# "not configured"/"paused" messages) keep their detail; headers are preserved.
from starlette.exceptions import HTTPException as _StarletteHTTPException


@app.exception_handler(_StarletteHTTPException)
async def _sanitised_http_exception_handler(request, exc):
    detail = exc.detail
    if exc.status_code >= 500 and exc.status_code != 503:
        log.error("HTTP %s on %s %s: %s", exc.status_code, request.method, request.url.path, detail)
        detail = "Internal server error. Please try again."
    return JSONResponse({"detail": detail}, status_code=exc.status_code,
                        headers=getattr(exc, "headers", None))


@app.exception_handler(RateLimitExceeded)
async def rate_limit_handler(request, exc: RateLimitExceeded):
    # Logging fix: this used the raw X-Forwarded-For header directly rather
    # than the properly-extracted client IP, so security logs for rate-limit
    # events showed whatever a client sent verbatim (including a forged
    # value) instead of the actual real IP the fixed _get_client_ip() now
    # resolves correctly.
    from services.security import _get_client_ip
    log.warning("rate_limit_exceeded  endpoint=%s  ip=%s", request.url.path,
                _get_client_ip(request))
    from services.security_events import emit
    emit("rate_limit_exceeded", request=request, rule=exc.limit_name)
    return JSONResponse(
        status_code=429,
        content={"detail": "Too many requests. Please wait and try again."},
        headers={"Retry-After": str(exc.retry_after)},
    )


app.mount("/static", StaticFiles(directory=STATIC_DIR), name="static")


# ── Outage handling ─────────────────────────────────────────────────────────
# Lightweight liveness probe: no DB, no auth. Point Render's "Health Check Path"
# at /healthz (Settings → Health Checks) so deploys only switch traffic once the
# app is really up, and the maintenance page uses it to know when to reconnect.
@app.get("/healthz", include_in_schema=False)
def healthz():
    return JSONResponse({"status": "ok"}, headers={"Cache-Control": "no-store"})


_MAINTENANCE_FALLBACK = (
    "<!DOCTYPE html><html><head><meta charset='UTF-8'/>"
    "<meta name='viewport' content='width=device-width,initial-scale=1'/>"
    "<title>We'll be right back — WaziBot</title></head>"
    "<body style='font-family:Arial,sans-serif;background:#0a0f0d;color:#e8f5e9;display:flex;"
    "align-items:center;justify-content:center;min-height:100vh;margin:0;text-align:center;padding:24px'>"
    "<div><h1>We're experiencing issues</h1>"
    "<p>Our technicians are working on it. Please try again in a few minutes.</p></div></body></html>"
)


def maintenance_response(status_code: int = 503) -> "HTMLResponse":
    """Branded 'system experiencing issues' page (never raises)."""
    from fastapi.responses import HTMLResponse
    try:
        with open(os.path.join(STATIC_DIR, "maintenance.html"), encoding="utf-8") as fh:
            body = fh.read()
    except Exception:
        body = _MAINTENANCE_FALLBACK
    return HTMLResponse(body, status_code=status_code,
                        headers={"Retry-After": "30", "Cache-Control": "no-store",
                                 "X-WZ-App": "1"})


@app.exception_handler(Exception)
async def unhandled_exception_handler(request: Request, exc: Exception):
    """
    Last-resort handler. Browser page loads get the friendly maintenance page
    instead of a bare error; API/fetch callers keep getting JSON so the
    dashboard can show its own message. Details are logged, never returned.
    """
    log.error("unhandled_exception path=%s: %r", request.url.path, exc, exc_info=exc)
    if "text/html" in (request.headers.get("accept") or ""):
        return maintenance_response(503)
    return JSONResponse(status_code=500, content={"detail": "Something went wrong on our side. Please try again shortly."},
                        headers={"X-WZ-App": "1"})


def _html(name: str) -> FileResponse:
    path = os.path.join(STATIC_DIR, name)
    if not os.path.exists(path):
        from fastapi import HTTPException
        raise HTTPException(404, detail=f"{name} not found")
    return FileResponse(path)


# ── SEO: sitemap.xml + robots.txt ───────────────────────────────────────────
# Registered here (before other page routes, at the top of the static-page
# block) so nothing can shadow them via a broader path pattern. Neither
# requires authentication and neither goes through any auth/tenant
# middleware — both must be reachable by Googlebot unconditionally.
#
# Only fixed, genuinely public platform pages are listed — no per-business
# storefronts (/store/{slug}, /site/{slug}, /book/{slug}) are included yet.
# Those are dynamically generated per-tenant pages; deciding which ones are
# "complete enough" to index is a real editorial judgment call (a business
# with no products/logo/description filled in shouldn't be indexed), not
# something to bulk-include here. That's a deliberate, separate decision —
# flagged in the SEO report rather than guessed at.
_SITEMAP_PAGES = [
    ("/",                          "1.0", "weekly"),
    ("/what-is-wazibot",           "0.9", "monthly"),
    ("/pricing",                   "0.9", "weekly"),
    ("/features",                  "0.8", "monthly"),
    ("/whatsapp-ai",               "0.8", "monthly"),
    ("/whatsapp-order-management",     "0.7", "monthly"),
    ("/whatsapp-customer-support",      "0.7", "monthly"),
    ("/whatsapp-business-automation",   "0.7", "monthly"),
    ("/whatsapp-marketing",             "0.7", "monthly"),
    ("/inventory-management",           "0.6", "monthly"),
    ("/solutions",                       "0.7", "monthly"),
    ("/solutions/restaurants",           "0.6", "monthly"),
    ("/solutions/retail",                "0.6", "monthly"),
    ("/solutions/beauty",                "0.6", "monthly"),
    ("/signup",                    "0.8", "monthly"),
    ("/about",                     "0.7", "monthly"),
    ("/faq",                       "0.7", "monthly"),
    ("/contact",                   "0.6", "monthly"),
    ("/directory",                 "0.8", "daily"),
    ("/privacy",                   "0.3", "yearly"),
    ("/terms",                     "0.3", "yearly"),
]

@app.get("/sitemap.xml", include_in_schema=False)
def sitemap_xml():
    from fastapi.responses import Response
    base = "https://wazibothq.com"
    urls = "\n".join(
        f"  <url>\n"
        f"    <loc>{base}{path}</loc>\n"
        f"    <priority>{priority}</priority>\n"
        f"    <changefreq>{freq}</changefreq>\n"
        f"  </url>"
        for path, priority, freq in _SITEMAP_PAGES
    )
    xml = (
        '<?xml version="1.0" encoding="UTF-8"?>\n'
        '<urlset xmlns="http://www.sitemaps.org/schemas/sitemap/0.9">\n'
        f"{urls}\n"
        '</urlset>'
    )
    return Response(content=xml, media_type="application/xml")


@app.get("/robots.txt", include_in_schema=False)
def robots_txt():
    from fastapi.responses import Response
    lines = [
        "User-agent: *",
        "Allow: /",
        "",
        # Genuinely private/authenticated application areas — kept out of
        # the crawl path entirely, not just left to noindex meta tags.
        "Disallow: /dashboard",
        "Disallow: /inbox",
        "Disallow: /onboarding",
        "Disallow: /config/public",
        "",
        "Sitemap: https://wazibothq.com/sitemap.xml",
    ]
    return Response(content="\n".join(lines), media_type="text/plain")


# ── Favicon / app-icon files at the site root ───────────────────────────────
# Browsers and crawlers (Googlebot, iOS, Android) request these at the root,
# unauthenticated. The files live in static/ and are also reachable there.
_ICON_FILES = {
    "/favicon.ico":                 ("favicon.ico", "image/x-icon"),
    "/favicon-16x16.png":           ("favicon-16x16.png", "image/png"),
    "/favicon-32x32.png":           ("favicon-32x32.png", "image/png"),
    "/apple-touch-icon.png":        ("apple-touch-icon.png", "image/png"),
    "/android-chrome-192x192.png":  ("android-chrome-192x192.png", "image/png"),
    "/android-chrome-512x512.png":  ("android-chrome-512x512.png", "image/png"),
    "/site.webmanifest":            ("site.webmanifest", "application/manifest+json"),
}


def _register_icon_route(route_path: str, filename: str, media_type: str) -> None:
    def _serve():
        path = os.path.join(STATIC_DIR, filename)
        if not os.path.exists(path):
            from fastapi import HTTPException
            raise HTTPException(404, detail=f"{filename} not found")
        return FileResponse(path, media_type=media_type,
                            headers={"Cache-Control": "public, max-age=86400"})
    app.add_api_route(route_path, _serve, methods=["GET", "HEAD"], include_in_schema=False,
                      name="icon_" + filename.replace(".", "_").replace("-", "_"))


for _p, (_f, _mt) in _ICON_FILES.items():
    _register_icon_route(_p, _f, _mt)


# ── Static page routes ────────────────────────────────────────────────────────
@app.get("/")
def landing():    return _html("landing.html")
@app.get("/dashboard")
def dashboard():  return _html("dashboard.html")

# SaaS public pages — only static fallbacks for slug-based pages
# /onboarding and /directory GET routes are served by the routers below
# to avoid duplicate route registration conflicts
@app.get("/store/{slug}", include_in_schema=False)
def store_fallback(slug: str):    return _html("store.html")

@app.get("/menu/{slug}", include_in_schema=False)
def menu_fallback(slug: str):     return _html("store.html")

def _jwt_role(token: str) -> str:
    """The unverified `role` claim of a Supabase JWT ('anon', 'service_role', ...), '' if unreadable.
    Used only to REFUSE to publish a privileged key - never to trust one."""
    import base64, json as _j
    try:
        payload = token.split(".")[1]
        payload += "=" * (-len(payload) % 4)
        return str(_j.loads(base64.urlsafe_b64decode(payload)).get("role", ""))
    except Exception:
        return ""


@app.get("/config/public")
def public_config():
    """Return public frontend config (Supabase URL + anon key).

    SECURITY: this endpoint is unauthenticated. It used to fall back to SUPABASE_KEY -
    the service_role key, which bypasses all Row Level Security - whenever
    SUPABASE_ANON_KEY was unset. Only a key whose JWT role is exactly "anon" is ever
    published; anything else (including a misconfigured service_role value) is withheld.
    """
    import os
    anon = os.getenv("SUPABASE_ANON_KEY", "").strip()
    if anon and (_jwt_role(anon) != "anon" or anon == os.getenv("SUPABASE_KEY", "").strip()):
        log.error("/config/public: SUPABASE_ANON_KEY does not hold an anon-role key - NOT publishing it")
        anon = ""
    return {
        "supabase_url":       os.getenv("SUPABASE_URL", ""),
        "supabase_anon_key":  anon,
    }
@app.get("/inbox")
def inbox():      return _html("inbox.html")
@app.get("/signup")
def signup_page(): return _html("signup.html")
@app.get("/privacy")
def privacy_page(): return _html("privacy.html")
@app.get("/terms")
def terms_page(): return _html("terms.html")
@app.get("/dmca")
def dmca_page(): return _html("dmca.html")

# ── SEO content pages ────────────────────────────────────────────────────────
@app.get("/what-is-wazibot")
def what_is_wazibot_page(): return _html("what-is-wazibot.html")
@app.get("/about")
def about_page(): return _html("about.html")
@app.get("/faq")
def faq_page(): return _html("faq.html")
@app.get("/contact")
def contact_page(): return _html("contact.html")
@app.get("/features")
def features_page(): return _html("features.html")
@app.get("/whatsapp-ai")
def whatsapp_ai_page(): return _html("whatsapp-ai.html")
@app.get("/whatsapp-order-management")
def whatsapp_order_mgmt_page(): return _html("whatsapp-order-management.html")
@app.get("/whatsapp-customer-support")
def whatsapp_support_page(): return _html("whatsapp-customer-support.html")
@app.get("/whatsapp-business-automation")
def whatsapp_automation_page(): return _html("whatsapp-business-automation.html")
@app.get("/whatsapp-marketing")
def whatsapp_marketing_page(): return _html("whatsapp-marketing.html")
@app.get("/inventory-management")
def inventory_mgmt_page(): return _html("inventory-management.html")
@app.get("/solutions")
def solutions_hub_page(): return _html("solutions.html")
@app.get("/solutions/restaurants")
def solutions_restaurants_page(): return _html("solutions/restaurants.html")
@app.get("/solutions/retail")
def solutions_retail_page(): return _html("solutions/retail.html")
@app.get("/solutions/beauty")
def solutions_beauty_page(): return _html("solutions/beauty.html")

@app.get("/pricing")
def pricing_page(): return _html("pricing.html")

@app.get("/onboarding", include_in_schema=False)
def onboarding_page(): return _html("onboarding.html")

@app.get("/directory", include_in_schema=False)
def directory_page(): return _html("marketplace.html")


# ── WebSocket connection manager ──────────────────────────────────────────────
class ConnectionManager:
    CLOSE_WAIT_SECONDS = 2

    def __init__(self):
        self._conns: dict[int, list[WebSocket]] = {}
        self._closing: set = set()

    async def connect(self, ws: WebSocket, business_id: int, accepted: bool = False):
        if not accepted:
            await ws.accept()
        self._conns.setdefault(business_id, []).append(ws)

    def count(self, business_id: int) -> int:
        return len(self._conns.get(business_id, []))

    def disconnect(self, ws: WebSocket, business_id: int):
        lst = self._conns.get(business_id, [])
        if ws in lst:
            lst.remove(ws)

    async def close_business(self, business_id: int, code: int = 4001):
        """End every live connection of one business (its sessions were revoked)."""
        sockets = list(self._conns.get(business_id, []))
        for ws in sockets:
            self.disconnect(ws, business_id)          # all first: nothing more is broadcast to any

        async def end(ws):
            try:
                await ws.close(code=code)
            except Exception as exc:
                log.debug("ws close failed: %s", type(exc).__name__)

        if not sockets:
            return
        # Together, and waiting only briefly: a client that never answers must not hold up the rest.
        _, slow = await asyncio.wait([asyncio.ensure_future(end(ws)) for ws in sockets],
                                     timeout=self.CLOSE_WAIT_SECONDS)
        for task in slow:                             # keep a reference until each one finishes
            self._closing.add(task)
            task.add_done_callback(self._closing.discard)

    async def broadcast(self, business_id: int, payload: dict):
        dead = []
        for ws in list(self._conns.get(business_id, [])):
            try:
                await ws.send_text(json.dumps(payload, default=str))
            except Exception:
                dead.append(ws)
        for ws in dead:
            self.disconnect(ws, business_id)


manager = ConnectionManager()


# ── Shared WhatsApp sender ────────────────────────────────────────────────────
def send_whatsapp(phone_number_id: str, token: str, to: str, message: str, _shared_fallback: bool = True) -> dict:
    """
    Send a WhatsApp text message via the Meta Cloud API.

    Feature 7: Retry logic with exponential backoff.
    Retries on: timeouts, connection failures, 5xx responses.
    Does NOT retry on 4xx responses (bad credentials, invalid number, etc.).

    Retry schedule:
      Attempt 1 — immediate
      Attempt 2 — after 2 seconds
      Attempt 3 — after 5 seconds

    Return value and API behaviour are identical to the original function.
    """
    import time as _time

    # SuperAdmin 2.0 emergency control — platform-wide outbound-send pause.
    # Checked before credentials/HTTP work, same fail-open guarantee as
    # every other pause flag (a DB hiccup here means "not paused").
    try:
        from core.platform_controls import is_paused
        if is_paused("whatsapp_send"):
            log.warning("send_whatsapp: SKIPPED — whatsapp_send is platform-paused")
            return {"error": "whatsapp_sending_paused"}
    except Exception as _swallowed_exc:
        from core.safelog import swallow as _swallow; _swallow(__name__, _swallowed_exc)

    if not phone_number_id or not token:
        missing = [k for k, v in {"phone_number_id": phone_number_id, "token": token}.items() if not v]
        log.error("send_whatsapp: ABORTED — missing %s", missing)
        return {"error": f"missing credentials: {missing}"}

    to  = to.replace("whatsapp:", "").strip()
    url = graph_url(f"{phone_number_id}/messages")
    headers = {"Authorization": f"Bearer {token}", "Content-Type": "application/json"}
    body    = {"messaging_product": "whatsapp", "to": to, "type": "text", "text": {"body": message}}

    _RETRY_DELAYS = [0, 2, 5]   # seconds before each attempt (0 = immediate)

    last_exc:  Exception | None = None
    last_result: dict = {}

    for attempt, delay in enumerate(_RETRY_DELAYS, start=1):
        if delay > 0:
            _time.sleep(delay)
        try:
            resp   = http_requests.post(url, headers=headers, json=body, timeout=10)
            result = resp.json()

            if resp.status_code == 200:
                msg_id = (result.get("messages") or [{}])[0].get("id", "?")
                if attempt > 1:
                    log.info("✅ WhatsApp OK (attempt %d)  msg_id=%s  to=%s", attempt, msg_id, to)
                else:
                    log.info("✅ WhatsApp OK  msg_id=%s  to=%s", msg_id, to)
                return result

            # Rate limiting (HTTP 429, or Meta throughput/pair-rate codes) is transient:
            # back off and retry using the same delays as a 5xx instead of giving up.
            _rl_err = (result.get("error") or {}) if isinstance(result, dict) else {}
            if resp.status_code == 429 or _rl_err.get("code") in (130429, 131056, 80007):
                log.warning("⚠️  WhatsApp rate limited (attempt %d/%d) — will retry  code=%s",
                            attempt, len(_RETRY_DELAYS), _rl_err.get("code"))
                last_result = result
                continue

            # 4xx — do NOT retry (bad request, auth failure, invalid number)
            if 400 <= resp.status_code < 500:
                err = result.get("error", {})
                log.error(
                    "❌ WhatsApp API %d (4xx — no retry)  code=%s  msg=%s",
                    resp.status_code, err.get("code"), err.get("message"),
                )
                # Code 100 / subcode 33 = the business's own phone-number ID
                # (or its token's access to it) is invalid — typically a stale
                # or mistyped ID left in Settings. Rather than dropping the
                # message, retry ONCE through the shared WaziBot number.
                if (_shared_fallback and err.get("code") == 100 and err.get("error_subcode") == 33
                        and SHARED_PHONE_NUMBER_ID and SHARED_WA_TOKEN
                        and (phone_number_id != SHARED_PHONE_NUMBER_ID or token != SHARED_WA_TOKEN)):
                    log.warning("send_whatsapp: phone id %s is invalid for its token — retrying via the shared number. "
                                "Fix the business's WhatsApp Phone Number ID in Settings.", phone_number_id)
                    return send_whatsapp(SHARED_PHONE_NUMBER_ID, SHARED_WA_TOKEN, to, message, _shared_fallback=False)
                return result

            # 5xx — log and retry
            err = result.get("error", {})
            log.warning(
                "⚠️  WhatsApp API %d (attempt %d/%d) — will retry  code=%s  msg=%s",
                resp.status_code, attempt, len(_RETRY_DELAYS),
                err.get("code"), err.get("message"),
            )
            last_result = result

        except http_requests.exceptions.ReadTimeout as exc:
            # The request reached Meta but the answer did not come back, so the message may
            # already have been accepted: resending could deliver it twice. WhatsApp has no
            # idempotency key, so treat this as ambiguous and do NOT retry.
            log.error("send_whatsapp: read timeout, delivery unknown - not retrying  to=***%s: %s", str(to)[-3:], exc)
            return {"error": "read timeout - delivery unknown", "ambiguous": True}

        except (http_requests.exceptions.Timeout,
                http_requests.exceptions.ConnectionError) as exc:
            log.warning(
                "⚠️  send_whatsapp network error (attempt %d/%d): %s",
                attempt, len(_RETRY_DELAYS), exc,
            )
            last_exc = exc

        except Exception as exc:
            # Unexpected error — log and abort (no retry)
            log.exception("send_whatsapp unexpected error: %s", exc)
            return {"error": str(exc)}

    # All retries exhausted
    if last_exc:
        log.error("❌ send_whatsapp: all %d attempts failed  to=%s  last_error=%s",
                  len(_RETRY_DELAYS), to, last_exc)
        return {"error": str(last_exc)}

    log.error("❌ send_whatsapp: all %d attempts failed  to=%s", len(_RETRY_DELAYS), to)
    return last_result or {"error": "all retry attempts failed"}


def _send_direct(phone_number_id: str, token: str, to: str, message: str) -> None:
    if not token:
        log.warning("_send_direct: no token — cannot send to %s", to)
        return
    try:
        result = send_whatsapp(phone_number_id, token, to, message)
        if "error" in result:
            log.error("_send_direct error: %s", result["error"])
    except Exception as exc:
        log.error("_send_direct exception: %s", exc)


def _log_event(event_type: str, **fields) -> None:
    try:
        kv = "  ".join(f"{k}={v!r}" for k, v in fields.items())
        log.info("EVENT %s  %s", event_type, kv)
    except Exception as _swallowed_exc:
        from core.safelog import swallow as _swallow; _swallow(__name__, _swallowed_exc)


# ── Inject runtime config into route modules ──────────────────────────────────
def _wire_routes():
    """Inject app-level objects into route modules after they're created."""
    import routes.webhook_routes as _wh
    import routes.admin_routes   as _ad
    import routes.business_routes as _biz
    import routes.chat_routes    as _ch

    # webhook_routes
    _wh.VERIFY_TOKEN        = VERIFY_TOKEN
    _wh.WHATSAPP_APP_SECRET = WHATSAPP_APP_SECRET
    _wh.SHARED_PHONE_NUMBER_ID = SHARED_PHONE_NUMBER_ID
    _wh.SHARED_WA_TOKEN     = SHARED_WA_TOKEN
    _wh.manager             = manager
    _wh.send_whatsapp       = send_whatsapp
    _wh._send_direct        = _send_direct
    _wh._log_event          = _log_event
    _wh.INVOICES_DIR        = INVOICES_DIR

    # admin_routes
    _ad.send_whatsapp         = send_whatsapp
    _ad.WHATSAPP_APP_SECRET   = WHATSAPP_APP_SECRET
    _ad.SHARED_PHONE_NUMBER_ID = SHARED_PHONE_NUMBER_ID

    # business_routes
    _biz.send_whatsapp          = send_whatsapp

    # Sprint 1: inject send_whatsapp into crud.orders for owner notifications
    try:
        import crud.orders as _crud_orders
        _crud_orders.send_whatsapp = send_whatsapp
    except Exception as _e:
        log.warning("Sprint1: could not inject send_whatsapp into crud.orders: %s", _e)
    _biz.SHARED_WA_TOKEN        = SHARED_WA_TOKEN
    _biz.SHARED_PHONE_NUMBER_ID = SHARED_PHONE_NUMBER_ID

    # chat_routes
    _ch.send_whatsapp          = send_whatsapp
    _ch.manager                = manager
    _ch.SHARED_WA_TOKEN        = SHARED_WA_TOKEN
    _ch.SHARED_PHONE_NUMBER_ID = SHARED_PHONE_NUMBER_ID


_wire_routes()

# ── Register routers ──────────────────────────────────────────────────────────
from routes.auth_routes          import router as auth_router
from routes.password_reset_routes import router as password_reset_router
from routes.webhook_routes  import router as webhook_router
from routes.admin_routes    import router as admin_router
from routes.business_routes import router as business_router
from routes.chat_routes     import router as chat_router
from routes.growth_routes     import router as growth_router
from routes.expansion_routes  import router as expansion_router
from routes.ux_routes         import router as ux_router

# ── SaaS Extension Routers (optional — try/except so system works if missing) ─
billing_router     = None
saas_admin_router  = None
onboarding_router  = None
marketplace_router = None
_SAAS_ROUTERS_LOADED = False

try:
    from routes_saas.billing_routes import router as billing_router
    log.info("SaaS billing_router loaded")
except Exception as _e:
    log.error("SaaS billing_routes failed: %s: %s", type(_e).__name__, _e)

try:
    from routes.saas_admin_routes import router as saas_admin_router
    log.info("SaaS saas_admin_router loaded")
except Exception as _e:
    log.error("SaaS saas_admin_routes failed: %s: %s", type(_e).__name__, _e)

try:
    from routes.onboarding_routes import router as onboarding_router
    log.info("SaaS onboarding_router loaded")
except Exception as _e:
    log.error("SaaS onboarding_routes failed: %s: %s", type(_e).__name__, _e)

try:
    from routes.marketplace_routes import router as marketplace_router
    log.info("SaaS marketplace_router loaded")
except Exception as _e:
    log.error("SaaS marketplace_routes failed: %s: %s", type(_e).__name__, _e)

booking_public_router = None
try:
    from routes.booking_routes import router as booking_public_router
    log.info("Public booking_router loaded")
except Exception as _e:
    log.error("Public booking_routes failed: %s: %s", type(_e).__name__, _e)

_SAAS_ROUTERS_LOADED = any([billing_router, saas_admin_router, onboarding_router, marketplace_router, booking_public_router])
if _SAAS_ROUTERS_LOADED:
    log.info("SaaS routers loaded successfully")
else:
    log.warning("No SaaS routers loaded — check warnings above")

from routes.csp_routes import router as csp_router
app.include_router(csp_router)
from routes.wa_compliance_routes import router as wa_compliance_router
app.include_router(wa_compliance_router)
app.include_router(auth_router)
app.include_router(password_reset_router)
app.include_router(webhook_router)
app.include_router(admin_router)

# ── Route-shadowing fix ────────────────────────────────────────────────────
# business_router registers GET /analytics/{business_id} (an int path param,
# used as a catch-all fallback). FastAPI matches routes in registration
# order, so ANY literal /analytics/<word> path defined in a router included
# AFTER business_router (e.g. marketing_router's /analytics/acquisition)
# would incorrectly fall through to /analytics/{business_id} first — FastAPI
# then tries to coerce "acquisition" to int and raises a 422 Validation
# Error before the real handler ever runs.
#
# Fix: register marketing_router BEFORE business_router so its literal
# /analytics/acquisition path wins the match. This must stay before
# business_router for as long as business_router keeps a parameterized
# /analytics/{business_id} route — see the note above that route definition
# in business_routes.py for the matching half of this fix.
try:
    from routes.marketing_routes import router as marketing_router
    app.include_router(marketing_router)
    log.info("marketing_router loaded")
except Exception as _e:
    log.error("marketing_routes failed to load: %s", _e)

app.include_router(business_router)
app.include_router(chat_router)
app.include_router(growth_router)
app.include_router(expansion_router)
app.include_router(ux_router)
from routes.crm_routes import router as crm_router      # customer profile and history
app.include_router(crm_router)

# SaaS extension routers — only registered if import succeeded
if billing_router:     app.include_router(billing_router)
if saas_admin_router:  app.include_router(saas_admin_router)
try:
    from routes.admin_outreach_routes import router as admin_outreach_router
    app.include_router(admin_outreach_router)
    log.info("admin_outreach_router loaded")
except Exception as _e:
    log.error("admin_outreach_routes failed: %s: %s", type(_e).__name__, _e)
if onboarding_router:  app.include_router(onboarding_router)
if marketplace_router: app.include_router(marketplace_router)
if booking_public_router: app.include_router(booking_public_router)

# ── Feature 1: Weekly report scheduler ───────────────────────────────────
# Runs in a daemon thread — never blocks startup or requests.
# Fires every Monday at 08:00 UTC. Fails silently if email not configured.
try:
    # The per-customer message lock, schedulers and several caches live inside ONE process.
    try:
        _workers = int(os.getenv("WEB_CONCURRENCY", "1") or 1)
    except ValueError:
        _workers = 1
    if _workers > 1:
        log.warning("WEB_CONCURRENCY=%d: WaziBot assumes a single worker process. Per-customer "
                    "message locking and the report/reminder schedulers are NOT coordinated across "
                    "workers (duplicate sends and concurrent state edits are possible).", _workers)
    if not os.getenv("RATE_LIMIT_BACKEND", "").strip():
        log.warning("RATE_LIMIT_BACKEND unset: rate limits are per process (set 'supabase' once "
                    "rl_hit exists if running more than one instance).")
    from services.weekly_report_service import attach_weekly_report_scheduler
    attach_weekly_report_scheduler(app)
except Exception as _wrs_err:
    log.warning("weekly_report_scheduler: failed to start (non-fatal): %s", _wrs_err)

# ── Feature 2: Booking reminder scheduler (Phase 7) ─────────────────────
# Runs in a daemon thread — never blocks startup or requests.
# Checks every 30 minutes for bookings needing a reminder. Before this,
# reminders only ever went out if a business owner (or their own external
# cron) manually hit POST /bookings/reminders/run — see
# services/booking_service.py's attach_booking_reminder_scheduler for why.
try:
    from services.booking_service import attach_booking_reminder_scheduler
    attach_booking_reminder_scheduler(app)
except Exception as _brs_err:
    log.warning("booking_reminder_scheduler: failed to start (non-fatal): %s", _brs_err)

# ── Security Center, read-only Super Admin API (security audit Stage 4b) ───
try:
    from routes.security_center_routes import router as security_center_router
    app.include_router(security_center_router)
except Exception as _sc_err:
    log.warning("security_center routes not loaded (non-fatal): %s", _sc_err)
try:
    from routes.security_cases_routes import router as security_cases_router
    app.include_router(security_cases_router)
except Exception as _scc_err:
    log.warning("security_cases routes not loaded (non-fatal): %s", _scc_err)
try:
    from routes.security_containment_routes import router as security_containment_router
    app.include_router(security_containment_router)
except Exception as _sct_err:
    log.warning("security_containment routes not loaded (non-fatal): %s", _sct_err)
try:
    from services.restrictions import attach_restriction_loader
    attach_restriction_loader(app)
except Exception as _srl_err:
    log.warning("restrictions: start-up read not attached (non-fatal): %s", _srl_err)

# ── Security event writer and retention (security audit Stage 4a) ──────────
try:
    from services.security_events import attach_security_event_worker
    attach_security_event_worker(app)
except Exception as _sev_err:
    log.warning("security_events: writer not attached (non-fatal): %s", _sev_err)

# 9 core routers are imported unconditionally above; the rest are optional.
_registered_modules = 9 + sum(
    1 for _r in (billing_router, saas_admin_router, onboarding_router,
                 marketplace_router, booking_public_router,
                 globals().get("marketing_router"), globals().get("admin_outreach_router"))
    if _r is not None
)
log.info("🚀 WaziBot API started — %d route modules registered", _registered_modules)

# ── Deployment consistency check ────────────────────────────────────────────
# This exact mismatch has broken checkout multiple times: order_lifecycle.py
# calls reduce_stock_by_name() with 4 arguments (including is_service_business),
# but if services/inventory.py doesn't ALSO have the matching 4-parameter
# signature deployed, every order creation crashes with a TypeError the
# moment a customer tries to check out — invisible until then. This check
# runs once at startup and logs loudly if the two files are out of sync,
# so a partial deploy is caught immediately in the boot logs instead of
# waiting for a customer to hit it.
try:
    import inspect
    from services.inventory import reduce_stock_by_name as _rsbn_check
    _rsbn_params = list(inspect.signature(_rsbn_check).parameters.keys())
    if "is_service_business" in _rsbn_params:
        log.info("✅ DEPLOY CHECK — inventory.reduce_stock_by_name has is_service_business param — OK")
    else:
        log.error(
            "🚨 DEPLOY MISMATCH — services/inventory.py is STALE (missing "
            "is_service_business parameter on reduce_stock_by_name). "
            "order_lifecycle.py calls this function with 4 arguments and "
            "WILL CRASH on every checkout until inventory.py is redeployed. "
            "params found: %s", _rsbn_params,
        )
except Exception as _deploy_check_exc:
    log.warning("Deploy consistency check failed to run: %s", _deploy_check_exc)

# ── Security configuration check ────────────────────────────────────────────
# WHATSAPP_APP_SECRET missing means webhook signature verification is
# currently DISABLED — verify_meta_signature() intentionally fails open
# (returns True) rather than rejecting all WhatsApp traffic outright, since
# hard-failing here would break live customer messaging the instant this
# deploys with the secret still unset. That tradeoff is the right one for
# not breaking working functionality, but it must never be silent — this
# fires a loud, repeated, impossible-to-miss warning on every boot until
# the secret is actually set in Render's environment variables.
if not WHATSAPP_APP_SECRET:
    log.error(
        "🚨🚨🚨 SECURITY: WHATSAPP_APP_SECRET is NOT SET — the WhatsApp webhook "
        "now REJECTS all incoming messages (fail closed) until it is set. "
        "Set WHATSAPP_APP_SECRET in Render's environment variables immediately "
        "(or ALLOW_UNSIGNED_WEBHOOKS=1 for local development only)."
    )
else:
    log.info("✅ SECURITY CHECK — WHATSAPP_APP_SECRET is configured, webhook signature verification active")
log.info("🏷️  BUILD MARKER — currency_fix_v3 + tenant_router_null_safe_v1 — "
         "if you do NOT see this exact line after a fresh deploy, the deploy did not pick up these files")
