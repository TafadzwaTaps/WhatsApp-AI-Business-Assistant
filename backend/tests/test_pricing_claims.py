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


def test_cta_and_trial_offer_still_present():
    h = _html()
    assert 'href="/signup" class="cta-big"' in h
    assert "30-day free trial" in h
