"""
routes/auth_routes.py — Authentication endpoints.

Routes: POST /auth/signup, POST /auth/login, POST /auth/refresh, POST /auth/change-password,
POST /auth/change-username
"""

import threading
from typing import Any, Optional

from fastapi import APIRouter, Request, Response, HTTPException, Depends
from fastapi.responses import HTMLResponse
from pydantic import BaseModel, Field, validator

import crud
from core.auth import (
    verify_password,
    hash_password,
    create_access_token, create_refresh_token,
    decode_token, revoke_token, is_token_revoked,
    get_current_user, require_superadmin, require_business,
    SUPER_ADMIN_USERNAME, SUPER_ADMIN_PASSWORD, SUPER_ADMIN_LOGIN_DISABLED,
    is_legacy_plaintext_match, legacy_plaintext_allowed,
)
from services.security import (
    check as _rate_check,
    record_failed_login, is_login_locked, clear_failed_logins,
    check_password_strength,
    check_signup_abuse, check_signup_success_limit, record_signup_success,
    is_disposable_email,
    get_client_ip,
    check_ip_login_limit, check_account_login_lockout,
    record_failed_login_ip, record_failed_login_account,
    clear_account_login_lockout,
    rate_limit as _rate_limit,
)
from services.security_events import emit as emit_security_event
from services import usernames
from routes._deps import log

router = APIRouter()

# Held from a "is this username free?" check to the write (sign-up and username change), so two
# requests handled by this process cannot both take one name (single worker, see SCALING_NOTES.md).
_USERNAME_LOCK = threading.Lock()


def _like_literal(value: str) -> str:
    """Narrow an ilike() filter to the text itself. PostgREST turns "*" into "%" and it cannot
    be escaped, so it becomes a one-character wildcard: callers must still compare exactly."""
    return value.replace("\\", "\\\\").replace("%", "\\%").replace("_", "\\_").replace("*", "_")


def _token_pair(sub: str, role: str, business_id: int | None = None, pwd_ts: str | None = None) -> dict:
    """
    pwd_ts (optional) embeds the business's password_changed_at value at
    the moment this token pair is issued. core.auth.get_current_user()
    compares this against the business's CURRENT value on each request
    (via a short-lived cache) — if they've since reset their password,
    this embedded value goes stale and the token stops being accepted,
    even though its signature and expiry are both still valid. Omitted
    entirely for superadmin tokens (no business_id, nothing to compare).
    """
    data: dict = {"sub": sub, "role": role}
    if business_id is not None:
        data["business_id"] = business_id
    if pwd_ts:
        data["pwd_ts"] = pwd_ts
    return {
        "access_token":  create_access_token(data),
        "refresh_token": create_refresh_token(data),
        "token_type":    "bearer",
    }


def _finish_session(request, response, pair: dict, extra: dict, *, sub, role, business_id) -> dict:
    """Return the login/signup/refresh body. Normal clients get today's JSON unchanged. When cookie
    sessions are enabled (flag OFF by default) AND this request opted in with X-Auth-Mode: cookie, the
    tokens go into HttpOnly cookies and are NOT in the body (so JavaScript never sees either of them)."""
    from core import cookie_auth
    # Superadmin sessions stay Bearer-only in Stage 1 (smaller blast radius).
    if response is not None and role != "superadmin" and cookie_auth.cookie_mode_requested(request):
        cookie_auth.set_session_cookies(response, pair["access_token"], pair["refresh_token"], sub, role, business_id)
        return {**extra, "auth_mode": "cookie"}
    return {**pair, **extra}


class SignupRequest(BaseModel):
    business_name:      str
    username:           str
    password:           str
    email:             str = ""   # C1 fix: collected at signup, stored as owner_email
    whatsapp_phone_id:  str = ""
    whatsapp_token:     str = ""
    category:          str = ""
    contact_phone:     str = ""
    use_shared_number: bool = True
    ref_code:          str  = ""   # optional referral code from signup link
    # H4: passed from pricing page (?tier=growth&billing_period=annual)
    # Included in signup response so frontend can redirect to checkout
    tier:              str  = ""   # plan tier selected on pricing page
    billing_period:    str  = "monthly"   # "monthly" | "annual"
    # Legal/compliance fix: WaziBot is a B2B tool (business owners signing
    # up to run their own store), not a service directed at children, but
    # COPPA liability turns on whether a site *knowingly* collects data
    # from a user under 13 — an unchecked signup form has no way to know
    # that. Rather than collecting date-of-birth (itself more personal
    # data to store and protect), this is a simple, low-friction age/
    # authority attestation: must be explicitly true to sign up at all.
    age_confirmed:     bool = False
    # ENG-REQ-002: optional first-touch campaign tags from the public pages. Typed loosely on
    # purpose so a malformed value can never turn into a 422 and block sign-up; it is
    # whitelisted and sanitised in services/attribution.py and anything else is dropped.
    attribution:       Optional[Any] = None

    @validator("username")
    def username_valid(cls, v):
        # Spaces are now allowed — usernames are purely a login credential
        # here (matched via .eq("owner_username", ...) in crud.py, never
        # used as a URL path segment or slug — that's derived separately
        # from the business name), so there's no technical reason to
        # forbid them. Uniqueness is still fully enforced below in
        # signup(), unchanged — this only removes the space restriction.
        v = v.strip().lower()
        if len(v) < 3: raise ValueError("Username must be ≥ 3 characters")
        return v

    @validator("password")
    def password_valid(cls, v):
        if len(v) < 8: raise ValueError("Password must be at least 8 characters")
        return v

    @validator("business_name")
    def bizname_valid(cls, v):
        v = v.strip()
        if len(v) < 2: raise ValueError("Business name too short")
        return v


def _email_in_use(email: str) -> bool:
    """True if a business already has this email (case-insensitive). A failed lookup is
    non-fatal and counts as not in use (existing behaviour)."""
    try:
        from core.db import supabase as _sdb
        res = (
            _sdb.table("businesses")
            .select("id, owner_email")
            .ilike("owner_email", _like_literal(email))
            .limit(10)
            .execute()
        )
        return any((r.get("owner_email") or "").strip().lower() == email for r in (res.data or []))
    except Exception as exc:
        log.warning("signup: email uniqueness check failed (non-fatal): %s", exc)
        return False


@router.post("/auth/signup")
def signup(data: SignupRequest, request: Request, response: Response = None):
    # SuperAdmin 2.0 emergency control — checked before any other work
    # (rate limiting, abuse checks, DB lookups) so a paused platform does
    # the least possible work per rejected request. Fails open: if this
    # check itself errors, is_paused() already returns False internally,
    # so signup proceeds normally rather than being blocked by accident.
    from core.platform_controls import is_paused
    if is_paused("signups"):
        raise HTTPException(503, "New signups are temporarily paused. Please try again shortly.")

    if not data.age_confirmed:
        raise HTTPException(
            400,
            "Please confirm you are 18 or older and authorized to create this "
            "business account before signing up.",
        )

    _rate_check("signup", request)
    # Layered signup abuse protection — hourly/daily attempt limits per IP,
    # checked before any other work so a scripted client burns nothing but
    # a rejected request. See services/security.py for the full policy and
    # why this is separate from the short-window "signup" limit above.
    check_signup_abuse(request)
    if is_disposable_email(data.email):
        # Generic message, matching every other signup rejection here —
        # never reveals that the rejection reason was specifically the
        # email domain, which would help an attacker iterate toward a
        # domain that isn't blocked.
        raise HTTPException(400, "We couldn't create your account with that email address. Please use a different email.")

    pw_ok, pw_msg = check_password_strength(data.password, (data.username, data.email, data.business_name))
    if not pw_ok:
        raise HTTPException(400, pw_msg)
    if data.username == SUPER_ADMIN_USERNAME.lower():
        raise HTTPException(400, "Username not available")
    if crud.get_business_by_username(data.username):
        raise HTTPException(400, "Username already taken. Please choose a different username.")

    # Email uniqueness — one account per email address
    _signup_email = (data.email or "").strip().lower()
    if _signup_email and _email_in_use(_signup_email):
        raise HTTPException(
            400,
            "An account with that email address already exists. "
            "Please log in or use a different email."
        )

    phone_id = data.whatsapp_phone_id.strip() or None
    if phone_id and crud.get_business_by_phone_id(phone_id):
        raise HTTPException(
            400,
            "That WhatsApp Phone Number ID is already registered. "
            "Check your Meta Developer Portal or update your existing account in Settings.",
        )

    class _Payload:
        name              = data.business_name
        owner_username    = data.username
        owner_password    = hash_password(data.password)   # bcrypt hash
        owner_email       = data.email.strip().lower() if data.email else ""  # C1
        whatsapp_phone_id = phone_id
        whatsapp_token    = data.whatsapp_token.strip() or None
        category          = data.category.strip() if data.category else ""
        contact_phone     = data.contact_phone.strip() if data.contact_phone else ""
        use_shared_number = data.use_shared_number

    # Checked here — right before creation, not earlier — so it only ever
    # rejects an IP that's actually about to succeed for the second time
    # today, not one still working through unrelated validation errors.
    check_signup_success_limit(request)

    try:
        # Checked again under the same lock as a username change, so neither can take a name
        # between the other's check and write.
        with _USERNAME_LOCK:
            if crud.get_business_by_username(data.username):
                raise HTTPException(400, "Username already taken. Please choose a different username.")
            # Re-checked under the lock: two concurrent signups can both pass the checks above.
            if phone_id and crud.get_business_by_phone_id(phone_id):
                raise HTTPException(400, "That WhatsApp Phone Number ID is already registered.")
            if _signup_email and _email_in_use(_signup_email):
                raise HTTPException(400, "An account with that email already exists.")
            biz = crud.create_business(_Payload())
            # TRIAL_REUSE_CHECK (default off): a reused identity gets an account but no new trial.
            from billing import trial_policy
            _trial_withheld = trial_policy.apply_at_signup(
                biz["id"], _signup_email, phone_id, _Payload.contact_phone)
    except HTTPException:
        raise
    except Exception as _dbe:
        _dbs = str(_dbe).lower()
        if "23505" in _dbs or "unique" in _dbs:
            if "username" in _dbs:
                raise HTTPException(400, "Username already taken. Please choose a different one.")
            if "email" in _dbs:
                raise HTTPException(400, "An account with that email already exists.")
        log.error("signup: DB error: %s", _dbe)
        raise HTTPException(500, "Signup failed. Please try again.")

    # Recorded only now that creation has genuinely succeeded — see
    # check_signup_success_limit's docstring for why this is a separate
    # step rather than folded into the check above.
    record_signup_success(request)
    log.info("🆕 Signup: %s (@%s)", biz["name"], biz["owner_username"])

    # Auto-start 14-day trial + generate referral code for every new signup
    try:
        from services.growth_service import start_trial
        start_trial(biz["id"])
    except Exception as exc:
        log.warning("trial start failed for biz %s: %s", biz["id"], exc)

    # Record referral if signup came via a referral link (?ref=CODE)
    ref_code = getattr(data, "ref_code", "").strip() if hasattr(data, "ref_code") else ""
    if ref_code:
        try:
            from services.growth_service import record_referral
            record_referral(biz["id"], ref_code)
        except Exception as exc:
            log.warning("referral record failed: %s", exc)

    # ENG-REQ-002: sign-up attribution. Fail-soft and skipped entirely when nothing valid was sent.
    if data.attribution:
        try:
            from services.attribution import store_signup_attribution
            store_signup_attribution(biz["id"], data.attribution)
        except Exception as _ae:
            log.warning("signup: attribution skipped (non-fatal): %s", type(_ae).__name__)

    # Phase 4 follow-up: when the verification migration is applied, a new account must prove its
    # address. It gets the verification link now and the welcome email after it is confirmed.
    _verification_pending = False
    try:
        from services.email_verification_service import columns_ready, mark_required, send_verification
        _vemail = (getattr(data, "email", "") or "").strip().lower()
        # Every new account is flagged, even one without an email: it stays restricted until the
        # owner adds an address (PATCH /me sends the link) and confirms it.
        if columns_ready() and mark_required(biz["id"]):
            _verification_pending = True
            if _vemail and not send_verification(biz["id"], _vemail, biz["name"], get_client_ip(request)):
                log.warning("signup: verification email not sent biz=%s (user can resend)", biz["id"])
    except Exception as _ve:
        log.warning("signup: verification setup failed (non-fatal): %s", type(_ve).__name__)

    # ── Feature 3: Send welcome email (non-blocking — signup succeeds regardless) ──
    try:
        from services.email_service import send_welcome_email
        _owner_email = getattr(data, "email", "").strip()
        if _owner_email and not _verification_pending:
            send_welcome_email(
                to_email=_owner_email,
                business_name=biz["name"],
                username=biz["owner_username"],
            )
    except Exception as _email_exc:
        log.warning("signup: welcome email failed (non-fatal): %s", _email_exc)

    # H4: pass back tier/billing_period so frontend can redirect to checkout
    # if the user arrived from the pricing page with a plan pre-selected
    _tier           = (data.tier or "").strip().lower()
    _billing_period = (data.billing_period or "monthly").strip().lower()

    return _finish_session(
        request, response, _token_pair(biz["owner_username"], "business", biz["id"]),
        {
            "role":           "business",
            "business_name":  biz["name"],
            "business_id":    biz["id"],
            "selected_tier":  _tier or None,
            "billing_period": _billing_period if _tier else None,
            "email_verification_required": _verification_pending,
            **({"trial_granted": False} if _trial_withheld else {}),
        },
        sub=biz["owner_username"], role="business", business_id=biz["id"])


class LoginRequest(BaseModel):
    username: str
    password: str


_DUMMY_HASH = None


def _dummy_verify(password: str) -> None:
    """Spend one bcrypt verification so an unknown username takes as long as a wrong password."""
    global _DUMMY_HASH
    try:
        if _DUMMY_HASH is None:
            _DUMMY_HASH = hash_password("wazibot-timing-equaliser")
        verify_password(password, _DUMMY_HASH)
    except Exception as exc:
        log.debug("dummy verify skipped: %s", type(exc).__name__)


@router.post("/auth/login")
def login(data: LoginRequest, request: Request, response: Response = None):
    # Bug fix: this endpoint previously computed its own inline IP extraction
    # ("x-forwarded-for"...split(",")[0]) instead of using the shared,
    # already-fixed get_client_ip() — meaning the proxy-spoofing fix from
    # the last round of this audit never actually reached the login
    # endpoint's rate limiting at all. Using the shared function here closes
    # that gap and matches the "reuse, don't duplicate" principle this
    # whole audit is built around.
    ip = get_client_ip(request)

    # Three independent dimensions, all must pass — closes two real gaps
    # in the original single IP+username tracker: an attacker trying many
    # DIFFERENT accounts from one IP (credential stuffing) never tripped
    # the old per-(ip,username) threshold since each pair only ever saw
    # one attempt; and an attacker rotating through many IPs against ONE
    # account (distributed brute force) never tripped it either, since
    # each IP+account pair looked fresh. Time-limited, not permanent —
    # a permanent account lock would let anyone lock a legitimate business
    # out of their own account just by failing a few login attempts.
    # Phase 4: normalise BEFORE the lockout checks. Failures are recorded under the normalised
    # name, so checking the raw (padded / differently cased) value let an attacker dodge the
    # per-account lockout by sending " victim" or "VICTIM".
    username = data.username.strip().lower()
    # A blocked address reaches this route only so that the Super Admin cannot be locked out.
    from services.restrictions import REFUSAL as BLOCKED_REFUSAL, guard_blocked_sign_in
    from_blocked = guard_blocked_sign_in(request, ip, username == SUPER_ADMIN_USERNAME.lower())
    # After the guard, so that names it refuses do not use up this address's sign-in allowance.
    _rate_check("login", request)
    if is_login_locked(ip, username):
        log.warning("login_locked  ip_account=%s  username=%s", ip, username)
        raise HTTPException(429, "Too many failed login attempts. Please try again in 5 minutes.")
    check_ip_login_limit(ip)
    check_account_login_lockout(username)

    if username == SUPER_ADMIN_USERNAME.lower():
        if SUPER_ADMIN_LOGIN_DISABLED:
            # SUPER_ADMIN_PASSWORD is still the known default — refusing
            # login outright rather than letting a publicly-known password
            # from this codebase work as a real credential.
            log.error("superadmin login attempt blocked — SUPER_ADMIN_PASSWORD not configured  ip=%s", ip)
            raise HTTPException(403, "Superadmin login is disabled until a secure password is configured.")
        if not verify_password(data.password, SUPER_ADMIN_PASSWORD):
            emit_security_event("login_failed", request=request, username=SUPER_ADMIN_USERNAME,
                                rule="superadmin", severity="medium")
            record_failed_login(ip, username)
            record_failed_login_ip(ip)
            if from_blocked:
                # No account lockout from a blocked address, and the same answer any other name
                # gets, so the Super Admin name cannot be discovered from there.
                raise HTTPException(403, BLOCKED_REFUSAL)
            record_failed_login_account(username)
            raise HTTPException(401, "Invalid credentials")
        clear_failed_logins(ip, username)
        clear_account_login_lockout(username)
        emit_security_event("superadmin_login", request=request, username=SUPER_ADMIN_USERNAME)
        return _finish_session(request, response, _token_pair(SUPER_ADMIN_USERNAME, "superadmin"),
                               {"role": "superadmin"}, sub=SUPER_ADMIN_USERNAME, role="superadmin", business_id=None)

    biz = crud.get_business_by_username(username)
    if not biz and "@" in username:
        # Sign in with email address: pick the owner account whose password matches.
        try:
            for cand in crud.get_businesses_by_email(username):
                if cand.get("owner_password") and verify_password(data.password, cand["owner_password"]):
                    biz = cand
                    break
        except Exception as exc:
            log.warning("login: email lookup failed: %s", exc)
    if not biz:
        _dummy_verify(data.password)      # same bcrypt cost as a wrong password: no timing oracle
    if (biz and not legacy_plaintext_allowed()
            and is_legacy_plaintext_match(data.password, biz.get("owner_password") or "")):
        # Correct password, but it is still stored as plaintext and plaintext logins are switched off.
        # Not counted as a failed attempt; the owner must set a new password through the reset flow.
        emit_security_event("login_failed", request=request,
                            username=biz.get("owner_username"), business_id=biz.get("id"),
                            rule="legacy_plaintext_disabled", severity="medium")
        raise HTTPException(401, "Your account needs a password reset before you can sign in. "
                                 "Please use 'Forgot password' to set a new password.")
    if not biz or not verify_password(data.password, biz["owner_password"]):
        # The typed name is only stored when it matches an account: people do type passwords there.
        emit_security_event("login_failed", request=request,
                            username=biz.get("owner_username") if biz else None,
                            business_id=biz.get("id") if biz else None,
                            rule="wrong_password" if biz else "unknown_account")
        record_failed_login(ip, username)
        record_failed_login_ip(ip)
        record_failed_login_account(username)
        raise HTTPException(401, "Invalid credentials")
    if not biz.get("is_active", True):
        raise HTTPException(403, "Account suspended. Contact support.")

    # Transparently upgrade a legacy plaintext password to bcrypt on the one
    # moment the plaintext is in hand. Best-effort: never blocks login.
    stored_pw = biz.get("owner_password", "")
    if stored_pw and not stored_pw.startswith(("$2b$", "$2a$", "$2y$")):
        try:
            crud.update_business(biz["id"], {"owner_password": hash_password(data.password)})
            log.info("login: upgraded legacy plaintext password to bcrypt  business_id=%s", biz["id"])
            emit_security_event("admin_action", request=request, username=biz.get("owner_username"),
                                business_id=biz.get("id"), rule="legacy_password_upgraded_to_bcrypt", severity="info")
        except Exception as _swallowed_exc:
            log.warning("login: legacy plaintext upgrade FAILED  business_id=%s  err=%s", biz.get("id"), type(_swallowed_exc).__name__)
            from core.safelog import swallow as _swallow; _swallow(__name__, _swallowed_exc)

    clear_failed_logins(ip, username)
    clear_account_login_lockout(username)
    log.info("🔑 Login: %s", biz["owner_username"])
    return _finish_session(
        request, response,
        _token_pair(biz["owner_username"], "business", biz["id"], biz.get("password_changed_at")),
        {"role": "business", "business_name": biz["name"], "business_id": biz["id"]},
        sub=biz["owner_username"], role="business", business_id=biz["id"])


class RefreshRequest(BaseModel):
    # Optional only for cookie sessions (flag OFF by default): the refresh cookie is then used instead.
    refresh_token: str | None = None


class LogoutRequest(BaseModel):
    refresh_token: str | None = None


@router.post("/auth/logout")
def logout_endpoint(data: LogoutRequest, request: Request, response: Response = None):
    """Server-side logout: revoke the presented access token (Authorization header) and
    refresh token so a copied token cannot be reused. Deliberately does not require a VALID
    access token (the user may be logging out because it expired); possession of a token is
    enough to revoke that token and nothing else. Idempotent."""
    _rate_check("refresh", request)
    revoked = 0
    attempted = 0
    auth = request.headers.get("authorization", "")
    candidates = ([auth[7:].strip()] if auth.lower().startswith("bearer ") else []) +                  ([data.refresh_token] if data.refresh_token else [])
    from core import cookie_auth
    if cookie_auth.enabled():                       # cookie sessions: revoke what the cookies hold too
        candidates += [c for c in (request.cookies.get(cookie_auth.ACCESS_COOKIE),
                                   request.cookies.get(cookie_auth.REFRESH_COOKIE)) if c]
        # Cookies are only cleared when this request actually presented one and looks same-origin: a
        # cross-site form POST cannot make the browser delete the user's session cookies.
        if response is not None and (request.cookies.get(cookie_auth.ACCESS_COOKIE)
                                     or request.cookies.get(cookie_auth.REFRESH_COOKIE)) and cookie_auth.origin_ok(request):
            cookie_auth.clear_session_cookies(response)
    for tok in candidates:
        ok = revoke_token(tok)
        revoked += bool(ok)
        # revoke_token is False for garbage AND for a failed write; only a decodable token
        # that failed to persist counts as a real failure.
        try:
            from jose import jwt as _j
            if _j.get_unverified_claims(tok).get("jti") and not ok:
                attempted += 1
        except Exception as _exc:
            log.debug("logout: unreadable token skipped: %s", type(_exc).__name__)
    if attempted:
        # Don't claim success: the token is only dead on this instance (table missing / DB down).
        raise HTTPException(503, "Logout could not be fully recorded. Please try again.")
    return {"ok": True, "revoked": revoked}


class ChangePasswordRequest(BaseModel):
    current_password: str = Field(..., max_length=128)
    new_password:     str = Field(..., max_length=128)


@router.post("/auth/change-password")
def change_password(data: ChangePasswordRequest, request: Request, user: dict = Depends(get_current_user)):
    """Change the authenticated business owner's password.

    Scoped strictly to the business_id in the verified JWT (never email or
    client input). Sets password_changed_at in the same update so previously
    issued tokens are invalidated, exactly like the password-reset flow.
    """
    business_id = user.get("business_id")
    _rate_limit("change_password", request, 5, 60, key_suffix=str(business_id))

    if user.get("role") != "business" or business_id is None or user.get("impersonated_by"):
        raise HTTPException(403, "Password change is not available for this account")

    biz = crud.get_business_by_id(business_id)
    stored_hash = (biz or {}).get("owner_password") or ""
    if (not biz or not data.current_password or not stored_hash
            or not verify_password(data.current_password, stored_hash)):
        raise HTTPException(400, "Current password is incorrect")

    pw_ok, pw_msg = check_password_strength(
        data.new_password, (biz.get("owner_username"), biz.get("owner_email"), biz.get("name")))
    if not pw_ok:
        raise HTTPException(400, pw_msg)
    if len(data.new_password.encode("utf-8")) > 72:
        raise HTTPException(400, "New password is too long (max 72 bytes in UTF-8; shorten it or use fewer non-ASCII characters)")
    if data.new_password == data.current_password:
        raise HTTPException(400, "New password must be different from current")

    from datetime import datetime, timezone
    from core.db import supabase
    try:
        supabase.table("businesses").update({
            "owner_password":      hash_password(data.new_password),
            "password_changed_at": datetime.now(timezone.utc).isoformat(),
        }).eq("id", business_id).execute()
    except Exception as exc:
        log.error("change_password: update failed biz=%s: %s", business_id, exc)
        raise HTTPException(500, "Could not update password. Please try again.")

    try:  # drop this process's cached auth state so old tokens are rejected now
        import core.auth as _ca
        _ca._pwd_ts_cache.pop(business_id, None)
        _ca._active_cache.pop(business_id, None)
    except Exception as _swallowed_exc:
        from core.safelog import swallow as _swallow; _swallow(__name__, _swallowed_exc)
    from services.containment import close_live_sessions
    close_live_sessions(business_id)       # an open live inbox belongs to the old sign-in
    log.info("change_password: updated biz=%s", business_id)
    return {"ok": True, "message": "Password updated"}


class ChangeUsernameRequest(BaseModel):
    current_password: str = Field(..., max_length=128)
    new_username:     str = Field(..., max_length=100)


@router.post("/auth/change-username")
def change_username(data: ChangeUsernameRequest, request: Request, user: dict = Depends(get_current_user)):
    """Change the name the authenticated business owner signs in with.

    Scoped to the business_id in the verified JWT. Every signed-in session carries the old name,
    so password_changed_at moves in the same update and all of them end, as for a new password.
    """
    business_id = user.get("business_id")
    _rate_limit("change_username", request, 5, 60, key_suffix=str(business_id))

    if user.get("role") != "business" or business_id is None or user.get("impersonated_by"):
        raise HTTPException(403, "Username change is not available for this account")

    biz = crud.get_business_by_id(business_id)
    stored_hash = (biz or {}).get("owner_password") or ""
    if (not biz or not data.current_password or not stored_hash
            or not verify_password(data.current_password, stored_hash)):
        raise HTTPException(400, "Current password is incorrect")

    old = biz.get("owner_username") or ""
    new = usernames.normalise(data.new_username)
    problem = usernames.format_problem(new)
    if problem:
        raise HTTPException(400, problem)
    # Compared with the stored text: sign-in lower-cases what is typed, so an owner whose name was
    # stored with capitals must be able to change it to the lower-case form.
    if new == old:
        raise HTTPException(400, "New username must be different from current")

    from datetime import datetime, timezone
    from core.db import supabase
    try:
        with _USERNAME_LOCK:
            if usernames.is_taken(new, business_id):
                raise HTTPException(400, usernames.TAKEN)
            saved = supabase.table("businesses").update({
                "owner_username":      new,
                "password_changed_at": datetime.now(timezone.utc).isoformat(),
            }).eq("id", business_id).execute()
    except HTTPException:
        raise
    except Exception as exc:
        if str(getattr(exc, "code", "")) == "23505":       # the database's own uniqueness rule
            raise HTTPException(400, usernames.TAKEN)
        log.error("change_username: update failed biz=%s: %s", business_id, type(exc).__name__)
        raise HTTPException(500, "Could not update username. Please try again.")
    if not saved.data:
        raise HTTPException(500, "Could not update username. Please try again.")

    from services.containment import close_live_sessions
    close_live_sessions(business_id)       # also forgets what is cached about the old sign-in
    # The old name is in the rule too: repeats are merged without looking at metadata, which would
    # drop names from a quick series of changes.
    emit_security_event("username_changed", request=request, username=new, business_id=business_id,
                        rule=f"from:{old}", metadata={"previous_username": old})
    log.info("change_username: updated biz=%s", business_id)
    return {"ok": True, "message": "Username updated", "username": new}


# Phase 4: refresh-token REUSE TRIPWIRE (best effort, not full family rotation: tokens carry no
# family id, so a thief who refreshes first keeps the chain they obtained; the victim's old token
# is the one that gets revoked and they must log in again, which also exposes the theft). The first use of a refresh token is
# recorded; a SECOND use inside the grace window is allowed (two browser tabs, or a retry after
# a dropped response, legitimately present the same token); a use after the window means
# someone kept a copy, so the token is revoked and refused. The record is per process (single
# worker, see SCALING_NOTES.md): after a restart the window simply starts again, which only
# ever errs towards letting a legitimate client through.
_ROTATED: dict = {}
_ROTATE_GRACE_SECONDS = 120


def _rotate_refresh_token(payload: dict, token: str) -> None:
    import time as _t
    jti = payload.get("jti")
    if not jti:
        return
    now = _t.time()
    for k in [k for k, ts in _ROTATED.items() if now - ts > 8 * 86400]:     # refresh tokens live 7 days
        _ROTATED.pop(k, None)
    first = _ROTATED.get(jti)
    if first is None:
        if len(_ROTATED) < 50000:
            _ROTATED[jti] = now
        return
    if now - first > _ROTATE_GRACE_SECONDS:
        log.warning("refresh token reuse detected after rotation; token revoked  sub=%s", payload.get("sub"))
        emit_security_event("refresh_token_reuse", username=payload.get("sub"),
                            business_id=payload.get("business_id"))
        try:
            revoke_token(token)
        except Exception as exc:
            log.debug("reuse revoke skipped: %s", type(exc).__name__)
        raise HTTPException(401, "Session ended. Please log in again.")


@router.post("/auth/refresh")
def refresh_token_endpoint(data: RefreshRequest, request: Request, response: Response = None):
    _rate_check("refresh", request)
    from core import cookie_auth
    presented = data.refresh_token
    from_cookie = False
    if not presented and cookie_auth.enabled():
        presented = request.cookies.get(cookie_auth.REFRESH_COOKIE)
        from_cookie = bool(presented)
    if not presented:
        # Same body Pydantic produced before this field became optional (flag off must be identical).
        raise HTTPException(422, [{"type": "missing", "loc": ["body", "refresh_token"], "msg": "Field required", "input": {}}])
    try:
        payload = decode_token(presented)
    except HTTPException:
        raise HTTPException(401, "Refresh token invalid or expired. Please log in again.")
    from services.restrictions import guard_blocked_refresh
    guard_blocked_refresh(request, get_client_ip(request), payload.get("role", "business"))
    if from_cookie:
        # Ambient credential: the same CSRF protection as any cookie-authenticated write.
        if payload.get("impersonated_by") or payload.get("role") == "superadmin" or cookie_auth.same_site_fetch_blocked(request) \
                or not cookie_auth.check_csrf(
                request, payload.get("sub"), payload.get("business_id"), payload.get("role", "business")):
            raise HTTPException(403, "CSRF check failed.")

    if payload.get("type") != "refresh":
        raise HTTPException(401, "Not a refresh token.")
    if is_token_revoked(payload.get("jti")):
        raise HTTPException(401, "Session ended. Please log in again.")

    sub         = payload.get("sub", "")
    role        = payload.get("role", "business")
    business_id = payload.get("business_id")
    pwd_ts      = None

    # Phase 4: a superadmin session must not outlive the superadmin login being disabled.
    if role == "superadmin" and SUPER_ADMIN_LOGIN_DISABLED:
        raise HTTPException(401, "Session ended. Please log in again.")

    if role == "business":
        biz = crud.get_business_by_username(sub)
        if not biz or not biz.get("is_active", True):
            raise HTTPException(401, "Account not found or suspended.")
        # A username can be freed (renamed or deleted) and taken by another business. The token
        # belongs to the business it was issued for, never to whoever holds the name now.
        if payload.get("business_id") != biz["id"]:
            log.warning("refresh_token rejected: name now belongs to another business  business_id=%s",
                        payload.get("business_id"))
            raise HTTPException(401, "Session ended. Please log in again.")
        business_id = biz["id"]

        # Reuses the biz row already fetched above — no extra DB query.
        # get_current_user() enforces this same check for regular access
        # tokens, but /auth/refresh has its own separate decode path and
        # never calls get_current_user(), so a stolen refresh token could
        # otherwise keep minting fresh access tokens forever even after a
        # password reset. Checked here directly for that reason.
        current_pwd_ts = biz.get("password_changed_at")
        token_pwd_ts   = payload.get("pwd_ts")
        # Phase 4: a token with NO pwd_ts (every signup token, and logins before the first password
        # change) is stale as soon as a password change exists; before, it skipped this check and
        # was re-issued a token carrying the new timestamp, surviving a password reset.
        if current_pwd_ts and current_pwd_ts != token_pwd_ts:
            log.warning("refresh_token rejected: password changed since issuance  business_id=%s", business_id)
            raise HTTPException(401, "Your password was changed. Please log in again.")
        pwd_ts = current_pwd_ts

    _rotate_refresh_token(payload, presented)

    log.info("🔄 Token refreshed for: %s", sub)
    _extra = {"role": role, **({} if business_id is None else {"business_id": business_id})}
    # A refresh by cookie always answers by cookie (the client never held a token to hand back).
    if from_cookie and response is not None:
        cookie_auth.set_session_cookies(response, *(lambda p: (p["access_token"], p["refresh_token"]))(
            _token_pair(sub, role, business_id, pwd_ts)), sub, role, business_id)
        return {**_extra, "auth_mode": "cookie"}
    return _finish_session(request, response, _token_pair(sub, role, business_id, pwd_ts), _extra,
                           sub=sub, role=role, business_id=business_id)


@router.get("/auth/session-mode")
def session_mode():
    """Public, harmless: lets the web client feature-detect cookie sessions (OFF unless enabled)."""
    from core import cookie_auth
    return {"cookie_auth": cookie_auth.enabled()}


# ── Email verification (Phase 4 follow-up) ────────────────────────────────────
class VerifyEmailRequest(BaseModel):
    token: str = Field(..., max_length=200)


@router.post("/auth/verify-email")
def verify_email(data: VerifyEmailRequest, request: Request):
    """Redeem the emailed link. Public (the link is opened from a mail client); the token is the
    credential. Generic failure text, per-address rate limit, single use."""
    _rate_limit("verify_email", request, 20, 600)
    from services.email_verification_service import verify_token
    res = verify_token(data.token)
    if not res.get("ok"):
        raise HTTPException(400, res.get("reason") or "Invalid or expired link.")
    if res.get("first_time"):
        try:                                    # the welcome email waits until the address is proven
            from services.email_service import send_welcome_email
            biz = crud.get_business_by_id(res["business_id"]) or {}
            if biz.get("owner_email"):
                send_welcome_email(to_email=biz["owner_email"], business_name=biz.get("name", ""),
                                   username=biz.get("owner_username", ""))
        except Exception as exc:
            log.warning("verify-email: welcome email failed (non-fatal): %s", type(exc).__name__)
    return {"ok": True, "message": "Your email address is confirmed."}


@router.post("/auth/resend-verification")
def resend_verification(request: Request, user: dict = Depends(get_current_user)):
    """Send a new verification link to the address already on the signed-in account. No email is
    accepted from the request, so this cannot be used to reach other addresses. Rate limited per
    account and per address; the answer never differs between accounts."""
    bid = user.get("business_id")
    if user.get("role") != "business" or bid is None or user.get("impersonated_by"):
        raise HTTPException(403, "Not available for this account")
    _rate_limit("resend_verification", request, 3, 3600, key_suffix=str(bid))
    _rate_limit("resend_verification_ip", request, 10, 3600)
    from services.email_verification_service import columns_ready, needs_verification, send_verification
    biz = crud.get_business_by_id(bid) or {}
    email = (biz.get("owner_email") or "").strip().lower()
    generic = {"ok": True, "message": "If your address still needs confirming, a new link is on its way."}
    if not columns_ready() or not email or biz.get("email_verified_at"):
        return generic
    # Grandfathered accounts (required = false) may verify voluntarily; only a missing flag value
    # on an inactive feature returns above.
    if not send_verification(bid, email, biz.get("name") or biz.get("owner_username") or "", get_client_ip(request)):
        log.warning("resend-verification: send failed biz=%s", bid)
    return generic


@router.get("/auth/verification-status")
def verification_status(user: dict = Depends(get_current_user)):
    """Safe summary for the dashboard banner."""
    bid = user.get("business_id")
    if user.get("role") != "business" or bid is None:
        return {"active": False, "required": False, "verified": True, "restricted": False, "has_email": False}
    from services.email_verification_service import status_for
    return status_for(crud.get_business_by_id(bid))


# ── Marketing-email unsubscribe (CAN-SPAM 15 U.S.C. § 7704) ───────────────────
# Public, unauthenticated by design: the link is clicked straight out of an
# email client, often in a different browser/session than the business ever
# logged in with. The HMAC token (not the business's login credentials) is
# what proves the request is legitimate — see email_service._unsubscribe_token.
@router.get("/email/unsubscribe", response_class=HTMLResponse)
def email_unsubscribe(business_id: int, token: str):
    from services.email_service import verify_unsubscribe_token
    if not verify_unsubscribe_token(business_id, token):
        raise HTTPException(400, "Invalid or expired unsubscribe link.")

    # Fail-soft: persisting the opt-out must not crash this page even if the
    # DB write fails — the visible confirmation still renders either way,
    # matching this codebase's existing fail-open/fail-soft convention.
    try:
        from core.db import supabase
        res = (
            supabase.table("businesses")
            .select("features_json")
            .eq("id", business_id)
            .limit(1)
            .execute()
        )
        fj = (res.data[0].get("features_json") if res.data else None) or {}
        fj["marketing_emails_opt_out"] = True
        supabase.table("businesses").update({"features_json": fj}).eq("id", business_id).execute()
        log.info("email: business_id=%s unsubscribed from marketing emails", business_id)
    except Exception as exc:
        log.warning("email: unsubscribe persist failed business_id=%s: %s", business_id, exc)

    return (
        "<!DOCTYPE html><html><head><meta charset='UTF-8'/>"
        "<title>Unsubscribed — WaziBot</title>"
        "<style>body{font-family:Arial,sans-serif;background:#0a0f0d;color:#e8f5e9;"
        "display:flex;align-items:center;justify-content:center;height:100vh;margin:0;}"
        ".box{text-align:center;max-width:420px;padding:32px;}"
        "a{color:#22c55e;}</style></head><body><div class='box'>"
        "<h2>You're unsubscribed</h2>"
        "<p>You won't receive promotional emails from WaziBot at this address anymore. "
        "You'll still get essential account emails (receipts, payment and security notices).</p>"
        "<p><a href='/'>Return to WaziBot</a></p>"
        "</div></body></html>"
    )


# ── Address-scoped unsubscribe (linked from EVERY outgoing email) ────────────
def _unsub_page(title: str, msg: str) -> str:
    return (
        "<!DOCTYPE html><html><head><meta charset='UTF-8'/>"
        f"<title>{title} — WaziBot</title>"
        "<style>body{font-family:Arial,sans-serif;background:#0a0f0d;color:#e8f5e9;"
        "display:flex;align-items:center;justify-content:center;height:100vh;margin:0;}"
        ".box{text-align:center;max-width:420px;padding:32px;}a{color:#22c55e;}</style>"
        f"</head><body><div class='box'><h2>{title}</h2><p>{msg}</p>"
        "<p><a href='/'>Return to WaziBot</a></p></div></body></html>"
    )


def _opt_out_address(email: str) -> None:
    """Flag marketing opt-out on every business owned by this email (fail-soft)."""
    try:
        from core.db import supabase
        e = (email or "").strip().lower()
        res = supabase.table("businesses").select("id,features_json,owner_email").ilike("owner_email", e).execute()
        for row in (res.data or []):
            if (row.get("owner_email") or "").strip().lower() != e:
                continue
            fj = row.get("features_json") if isinstance(row.get("features_json"), dict) else {}
            fj = dict(fj)
            fj["marketing_emails_opt_out"] = True
            fj["pref_weekly_reports"] = False   # the monthly report email links here too
            supabase.table("businesses").update({"features_json": fj}).eq("id", row["id"]).execute()
        log.info("email: address unsubscribed")
    except Exception as exc:
        log.warning("email: address unsubscribe persist failed: %s", exc)


@router.api_route("/email/unsubscribe-address", methods=["GET", "POST"], response_class=HTMLResponse)
def email_unsubscribe_address(email: str, token: str):
    """GET = link click, POST = RFC 8058 one-click from the mail client."""
    from services.email_service import verify_address_token
    if not verify_address_token(email, token):
        raise HTTPException(400, "Invalid or expired unsubscribe link.")
    _opt_out_address(email)
    return _unsub_page(
        "You're unsubscribed",
        "You won't receive promotional emails from WaziBot at this address anymore. "
        "You'll still get essential account emails (receipts, payment and security notices).",
    )
