"""Handoff internal notes must really be stored (they were reported saved and then lost)."""
import itertools
import types

import pytest
from fastapi import HTTPException

from crud import customer_notes
from routes import ux_routes as ux

OWNER_A = {"username": "agent-a", "role": "business", "business_id": 1}
OWNER_B = {"username": "agent-b", "role": "business", "business_id": 2}


class _Missing(Exception):
    code = "PGRST205"


class _Query:
    def __init__(self, db, name):
        self.db, self.name, self.filters, self.row, self.n, self.desc = db, name, {}, None, None, False

    def select(self, *a):
        return self

    def eq(self, col, val):
        self.filters[col] = val
        return self

    def order(self, col, desc=False):
        self.desc = desc
        return self

    def limit(self, n):
        self.n = n
        return self

    def insert(self, row):
        self.row = row
        return self

    def execute(self):
        if self.db.fail:
            raise self.db.fail
        assert self.name == "customer_notes", "notes must not be written anywhere else"
        if self.row is not None:
            row = dict(self.row, id=next(self.db.ids), created_at="2026-12-13T10:00:00+00:00")
            self.db.rows.append(row)
            return types.SimpleNamespace(data=[row])
        hit = [r for r in self.db.rows if all(r[k] == v for k, v in self.filters.items())]
        hit.sort(key=lambda r: r["id"], reverse=self.desc)
        return types.SimpleNamespace(data=hit[: self.n])


class _Db:
    def __init__(self):
        self.rows, self.ids, self.fail = [], itertools.count(1), None

    def table(self, name):
        return _Query(self, name)


@pytest.fixture
def db(monkeypatch):
    fake = _Db()
    monkeypatch.setattr(customer_notes, "supabase", fake)
    owners = {11: 1, 21: 2}
    monkeypatch.setattr(ux.crud, "get_customer_by_id",
                        lambda cid, bid: {"id": cid, "phone": "263700000001"} if owners.get(cid) == bid else None)
    monkeypatch.setattr(ux.crud, "save_user_memory",
                        lambda *a, **k: pytest.fail("notes must not go through the bot's memory"))
    return fake


def test_a_saved_note_can_be_read_back(db):
    out = ux.add_agent_note(11, "  Prefers delivery after 5pm  ", user=OWNER_A)
    assert out["ok"] and out["note_count"] == 1
    got = ux.get_agent_notes(11, user=OWNER_A)
    assert got["count"] == 1
    assert got["notes"][0]["text"] == "Prefers delivery after 5pm"
    assert got["notes"][0]["agent"] == "agent-a"
    assert got["notes"][0]["timestamp"]


def test_latest_twenty_oldest_first(db):
    for i in range(25):
        ux.add_agent_note(11, f"note {i}", user=OWNER_A)
    texts = [n["text"] for n in ux.get_agent_notes(11, user=OWNER_A)["notes"]]
    assert texts == [f"note {i}" for i in range(5, 25)]


def test_another_business_can_neither_read_nor_write(db):
    ux.add_agent_note(11, "private", user=OWNER_A)
    for call in (lambda: ux.get_agent_notes(11, user=OWNER_B), lambda: ux.add_agent_note(11, "x", user=OWNER_B)):
        with pytest.raises(HTTPException) as err:
            call()
        assert err.value.status_code == 404
    assert [r["business_id"] for r in db.rows] == [1]
    assert customer_notes.list_notes(11, 2) == []


@pytest.mark.parametrize("text", ["   ", "x" * 501])
def test_bad_length_is_refused(db, text):
    with pytest.raises(HTTPException) as err:
        ux.add_agent_note(11, text, user=OWNER_A)
    assert err.value.status_code == 400 and not db.rows


def test_before_the_migration_saving_fails_honestly(db):
    db.fail = _Missing("relation does not exist")
    with pytest.raises(HTTPException) as err:
        ux.add_agent_note(11, "hello", user=OWNER_A)
    assert err.value.status_code == 503 and "not saved" in err.value.detail
    assert ux.get_agent_notes(11, user=OWNER_A)["notes"] == []


def test_other_database_errors_do_not_leak(db):
    db.fail = RuntimeError("secret connection string")
    for call in (lambda: ux.add_agent_note(11, "hello", user=OWNER_A), lambda: ux.get_agent_notes(11, user=OWNER_A)):
        with pytest.raises(HTTPException) as err:
            call()
        assert err.value.status_code == 500 and "secret" not in err.value.detail


def test_notes_are_in_the_account_deletion_backup():
    from services.account_deletion import _BACKUP_DATASETS
    assert _BACKUP_DATASETS["customer_notes"]["filter_field"] == "business_id"
