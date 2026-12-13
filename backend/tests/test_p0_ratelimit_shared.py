"""Shared rate limiter: mocked-RPC contract tests, plus a Postgres test for the SQL itself.

The Postgres test runs ONLY when TEST_DATABASE_URL points at a disposable database (there is no
default) and psycopg is installed. It creates the Supabase role names if they are absent.
"""
import os
import re
import sys
import types
import uuid
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from urllib.parse import urlsplit

import pytest

BACKEND = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(BACKEND))
if "core.db" not in sys.modules:                 # never build a real client in tests
    try:
        import core
        stub = types.ModuleType("core.db")
        stub.supabase = None
        sys.modules["core.db"] = stub
        core.db = stub
    except ImportError:
        pass

from services import security as sec  # noqa: E402

SQL_PATH = BACKEND / "migrations" / "20261213_02_rate_limit_shared.sql"


class _Rpc:
    def __init__(self, data=1):
        self.calls, self.data = [], data

    def rpc(self, name, params):
        self.calls.append((name, params))
        return self

    def execute(self):
        return types.SimpleNamespace(data=self.data)


@pytest.fixture
def shared(monkeypatch):
    fake = _Rpc()
    monkeypatch.setenv("RATE_LIMIT_BACKEND", "supabase")
    monkeypatch.setattr(sys.modules["core.db"], "supabase", fake, raising=False)
    monkeypatch.setattr(sec, "_shared_down_until", 0.0)
    return fake


def test_rpc_names_and_params_match_sql(shared):
    sec._shared_hit("a", 60)
    sec._shared_peek("a", 60)
    sec._shared_clear("a")
    sql = SQL_PATH.read_text(encoding="utf-8")
    assert [c[0] for c in shared.calls] == ["rl_hit", "rl_peek", "rl_clear"]
    for name, params in shared.calls:
        signature = re.search(rf"FUNCTION public\.{name}\(([^)]*)\)", sql).group(1)
        assert [a.split()[0] for a in signature.split(",")] == list(params)


@pytest.mark.parametrize("data", [4, [4]])
def test_return_shapes(shared, data):
    shared.data = data
    assert sec._shared_hit("a", 60) == 4


def test_short_keys_unchanged():
    assert sec._shared_key("login:1.2.3.4:") == "login:1.2.3.4:"


def test_long_keys_are_bounded_and_do_not_collide():
    a, b = sec._shared_key("loginacct:" + "x" * 199 + "a"), sec._shared_key("loginacct:" + "x" * 199 + "b")
    assert a != b and len(a) == len(b) == 200


@pytest.mark.parametrize("bad", ["a\x00b", "a\ud800b"])
def test_unstorable_key_is_made_safe(bad):
    out = sec._shared_key("loginacct:" + bad)
    out.encode("utf-8")
    assert "\x00" not in out and len(out) <= 200
    assert out != sec._shared_key("loginacct:a?b")


def test_junk_result_degrades_to_memory(shared):
    shared.data = None
    for _ in range(2):
        sec._hit_key("p0junk", "p0junk:k", "k", 2, 60)
    with pytest.raises(sec.RateLimitExceeded):
        sec._hit_key("p0junk", "p0junk:k", "k", 2, 60)


def test_sql_is_locked_down_and_keeps_data():
    sql = SQL_PATH.read_text(encoding="utf-8")
    code = "\n".join(line.split("--")[0] for line in sql.splitlines())
    for fn in ("rl_hit", "rl_peek", "rl_clear"):
        assert re.search(rf"REVOKE ALL ON FUNCTION public\.{fn}\([^)]*\)\s+FROM PUBLIC, anon, authenticated", code)
        assert re.search(rf"GRANT EXECUTE ON FUNCTION public\.{fn}\([^)]*\)\s+TO service_role", code)
    assert code.count("SET search_path = ''") == 3
    assert "ENABLE ROW LEVEL SECURITY" in code
    assert not re.search(r"\b(DROP|TRUNCATE)\b", code, re.I)


# ── real Postgres ───────────────────────────────────────────────────────────
def _test_db_url():
    url = os.getenv("TEST_DATABASE_URL", "").strip()
    if not url:
        pytest.skip("TEST_DATABASE_URL not set")
    host = (urlsplit(url).hostname or "").lower()
    local = host in {"localhost", "127.0.0.1", "::1"}
    # Anything not clearly local (hosted, or a DSN form we cannot parse) needs the explicit flag.
    if not local and os.getenv("ALLOW_REMOTE_TEST_DATABASE") != "1":
        pytest.skip("TEST_DATABASE_URL is not local; set ALLOW_REMOTE_TEST_DATABASE=1 for a disposable database")
    return url


def test_sql_on_real_postgres():
    url = _test_db_url()
    psycopg = pytest.importorskip("psycopg")
    key = f"p0test:{uuid.uuid4()}"
    with psycopg.connect(url, autocommit=True) as db:
        for role in ("anon", "authenticated", "service_role"):
            if not db.execute("select 1 from pg_roles where rolname = %s", (role,)).fetchone():
                db.execute(f"create role {role}")
        sql = SQL_PATH.read_text(encoding="utf-8")
        db.execute(sql)
        db.execute(sql)                                   # safe to re-run

        def hit(_):
            with psycopg.connect(url, autocommit=True) as c:
                return c.execute("select public.rl_hit(%s, 60)", (key,)).fetchone()[0]

        try:
            with ThreadPoolExecutor(max_workers=20) as pool:
                counts = list(pool.map(hit, range(200)))
            assert sorted(counts) == list(range(1, 201))  # no lost or repeated counts
            assert db.execute("select public.rl_peek(%s, 60)", (key,)).fetchone()[0] == 200

            db.execute("update public.rate_limit_counters set window_start = now() - interval '2 minutes' "
                       "where key = %s", (key,))
            assert db.execute("select public.rl_peek(%s, 60)", (key,)).fetchone()[0] == 0
            assert hit(0) == 1                            # expired window restarts
            db.execute("select public.rl_clear(%s)", (key,))
            assert db.execute("select public.rl_peek(%s, 60)", (key,)).fetchone()[0] == 0

            for role in ("anon", "authenticated"):
                for fn in ("rl_hit(text,integer)", "rl_peek(text,integer)", "rl_clear(text)"):
                    assert not db.execute("select has_function_privilege(%s, %s, 'execute')",
                                          (role, f"public.{fn}")).fetchone()[0]
        finally:
            db.execute("delete from public.rate_limit_counters where key = %s", (key,))
