"""A support session re-saving the unchanged WhatsApp number must not flip use_shared_number."""
import routes.business_routes as br

SUPPORT = {"business_id": 1, "role": "business", "impersonated_by": "root"}
OWNER = {"business_id": 1, "role": "business"}


def _save(monkeypatch, user):
    saved = []
    monkeypatch.setattr(br.crud, "get_business_by_id", lambda _: {"id": 1, "whatsapp_phone_id": "123"})
    monkeypatch.setattr(br.crud, "get_business_by_phone_id", lambda _: {"id": 1})
    monkeypatch.setattr(br.crud, "update_business", lambda bid, d: saved.append(d.dict()) or {"id": bid})
    br.update_me(br.BusinessUpdate(whatsapp_phone_id="123"), user=user)
    return saved[0]


def test_support_resave_leaves_the_flag_alone(monkeypatch):
    assert "use_shared_number" not in _save(monkeypatch, SUPPORT)


def test_owner_resave_of_the_same_number_still_clears_it(monkeypatch):
    assert _save(monkeypatch, OWNER)["use_shared_number"] is False
