"""ENG-REQ-002 frontend half: static checks on static/attribution.js and where it is included."""
from __future__ import annotations

import glob
import os
import re

from fastapi.testclient import TestClient

from main import app, STATIC_DIR

client = TestClient(app)
JS_PATH = os.path.join(STATIC_DIR, "attribution.js")
TAG = '<script src="/static/attribution.js" defer></script>'

PUBLIC_PAGES = [
    "landing.html", "pricing.html", "features.html", "faq.html", "about.html", "contact.html",
    "solutions.html", "what-is-wazibot.html", "inventory-management.html", "signup.html",
    "whatsapp-ai.html", "whatsapp-business-automation.html", "whatsapp-customer-support.html",
    "whatsapp-marketing.html", "whatsapp-order-management.html",
] + [os.path.join("solutions", os.path.basename(p))
     for p in sorted(glob.glob(os.path.join(STATIC_DIR, "solutions", "*.html")))]

# Authenticated / private / customer-branded pages must never load the attribution snippet.
EXCLUDED_PAGES = [
    "dashboard.html", "inbox.html", "onboarding.html", "multidash.html", "store.html",
    "forgot-password.html", "reset-password.html", "verify-email.html", "maintenance.html",
    "marketplace.html",
]


def _read(rel):
    with open(os.path.join(STATIC_DIR, rel), encoding="utf-8") as fh:
        return fh.read()


def _js():
    with open(JS_PATH, encoding="utf-8") as fh:
        return fh.read()


def test_attribution_js_exists():
    assert os.path.isfile(JS_PATH)


def test_attribution_js_is_served_from_static_mount():
    r = client.get("/static/attribution.js")
    assert r.status_code == 200
    assert "wbGetAttribution" in r.text


def test_attribution_js_uses_no_cookies_or_network():
    src = _js().lower()
    assert "cookie" not in src
    assert "fetch(" not in src
    assert "xmlhttprequest" not in src
    assert "sendbeacon" not in src
    assert "websocket" not in src


def test_attribution_js_contract():
    src = _js()
    assert "window.wbGetAttribution" in src
    assert "'wb_attr'" in src
    assert "localStorage" in src
    assert "90 * 24 * 60 * 60 * 1000" in src            # 90-day expiry
    assert "/^[a-z0-9_-]{1,64}$/" in src                  # same UTM rule as the backend
    assert "'@'" in src and "\\d{9,}" in src              # personal-data guard


def test_signup_sends_attribution_and_clears_it():
    html = _read("signup.html")
    assert "wbGetAttribution" in html
    assert "payload.attribution" in html
    assert "removeItem('wb_attr')" in html
    assert html.count(TAG) == 1


def test_public_pages_include_snippet_once():
    for rel in PUBLIC_PAGES:
        html = _read(rel)
        assert html.count(TAG) == 1, rel
        # Included in <head>, before it closes.
        assert html.index(TAG) < html.index("</head>"), rel


def test_private_pages_do_not_include_snippet():
    for rel in EXCLUDED_PAGES:
        path = os.path.join(STATIC_DIR, rel)
        if not os.path.exists(path):
            continue
        assert "attribution.js" not in _read(rel), rel
    assert "attribution.js" not in _read("dashboard.html")


def test_no_admin_page_includes_snippet():
    for path in glob.glob(os.path.join(STATIC_DIR, "**", "*.html"), recursive=True):
        name = os.path.basename(path).lower()
        if re.search(r"admin|login", name):
            with open(path, encoding="utf-8") as fh:
                assert "attribution.js" not in fh.read(), name
