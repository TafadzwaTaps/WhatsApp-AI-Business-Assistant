"""An open live inbox must close when its sign-in ends (review finding R4)."""
from __future__ import annotations

import asyncio

import pytest
from starlette.websockets import WebSocketDisconnect

import core.auth as auth
import crud
import routes.admin_routes as admin_routes
import routes.webhook_routes as webhook_routes
import services.account_deletion as account_deletion
import services.password_reset_service as password_reset
from main import ConnectionManager
from test_security_containment import _Socket, _admin, _bearer, app_client, db  # noqa: F401  (fixtures)

OLD, NEW = "Old-passphrase-4471", "New-passphrase-9023"


@pytest.fixture
def live(monkeypatch):
    manager = ConnectionManager()
    monkeypatch.setattr(webhook_routes, "manager", manager)
    monkeypatch.setattr(admin_routes, "log_admin_action", lambda **_: None)
    return manager


def _open(live):
    """One open inbox for the business being changed and one for another business."""
    mine, other = _Socket("a"), _Socket("b")
    live._conns.update({7: [mine], 8: [other]})
    return mine, other


def _only_mine_closed(live, mine, other):
    assert mine.closed == 4001 and live.count(7) == 0
    assert other.closed is None and live.count(8) == 1


def _owner():
    return _bearer("business", business_id=7)


def _fake_update(monkeypatch, db):
    def update(business_id, data):
        row = next(r for r in db.rows("businesses") if r["id"] == business_id)
        row.update(data.dict())
        return row

    monkeypatch.setattr(crud, "update_business", update)


# ── Every action that ends a sign-in closes the inbox at once ─────────────────

def test_changing_the_password_closes_the_live_inbox(app_client, db, live):
    db.rows("businesses")[0]["owner_password"] = auth.hash_password(OLD)
    mine, other = _open(live)
    auth._lookup_auth_state(7)                                          # remembered before the change
    r = app_client.post("/auth/change-password", headers=_owner(),
                        json={"current_password": OLD, "new_password": NEW})
    assert r.status_code == 200, r.text
    _only_mine_closed(live, mine, other)
    assert not webhook_routes._ws_session_current({"role": "business", "business_id": 7}, 7)


def test_a_refused_password_change_leaves_the_live_inbox_open(app_client, db, live):
    db.rows("businesses")[0]["owner_password"] = auth.hash_password(OLD)
    mine, _other = _open(live)
    r = app_client.post("/auth/change-password", headers=_owner(),
                        json={"current_password": "wrong", "new_password": NEW})
    assert r.status_code == 400
    assert mine.closed is None and live.count(7) == 1


def test_resetting_the_password_closes_the_live_inbox(app_client, db, live, monkeypatch):
    monkeypatch.setattr(password_reset, "validate_reset_token",
                        lambda _t: {"valid": True, "business_id": 7, "token_id": None})
    mine, other = _open(live)
    r = app_client.post("/auth/reset-password",
                        json={"token": "t" * 32, "new_password": NEW, "confirm_password": NEW})
    assert r.status_code == 200, r.text
    _only_mine_closed(live, mine, other)


def test_the_inbox_is_closed_after_the_reset_link_is_used_up_and_even_if_that_fails(db, live, monkeypatch):
    import anyio
    import services.containment as containment
    monkeypatch.setattr(password_reset, "validate_reset_token",
                        lambda _t: {"valid": True, "business_id": 7, "token_id": 1})
    db.rows("password_reset_tokens").append({"id": 1, "business_id": 7, "used_at": None})
    used_when_closed = []
    monkeypatch.setattr(containment, "close_live_sessions",
                        lambda _b: used_when_closed.append(db.rows("password_reset_tokens")[0]["used_at"]))
    assert anyio.run(anyio.to_thread.run_sync, password_reset.complete_password_reset, "t", NEW) == {"ok": True}
    assert used_when_closed[0]

    table = db.table

    def broken(name):
        if name == "password_reset_tokens":
            raise RuntimeError("could not mark the link")
        return table(name)

    monkeypatch.setattr(db, "table", broken)
    assert password_reset.complete_password_reset("t", NEW)["ok"] is False
    assert len(used_when_closed) == 2          # the password did change, so the inbox is still closed


def test_a_refused_reset_leaves_the_live_inbox_open(app_client, db, live, monkeypatch):
    monkeypatch.setattr(password_reset, "validate_reset_token", lambda _t: {"valid": False, "reason": "expired"})
    mine, _other = _open(live)
    r = app_client.post("/auth/reset-password",
                        json={"token": "t" * 32, "new_password": NEW, "confirm_password": NEW})
    assert r.status_code == 400
    assert mine.closed is None and live.count(7) == 1


@pytest.mark.parametrize("path,body", [
    ("/platform/businesses/7", {"is_active": False}),
    ("/admin/businesses/7", {"is_active": False}),
    ("/admin/businesses/7", {"is_active": "false"}),
    ("/admin/businesses/7", {"password_changed_at": "2030-01-01T00:00:00+00:00"})])
def test_an_edit_that_ends_the_sign_in_closes_the_live_inbox(app_client, db, live, monkeypatch, path, body):
    _fake_update(monkeypatch, db)
    mine, other = _open(live)
    r = app_client.patch(path, json=body, headers=_admin())
    assert r.status_code == 200, r.text
    _only_mine_closed(live, mine, other)


@pytest.mark.parametrize("path,body", [
    ("/platform/businesses/7", {"category": "food"}),
    ("/platform/businesses/7", {"is_active": True}),
    ("/admin/businesses/7", {"name": "New name"}),
    ("/admin/businesses/7", {"is_active": True})])
def test_other_edits_leave_the_live_inbox_open(app_client, db, live, monkeypatch, path, body):
    _fake_update(monkeypatch, db)
    mine, _other = _open(live)
    r = app_client.patch(path, json=body, headers=_admin())
    assert r.status_code == 200, r.text
    assert mine.closed is None and live.count(7) == 1


def test_deleting_a_business_closes_its_live_inbox(app_client, db, live, monkeypatch):
    monkeypatch.setattr(crud, "delete_business", lambda _b: {"id": 7, "name": "Shop"})
    mine, other = _open(live)
    r = app_client.delete("/admin/businesses/7", headers=_admin())
    assert r.status_code == 200, r.text
    _only_mine_closed(live, mine, other)


def _delete_own_account(app_client, monkeypatch, request_deletion):
    import routes.business_routes as business_routes
    monkeypatch.setattr(business_routes, "verify_password", lambda *_: True)
    monkeypatch.setattr(account_deletion, "request_deletion", request_deletion)
    return app_client.post("/me/delete-account", headers=_owner(),
                           json={"password": OLD, "confirm": "DELETE"})


def test_a_delete_that_finds_nothing_leaves_the_live_inbox_open(app_client, db, live, monkeypatch):
    monkeypatch.setattr(crud, "delete_business", lambda _b: None)
    mine, _other = _open(live)
    assert app_client.delete("/admin/businesses/7", headers=_admin()).status_code == 404
    assert mine.closed is None and live.count(7) == 1


def test_deleting_your_own_account_closes_the_live_inbox(app_client, db, live, monkeypatch):
    def deactivate(**_):
        db.rows("businesses")[0]["is_active"] = False
        return {"purge_after": "2030-01-01"}

    session = {"role": "business", "business_id": 7}
    mine, other = _open(live)
    assert webhook_routes._ws_session_current(session, 7)               # remembered as active
    r = _delete_own_account(app_client, monkeypatch, deactivate)
    assert r.status_code == 200, r.text
    _only_mine_closed(live, mine, other)
    assert not webhook_routes._ws_session_current(session, 7)           # so a reconnect is refused


def test_a_failed_account_deletion_leaves_the_live_inbox_open(app_client, db, live, monkeypatch):
    def fail(**_):
        raise RuntimeError("backup failed")

    mine, _other = _open(live)
    assert _delete_own_account(app_client, monkeypatch, fail).status_code == 500
    assert mine.closed is None and live.count(7) == 1


# ── A client that never pings ────────────────────────────────────────────────

class _SilentClient(_Socket):
    """Signs in and then only listens, until the connection is closed or the test ends it."""

    def __init__(self, token):
        super().__init__(token)
        self.gone = asyncio.Event()

    async def close(self, code=1000):
        self.closed = code
        self.gone.set()

    async def receive_text(self):
        await self.gone.wait()
        raise WebSocketDisconnect(self.closed or 1000)


def _silent_run(monkeypatch, during):
    """Open a silent client's inbox, run `during(socket)`, and return it once the handler has ended."""
    monkeypatch.setattr(webhook_routes, "_WS_RECHECK_SECONDS", 0.01)

    async def scenario():
        socket = _SilentClient(auth.create_access_token({"sub": "shop", "role": "business", "business_id": 7}))
        handler = asyncio.ensure_future(webhook_routes.websocket_chat(socket, 7))
        await asyncio.sleep(0.05)
        assert not handler.done() and socket.closed is None
        await during(socket)
        await asyncio.wait_for(handler, 2)
        await asyncio.sleep(0)
        assert asyncio.all_tasks() == {asyncio.current_task()}          # no watcher left behind
        return socket

    return asyncio.run(scenario())


def test_a_silent_client_is_closed_after_a_change_made_elsewhere(db, live, monkeypatch):
    monkeypatch.setattr(auth, "is_token_revoked", lambda _j: False)
    monkeypatch.setattr(auth, "_PWD_TS_CACHE_TTL", 0)

    async def deactivate_in_the_database(_socket):
        db.rows("businesses")[0]["is_active"] = False

    socket = _silent_run(monkeypatch, deactivate_in_the_database)
    assert socket.closed == 4001 and live.count(7) == 0


def test_a_silent_client_is_closed_after_logging_out(db, live, monkeypatch):
    revoked = set()
    monkeypatch.setattr(auth, "is_token_revoked", lambda jti: jti in revoked)

    async def log_out(socket):
        revoked.add(auth.decode_token(socket.token)["jti"])

    assert _silent_run(monkeypatch, log_out).closed == 4001


def test_a_current_session_stays_open_and_the_check_stops_with_it(db, live, monkeypatch):
    monkeypatch.setattr(auth, "is_token_revoked", lambda _j: False)

    async def leave(socket):
        await asyncio.sleep(0.05)
        assert socket.closed is None and live.count(7) == 1
        socket.gone.set()                                               # the client goes away

    socket = _silent_run(monkeypatch, leave)
    assert socket.closed is None and live.count(7) == 0


def test_nothing_more_is_sent_while_a_silent_client_is_being_closed(db, live, monkeypatch):
    monkeypatch.setattr(auth, "is_token_revoked", lambda _j: False)

    async def message_arrives_during_the_close(socket):
        close = socket.close

        async def slow_close(code=1000):
            await live.broadcast(7, {"event": "new_message"})
            await close(code)

        socket.close = slow_close
        monkeypatch.setattr(webhook_routes, "_ws_still_allowed", lambda *_: False)

    socket = _silent_run(monkeypatch, message_arrives_during_the_close)
    assert socket.closed == 4001 and not socket.sent


def test_the_periodic_check_does_not_block_the_event_loop(db, live, monkeypatch):
    import threading
    seen = []

    async def record_the_thread(_socket):
        loop_thread = threading.get_ident()

        def check(*_):
            seen.append(threading.get_ident() != loop_thread)
            return False

        monkeypatch.setattr(webhook_routes, "_ws_still_allowed", check)

    monkeypatch.setattr(auth, "is_token_revoked", lambda _j: False)
    _silent_run(monkeypatch, record_the_thread)
    assert seen == [True]


def test_a_failed_check_is_tried_again(db, live, monkeypatch):
    monkeypatch.setattr(auth, "is_token_revoked", lambda _j: False)
    calls = []

    async def break_the_check(_socket):
        def check(*_):
            calls.append(1)
            if len(calls) == 1:
                raise RuntimeError("lookup failed")
            return False

        monkeypatch.setattr(webhook_routes, "_ws_still_allowed", check)

    socket = _silent_run(monkeypatch, break_the_check)
    assert socket.closed == 4001 and len(calls) == 2
