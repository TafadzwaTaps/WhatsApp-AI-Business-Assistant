"""Real-PostgreSQL security tests (RLS, grants, tenant scoping, unique keys).

The rest of the suite uses a fake database and cannot prove any of this. Every test here is SKIPPED
unless it is deliberately pointed at a database. See docs/ai-development/P0_TEST_RELIABILITY.md.

  TEST_DATABASE_URL       disposable LOCAL PostgreSQL (synthetic mode). Superuser needed. Everything runs
                          inside one transaction that is rolled back, so nothing is left behind.
  STAGING_DATABASE_URL    a staging Supabase database (read-only mode), with STAGING_PROJECT_REF set to
                          its project ref.
  TEST_DATABASE_CONFIRM   must be exactly "isolated" for either mode.

Never point either URL at production. The guard below refuses obvious mistakes; it cannot recognise a
production database that carries no hint of it.
"""
from __future__ import annotations

import os
import uuid
from pathlib import Path

import pytest
from fastapi import HTTPException

from core import tenant

BACKEND = Path(__file__).resolve().parents[2]
_LOCAL_HOSTS = {"localhost", "127.0.0.1", "::1"}
_PRODUCTION_HINTS = ("prod", "wazibothq", "onrender.com")


def _connect(url_var: str, *, local_only: bool):
    url = os.getenv(url_var, "").strip()
    if not url:
        pytest.skip(f"{url_var} is not set (real-database tests are opt-in)")
    psycopg = pytest.importorskip("psycopg")
    if os.getenv("TEST_DATABASE_CONFIRM") != "isolated":
        pytest.fail(f"REFUSED: {url_var} is set but TEST_DATABASE_CONFIRM is not 'isolated'")
    info = psycopg.conninfo.conninfo_to_dict(url)
    host = str(info.get("host") or "").lower()
    # hostaddr/service (also from the environment) could redirect the connection past the checks.
    if not host or "," in host or info.get("hostaddr") or info.get("service") \
            or os.getenv("PGHOSTADDR") or os.getenv("PGSERVICE"):
        pytest.fail("REFUSED: give one explicit host, with no hostaddr or service")
    target = f"{host} {info.get('dbname', '')} {info.get('user', '')}".lower()
    if any(hint in target for hint in _PRODUCTION_HINTS):
        pytest.fail("REFUSED: the connection looks like production")
    if local_only and host not in _LOCAL_HOSTS:
        pytest.fail("REFUSED: synthetic mode writes objects and only accepts localhost")
    if not local_only:
        ref = os.getenv("STAGING_PROJECT_REF", "").strip().lower()
        if len(ref) < 8 or ref not in target:
            pytest.fail("REFUSED: STAGING_PROJECT_REF must be set and appear in the staging host or user")
    return psycopg.connect(url, connect_timeout=10)


# ---------------------------------------------------------------------------------------------------
# Synthetic mode
# ---------------------------------------------------------------------------------------------------
_SYNTHETIC_SCHEMA = """
CREATE TABLE customers (
    id bigserial PRIMARY KEY, business_id integer NOT NULL, phone text NOT NULL, name text,
    UNIQUE (phone, business_id));
CREATE TABLE messages (
    id bigserial PRIMARY KEY, business_id integer NOT NULL, wa_message_id text UNIQUE, body text);
ALTER TABLE customers ENABLE ROW LEVEL SECURITY;
ALTER TABLE messages  ENABLE ROW LEVEL SECURITY;
REVOKE ALL ON customers, messages FROM anon, authenticated;
GRANT ALL ON customers, messages TO service_role;
GRANT USAGE ON ALL SEQUENCES IN SCHEMA {schema} TO service_role;
INSERT INTO customers (business_id, phone, name) VALUES (1, '000111', 'Tenant one'), (2, '000222', 'Tenant two');
"""
# Real repository migrations with unqualified table names, so they land in the throwaway schema.
_MIGRATIONS = ("job_runs.sql", "whatsapp_consent_and_templates.sql")
_LOCKED_OBJECTS = ("customers", "messages", "job_runs", "whatsapp_consent_events", "whatsapp_templates",
                   "whatsapp_marketing_consent_current")


@pytest.fixture(scope="module")
def database():
    conn = _connect("TEST_DATABASE_URL", local_only=True)
    schema = f"wazibot_it_{uuid.uuid4().hex[:12]}"
    try:
        with conn.cursor() as cur:            # one transaction: roles, schema and rows are all rolled back
            for role, extra in (("anon", ""), ("authenticated", ""), ("service_role", "BYPASSRLS")):
                cur.execute("SELECT 1 FROM pg_roles WHERE rolname = %s", (role,))
                if not cur.fetchone():
                    cur.execute(f"CREATE ROLE {role} NOLOGIN {extra}")
            cur.execute(f"CREATE SCHEMA {schema}")
            cur.execute(f"SET LOCAL search_path = {schema}")
            cur.execute(f"GRANT USAGE ON SCHEMA {schema} TO anon, authenticated, service_role")
            cur.execute(_SYNTHETIC_SCHEMA.format(schema=schema))
            for _ in range(2):                # twice: the migrations claim to be idempotent
                for name in _MIGRATIONS:
                    cur.execute((BACKEND / "migrations" / name).read_text(encoding="utf-8"))
            # The migrations assume Supabase's default grants to service_role; reproduce them.
            cur.execute(f"GRANT ALL ON ALL TABLES IN SCHEMA {schema} TO service_role")
            cur.execute(f"GRANT USAGE ON ALL SEQUENCES IN SCHEMA {schema} TO service_role")
        yield conn
    finally:
        conn.rollback()
        conn.close()


@pytest.fixture
def cur(database):
    with database.cursor() as cursor:
        cursor.execute("SAVEPOINT one_test")
        try:
            yield cursor
        finally:
            cursor.execute("ROLLBACK TO SAVEPOINT one_test")     # also undoes SET LOCAL ROLE and GRANTs


def _denied(cur, sql):
    import psycopg
    cur.execute("SAVEPOINT expect_denied")
    with pytest.raises(psycopg.errors.InsufficientPrivilege):
        cur.execute(sql)
    cur.execute("ROLLBACK TO SAVEPOINT expect_denied")


@pytest.mark.parametrize("role", ["anon", "authenticated"])
@pytest.mark.parametrize("obj", _LOCKED_OBJECTS)
def test_api_roles_are_denied(cur, role, obj):
    cur.execute(f"SET LOCAL ROLE {role}")
    _denied(cur, f"SELECT * FROM {obj}")


@pytest.mark.parametrize("role", ["anon", "authenticated"])
def test_rls_still_blocks_if_a_grant_slips_back(cur, role):
    """Supabase grants broad default privileges; RLS with no policy is the second lock."""
    cur.execute(f"GRANT ALL ON customers TO {role}")
    cur.execute(f"GRANT USAGE ON SEQUENCE customers_id_seq TO {role}")
    cur.execute(f"SET LOCAL ROLE {role}")
    cur.execute("SELECT count(*) FROM customers")
    assert cur.fetchone()[0] == 0
    cur.execute("UPDATE customers SET name = 'x'")
    assert cur.rowcount == 0
    cur.execute("DELETE FROM customers")
    assert cur.rowcount == 0
    _denied(cur, "INSERT INTO customers (business_id, phone) VALUES (1, '000333')")


def test_service_role_bypasses_rls_so_the_application_filter_is_the_tenant_boundary(cur):
    cur.execute("SET LOCAL ROLE service_role")
    cur.execute("SELECT count(DISTINCT business_id) FROM customers")
    assert cur.fetchone()[0] == 2


class _Builder:
    """The small part of the postgrest builder that core/tenant.py uses, executed as real SQL."""

    def __init__(self, cur, table):
        self.cur, self.table_name, self.op, self.patch, self.filters = cur, table, "select", {}, []

    def select(self, *_):
        self.op = "select"
        return self

    def update(self, patch):
        self.op, self.patch = "update", patch
        return self

    def delete(self):
        self.op = "delete"
        return self

    def eq(self, column, value):
        self.filters.append((column, value))
        return self

    def limit(self, _n):
        return self

    def execute(self):
        from psycopg import sql
        table = sql.Identifier(self.table_name)
        where = sql.SQL(" AND ").join(sql.SQL("{} = %s").format(sql.Identifier(c)) for c, _ in self.filters)
        params = [v for _, v in self.filters]
        if self.op == "select":
            query = sql.SQL("SELECT * FROM {} WHERE {}").format(table, where)
        elif self.op == "delete":
            query = sql.SQL("DELETE FROM {} WHERE {} RETURNING *").format(table, where)
        else:
            sets = sql.SQL(", ").join(sql.SQL("{} = %s").format(sql.Identifier(c)) for c in self.patch)
            query = sql.SQL("UPDATE {} SET {} WHERE {} RETURNING *").format(table, sets, where)
            params = list(self.patch.values()) + params
        self.cur.execute(query, params)
        names = [d.name for d in self.cur.description]
        return type("Result", (), {"data": [dict(zip(names, r)) for r in self.cur.fetchall()]})()


def test_tenant_helpers_cannot_reach_another_business(cur):
    cur.execute("SET LOCAL ROLE service_role")
    client = type("Client", (), {"table": lambda _self, name: _Builder(cur, name)})()
    cur.execute("SELECT id FROM customers WHERE business_id = 2")
    theirs = cur.fetchone()[0]

    for attempt in (lambda: tenant.get_owned_row(client, "customers", theirs, 1),
                    lambda: tenant.scoped_update(client, "customers", theirs, 1, {"name": "taken"}),
                    lambda: tenant.scoped_delete(client, "customers", theirs, 1)):
        with pytest.raises(HTTPException) as refused:
            attempt()
        assert refused.value.status_code == 404

    # The owner can, and a patch cannot move the row to another business.
    row = tenant.scoped_update(client, "customers", theirs, 2, {"name": "renamed", "business_id": 1})
    assert (row["name"], row["business_id"]) == ("renamed", 2)
    assert tenant.get_owned_row(client, "customers", theirs, 2)["name"] == "renamed"


def test_one_customer_per_phone_per_business(cur):
    import psycopg
    cur.execute("INSERT INTO customers (business_id, phone) VALUES (2, '000111')")   # other business: allowed
    cur.execute("INSERT INTO customers (business_id, phone, name) VALUES (1, '000111', 'again') "
                "ON CONFLICT (phone, business_id) DO UPDATE SET name = EXCLUDED.name")
    cur.execute("SELECT count(*) FROM customers WHERE business_id = 1 AND phone = '000111'")
    assert cur.fetchone()[0] == 1
    with pytest.raises(psycopg.errors.UniqueViolation):
        cur.execute("INSERT INTO customers (business_id, phone) VALUES (1, '000111')")


def test_a_redelivered_whatsapp_message_is_stored_once(cur):
    import psycopg
    cur.execute("INSERT INTO messages (business_id, wa_message_id) VALUES (1, 'wamid.TEST')")
    with pytest.raises(psycopg.errors.UniqueViolation):
        cur.execute("INSERT INTO messages (business_id, wa_message_id) VALUES (1, 'wamid.TEST')")


# ---------------------------------------------------------------------------------------------------
# Staging mode (read-only): catalog checks only, no rows are printed or changed
# ---------------------------------------------------------------------------------------------------
def test_staging_passes_the_read_only_verification():
    conn = _connect("STAGING_DATABASE_URL", local_only=False)
    try:
        conn.read_only = True                 # the server itself rejects any write in this session
        with conn.cursor() as cursor:
            cursor.execute("SET LOCAL statement_timeout = '60s'")
            cursor.execute((BACKEND / "sql" / "verify_production_readonly.sql").read_text(encoding="utf-8"))
            names = [d.name for d in cursor.description]
            rows = [dict(zip(names, r)) for r in cursor.fetchall()]
    finally:
        conn.rollback()
        conn.close()
    failures = [f"{r['check_id']} {r['area']} {r['object']}: {r['detail']}" for r in rows if r["status"] == "FAIL"]
    assert not failures, "\n".join(failures)
