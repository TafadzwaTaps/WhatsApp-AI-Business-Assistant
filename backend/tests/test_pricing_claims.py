"""ENG-REQ-001 Part A: the public pricing page makes no unsupported social-proof claims.

WaziBot has no paying subscribers yet, so the page must not show customer testimonials
or user-count claims that are not true. Reads the static file only.
"""
import os
import re

PRICING = os.path.join(os.path.dirname(__file__), "..", "..", "static", "pricing.html")


def _html() -> str:
    with open(PRICING, encoding="utf-8") as f:
        return f.read()


def test_no_testimonial_cards_or_star_ratings():
    h = _html()
    assert 'class="tcard"' not in h and 'class="tquote"' not in h
    assert "★★★★★" not in h
    assert "aggregateRating" not in h
    for name in ("Tapera M.", "Amara K.", "Sarah P."):
        assert name not in h


def test_no_unsupported_user_count_or_result_claims():
    h = _html().lower()
    assert "thousands of businesses" not in h
    assert not re.search(r"\b\d[\d,]*\+?\s+businesses (already )?(use|using|trust)", h)
    assert "tripled" not in h and "40%" not in h


def test_value_cards_present_without_social_proof():
    h = _html()
    assert "What WaziBot does for your business" in h
    for heading in (
        "Answers customers on WhatsApp",
        "Takes orders and bookings",
        "Runs from one dashboard",
    ):
        assert f"<h3>{heading}</h3>" in h
    assert h.count('class="vcard"') == 3


def test_cta_and_trial_offer_still_present():
    h = _html()
    assert 'href="/signup" class="cta-big"' in h
    assert "30-day free trial" in h


# ── ENG-REQ-001 Part B + ENG-REQ-SEO-1: plan details match enforced facts ──
_STATIC = os.path.join(os.path.dirname(__file__), "..", "..", "static")
_PLAN_PAGES = ("pricing.html", "landing.html", "signup.html", "faq.html", "features.html")
_PUBLIC_PAGES = (
    "about.html", "contact.html", "faq.html", "features.html", "inventory-management.html",
    "landing.html", "pricing.html", "signup.html", "solutions.html", "what-is-wazibot.html",
    "whatsapp-ai.html", "whatsapp-business-automation.html", "whatsapp-customer-support.html",
    "whatsapp-marketing.html", "whatsapp-order-management.html",
    "solutions/beauty.html", "solutions/restaurants.html", "solutions/retail.html",
)


def _read(name: str) -> str:
    with open(os.path.join(_STATIC, name), encoding="utf-8") as f:
        return f.read()


def test_no_unverified_plan_claims_on_public_pages():
    for name in _PUBLIC_PAGES:
        low = _read(name).lower()
        assert "unlimited ai" not in low, name
        assert "multiple staff" not in low, name
        assert "priority support" not in low, name
        assert "most popular" not in low, name
        assert "live in minutes" not in low, name
        assert "sla guarantee" not in low, name
        assert "white-label" not in low, name


def test_growth_ai_cap_stated_and_starter_products_consistent():
    h = _html()
    assert "Up to 1,000 AI replies a day" in h
    assert "Up to 25 products" in h
    assert '<td class="t-lim">25</td>' in h
    assert "Up to 20 products" not in h and '<td class="t-lim">100</td>' not in h
    assert "Up to 25 products" in _read("landing.html")
    assert "Up to 20 products" not in _read("landing.html")
    assert "25 products" in _read("signup.html") and "20 products" not in _read("signup.html")


def test_trial_end_faq_is_neutral():
    h = _html()
    assert "becomes read-only" not in h
    assert "your products, customers and orders stay saved" in h
