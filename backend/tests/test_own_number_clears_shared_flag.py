"""Saving a business's own WhatsApp number must clear use_shared_number (sign-up sets it to True)."""
import pytest
from fastapi import HTTPException

import routes.business_routes as br

USER = {"business_id": 1, "role": "business"}


def _save(monkeypatch, owner_of_number=None, **fields):
    saved = []
    monkeypatch.setattr(br.crud, "get_business_by_phone_id", lambda _: owner_of_number)
    monkeypatch.setattr(br.crud, "update_business", lambda bid, d: saved.append((bid, d.dict())) or {"id": bid})
    br.update_me(br.BusinessUpdate(**fields), user=USER)
    return saved


def test_saving_own_number_clears_the_flag(monkeypatch):
    [(bid, data)] = _save(monkeypatch, whatsapp_phone_id="123", whatsapp_token="EAAx")
    assert bid == 1 and data["use_shared_number"] is False


def test_other_settings_leave_the_flag_alone(monkeypatch):
    [(_, data)] = _save(monkeypatch, tagline="Fresh bread")
    assert "use_shared_number" not in data


def test_a_number_owned_by_another_business_changes_nothing(monkeypatch):
    with pytest.raises(HTTPException):
        _save(monkeypatch, owner_of_number={"id": 2}, whatsapp_phone_id="123")
