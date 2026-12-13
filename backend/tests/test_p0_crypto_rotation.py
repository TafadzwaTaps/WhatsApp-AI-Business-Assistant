"""P0 CRYPTO: key rotation tests for core/crypto.py (synthetic keys only)."""
import importlib.util
import logging
import pathlib

import pytest
from cryptography.fernet import Fernet

CRYPTO_PATH = pathlib.Path(__file__).resolve().parent.parent / "core" / "crypto.py"
PLAINTEXT = "EAAG-synthetic-whatsapp-token-12345"


def _load(monkeypatch, *, key=None, keys=None):
    """Import a fresh, isolated copy of core/crypto.py under the given env."""
    import dotenv
    monkeypatch.setattr(dotenv, "load_dotenv", lambda *a, **k: False)
    for name, val in (("FERNET_KEY", key), ("FERNET_KEYS", keys)):
        if val is None:
            monkeypatch.delenv(name, raising=False)
        else:
            monkeypatch.setenv(name, val)
    spec = importlib.util.spec_from_file_location("crypto_under_test", CRYPTO_PATH)
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


def _k():
    return Fernet.generate_key().decode()


def test_single_key_backward_compatible(monkeypatch):
    k = _k()
    m = _load(monkeypatch, key=k)
    ct = m.encrypt_token(PLAINTEXT)
    assert m.is_encrypted(ct) and m.decrypt_token(ct) == PLAINTEXT
    assert Fernet(k.encode()).decrypt(ct.encode()).decode() == PLAINTEXT
    assert m.encrypt_token(ct) == ct          # idempotent
    assert m.encrypt_token("") == "" and m.decrypt_token("") == ""


def test_old_ciphertext_decrypts_after_rotation_and_new_writes_use_new_key(monkeypatch):
    old, new = _k(), _k()
    old_ct = _load(monkeypatch, key=old).encrypt_token(PLAINTEXT)
    m = _load(monkeypatch, keys=f"{new},{old}")
    assert m.decrypt_token(old_ct) == PLAINTEXT
    new_ct = m.encrypt_token(PLAINTEXT)
    assert Fernet(new.encode()).decrypt(new_ct.encode()).decode() == PLAINTEXT
    with pytest.raises(Exception):
        Fernet(old.encode()).decrypt(new_ct.encode())


def test_reencrypt_moves_to_newest_key_and_old_key_can_retire(monkeypatch):
    old, new = _k(), _k()
    old_ct = _load(monkeypatch, key=old).encrypt_token(PLAINTEXT)
    m = _load(monkeypatch, keys=f"{new},{old}")
    assert m.needs_reencrypt(old_ct) is True
    rotated = m.reencrypt_token(old_ct)
    assert m.needs_reencrypt(rotated) is False
    assert m.needs_reencrypt("") is False
    # legacy plaintext -> encrypted with newest
    assert m.needs_reencrypt("plain-legacy") is True
    assert Fernet(new.encode()).decrypt(m.reencrypt_token("plain-legacy").encode()) == b"plain-legacy"
    assert m.reencrypt_token("") == ""
    # old key retired: still decrypts
    retired = _load(monkeypatch, key=new)
    assert retired.decrypt_token(rotated) == PLAINTEXT


def test_rollback_old_key_first_still_reads_old_ciphertext(monkeypatch):
    old, new = _k(), _k()
    old_ct = _load(monkeypatch, key=old).encrypt_token(PLAINTEXT)
    m = _load(monkeypatch, keys=f"{old},{new}")   # rollback order
    assert m.decrypt_token(old_ct) == PLAINTEXT


def test_keys_env_takes_precedence_over_single_key(monkeypatch):
    a, b = _k(), _k()
    m = _load(monkeypatch, key=a, keys=b)
    ct = m.encrypt_token(PLAINTEXT)
    assert Fernet(b.encode()).decrypt(ct.encode()).decode() == PLAINTEXT


def test_unknown_key_raises_without_leaking(monkeypatch):
    other = _k()
    ct = _load(monkeypatch, key=other).encrypt_token(PLAINTEXT)
    cur = _k()
    m = _load(monkeypatch, key=cur)
    with pytest.raises(m.TokenDecryptionError) as ei:
        m.decrypt_token(ct)
    msg = str(ei.value)
    for secret in (PLAINTEXT, cur, other, ct, ct[:16]):
        assert secret not in msg
    with pytest.raises(m.TokenDecryptionError):
        m.reencrypt_token(ct)
    with pytest.raises(m.TokenDecryptionError):
        m.needs_reencrypt(ct)


def test_plaintext_tolerance_unchanged(monkeypatch):
    m = _load(monkeypatch, key=_k())
    assert m.decrypt_token("legacy-plain") == "legacy-plain"
    with pytest.raises(m.TokenDecryptionError):
        m.decrypt_token("legacy-plain", allow_plaintext=False)
    assert m.safe_decrypt_token("legacy-plain") == "legacy-plain"


@pytest.mark.parametrize("bad", [
    None, "", "not-base64!!!", "c2hvcnQ=", ",", "   ",
])
def test_invalid_single_key_rejected(monkeypatch, bad):
    with pytest.raises(SystemExit):
        _load(monkeypatch, key=bad)


@pytest.mark.parametrize("make", [
    lambda g: f"{g},short",          # one invalid entry
    lambda g: f"{g},,{g}",           # empty entry
    lambda g: f"{g},",               # trailing comma
    lambda g: f"{g},not-base64!!!",
])
def test_invalid_key_in_list_rejected_and_no_key_in_logs(monkeypatch, caplog, make):
    good = _k()
    caplog.set_level(logging.DEBUG)
    with pytest.raises(SystemExit):
        _load(monkeypatch, keys=make(good))
    assert good not in caplog.text


def test_no_secret_in_logs_during_normal_use(monkeypatch, caplog):
    k = _k()
    caplog.set_level(logging.DEBUG)
    m = _load(monkeypatch, keys=f"{k},{_k()}")
    ct = m.encrypt_token(PLAINTEXT)
    m.decrypt_token(ct)
    m.reencrypt_token(ct)
    m.safe_decrypt_token("gAAAbroken")
    assert k not in caplog.text and PLAINTEXT not in caplog.text and ct not in caplog.text


def test_safe_decrypt_returns_empty_on_failure(monkeypatch):
    m = _load(monkeypatch, key=_k())
    assert m.safe_decrypt_token("gAAAAAbroken") == ""


def test_reencrypt_script_import_is_inert_and_plans_rows(monkeypatch):
    import sys
    had_db = "core.db" in sys.modules
    spec = importlib.util.spec_from_file_location(
        "reencrypt_secrets_under_test",
        CRYPTO_PATH.parent.parent / "scripts" / "reencrypt_secrets.py")
    s = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(s)            # must not connect / need env
    assert had_db or "core.db" not in sys.modules   # import did not load the DB
    needs = lambda v: v.startswith("old")
    reenc = lambda v: "new" + v[3:]
    row = {"whatsapp_token": "old1", "features_json": {"x": 1, "stripe": {
        "secret_key": "old2", "webhook_secret": "cur3", "pub_key": "old"}}}
    upd, n = s.plan_row(row, needs, reenc)
    assert n == 2 and upd["whatsapp_token"] == "new1"
    assert upd["features_json"]["stripe"] == {"secret_key": "new2", "webhook_secret": "cur3", "pub_key": "old"}
    assert row["features_json"]["stripe"]["secret_key"] == "old2"   # input untouched
    assert s.plan_row({"whatsapp_token": None, "features_json": None}, needs, reenc) == ({}, 0)


def test_reencrypt_script_apply_requires_confirm(monkeypatch, capsys):
    spec = importlib.util.spec_from_file_location(
        "reencrypt_secrets_under_test2",
        CRYPTO_PATH.parent.parent / "scripts" / "reencrypt_secrets.py")
    s = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(s)
    monkeypatch.delenv("REENCRYPT_CONFIRM", raising=False)
    assert s.main(["--apply"]) == 2
