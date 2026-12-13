"""
services/security.py — Rate Limiting, Spam Prevention, Webhook Security

Phases 2, 3, 4 of the security hardening plan.

All implementations are:
  • Pure Python — no Redis, no Celery, no external services
  • In-process — resets on redeploy (acceptable for Render free/starter)
  • Non-blocking — never crash the request path
  • Render-compatible

RATE LIMITER
────────────
IP-based sliding window. Thread-safe using a lock.
Usage:
    from services.security import rate_limit, RateLimitExceeded
    rate_limit("login", request, max_calls=5, window_seconds=60)

WEBHOOK SIGNATURE VERIFIER
───────────────────────────
Meta sends X-Hub-Signature-256: sha256=<hex> on every webhook POST.
We verify this to prevent spoofed webhook calls.

SPAM / ABUSE DETECTION
────────────────────────
Message fingerprinting prevents:
  • Same customer sending identical message twice in 5s
  • Broadcast endpoint called multiple times in rapid succession
  • Login brute-force (tracked per IP)
"""

from __future__ import annotations

import hashlib
import hmac
import logging
import threading
import time
from collections import defaultdict, deque
from typing import Optional

log = logging.getLogger(__name__)


# ─────────────────────────────────────────────────────────────────────────────
# EXCEPTIONS
# ─────────────────────────────────────────────────────────────────────────────

class RateLimitExceeded(Exception):
    """Raised when a rate limit is hit. Caller converts to HTTP 429."""
    def __init__(self, limit_name: str, retry_after: int = 60):
        self.limit_name  = limit_name
        self.retry_after = retry_after
        super().__init__(f"Rate limit exceeded for {limit_name}")


# ─────────────────────────────────────────────────────────────────────────────
# RATE LIMITER — sliding window, in-process
# ─────────────────────────────────────────────────────────────────────────────

_rate_lock  = threading.Lock()
# Structure: { "limit_name:ip": deque([timestamp, ...]) }
_rate_store: dict[str, deque] = defaultdict(deque)
_rate_windows: dict[str, int] = {}     # key -> window seconds, so expired keys can be dropped
_rate_maxima:  dict[str, int] = {}     # key -> its limit, so limited keys are evicted last

# Security audit F-03: every tracker below is keyed by client-controlled values (IP, username),
# so each is capped. Nothing happens until a store exceeds the cap.
MAX_TRACKER_KEYS = 20_000
_MAX_KEY_PART = 200


def _bound_store(store: dict, window_of, now: float, max_of=lambda _k: 10**9) -> None:
    """Call with the store's lock held. Over the cap: drop expired keys, then (if still above
    90% of the cap) evict down to 90%. Keys that have reached their limit (max_of) go last,
    otherwise the fewest and oldest hits go first. The headroom keeps sweeps infrequent."""
    if len(store) <= MAX_TRACKER_KEYS:
        return
    for k in [k for k, v in store.items() if not v or v[-1] < now - window_of(k)]:
        del store[k]
    target = int(MAX_TRACKER_KEYS * 0.9)
    if len(store) > target:
        order = sorted(store, key=lambda k: (len(store[k]) >= max_of(k), len(store[k]), store[k][-1]))
        for k in order[:len(store) - target]:
            del store[k]


def get_client_ip(request) -> str:
    """
    Extract the real client IP, correctly handling Render's proxy layer.

    Bug fix: this previously took the FIRST value in X-Forwarded-For
    unconditionally. On Render (and any single-trusted-proxy setup), the
    platform's own edge proxy APPENDS the true client IP to the end of
    that header — it does not overwrite whatever the client already sent.
    That means an attacker could send a request with
    "X-Forwarded-For: 1.2.3.4" and Render would forward it as
    "X-Forwarded-For: 1.2.3.4, <attacker's real IP>" — taking the FIRST
    value picked up the attacker's own forged IP, not their real one,
    completely defeating every IP-based rate limit in this file (login
    lockout, booking limits, and the new signup limiter below) with a
    single custom header on each request.

    Taking the LAST value instead is correct for Render's single-hop
    proxy architecture: only Render's own edge can add that final
    segment, so it's the one part of the header a client cannot forge.
    If WaziBot is ever deployed behind an additional trusted proxy layer
    (e.g. a CDN in front of Render), this would need to trust the
    second-to-last value instead — see TRUSTED_PROXY_DEPTH below.
    """
    import os, hmac
    # A malformed or out-of-range value used to raise here (ValueError, or IndexError for 0), which
    # rate_limit() swallowed, silently DISABLING every IP limit. Fall back to 1 (Render's single hop).
    try:
        trusted_proxy_depth = int(os.getenv("TRUSTED_PROXY_DEPTH", "1"))
    except (TypeError, ValueError):
        trusted_proxy_depth = 1
    trusted_proxy_depth = min(max(trusted_proxy_depth, 1), 10)

    # Cloudflare in front of Render: our Cloudflare Worker stamps every request
    # with X-WZ-Edge = EDGE_SHARED_SECRET. Only when that secret matches do we
    # trust Cloudflare's CF-Connecting-IP header (a request that reaches Render
    # directly, e.g. via the onrender.com URL, can't know the secret, so it
    # can't forge its IP). With no EDGE_SHARED_SECRET set, behaviour is unchanged.
    edge_secret = os.getenv("EDGE_SHARED_SECRET", "")
    if edge_secret:
        sent = request.headers.get("x-wz-edge", "")
        if sent and hmac.compare_digest(sent.encode(), edge_secret.encode()):
            cf_ip = request.headers.get("cf-connecting-ip", "").strip()
            if cf_ip:
                return cf_ip

    xff = request.headers.get("x-forwarded-for", "")
    if xff:
        parts = [p.strip() for p in xff.split(",") if p.strip()]
        if parts:
            # trusted_proxy_depth=1 (Render's default single hop) -> last value.
            # A higher value accounts for additional trusted proxies in front
            # of Render, configurable via env var rather than hardcoded.
            idx = max(0, len(parts) - trusted_proxy_depth)
            return parts[idx]
    return getattr(request.client, "host", "unknown")


# ── Optional shared storage (survives restarts, works across instances) ─────
# Enable with env RATE_LIMIT_BACKEND=supabase after running
# backend/migrations/20261213_02_rate_limit_shared.sql in Supabase. If the database call fails
# (or the table is missing) we silently fall back to the in-memory counters
# below, and retry the shared store after a short pause — so enabling this
# can never take the API down.
_SHARED_SKIP = {"webhook", "ai_reply"}   # high-volume: keep in memory only
_shared_down_until = 0.0
_last_limiter_error_log = 0.0


def _shared_enabled() -> bool:
    import os as _o
    return _o.getenv("RATE_LIMIT_BACKEND", "").strip().lower() == "supabase" and time.time() >= _shared_down_until


def _shared_mark_down(exc) -> None:
    global _shared_down_until
    _shared_down_until = time.time() + 60
    log.warning("rate_limit: shared store unavailable, using in-memory for 60s: %s", exc)


def _shared_key(key: str) -> str:
    """Bound a key for the shared store. Keys carry client-controlled text (username, IP), so an
    over-long key is hashed rather than cut (cutting let different accounts share a counter), and
    so is one Postgres cannot store (NUL, lone surrogate): the RPC error would otherwise switch
    the shared store off for every caller."""
    raw = key.encode("utf-8", "surrogatepass")
    safe = raw.decode("utf-8", "replace").replace("\x00", "?")
    if safe == key and len(key) <= 200:
        return key
    return f"{safe[:135]}#{hashlib.sha256(raw).hexdigest()}"


def _shared_hit(key: str, window: int):
    """Atomically count a hit; returns the count in the current window, or None."""
    if not _shared_enabled():
        return None
    try:
        from core.db import supabase
        res = supabase.rpc("rl_hit", {"p_key": _shared_key(key), "p_window": int(window)}).execute()
        d = res.data
        return int(d[0] if isinstance(d, list) and d else d)
    except Exception as exc:
        _shared_mark_down(exc)
        return None


def _shared_peek(key: str, window: int):
    if not _shared_enabled():
        return None
    try:
        from core.db import supabase
        res = supabase.rpc("rl_peek", {"p_key": _shared_key(key), "p_window": int(window)}).execute()
        d = res.data
        return int(d[0] if isinstance(d, list) and d else d)
    except Exception as exc:
        _shared_mark_down(exc)
        return None


def _shared_clear(key: str) -> None:
    if not _shared_enabled():
        return
    try:
        from core.db import supabase
        supabase.rpc("rl_clear", {"p_key": _shared_key(key)}).execute()
    except Exception as exc:
        _shared_mark_down(exc)


def rate_limit(
    limit_name:      str,
    request,
    max_calls:       int,
    window_seconds:  int,
    key_suffix:      str = "",
) -> None:
    """
    Sliding window rate limiter.

    Parameters
    ──────────
    limit_name      Identifier for this limit (e.g. "login", "broadcast")
    request         FastAPI Request object
    max_calls       Maximum allowed calls in the window
    window_seconds  Window size in seconds
    key_suffix      Optional extra key (e.g. username for per-user limits)

    Raises RateLimitExceeded if limit is hit.
    Never raises any other exception.
    """
    try:
        ip = get_client_ip(request)
        _hit_key(limit_name, f"{limit_name}:{ip}:{str(key_suffix)[:_MAX_KEY_PART]}",
                 ip, max_calls, window_seconds)
    except RateLimitExceeded:
        raise
    except Exception as exc:
        # Rate limiter must never crash the endpoint. Fail open for THIS request only, but make it
        # visible (type only, at most once a minute): a persistent failure here means no limiting.
        global _last_limiter_error_log
        _t = time.time()
        if _t - _last_limiter_error_log >= 60:
            _last_limiter_error_log = _t
            log.warning("rate_limit internal error (request not limited): %s", type(exc).__name__)
        log.debug("rate_limit error (non-fatal): %s", exc)


def _hit_key(limit_name: str, key: str, who: str, max_calls: int, window_seconds: int) -> None:
    """Count one hit against `key`; raise RateLimitExceeded when over the limit."""
    now = time.time()
    if limit_name not in _SHARED_SKIP:
        _n = _shared_hit(key, window_seconds)
        if _n is not None:
            if _n > max_calls:
                log.warning("rate_limit: EXCEEDED (shared)  limit=%s  ip=%s  calls=%d  max=%d",
                            limit_name, who, _n, max_calls)
                raise RateLimitExceeded(limit_name, retry_after=window_seconds)
            return

    with _rate_lock:
        window = _rate_store[key]

        # Remove entries outside the window
        cutoff = now - window_seconds
        while window and window[0] < cutoff:
            window.popleft()

        if len(window) >= max_calls:
            log.warning(
                "rate_limit: EXCEEDED  limit=%s  ip=%s  calls=%d  max=%d",
                limit_name, who, len(window), max_calls,
            )
            raise RateLimitExceeded(limit_name, retry_after=window_seconds)

        window.append(now)
        _rate_windows[key] = window_seconds
        _rate_maxima[key] = max_calls
        if len(_rate_store) > MAX_TRACKER_KEYS:
            _bound_store(_rate_store, lambda k: _rate_windows.get(k, 86400), now,
                         lambda k: _rate_maxima.get(k, 10**9))
            for meta in (_rate_windows, _rate_maxima):
                for k in [k for k in meta if k not in _rate_store]:
                    del meta[k]


# Per-account write limit (security audit Stage 3). Keyed by the signed-in account, not
# the IP. Set either variable to 0 to disable.
def check_account_write(role: str, identity) -> None:
    """Cap state-changing API calls per business (or per Super Admin) per minute."""
    import os as _o
    admin = role == "superadmin"
    # The business default leaves room for the dashboard's bulk actions (one request per item).
    var, default = (("ADMIN_WRITE_LIMIT_PER_MIN", 120) if admin
                    else ("USER_WRITE_LIMIT_PER_MIN", 600))
    try:
        limit = int(_o.getenv(var, str(default)))
    except ValueError:
        limit = default
    if limit <= 0:
        return
    name = "admin_write" if admin else "account_write"
    who = str(identity)[:_MAX_KEY_PART]
    _hit_key(name, f"{name}:{who}", who, limit, 60)


def get_rate_limit_headers(limit_name: str, request, max_calls: int, window_seconds: int) -> dict:
    """Return X-RateLimit-* headers for the response."""
    try:
        ip  = get_client_ip(request)
        key = f"{limit_name}:{ip}:"
        now = time.time()
        with _rate_lock:
            window = _rate_store.get(key, deque())
            cutoff = now - window_seconds
            current = sum(1 for t in window if t >= cutoff)
        return {
            "X-RateLimit-Limit":     str(max_calls),
            "X-RateLimit-Remaining": str(max(0, max_calls - current)),
            "X-RateLimit-Reset":     str(int(now + window_seconds)),
        }
    except Exception:
        return {}


# ─────────────────────────────────────────────────────────────────────────────
# LIMITS CONFIG — single place to tune all limits
# ─────────────────────────────────────────────────────────────────────────────

LIMITS = {
    "login":        {"max_calls": 5,  "window": 60},    # 5/min per IP
    "signup":       {"max_calls": 3,  "window": 60},    # 3/min per IP
    "ai_reply":     {"max_calls": 30, "window": 60},    # 30/min per IP
    "broadcast":    {"max_calls": 5,  "window": 60},    # 5/min per IP
    "campaign":     {"max_calls": 5,  "window": 60},    # 5/min per IP
    "payment_verify":{"max_calls": 10,"window": 60},    # 10/min per IP
    "webhook":      {"max_calls": 300,"window": 60},    # 300/min (Meta sends bursts)
    "reminders":    {"max_calls": 3,  "window": 300},   # 3 per 5min
    # Public-facing booking creation/availability endpoints had no rate
    # limiting at all — a scripted client could spam fake bookings or
    # hammer availability checks with no cost. 10/min is generous for a
    # genuine customer booking an appointment, but blocks casual abuse.
    "booking":      {"max_calls": 10, "window": 60},    # 10/min per IP
    # Public endpoints that previously had no limit at all
    "public_ask":   {"max_calls": 20, "window": 60},    # help-bot questions
    "checkout":     {"max_calls": 10, "window": 60},    # storefront payment sessions
    "public_read":  {"max_calls": 120,"window": 60},    # public store/site/directory pages
    "reset":        {"max_calls": 10, "window": 60},    # reset-token validate/submit
    "refresh":      {"max_calls": 30, "window": 60},    # token refresh
}


def check(name: str, request) -> None:
    """Convenience: check a named limit from LIMITS config."""
    cfg = LIMITS.get(name, {"max_calls": 60, "window": 60})
    rate_limit(name, request, cfg["max_calls"], cfg["window"])


# Security audit F-02: unauthenticated webhooks buffered the whole body before
# verifying the signature. Cap it first (Meta/Stripe/PayPal payloads are small).
MAX_WEBHOOK_BODY_BYTES = 1_000_000


async def read_body_capped(request, max_bytes: int = MAX_WEBHOOK_BODY_BYTES) -> bytes:
    """Read the request body, raising HTTP 413 once it exceeds max_bytes.

    Checks Content-Length up front, then enforces the cap while streaming so a
    chunked or lying client cannot make the server buffer an unbounded body.
    """
    from fastapi import HTTPException
    try:
        if int(request.headers.get("content-length") or 0) > max_bytes:
            raise HTTPException(413, "Payload too large")
    except ValueError:
        raise HTTPException(400, "Invalid Content-Length")
    chunks, size = [], 0
    async for chunk in request.stream():
        size += len(chunk)
        if size > max_bytes:
            raise HTTPException(413, "Payload too large")
        chunks.append(chunk)
    body = b"".join(chunks)
    # Cache like Request.body() does so a later request.json()/body() still works.
    try:
        request._body = body
    except Exception as exc:
        log.debug("read_body_capped: could not cache body: %s", type(exc).__name__)
    return body


# ─────────────────────────────────────────────────────────────────────────────
# SIGNUP ABUSE PROTECTION
#
# Layered, IP-based signup limiting. Reuses the same rate_limit() engine
# and _get_client_ip() above rather than a separate mechanism — the fixed
# proxy-aware IP extraction is what makes any of this meaningful; without
# it, every limit here could be bypassed with a single forged header.
#
# All thresholds are configurable via env vars with sensible defaults, per
# the spec's own requirement not to hardcode them. Defaults deliberately
# generous enough that shared-IP situations (offices, campuses, mobile
# carrier NAT) aren't punished for normal, infrequent signups — this is
# about stopping scripted mass account creation, not rationing genuine use.
# ─────────────────────────────────────────────────────────────────────────────

import os as _os_signup

SIGNUP_MAX_ATTEMPTS_PER_IP_HOUR         = int(_os_signup.getenv("SIGNUP_MAX_ATTEMPTS_PER_IP_HOUR", "3"))
SIGNUP_MAX_ATTEMPTS_PER_IP_DAY          = int(_os_signup.getenv("SIGNUP_MAX_ATTEMPTS_PER_IP_DAY", "5"))
SIGNUP_MAX_SUCCESSFUL_ACCOUNTS_PER_IP_DAY = int(_os_signup.getenv("SIGNUP_MAX_SUCCESSFUL_ACCOUNTS_PER_IP_DAY", "1"))

_signup_success_lock:  threading.Lock = threading.Lock()
_signup_success_store: dict[str, deque] = defaultdict(deque)
_SIGNUP_SUCCESS_WINDOW = 24 * 60 * 60  # 24 hours


def check_signup_abuse(request) -> None:
    """
    Call at the very start of the signup endpoint, before any other work.
    Raises RateLimitExceeded (same exception the rest of this module uses,
    caught by the same global handler) if this IP has made too many signup
    ATTEMPTS recently — regardless of whether those attempts succeeded.

    Two windows, both enforced: an hourly burst limit (catches fast
    scripted abuse) and a daily total (catches slower, spread-out abuse
    that stays under the hourly threshold). Both must pass.
    """
    rate_limit("signup_hourly", request,
               SIGNUP_MAX_ATTEMPTS_PER_IP_HOUR, 3600)
    rate_limit("signup_daily", request,
               SIGNUP_MAX_ATTEMPTS_PER_IP_DAY, 86400)


def check_signup_success_limit(request) -> None:
    """
    Call after check_signup_abuse() but BEFORE actually creating the
    account. Raises RateLimitExceeded if this IP has already produced its
    daily quota of successful accounts.

    Deliberately separate from rate_limit()'s check+record-in-one-step
    design: this only PEEKS at the count, never records here. Recording a
    "successful signup" attempt that then fails for an unrelated reason
    (duplicate email, DB error) would wrongly burn this IP's daily quota
    for an account that was never actually created — record_signup_success()
    below is the only thing that actually adds an entry, and it's only
    called once account creation has genuinely succeeded.
    """
    ip = get_client_ip(request)
    now = time.time()
    with _signup_success_lock:
        window = _signup_success_store.get(ip, deque())     # checking never creates an entry
        cutoff = now - _SIGNUP_SUCCESS_WINDOW
        while window and window[0] < cutoff:
            window.popleft()
        if len(window) >= SIGNUP_MAX_SUCCESSFUL_ACCOUNTS_PER_IP_DAY:
            log.warning("signup_success_limit: EXCEEDED  ip=%s  count=%d", ip, len(window))
            _persist_security_event("signup_success_limit_exceeded", ip=ip, metadata={"accounts_today": len(window)})
            raise RateLimitExceeded("signup_success", retry_after=_SIGNUP_SUCCESS_WINDOW)


def record_signup_success(request) -> None:
    """Call exactly once, immediately after an account is genuinely created."""
    ip = get_client_ip(request)
    with _signup_success_lock:
        now = time.time()
        _signup_success_store[ip].append(now)
        _bound_store(_signup_success_store, lambda _k: _SIGNUP_SUCCESS_WINDOW, now)


# ── Disposable email protection ─────────────────────────────────────────────
# Configurable via BLOCK_DISPOSABLE_EMAILS rather than always-on, so this
# never blocks a legitimate signup in an environment that hasn't reviewed
# the list. The list itself is a small, well-known baseline — genuinely
# comprehensive disposable-domain coverage needs a maintained external
# list/API (several free ones exist), which is a reasonable thing to wire
# in later without changing how this function is called.
BLOCK_DISPOSABLE_EMAILS = _os_signup.getenv("BLOCK_DISPOSABLE_EMAILS", "false").lower() == "true"

_DISPOSABLE_EMAIL_DOMAINS = {
    "mailinator.com", "guerrillamail.com", "10minutemail.com", "tempmail.com",
    "temp-mail.org", "throwawaymail.com", "yopmail.com", "trashmail.com",
    "getnada.com", "sharklasers.com", "dispostable.com", "maildrop.cc",
    "fakeinbox.com", "mailnesia.com", "mintemail.com", "spamgourmet.com",
}


def is_disposable_email(email: str) -> bool:
    """
    Returns True only if BLOCK_DISPOSABLE_EMAILS is enabled AND the
    domain matches the known baseline list. Never blocks anything when
    the feature flag is off — safe default for local development, per
    the spec's explicit requirement not to break that.
    """
    if not BLOCK_DISPOSABLE_EMAILS:
        return False
    email = (email or "").strip().lower()
    if "@" not in email:
        return False
    domain = email.rsplit("@", 1)[-1]
    return domain in _DISPOSABLE_EMAIL_DOMAINS


# ─────────────────────────────────────────────────────────────────────────────
# FAILED LOGIN TRACKER
# ─────────────────────────────────────────────────────────────────────────────

_failed_login_lock  = threading.Lock()
_failed_logins: dict[str, list[float]] = defaultdict(list)
FAILED_LOGIN_WINDOW = 300   # 5 minutes
FAILED_LOGIN_MAX    = 10    # lock after 10 failures in window


def record_failed_login(ip: str, username: str) -> None:
    key = f"{ip}:{username.lower()[:_MAX_KEY_PART]}"
    now = time.time()
    with _failed_login_lock:
        _failed_logins[key].append(now)
        # Prune old entries
        _failed_logins[key] = [t for t in _failed_logins[key]
                                 if now - t < FAILED_LOGIN_WINDOW]
        count = len(_failed_logins[key])
        _bound_store(_failed_logins, lambda _k: FAILED_LOGIN_WINDOW, now,
                     lambda _k: FAILED_LOGIN_MAX)
    log.warning("failed_login  ip=%s  username=%s  count=%d",
                ip, username[:_MAX_KEY_PART], count)


def is_login_locked(ip: str, username: str) -> bool:
    key = f"{ip}:{username.lower()[:_MAX_KEY_PART]}"
    now = time.time()
    with _failed_login_lock:
        recent = [t for t in _failed_logins.get(key, []) if now - t < FAILED_LOGIN_WINDOW]
        if recent:
            _failed_logins[key] = recent
        else:
            _failed_logins.pop(key, None)      # a mere check must not create an entry
    return len(recent) >= FAILED_LOGIN_MAX


def clear_failed_logins(ip: str, username: str) -> None:
    key = f"{ip}:{username.lower()[:_MAX_KEY_PART]}"
    with _failed_login_lock:
        _failed_logins.pop(key, None)


# ─────────────────────────────────────────────────────────────────────────────
# LOGIN LIMITS — IP-only and account-only dimensions
#
# The tracker above only catches ONE (ip, username) pair repeating — it
# misses two real attack patterns:
#   - credential stuffing: one IP trying many DIFFERENT accounts, each
#     pair only ever attempted once or twice, never tripping the combined
#     threshold
#   - distributed brute force: one account attacked from many rotating
#     IPs, where each individual IP+account pair also never trips it
#
# These two trackers close both gaps independently. Both are time-limited,
# not permanent — a permanent account lock would let anyone lock a real
# business out of their own account just by deliberately failing a few
# logins against it, which is worse than the attack it would prevent.
# ─────────────────────────────────────────────────────────────────────────────

import os as _os_login

LOGIN_MAX_ATTEMPTS_PER_IP      = int(_os_login.getenv("LOGIN_MAX_ATTEMPTS_PER_IP", "20"))
LOGIN_MAX_ATTEMPTS_PER_ACCOUNT = int(_os_login.getenv("LOGIN_MAX_ATTEMPTS_PER_ACCOUNT", "10"))
LOGIN_LOCKOUT_MINUTES          = int(_os_login.getenv("LOGIN_LOCKOUT_MINUTES", "15"))

_ip_login_lock:      threading.Lock = threading.Lock()
_ip_login_fails:     dict[str, list[float]] = defaultdict(list)
_IP_LOGIN_WINDOW = 300  # 5 minutes — same window as the combined tracker

_account_login_lock:  threading.Lock = threading.Lock()
_account_login_fails: dict[str, list[float]] = defaultdict(list)


def record_failed_login_ip(ip: str) -> None:
    """Record a failed login attempt against this IP, independent of which
    account was targeted — this is what catches credential stuffing."""
    now = time.time()
    with _ip_login_lock:
        _ip_login_fails[ip].append(now)
        _ip_login_fails[ip] = [t for t in _ip_login_fails[ip] if now - t < _IP_LOGIN_WINDOW]
        _bound_store(_ip_login_fails, lambda _k: _IP_LOGIN_WINDOW, now,
                     lambda _k: LOGIN_MAX_ATTEMPTS_PER_IP)
    _shared_hit(f"loginip:{ip}", _IP_LOGIN_WINDOW)


def check_ip_login_limit(ip: str) -> None:
    """
    Raises RateLimitExceeded if this IP has failed too many logins recently,
    regardless of which account(s) it was trying. Deliberately generous
    (default 20 in 5 minutes) — an office, campus, or mobile carrier NAT
    can plausibly produce several unrelated legitimate failed logins in a
    short window; this is about stopping automated stuffing, not
    rationing normal shared-IP use.
    """
    now = time.time()
    with _ip_login_lock:
        recent = [t for t in _ip_login_fails.get(ip, []) if now - t < _IP_LOGIN_WINDOW]
        if recent:
            _ip_login_fails[ip] = recent
        else:
            _ip_login_fails.pop(ip, None)
    _sn = _shared_peek(f"loginip:{ip}", _IP_LOGIN_WINDOW)
    if _sn is not None and _sn > len(recent):
        recent = [0.0] * _sn
    if len(recent) >= LOGIN_MAX_ATTEMPTS_PER_IP:
        log.warning("login_ip_limit: EXCEEDED  ip=%s  count=%d", ip, len(recent))
        _persist_security_event("ip_login_flagged", ip=ip, metadata={"failed_attempts": len(recent)})
        raise RateLimitExceeded("login_ip", retry_after=_IP_LOGIN_WINDOW)


def record_failed_login_account(username: str) -> None:
    """Record a failed login attempt against this account, independent of
    which IP it came from — this is what catches distributed brute force
    (the same account attacked from many rotating IPs)."""
    key = username.lower()[:_MAX_KEY_PART]
    now = time.time()
    with _account_login_lock:
        _account_login_fails[key].append(now)
        window = LOGIN_LOCKOUT_MINUTES * 60
        _account_login_fails[key] = [t for t in _account_login_fails[key] if now - t < window]
        _bound_store(_account_login_fails, lambda _k: window, now,
                     lambda _k: LOGIN_MAX_ATTEMPTS_PER_ACCOUNT)
    _shared_hit(f"loginacct:{key}", LOGIN_LOCKOUT_MINUTES * 60)


def check_account_login_lockout(username: str) -> None:
    """
    Raises RateLimitExceeded if this account has been targeted too many
    times recently, regardless of which IP(s) the attempts came from.
    Time-limited (LOGIN_LOCKOUT_MINUTES, default 15) — never a permanent
    lock, so this can't be weaponized as a denial-of-service against a
    real business by an attacker who just wants them locked out.
    """
    key = username.lower()[:_MAX_KEY_PART]
    now = time.time()
    window = LOGIN_LOCKOUT_MINUTES * 60
    with _account_login_lock:
        recent = [t for t in _account_login_fails.get(key, []) if now - t < window]
        if recent:
            _account_login_fails[key] = recent
        else:
            _account_login_fails.pop(key, None)
    _sn = _shared_peek(f"loginacct:{key}", window)
    if _sn is not None and _sn > len(recent):
        recent = [0.0] * _sn
    if len(recent) >= LOGIN_MAX_ATTEMPTS_PER_ACCOUNT:
        log.warning("login_account_lockout: EXCEEDED  username=%s  count=%d", username, len(recent))
        _persist_security_event("account_lockout", username=username, metadata={"failed_attempts": len(recent)})
        raise RateLimitExceeded("login_account", retry_after=window)


def clear_account_login_lockout(username: str) -> None:
    """Call on successful login — the real owner has proven their identity,
    so past failures against this account no longer need to count against
    them. Deliberately NOT mirrored for the IP-level tracker: a successful
    login by one legitimate user on a shared IP shouldn't erase evidence
    that the same IP was recently used to attack OTHER accounts."""
    key = username.lower()[:_MAX_KEY_PART]
    with _account_login_lock:
        _account_login_fails.pop(key, None)
    _shared_clear(f"loginacct:{key}")


# ─────────────────────────────────────────────────────────────────────────────
# MESSAGE FINGERPRINTING — duplicate / spam detection
# ─────────────────────────────────────────────────────────────────────────────

_msg_fp_lock  = threading.Lock()
_msg_seen: dict[str, float] = {}   # fingerprint → last_seen timestamp
MSG_DEDUP_WINDOW = 5               # seconds — same message within 5s = duplicate


def is_duplicate_message(phone: str, business_id: int, text: str) -> bool:
    """
    Returns True if this exact (phone, business_id, text) combination
    was seen within MSG_DEDUP_WINDOW seconds. Prevents rapid-fire spam.
    """
    try:
        fp = hashlib.sha256(f"{phone}:{business_id}:{text}".encode()).hexdigest()[:16]
        now = time.time()
        with _msg_fp_lock:
            # Prune old entries
            expired = [k for k, ts in _msg_seen.items() if now - ts > MSG_DEDUP_WINDOW * 10]
            for k in expired:
                del _msg_seen[k]

            if fp in _msg_seen and (now - _msg_seen[fp]) < MSG_DEDUP_WINDOW:
                log.debug("duplicate_message: suppressed  fp=%s  phone=%s", fp, phone)
                return True

            _msg_seen[fp] = now
            return False
    except Exception:
        return False   # never block on error


# ─────────────────────────────────────────────────────────────────────────────
# WEBHOOK SIGNATURE VERIFICATION (Phase 4)
# ─────────────────────────────────────────────────────────────────────────────

# SuperAdmin 2.0 Security Dashboard — a lightweight, in-process counter of
# invalid webhook signatures (missing header, bad format, or a mismatch),
# so the dashboard can show "possible spoofing attempts" without changing
# verify_meta_signature's actual behavior at all. Same in-process/resets-
# on-redeploy tradeoff as the rest of this file — acceptable for a live
# security snapshot, documented as such wherever it's surfaced.
_webhook_sig_lock: threading.Lock = threading.Lock()
_webhook_sig_failures: deque = deque()
_WEBHOOK_SIG_WINDOW = 24 * 60 * 60  # 24 hours


def _record_webhook_sig_failure() -> None:
    now = time.time()
    with _webhook_sig_lock:
        _webhook_sig_failures.append(now)
        cutoff = now - _WEBHOOK_SIG_WINDOW
        while _webhook_sig_failures and _webhook_sig_failures[0] < cutoff:
            _webhook_sig_failures.popleft()
    _persist_security_event("webhook_invalid_signature")


# SuperAdmin 2.0 (Phase 11) — best-effort bridge from these in-process
# threshold crossings to the durable security_events log (see
# crud/security_events.py). Deliberately local to this module rather than
# imported at the top: security.py has no DB dependency today, and a
# lazy, try/except-wrapped import keeps it that way even if the events
# table/crud module is ever unavailable — a security CHECK must never be
# able to fail because its (secondary) persistence step had a problem.
def _persist_security_event(event_type: str, *, ip: Optional[str] = None,
                             username: Optional[str] = None, metadata: Optional[dict] = None) -> None:
    try:
        from services.security_events import emit
        emit(event_type, ip=ip, username=username, metadata=metadata)
    except Exception as exc:
        log.debug("_persist_security_event skipped  type=%s  error=%s", event_type, exc)


def verify_meta_signature(
    payload_bytes: bytes,
    signature_header: str,
    app_secret: str,
) -> bool:
    """
    Verify the X-Hub-Signature-256 header from Meta WebhooksAPI.

    Meta sends: X-Hub-Signature-256: sha256=<hex_digest>
    We recompute: HMAC-SHA256(app_secret, payload_bytes)
    and compare in constant time.

    Returns True if valid, False otherwise.
    If app_secret is not configured the request is REJECTED (fail closed),
    because otherwise anyone who finds the webhook URL could send forged
    customer messages. For local development only, set the environment
    variable ALLOW_UNSIGNED_WEBHOOKS=1 to skip verification.
    """
    if not app_secret:
        import os as _os
        if _os.getenv("ALLOW_UNSIGNED_WEBHOOKS", "").strip() == "1":
            log.warning("webhook_signature: WHATSAPP_APP_SECRET not set — ALLOW_UNSIGNED_WEBHOOKS=1, skipping verification (dev only)")
            return True
        log.critical("webhook_signature: WHATSAPP_APP_SECRET not set — rejecting webhook request. "
                     "Set WHATSAPP_APP_SECRET in the environment.")
        return False

    if not signature_header:
        log.warning("webhook_signature: X-Hub-Signature-256 header missing")
        _record_webhook_sig_failure()
        return False

    if not signature_header.startswith("sha256="):
        log.warning("webhook_signature: unexpected signature format: %r", signature_header[:20])
        _record_webhook_sig_failure()
        return False

    received_hex = signature_header[7:]   # strip "sha256="
    expected = hmac.new(
        app_secret.encode("utf-8"),
        payload_bytes,
        hashlib.sha256,
    ).hexdigest()

    valid = hmac.compare_digest(expected, received_hex)
    if not valid:
        log.error("webhook_signature: INVALID — possible spoofing attempt")
        _record_webhook_sig_failure()
    return valid


# ─────────────────────────────────────────────────────────────────────────────
# INPUT VALIDATION HELPERS (Phase 6 — safe query inputs)
# ─────────────────────────────────────────────────────────────────────────────

_SAFE_ORDER_DIRS = {"asc", "desc"}
_SAFE_SORT_FIELDS = {
    "id", "created_at", "updated_at", "total_price",
    "status", "payment_status", "customer_phone",
}


def safe_sort_field(field: str, default: str = "created_at") -> str:
    """Validate sort field to prevent injection via dynamic Supabase .order() calls."""
    cleaned = field.strip().lower().replace("-", "_")
    if cleaned in _SAFE_SORT_FIELDS:
        return cleaned
    log.warning("safe_sort_field: rejected field=%r, using default=%r", field, default)
    return default


def safe_sort_dir(direction: str) -> bool:
    """Return True for desc, False for asc. Rejects invalid values."""
    return direction.strip().lower() not in {"asc", "ascending", "1", "false"}


def sanitize_string(value: str, max_length: int = 500) -> str:
    """Strip leading/trailing whitespace and enforce max length."""
    if not isinstance(value, str):
        return ""
    return value.strip()[:max_length]


def validate_phone(phone: str) -> str:
    """Strip non-digit characters from phone for safe DB queries."""
    import re
    cleaned = re.sub(r"[^\d+]", "", phone.strip())
    return cleaned[:20]   # max 20 chars


# ─────────────────────────────────────────────────────────────────────────────
# PASSWORD POLICY (Phase 8)
# ─────────────────────────────────────────────────────────────────────────────

def check_password_strength(password: str, context=()) -> tuple[bool, str]:
    """Single password policy for signup, reset and change (see services/password_policy.py).

    Returns (ok: bool, message: str). Message is empty when ok=True."""
    from services.password_policy import check_password
    return check_password(password, context)


# ─────────────────────────────────────────────────────────────────────────────
# FILE UPLOAD VALIDATION (Phase 7)
# ─────────────────────────────────────────────────────────────────────────────

ALLOWED_IMAGE_EXTENSIONS = {".jpg", ".jpeg", ".png", ".gif", ".webp", ".heic"}
ALLOWED_DOCUMENT_EXTENSIONS = {".pdf", ".jpg", ".jpeg", ".png"}
MAX_UPLOAD_SIZE_BYTES = 10 * 1024 * 1024   # 10 MB

# Dangerous extensions — always reject
BLOCKED_EXTENSIONS = {
    ".exe", ".sh", ".bat", ".cmd", ".ps1", ".php", ".py", ".js",
    ".jar", ".dll", ".so", ".dylib", ".zip", ".tar", ".gz",
    ".svg",   # SVG can contain scripts
    ".html", ".htm",
}


def validate_upload(
    filename: str,
    content_type: str,
    size_bytes: int,
    images_only: bool = False,
) -> tuple[bool, str]:
    """
    Validate an uploaded file.

    Returns (ok: bool, error_message: str).
    error_message is empty when ok=True.
    """
    import os
    if not filename:
        return False, "No filename provided"

    # Sanitize filename — strip path separators
    safe_name = os.path.basename(filename.replace("\\", "/"))
    if not safe_name or safe_name.startswith("."):
        return False, "Invalid filename"

    ext = os.path.splitext(safe_name)[1].lower()

    if ext in BLOCKED_EXTENSIONS:
        log.warning("upload_validation: BLOCKED extension=%r  filename=%r", ext, filename)
        return False, f"File type '{ext}' is not allowed"

    allowed = ALLOWED_IMAGE_EXTENSIONS if images_only else ALLOWED_DOCUMENT_EXTENSIONS
    if ext not in allowed:
        return False, f"File type '{ext}' is not allowed. Allowed: {', '.join(sorted(allowed))}"

    if size_bytes > MAX_UPLOAD_SIZE_BYTES:
        mb = MAX_UPLOAD_SIZE_BYTES // (1024 * 1024)
        return False, f"File too large (max {mb}MB)"

    # Basic MIME type check
    safe_mime_prefixes = ("image/", "application/pdf")
    if not any(content_type.startswith(p) for p in safe_mime_prefixes):
        log.warning("upload_validation: suspicious MIME  content_type=%r  filename=%r",
                    content_type, filename)
        return False, f"Unexpected file type: {content_type}"

    return True, ""


# Backward-compatible alias — some call sites (main.py) already import the
# private name directly; keeping both avoids a churny rename across files
# that don't need to change for this fix.
_get_client_ip = get_client_ip


# ─────────────────────────────────────────────────────────────────────────────
# SuperAdmin 2.0 — Security Dashboard snapshot
#
# Everything in this module is in-process and resets on redeploy (see the
# module docstring) — there is no persisted history to query. This function
# does not invent one: it's a LIVE snapshot of the counters already kept
# for enforcement (failed logins, IP/account lockouts, signup-abuse
# windows, webhook signature failures, duplicate-message fingerprints,
# active rate-limit buckets), read-only, taken at call time. The
# SuperAdmin UI must label it as live/point-in-time, not a historical
# trend. Never raises — a bug in one counter must not take the whole
# dashboard down.
# ─────────────────────────────────────────────────────────────────────────────

def get_security_snapshot() -> dict:
    now = time.time()

    locked_accounts = []
    try:
        with _account_login_lock:
            for username, times in list(_account_login_fails.items()):
                window = LOGIN_LOCKOUT_MINUTES * 60
                recent = [t for t in times if now - t < window]
                if len(recent) >= LOGIN_MAX_ATTEMPTS_PER_ACCOUNT:
                    locked_accounts.append({"username": username, "failed_attempts": len(recent)})
    except Exception as exc:
        log.debug("get_security_snapshot: locked_accounts failed (%s)", exc)

    flagged_ips = []
    try:
        with _ip_login_lock:
            for ip, times in list(_ip_login_fails.items()):
                recent = [t for t in times if now - t < _IP_LOGIN_WINDOW]
                if len(recent) >= LOGIN_MAX_ATTEMPTS_PER_IP:
                    flagged_ips.append({"ip": ip, "failed_attempts": len(recent)})
    except Exception as exc:
        log.debug("get_security_snapshot: flagged_ips failed (%s)", exc)

    active_failed_login_pairs = 0
    try:
        with _failed_login_lock:
            active_failed_login_pairs = sum(1 for v in _failed_logins.values() if v)
    except Exception as exc:
        log.debug("get_security_snapshot: failed_login_pairs failed (%s)", exc)

    suspicious_signup_ips = []
    try:
        with _rate_lock:
            for key, times in list(_rate_store.items()):
                if not key.startswith("signup_hourly:") and not key.startswith("signup_daily:"):
                    continue
                if not times:
                    continue
                # rate_limit() keys are "limit_name:ip:key_suffix" (key_suffix
                # is "" here, leaving a trailing ":") — split into exactly 3
                # parts so the IP itself isn't truncated or left with a
                # trailing colon.
                limit_name, ip, _suffix = key.split(":", 2)
                suspicious_signup_ips.append({"ip": ip, "limit": limit_name, "attempts": len(times)})
    except Exception as exc:
        log.debug("get_security_snapshot: suspicious_signup_ips failed (%s)", exc)

    webhook_invalid_signatures_24h = 0
    try:
        with _webhook_sig_lock:
            cutoff = now - _WEBHOOK_SIG_WINDOW
            webhook_invalid_signatures_24h = sum(1 for t in _webhook_sig_failures if t >= cutoff)
    except Exception as exc:
        log.debug("get_security_snapshot: webhook_sig failed (%s)", exc)

    duplicate_message_fingerprints_active = 0
    active_rate_limit_buckets = 0
    try:
        duplicate_message_fingerprints_active = len(_msg_seen)
    except Exception as _swallowed_exc:
        from core.safelog import swallow as _swallow; _swallow(__name__, _swallowed_exc)
    try:
        with _rate_lock:
            active_rate_limit_buckets = sum(1 for v in _rate_store.values() if v)
    except Exception as _swallowed_exc:
        from core.safelog import swallow as _swallow; _swallow(__name__, _swallowed_exc)

    return {
        "locked_accounts":            locked_accounts,
        "flagged_login_ips":          flagged_ips,
        "active_failed_login_pairs":  active_failed_login_pairs,
        "suspicious_signup_ips":      suspicious_signup_ips,
        "webhook_invalid_signatures_24h": webhook_invalid_signatures_24h,
        "duplicate_message_fingerprints_active": duplicate_message_fingerprints_active,
        "active_rate_limit_buckets":  active_rate_limit_buckets,
        "note": "Live, in-process snapshot — resets on redeploy. Not a historical log.",
    }
