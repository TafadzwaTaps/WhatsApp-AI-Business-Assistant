"""WhatsApp template draft checker: the rules, and POST /me/whatsapp/templates/check."""
import logging
import time

import pytest
from fastapi.testclient import TestClient

import core.auth as auth
import routes.wa_compliance_routes as wr
from services.wa_template_checker import DISCLAIMER, check_template

URL = "/me/whatsapp/templates/check"
UTILITY = {"category": "utility", "name": "order_ready_v1", "language": "en_US", "header": "Order update",
           "body": "Hello {{1}}, your order {{2}} is ready for collection today.", "footer": "Thank you",
           "buttons": [{"type": "quick_reply", "text": "Got it"}], "samples": ["Sam", "A100"]}
MARKETING = {"category": "marketing", "body": "Our new menu is here. Come and see what is cooking this week.",
             "footer": "Reply STOP to opt out"}
AUTH = {"category": "authentication", "body": "Your code is {{1}}. Do not share it.", "samples": ["123456"],
        "buttons": [{"type": "copy_code", "text": "Copy code"}]}


def _codes(base, **changes):
    return {f["code"] for f in check_template(**{**base, **changes})["findings"]}


@pytest.mark.parametrize("draft", [UTILITY, MARKETING, AUTH], ids=["utility", "marketing", "authentication"])
def test_clean_templates_have_no_findings(draft):
    out = check_template(**draft)
    assert out == {"result": "no_common_issues_found", "findings": [], "rules_date": "2026-12-19",
                   "disclaimer": DISCLAIMER}


def _b(kind, n=1, text="Go", **extra):
    return [{"type": kind, "text": text, **extra} for _ in range(n)]


def _body(text, *samples):
    return {"body": text, "samples": list(samples)}


# code, severity, failing change, passing change (both applied to the clean utility template)
CASES = [
    ("name_format", "error", {"name": "Order Ready"}, {"name": "a" * 512}),
    ("name_format", "error", {"name": "a" * 513}, {"name": None}),
    ("body_required", "error", _body("   "), _body("Your order is ready.")),
    ("body_length", "error", _body("word " * 204 + "tails"), _body("word " * 204 + "tail")),
    ("header_length", "error", {"header": "h" * 61}, {"header": "h" * 60}),
    ("header_variables", "error", {"header": "{{1}} and {{2}}"}, {"header": "Order {{1}}"}),
    ("footer_length", "error", {"footer": "f" * 61}, {"footer": "f" * 60}),
    ("footer_variables", "error", {"footer": "Bye {{1}}"}, {"footer": "Bye"}),
    ("button_text_length", "error", {"buttons": _b("quick_reply", text="x" * 41)},
     {"buttons": _b("quick_reply", text="x" * 40)}),
    ("button_counts", "error", {"buttons": _b("quick_reply", 11)}, {"buttons": _b("quick_reply", 10)}),
    ("button_counts", "error", {"buttons": _b("url", 3)}, {"buttons": _b("url", 2)}),
    ("button_counts", "error", {"buttons": _b("phone", 2)}, {"buttons": _b("phone")}),
    ("button_counts", "error", {"buttons": _b("copy_code", 2)}, {"buttons": _b("copy_code")}),
    ("button_grouping", "error", {"buttons": _b("quick_reply") + _b("url") + _b("quick_reply")},
     {"buttons": _b("url") + _b("quick_reply", 2) + _b("phone")}),
    ("url_variable", "error", {"buttons": _b("url", url="https://x.test/{{1}}/more")},
     {"buttons": _b("url", url="https://x.test/o/{{1}}")}),
    ("url_variable", "error", {"buttons": _b("url", url="https://x.test/{{1}}{{2}}")},
     {"buttons": _b("url", url="https://x.test/")}),
    ("url_variable", "error", {"buttons": _b("url", url="https://x.test/" + "a" * 1986)},
     {"buttons": _b("url", url="https://x.test/" + "a" * 1985)}),
    ("variable_syntax", "error", _body("Your order {{1} is ready now."), _body("Your order {{1}} is ready now.", "A1")),
    ("variable_syntax", "error", _body("Your order {{Order Id}} is ready now.", "A1"),
     _body("Your order {{order_id}} is ready now.", "A1")),
    ("variable_syntax", "error", _body("Order {{1}} for {{name}} is ready now.", "A1", "Sam"),
     _body("Order {{ref}} for {{name}} is ready now.", "A1", "Sam")),
    ("variable_sequence", "error", _body("Hello {{1}}, order {{3}} is ready now.", "Sam", "A1"),
     _body("Order {{2}} is ready for {{1}} now, {{1}}.", "A1", "Sam")),
    ("variable_at_edge", "error", _body("{{1}} your order is ready.", "Sam"),
     _body("Hi {{1}}, your order is ready.", "Sam")),
    ("variable_at_edge", "error", _body("Your order number is {{1}}", "A1"),
     _body("Your order number is {{1}}.", "A1")),
    ("sample_missing", "error", {"samples": ["Sam"]}, {"samples": ["Sam", "A100"]}),
    ("sample_missing", "error", {"samples": ["Sam", " "]}, _body("Your order is ready.")),
    ("sample_characters", "error", {"samples": ["Sam", "#100"]}, {"samples": ["Sam", "100"]}),
    ("adjacent_variables", "warning", _body("Your order for {{1}} {{2}} is ready to collect now.", "a", "b"),
     _body("Your order for {{1}} and {{2}} is ready to collect now.", "a", "b")),
    ("many_variables_for_length", "warning", _body("Order {{1}} at {{2}} now.", "a", "b"),
     _body("Your order {{1}} is at {{2}} now.", "a", "b")),
    ("unclear_content", "warning", _body("Hi {{1}}!", "Sam"), _body("Hi {{1}}, your table is booked.", "Sam")),
    ("unclear_content", "warning", _body("Hello there!"), _body("Hello, your table is booked.")),
    ("many_emoji", "warning", _body("Your order is ready " + "\U0001F389" * 6), _body("Your order is ready " + "\U0001F389" * 5)),
    ("utility_looks_promotional", "warning", _body("Your order is ready. Get 10% off next time."),
     _body("Your order is ready. Please collect it.")),
]


@pytest.mark.parametrize("code,severity,bad,good", CASES, ids=[f"{i}-{c[0]}" for i, c in enumerate(CASES)])
def test_each_rule_fails_and_passes(code, severity, bad, good):
    out = check_template(**{**UTILITY, **bad})
    assert out["result"] == ("likely_issues" if severity == "error" else "no_common_issues_found")
    hits = [f for f in out["findings"] if f["code"] == code]
    assert hits and all(f["severity"] == severity and f["field"] and f["message"] for f in hits)
    assert code not in _codes(UTILITY, **good)


@pytest.mark.parametrize("change", [
    _body("Your code is {{1}}. See www.example.com now.", "123456"),
    _body("Your code is {{1}}. Keep it safe \U0001F512.", "123456"),
    {"samples": ["1" * 16]},
    {"buttons": _b("url", url="https://x.test/")},
])
def test_authentication_content_rule(change):
    assert "auth_content" in _codes(AUTH, **change)
    assert "auth_content" not in _codes(AUTH, samples=["1" * 15])


def test_marketing_note_is_only_about_a_missing_opt_out():
    out = check_template(**{**MARKETING, "footer": None})
    assert [(f["code"], f["severity"]) for f in out["findings"]] == [("marketing_note", "warning")]
    assert "marketing_note" not in _codes(UTILITY)


def test_promotional_words_are_fine_in_marketing():
    assert _codes(MARKETING, body="Big sale this week: 20% off everything in store.") == set()


def test_non_english_skips_wording_checks_and_says_so():
    out = check_template("utility", "Oferta: free {{1}}", language="es", samples=["x"])
    assert {f["code"] for f in out["findings"]} == {"variable_at_edge"}
    assert out["disclaimer"].startswith(DISCLAIMER) and "English only" in out["disclaimer"]
    assert check_template("utility", "Your order is ready.", language="en-GB")["disclaimer"] == DISCLAIMER


@pytest.mark.parametrize("text", ["{{" * 2048, "{" * 4096, "a-" * 2048, "a." * 2048, "%" + " " * 4095, "{{1}}" * 800])
def test_hostile_input_is_fast(text):
    start = time.perf_counter()
    for category in ("utility", "authentication"):
        check_template(category, text, header=text[:500], samples=[text[:1024]] * 50,
                       buttons=_b("url", 20, url=text))
    assert time.perf_counter() - start < 3


# ── route ──────────────────────────────────────────────────────────────────────────────────────────
@pytest.fixture
def client(monkeypatch):
    import main
    monkeypatch.setattr(auth, "_get_current_password_changed_at", lambda b: None)
    monkeypatch.setattr(auth, "_lookup_auth_state", lambda b: None)
    return TestClient(main.app)


def _h(bid=1, role="business", **extra):
    return {"Authorization": "Bearer " + auth.create_access_token(
        {"sub": f"owner{bid}", "role": role, "business_id": bid, **extra})}


def test_route_returns_the_contract_shape(client):
    r = client.post(URL, headers=_h(), json=UTILITY)
    assert r.status_code == 200 and r.json() == check_template(**UTILITY)
    r = client.post(URL, headers=_h(), json={"category": "utility", "body": ""})
    assert r.status_code == 200 and r.json()["findings"][0]["code"] == "body_required"


def test_route_requires_a_business_login(client):
    assert client.post(URL, json=UTILITY).status_code == 401
    assert client.post(URL, headers=_h(role="staff"), json=UTILITY).status_code == 403


@pytest.mark.parametrize("change", [
    {"category": "other"}, {"body": None}, {"body": "x" * 4097}, {"name": "x" * 1025}, {"language": "x" * 21},
    {"header": "x" * 501}, {"footer": "x" * 501}, {"buttons": _b("quick_reply", 21)},
    {"buttons": _b("quick_reply", text="x" * 201)}, {"buttons": _b("url", url="x" * 4097)},
    {"buttons": _b("other")}, {"samples": ["x"] * 51}, {"samples": ["x" * 1025]},
])
def test_route_refuses_oversized_or_invalid_input(client, change):
    assert client.post(URL, headers=_h(), json={**UTILITY, **change}).status_code == 422


def test_route_is_rate_limited_per_business(client):
    for _ in range(60):
        assert client.post(URL, headers=_h(1), json=UTILITY).status_code == 200
    assert client.post(URL, headers=_h(1), json=UTILITY).status_code == 429
    assert client.post(URL, headers=_h(2), json=UTILITY).status_code == 200


def test_result_does_not_depend_on_the_business(client, monkeypatch):
    monkeypatch.setattr(wr, "rate_limit", lambda *a, **k: None)
    one = client.post(URL, headers=_h(1), json=UTILITY).json()
    two = client.post(URL, headers=_h(2), json={**UTILITY, "business_id": 1}).json()
    assert one == two


def test_template_text_is_never_logged(client, caplog):
    marker = "zzsecretmarker"
    draft = {"category": "utility", "body": f"{{{{1}}}} {marker}", "header": marker, "footer": marker,
             "name": marker, "samples": [marker], "buttons": _b("url", text=marker, url="https://x.test/" + marker)}
    with caplog.at_level(logging.DEBUG):
        r = client.post(URL, headers=_h(), json=draft)
        client.post(URL, headers=_h(), json={**draft, "body": marker * 400})
    assert r.status_code == 200 and marker not in r.text and marker not in caplog.text


def test_authentication_may_start_with_the_code():
    assert "variable_at_edge" not in _codes(AUTH, **_body("{{1}} is your verification code.", "123456"))


@pytest.mark.parametrize("buttons", [
    _b("url", text="", url="https://x.test/"), _b("url", url="not a url"), _b("phone", text=" "),
])
def test_incomplete_buttons(buttons):
    assert "button_incomplete" in _codes(UTILITY, buttons=buttons)


def test_header_variable_needs_a_sample():
    assert "sample_missing" in _codes(UTILITY, header="Hi {{1}}")
    assert "sample_missing" not in _codes(UTILITY, header="Hi {{1}}", header_sample="Sam")


def test_single_brace_and_polite_free():
    assert "variable_syntax" in _codes(UTILITY, **_body("Hi {1}, your order is ready."))
    assert "utility_looks_promotional" not in _codes(UTILITY, **_body("Your order is ready. Feel free to reply."))

