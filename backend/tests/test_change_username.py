"""POST /auth/change-username: the owner can change the name they sign in with, safely."""
from __future__ import annotations

import re
import threading
import time
import types

import pytest

import core.auth as auth
import routes.auth_routes as auth_routes
import routes.webhook_routes as webhook_routes
import services.usernames as usernames
from main import ConnectionManager
from test_security_containment import _Socket, _bearer, _queued, app_client, db  # noqa: F401  (fixtures)

PASSWORD = "Old-passphrase-4471"


def _like(pattern: str):
    """SQL LIKE with backslash escapes, ignoring case."""
    parts = re.findall(r"\\.|.", pattern, re.S)
    regex = "".join(re.escape(p[1]) if len(p) == 2 else {"%": ".*", "_": "."}.get(p, re.escape(p)) for p in parts)
    return re.compile(regex, re.I)


@pytest.fixture
def shops(db, monkeypatch):
    """The shared fake plus ilike() and neq(); businesses 7 ("shop") and 8 ("other") have a password."""
    table = db.table

    def with_filters(name):
        query = table(name)
        query.neq = lambda column, value: (query.tests.append(lambda r: r.get(column) != value), query)[1]
        query.ilike = lambda column, value: (query.tests.append(
            lambda r: bool(_like(value).fullmatch(str(r.get(column) or "")))), query)[1]
        return query

    monkeypatch.setattr(db, "table", with_filters)
    hashed = auth.hash_password(PASSWORD)
    for row in db.rows("businesses"):
        row["owner_password"] = hashed
    monkeypatch.setattr(webhook_routes, "manager", ConnectionManager())
    return db


def _row(db, business_id=7):
    return next(r for r in db.rows("businesses") if r["id"] == business_id)


def _sign_in(client, username, password=PASSWORD):
    return client.post("/auth/login", json={"username": username, "password": password})


def _change(client, new_username, password=PASSWORD, headers=None):
    return client.post("/auth/change-username", headers=headers or _bearer("business", business_id=7),
                       json={"current_password": password, "new_username": new_username})


def test_the_name_changes_and_every_session_ends(app_client, shops):
    session = _sign_in(app_client, "shop").json()
    access = {"Authorization": "Bearer " + session["access_token"]}
    inbox = _Socket("a")
    webhook_routes.manager._conns[7] = [inbox]

    r = _change(app_client, "  New_Name ", headers=access)

    assert r.status_code == 200, r.text
    assert r.json()["username"] == "new_name" == _row(shops)["owner_username"]
    assert _row(shops)["password_changed_at"]
    assert app_client.get("/me", headers=access).status_code == 401
    assert app_client.post("/auth/refresh", json={"refresh_token": session["refresh_token"]}).status_code == 401
    assert inbox.closed == 4001
    assert _sign_in(app_client, "shop").status_code == 401
    assert _sign_in(app_client, "NEW_NAME").json()["business_id"] == 7
    event = _queued("username_changed")[0]
    assert event["business_id"] == 7 and event["metadata"]["previous_username"] == "shop"
    assert _row(shops, 8)["owner_username"] == "other" and not _row(shops, 8)["password_changed_at"]


def test_a_new_sign_in_after_the_change_can_be_renewed(app_client, shops):
    assert _change(app_client, "newname").status_code == 200
    session = _sign_in(app_client, "newname").json()
    assert app_client.post("/auth/refresh", json={"refresh_token": session["refresh_token"]}).status_code == 200


def test_a_session_never_moves_to_whoever_takes_the_old_name(app_client, shops):
    session = _sign_in(app_client, "shop").json()
    _row(shops)["owner_username"] = "renamed"                     # renamed, or deleted
    shops.rows("businesses").append({"id": 9, "name": "Newcomer", "owner_username": "shop",
                                     "is_active": True, "password_changed_at": None})
    r = app_client.post("/auth/refresh", json={"refresh_token": session["refresh_token"]})
    assert r.status_code == 401 and "access_token" not in r.json()


@pytest.mark.parametrize("new,password,reason", [
    ("newname", "wrong", "Current password is incorrect"),
    ("ab", PASSWORD, "At least 3"),
    ("a" * 51, PASSWORD, "At most 50"),
    ("two words", PASSWORD, "Only letters"),
    ("me@example.com", PASSWORD, "Only letters"),
    ("star*", PASSWORD, "Only letters"),
    ("ünicode", PASSWORD, "Only letters"),
    ("shop", PASSWORD, "different from current"),
    (" SHOP ", PASSWORD, "different from current"),
    ("Other", PASSWORD, usernames.TAKEN),
    (auth.SUPER_ADMIN_USERNAME.upper(), PASSWORD, usernames.TAKEN)])
def test_refused_changes_change_nothing(app_client, shops, new, password, reason):
    r = _change(app_client, new, password)
    assert r.status_code == 400 and reason in r.json()["detail"], r.text
    assert _row(shops)["owner_username"] == "shop" and not _row(shops)["password_changed_at"]
    assert not _queued("username_changed")


def test_an_owner_stored_with_capitals_can_move_to_lower_case(app_client, shops):
    _row(shops)["owner_username"] = "Corner_Cafe"
    assert _sign_in(app_client, "Corner_Cafe").status_code == 401     # why the repair matters
    assert _change(app_client, "corner_cafe").status_code == 200
    assert _sign_in(app_client, "Corner_Cafe").status_code == 200


def test_every_previous_name_is_recorded(app_client, shops):
    import services.security as sec
    current = "shop"
    for name in ("bbb", "ccc", "bbb"):
        sec._rate_store.clear()
        token = _sign_in(app_client, current).json()["access_token"]     # each change ends the session
        assert _change(app_client, name, headers={"Authorization": "Bearer " + token}).status_code == 200
        current = name
    assert sorted(e["metadata"]["previous_username"] for e in _queued("username_changed")) == ["bbb", "ccc", "shop"]


def test_sign_up_cannot_take_a_name_while_it_is_being_claimed(app_client, shops, monkeypatch):
    import crud
    import services.security as sec
    monkeypatch.setattr(auth_routes, "check_signup_abuse", lambda _r: None)
    monkeypatch.setattr(auth_routes, "check_signup_success_limit", lambda _r: None)
    answers = iter([None, {"id": 7, "owner_username": "wanted"}])     # free at first, taken at the write
    monkeypatch.setattr(crud, "get_business_by_username", lambda _u: next(answers))
    monkeypatch.setattr(crud, "create_business", lambda _p: pytest.fail("created a second business with this name"))
    sec._rate_store.clear()
    r = app_client.post("/auth/signup", json={"business_name": "Shop Two", "username": "wanted",
                                              "password": "purple-giraffe-lamp", "email": "two@example.com",
                                              "age_confirmed": True})
    assert r.status_code == 400 and "already taken" in r.json()["detail"], r.text


def test_a_name_stored_in_mixed_case_is_still_taken(app_client, shops):
    _row(shops, 8)["owner_username"] = "Corner_Cafe"
    assert _change(app_client, "corner_cafe").status_code == 400


def test_an_underscore_is_not_a_wildcard(app_client, shops):
    _row(shops, 8)["owner_username"] = "cornerxcafe"
    assert _change(app_client, "corner_cafe").status_code == 200


@pytest.mark.parametrize("headers", [
    {}, _bearer(), _bearer("business", business_id=7, impersonated_by="root")])
def test_only_the_owner_may_change_it(app_client, shops, headers):
    r = app_client.post("/auth/change-username", headers=headers,
                        json={"current_password": PASSWORD, "new_username": "newname"})
    assert r.status_code in (401, 403)
    assert _row(shops)["owner_username"] == "shop"


def test_a_client_cannot_name_another_business(app_client, shops):
    r = app_client.post("/auth/change-username", headers=_bearer("business", business_id=7),
                        json={"current_password": PASSWORD, "new_username": "newname", "business_id": 8})
    assert r.status_code == 200
    assert (_row(shops)["owner_username"], _row(shops, 8)["owner_username"]) == ("newname", "other")


@pytest.mark.parametrize("code,status,detail", [
    ("23505", 400, usernames.TAKEN), ("XX000", 500, "Internal server error. Please try again.")])
def test_a_failed_write_is_reported_without_database_detail(app_client, shops, code, status, detail):
    shops.fail, shops.code = {("businesses", "update")}, code
    r = _change(app_client, "newname")
    assert (r.status_code, r.json()["detail"]) == (status, detail)


def test_nothing_is_written_if_availability_cannot_be_checked(app_client, shops, monkeypatch):
    def broken(*_):
        raise RuntimeError("secret database detail")

    monkeypatch.setattr(usernames, "is_taken", broken)
    r = _change(app_client, "newname")
    assert r.status_code == 500 and "secret" not in r.text
    assert _row(shops)["owner_username"] == "shop"


def test_guessing_the_password_is_rate_limited(app_client, shops):
    codes = [_change(app_client, "newname", "wrong").status_code for _ in range(6)]
    assert codes == [400] * 5 + [429]


def test_two_businesses_cannot_both_take_one_name(app_client, shops, monkeypatch):
    real = usernames.is_taken

    def slow(*args):
        taken = real(*args)
        time.sleep(0.2)
        return taken

    monkeypatch.setattr(usernames, "is_taken", slow)
    outcomes = []

    def attempt(business_id):
        request = types.SimpleNamespace(headers={}, client=types.SimpleNamespace(host="93.184.216.34"),
                                        url=types.SimpleNamespace(path="/auth/change-username"), scope={})
        body = auth_routes.ChangeUsernameRequest(current_password=PASSWORD, new_username="wanted")
        try:
            auth_routes.change_username(body, request, {"role": "business", "business_id": business_id})
            outcomes.append("changed")
        except auth_routes.HTTPException as exc:
            outcomes.append(exc.detail)

    threads = [threading.Thread(target=attempt, args=(b,)) for b in (7, 8)]
    for thread in threads:
        thread.start()
    for thread in threads:
        thread.join(10)
    assert sorted(outcomes) == sorted(["changed", usernames.TAKEN])
    assert [r["owner_username"] for r in shops.rows("businesses")].count("wanted") == 1


@pytest.mark.parametrize("name,available", [
    ("free_name", True), ("shop", True), ("OTHER", False), ("two words", False),
    (auth.SUPER_ADMIN_USERNAME, False)])
def test_the_availability_check_agrees_with_the_change(app_client, shops, name, available):
    r = app_client.post("/me/check-username", headers=_bearer("business", business_id=7), json={"username": name})
    assert r.status_code == 200 and r.json()["available"] is available, r.text
