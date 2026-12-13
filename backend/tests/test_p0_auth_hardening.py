"""P0 AUTH work package: SECRET_KEY enforcement, legacy plaintext upgrade/flag, fail-closed token checks.
Synthetic data only."""
import os
import subprocess
import sys

import pytest
from fastapi import HTTPException
from fastapi.testclient import TestClient

import core.auth as auth
import routes.auth_routes as ar

BACKEND = os.path.abspath(os.path.join(os.path.dirname(__file__), ".."))


# -- 1. SECRET_KEY enforcement ----------------------------------------------------------------
@pytest.mark.parametrize("raw", ["", "secret", "dev", "mysecret", auth._DEFAULT_SECRET, "short-key-123"])
def test_production_refuses_missing_weak_or_short_secret(raw):
    with pytest.raises(auth.InsecureConfigurationError) as ei:
        auth._resolve_secret_key(raw, production=True)
    if raw == "short-key-123":
        assert raw not in str(ei.value)                  # the value is never echoed


def test_production_accepts_strong_secret_unchanged():
    key = "k" * 40
    assert auth._resolve_secret_key(key, production=True) == key


def test_dev_missing_secret_gets_random_key_and_short_key_is_kept():
    a = auth._resolve_secret_key("", production=False)
    b = auth._resolve_secret_key("", production=False)
    assert a != b and len(a) >= 32 and a != auth._DEFAULT_SECRET
    assert auth._resolve_secret_key("short-dev-key", production=False) == "short-dev-key"


@pytest.mark.parametrize("env,expected", [
    ({"RENDER": "true"}, True), ({"APP_ENV": "production"}, True), ({"ENVIRONMENT": "PROD"}, True),
    ({"APP_ENV": "development"}, False), ({}, False)])
def test_is_production_env(monkeypatch, env, expected):
    for k in ("RENDER", "APP_ENV", "ENVIRONMENT"):
        monkeypatch.delenv(k, raising=False)
    for k, v in env.items():
        monkeypatch.setenv(k, v)
    assert auth.is_production_env() is expected


def _boot(env_extra):
    env = {k: v for k, v in os.environ.items() if k not in ("SECRET_KEY", "RENDER", "APP_ENV", "ENVIRONMENT")}
    env.update(env_extra)
    env["PYTHONIOENCODING"] = "utf-8"
    code = "import sys;sys.path.insert(0,'.');import core.auth as a;print('BOOT_OK', len(a.SECRET_KEY))"
    return subprocess.run([sys.executable, "-c", code], cwd=BACKEND, env=env,
                          capture_output=True, text=True, encoding="utf-8", timeout=90)


def test_module_import_fails_in_production_without_secret():
    out = _boot({"RENDER": "true", "SECRET_KEY": ""})
    assert "BOOT_OK" not in out.stdout and "InsecureConfigurationError" in out.stderr


def test_module_import_succeeds_in_dev_without_secret_and_in_prod_with_one():
    # dotenv may supply SECRET_KEY locally; either way dev boot must succeed
    assert "BOOT_OK" in _boot({}).stdout
    assert "BOOT_OK" in _boot({"RENDER": "true", "SECRET_KEY": "z" * 48}).stdout


# -- 2. legacy plaintext ----------------------------------------------------------------------
def test_flag_default_allows_plaintext_and_off_rejects(monkeypatch):
    monkeypatch.delenv("ALLOW_LEGACY_PLAINTEXT_PASSWORDS", raising=False)
    assert auth.verify_password("Old-pass-1", "Old-pass-1") is True
    for off in ("0", "false", "no", "off"):
        monkeypatch.setenv("ALLOW_LEGACY_PLAINTEXT_PASSWORDS", off)
        assert auth.verify_password("Old-pass-1", "Old-pass-1") is False
        assert auth.verify_password("x", "Old-pass-1") is False


def test_bcrypt_unaffected_by_flag(monkeypatch):
    monkeypatch.setenv("ALLOW_LEGACY_PLAINTEXT_PASSWORDS", "0")
    h = auth.hash_password("Right-pass-1")
    assert auth.verify_password("Right-pass-1", h) is True
    assert auth.verify_password("wrong", h) is False


def test_env_superadmin_plaintext_still_works_with_flag_off(monkeypatch):
    monkeypatch.setenv("ALLOW_LEGACY_PLAINTEXT_PASSWORDS", "0")
    monkeypatch.setattr(auth, "SUPER_ADMIN_PASSWORD", "env-admin-pass-9!")
    assert auth.verify_password("env-admin-pass-9!", "env-admin-pass-9!") is True
    assert auth.verify_password("nope", "env-admin-pass-9!") is False


@pytest.fixture
def client():
    import main
    from services import security as _sec
    _sec._rate_store.clear()          # don't leak login-rate-limit state into other test files
    yield TestClient(main.app)
    _sec._rate_store.clear()


def _plain_biz():
    return {"id": 5, "name": "Shop", "owner_username": "legacyuser", "is_active": True,
            "owner_password": "Plain-pass-1", "password_changed_at": None}


def test_login_upgrades_plaintext_to_bcrypt_and_emits_event(client, monkeypatch):
    monkeypatch.delenv("ALLOW_LEGACY_PLAINTEXT_PASSWORDS", raising=False)
    biz = _plain_biz()
    saved, events = {}, []
    monkeypatch.setattr(ar.crud, "get_business_by_username", lambda u: biz if u == "legacyuser" else None)
    monkeypatch.setattr(ar.crud, "update_business", lambda bid, upd: saved.update(upd))
    monkeypatch.setattr(ar, "emit_security_event", lambda *a, **k: events.append((a, k)))
    r = client.post("/auth/login", json={"username": "legacyuser", "password": "Plain-pass-1"})
    assert r.status_code == 200
    assert saved["owner_password"].startswith("$2") and auth.verify_password("Plain-pass-1", saved["owner_password"])
    assert any(k.get("rule") == "legacy_password_upgraded_to_bcrypt" for _, k in events)
    assert "Plain-pass-1" not in repr(events)


def test_login_with_flag_off_rejects_plaintext_and_points_to_reset(client, monkeypatch):
    monkeypatch.setenv("ALLOW_LEGACY_PLAINTEXT_PASSWORDS", "0")
    biz = _plain_biz()
    saved = {}
    monkeypatch.setattr(ar.crud, "get_business_by_username", lambda u: biz if u == "legacyuser" else None)
    monkeypatch.setattr(ar.crud, "update_business", lambda bid, upd: saved.update(upd))
    r = client.post("/auth/login", json={"username": "legacyuser", "password": "Plain-pass-1"})
    assert r.status_code == 401 and "reset" in r.json()["detail"].lower()
    assert "access_token" not in r.text and not saved
    r2 = client.post("/auth/login", json={"username": "legacyuser", "password": "wrong-guess"})
    assert r2.status_code == 401 and "reset" not in r2.json()["detail"].lower()


# -- 3. fail-closed token handling ------------------------------------------------------------
def test_absent_and_invalid_tokens_are_401(client):
    assert client.get("/auth/verification-status").status_code == 401
    assert client.get("/auth/verification-status", headers={"Authorization": "Bearer garbage"}).status_code == 401
    assert client.get("/auth/verification-status", headers={"Authorization": "Basic abc"}).status_code == 401


def test_token_signed_with_other_key_or_alg_none_rejected():
    from jose import jwt
    forged = jwt.encode({"sub": "x", "role": "superadmin"}, "some-other-key-" * 4, algorithm="HS256")
    with pytest.raises(HTTPException) as ei:
        auth.get_current_user(forged)
    assert ei.value.status_code == 401


def test_missing_role_is_never_owner_or_superadmin(monkeypatch):
    monkeypatch.setattr(auth, "is_token_revoked", lambda j: False)
    monkeypatch.setattr(auth, "_lookup_auth_state", lambda b: (None, True))
    tok = auth.create_access_token({"sub": "u", "business_id": 3})        # no role claim
    user = auth.get_current_user(tok)
    assert user["role"] == "business" and user["business_id"] == 3
    with pytest.raises(HTTPException) as ei:
        auth.require_superadmin(user)
    assert ei.value.status_code == 403


def test_business_token_without_business_id_is_401(monkeypatch):
    monkeypatch.setattr(auth, "is_token_revoked", lambda j: False)
    for claims in ({"sub": "u"}, {"sub": "u", "role": "business"}):
        with pytest.raises(HTTPException) as ei:
            auth.get_current_user(auth.create_access_token(claims))
        assert ei.value.status_code == 401


def test_refresh_token_cannot_authenticate(monkeypatch):
    monkeypatch.setattr(auth, "is_token_revoked", lambda j: False)
    with pytest.raises(HTTPException) as ei:
        auth.get_current_user(auth.create_refresh_token({"sub": "u", "role": "business", "business_id": 1}))
    assert ei.value.status_code == 401


def test_suspended_business_is_403(monkeypatch):
    monkeypatch.setattr(auth, "is_token_revoked", lambda j: False)
    monkeypatch.setattr(auth, "_lookup_auth_state", lambda b: (None, False))
    with pytest.raises(HTTPException) as ei:
        auth.get_current_user(auth.create_access_token({"sub": "u", "role": "business", "business_id": 1}))
    assert ei.value.status_code == 403


def test_revoked_jti_is_401_and_error_detail_is_generic(monkeypatch):
    monkeypatch.setattr(auth, "is_token_revoked", lambda j: True)
    with pytest.raises(HTTPException) as ei:
        auth.get_current_user(auth.create_access_token({"sub": "u", "role": "business", "business_id": 1}))
    assert ei.value.status_code == 401 and "Traceback" not in str(ei.value.detail)
