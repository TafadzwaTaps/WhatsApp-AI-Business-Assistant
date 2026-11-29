"""services/restrictions.py — enforcing temporary restrictions (security audit Stage 4d).

Restrictions are rows in security_restrictions. Every check reads an in-memory copy, refreshed in
the background at most every CACHE_SECONDS, so no request waits on the database.

The first read happens at start-up (and before the first feature check), so a restart does not
leave a gap.

FAIL OPEN: if the list cannot be read, the last good copy is used for STALE_SECONDS, after which
nothing is restricted and a high-severity security event is recorded. Without the database change
there are no restrictions. Expiry is checked at the moment of use.

IP blocks never apply to the payment and WhatsApp webhooks or the health check, nor to a request
carrying a valid Super Admin token. So that an operator who shares a blocked address is not shut
out, it can still load the dashboard page and its files, and the Super Admin (nobody else) can sign
in, renew a session or sign out from it, with a much tighter attempt limit. Someone else on that
address can use up the attempts; SECURITY_IP_BLOCKING=0, which switches IP blocking off entirely,
is the way back then.
"""
from __future__ import annotations

import datetime as _dt
import ipaddress
import logging
import os
import re
import threading
import time
from collections import deque
from typing import Optional

from fastapi import HTTPException
from starlette.requests import HTTPConnection
from starlette.responses import JSONResponse

log = logging.getLogger(__name__)

CACHE_SECONDS = 30
STALE_SECONDS = 300
FEATURES = {
    "ai_replies": "AI replies to customers",
    "campaigns": "Campaigns and broadcasts",
    "uploads": "Image uploads",
}
EXEMPT_PATHS = frozenset({"/webhook", "/payment/webhook", "/payments/paypal/webhook", "/billing/webhook",
                          "/healthz"})
# Public pages and files a blocked address may still load, so the Super Admin can reach the sign-in form.
PAGE_PATHS = frozenset({"/", "/dashboard"})
# Passed on to the route, which lets only the Super Admin through (see guard_blocked_sign_in/_refresh).
SIGN_IN_PATHS = frozenset({"/auth/login", "/auth/refresh"})
BLOCKED_SIGN_IN_ATTEMPTS, BLOCKED_SIGN_IN_WINDOW = 5, 900
FIRST_READ_SECONDS = 5
_NOTHING = {"ips": {}, "features": {}}
REFUSAL = "Access from this address is temporarily restricted."

_lock = threading.Lock()
_snapshot: dict = _NOTHING
_tried_at: Optional[float] = None
_failing_since: Optional[float] = None
_first_read = threading.Event()          # set once the first read has finished (or been given up on)
_first_started = False
_sign_in_attempts: dict = {}


def _now() -> _dt.datetime:
    return _dt.datetime.now(_dt.timezone.utc)


def normalise_ip(value) -> Optional[str]:
    """One canonical spelling per address ("::ffff:1.2.3.4" is 1.2.3.4, and a port is dropped);
    None if not an address."""
    text = str(value).strip()
    with_port = re.fullmatch(r"\[([^\]]+)\](?::\d{1,5})?|([0-9.]+):\d{1,5}", text)
    if with_port:
        text = with_port.group(1) or with_port.group(2)
    try:
        address = ipaddress.ip_address(text)
    except ValueError:
        return None
    mapped = getattr(address, "ipv4_mapped", None)
    return str(mapped or address)


def expiry_of(value) -> Optional[_dt.datetime]:
    if not value:
        return None
    try:
        parsed = _dt.datetime.fromisoformat(str(value).replace("Z", "+00:00"))
    except ValueError:
        return None
    return parsed if parsed.tzinfo else parsed.replace(tzinfo=_dt.timezone.utc)


def _build(rows: list) -> dict:
    """Several rows may name one target: the one that lasts longest wins, whatever their order."""
    ips, features = {}, {}
    for row in rows:
        if row.get("revoked_at"):
            continue
        expires = expiry_of(row.get("expires_at"))
        if row.get("expires_at") and expires is None:
            continue                                   # unreadable expiry: never restrict forever
        if row.get("kind") == "ip":
            ip = normalise_ip(row.get("target"))
            if ip and expires:                         # an address block always ends
                ips[ip] = max(expires, ips.get(ip, expires))
        elif row.get("kind") == "feature":
            key = (str(row.get("target")), row.get("feature"))
            if key not in features:
                features[key] = expires
            elif features[key] is not None:            # None: no end, which nothing outlasts
                features[key] = None if expires is None else max(expires, features[key])
    return {"ips": ips, "features": features}


def refresh() -> bool:
    """Read the list now. Returns False if it could not be read."""
    global _snapshot, _failing_since
    try:
        from core.db import supabase

        def unrevoked():
            return (supabase.table("security_restrictions").select("kind,target,feature,expires_at,revoked_at")
                    .is_("revoked_at", "null"))

        # Only rows still in force are asked for: ended ones are never revoked and would pile up.
        running = unrevoked().gt("expires_at", _now().isoformat())
        endless = unrevoked().is_("expires_at", "null")
        rows = []
        for query in (running, endless):
            rows += query.order("created_at", desc=True).limit(1000).execute().data or []
        _snapshot, _failing_since = _build(rows), None
        return True
    except Exception as exc:
        if str(getattr(exc, "code", "")) in ("42P01", "PGRST205"):      # database change not applied
            _snapshot, _failing_since = _NOTHING, None
            return True
        now = time.monotonic()
        if _failing_since is None:
            _failing_since = now
        log.warning("restrictions: list unreadable (%s)", type(exc).__name__)
        if now - _failing_since >= STALE_SECONDS:
            from services.security_events import emit
            emit("restriction_check_failed", rule="list_unreadable")
        return False
    finally:
        _first_read.set()


def _refresh_in_background() -> None:
    threading.Thread(target=refresh, name="restrictions-refresh", daemon=True).start()


def load_first() -> None:
    """Make sure the list has been read once since the process started. Waits FIRST_READ_SECONDS
    at most; if the database does not answer, nothing is restricted yet (fail open) and callers
    stop waiting."""
    global _first_started, _tried_at
    if _first_read.is_set():
        return
    with _lock:
        start, _first_started = not _first_started, True
        if start:
            _tried_at = time.monotonic()
    if start:
        threading.Thread(target=refresh, name="restrictions-first-read", daemon=True).start()
    if not _first_read.wait(FIRST_READ_SECONDS):
        log.error("restrictions: first read did not finish; nothing is restricted yet")
        _first_read.set()


def attach_restriction_loader(app) -> None:
    """Read the list before the app starts taking requests."""
    @app.on_event("startup")
    def _startup() -> None:
        load_first()


def _current() -> dict:
    global _tried_at
    now = time.monotonic()
    with _lock:
        due = _tried_at is None or now - _tried_at >= CACHE_SECONDS
        if due:
            _tried_at = now
    if due:
        _refresh_in_background()
    if _failing_since is not None and now - _failing_since >= STALE_SECONDS:
        return _NOTHING
    return _snapshot


def _in_force(expires: Optional[_dt.datetime]) -> bool:
    return expires is None or expires > _now()


def ip_blocking_enabled() -> bool:
    return os.getenv("SECURITY_IP_BLOCKING", "1").strip().lower() not in ("0", "false", "no", "off")


def feature_blocked(business_id, feature: str) -> bool:
    """True while this business's feature is restricted. Never raises (False on any problem)."""
    try:
        load_first()
        features = _current()["features"]
        key = (str(business_id), feature)
        if key not in features or not _in_force(features[key]):
            return False
        from services.security_events import emit
        emit("restricted_feature_blocked", business_id=business_id, rule=feature)
        return True
    except Exception as exc:
        log.warning("restrictions: feature check failed (%s)", type(exc).__name__)
        return False


def _is_super_admin(connection: HTTPConnection) -> bool:
    header = connection.headers.get("authorization", "")
    if not header.lower().startswith("bearer "):
        return False
    try:
        from core.auth import decode_token
        payload = decode_token(header[7:].strip())
        return payload.get("role") == "superadmin" and payload.get("type") != "refresh"
    except Exception:
        return False


def _expired_super_admin(connection: HTTPConnection) -> bool:
    """A genuine Super Admin access token that has only run out: answering 401 (not 403) lets the
    dashboard renew it."""
    header = connection.headers.get("authorization", "")
    if not header.lower().startswith("bearer "):
        return False
    try:
        from jose import jwt
        from core.auth import ALGORITHM, SECRET_KEY
        payload = jwt.decode(header[7:].strip(), SECRET_KEY, algorithms=[ALGORITHM],
                             options={"verify_exp": False})
        return payload.get("role") == "superadmin" and payload.get("type") != "refresh"
    except Exception:
        return False


def _refusal_status(scope) -> Optional[int]:
    """The status to refuse this request with, or None to let it through."""
    try:
        if not ip_blocking_enabled():
            return None
        blocked = _current()["ips"]
        raw = scope.get("path", "")
        path = raw.rstrip("/") or "/"
        method = scope.get("method")
        if not blocked or path in EXEMPT_PATHS:
            return None
        if method in ("GET", "HEAD") and (path in PAGE_PATHS or raw.startswith("/static/")):
            return None
        connection = HTTPConnection(scope)
        from services.security import get_client_ip
        ip = normalise_ip(get_client_ip(connection))
        if ip not in blocked or not _in_force(blocked[ip]) or _is_super_admin(connection):
            return None
        if method == "POST" and path in SIGN_IN_PATHS:
            scope.setdefault("state", {})["address_blocked"] = True
            return None
        if method == "POST" and path == "/auth/logout" and _expired_super_admin(connection):
            return None                          # signing out must still revoke the session
        _record_blocked(ip)
        return 401 if _expired_super_admin(connection) else 403
    except Exception as exc:
        log.warning("restrictions: address check failed (%s)", type(exc).__name__)
        return None


def _record_blocked(ip: Optional[str]) -> None:
    # No path: every new one would be a new event, letting a blocked address crowd out others.
    from services.security_events import emit
    emit("ip_blocked_request", ip=ip)


def _from_blocked_address(request) -> bool:
    return getattr(getattr(request, "state", None), "address_blocked", False) is True


def guard_blocked_sign_in(request, ip: str, is_super_admin: bool) -> bool:
    """For /auth/login. Returns False for an ordinary request. From a blocked address: refuses
    everyone but the Super Admin name, allows few attempts, and returns True. Every refusal reads
    the same."""
    if not _from_blocked_address(request):
        return False
    if not is_super_admin:
        _record_blocked(normalise_ip(ip))
        raise HTTPException(403, REFUSAL)
    now = time.monotonic()
    with _lock:
        attempts = _sign_in_attempts.setdefault(normalise_ip(ip) or ip, deque())
        while attempts and now - attempts[0] >= BLOCKED_SIGN_IN_WINDOW:
            attempts.popleft()
        allowed = len(attempts) < BLOCKED_SIGN_IN_ATTEMPTS
        if allowed:
            attempts.append(now)
    if not allowed:
        _record_blocked(normalise_ip(ip))
        raise HTTPException(403, REFUSAL)
    return True


def guard_blocked_refresh(request, ip: str, role: str) -> None:
    """For /auth/refresh, after the token's signature has been checked."""
    if _from_blocked_address(request) and role != "superadmin":
        _record_blocked(normalise_ip(ip))
        raise HTTPException(403, REFUSAL)


class IPRestrictionMiddleware:
    """Refuses requests and sockets from blocked addresses; everything else passes untouched."""

    def __init__(self, app):
        self.app = app

    async def __call__(self, scope, receive, send):
        status = _refusal_status(scope) if scope["type"] in ("http", "websocket") else None
        if status is None:
            await self.app(scope, receive, send)
            return
        if scope["type"] == "websocket":
            await send({"type": "websocket.close", "code": 4003})
            return
        await JSONResponse({"detail": REFUSAL}, status_code=status)(scope, receive, send)


def _reset_for_tests() -> None:
    global _snapshot, _tried_at, _failing_since, _first_started
    _snapshot, _tried_at, _failing_since, _first_started = _NOTHING, None, None, False
    _first_read.clear()
    _sign_in_attempts.clear()
