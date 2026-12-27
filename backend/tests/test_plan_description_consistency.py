"""ENG-REQ-001 Part B: plan descriptions (TIERS display values, email wording) match what
core/plan_guard.py actually enforces. Pure checks: no network, no database."""
import inspect

from billing.stripe_service import TIERS
from core.plan_guard import PLAN_AI_REQUEST_LIMITS, PLAN_PRODUCT_LIMITS
import services.email_service as email_service


def test_starter_product_limit_matches_enforcement():
    assert TIERS["starter"]["products_limit"] == PLAN_PRODUCT_LIMITS["STARTER"] == 25


def test_starter_ai_limit_matches_enforcement():
    assert TIERS["starter"]["messages_per_day"] == PLAN_AI_REQUEST_LIMITS["STARTER"]


def test_growth_ai_limit_matches_enforcement_and_is_not_unlimited():
    assert PLAN_AI_REQUEST_LIMITS["GROWTH"] == 1000
    assert TIERS["growth"]["messages_per_day"] == PLAN_AI_REQUEST_LIMITS["GROWTH"]
    assert TIERS["growth"]["messages_per_day"] != -1


def test_growth_offers_no_multi_staff_or_priority_support():
    assert TIERS["growth"]["multi_agent"] is False
    assert TIERS["growth"]["priority_support"] is False


def test_starter_has_no_unenforced_monthly_broadcast_cap():
    # /broadcast and /campaigns/send are STARTER-gated with no monthly counter.
    assert TIERS["starter"]["broadcasts_per_month"] == -1


def test_prices_unchanged():
    assert (TIERS["starter"]["price_monthly"], TIERS["starter"]["price_annual"]) == (6.99, 69)
    assert (TIERS["growth"]["price_monthly"], TIERS["growth"]["price_annual"]) == (15.99, 159)


def test_email_templates_make_no_unlimited_or_wrong_plan_claims():
    src = inspect.getsource(email_service).lower()
    assert "unlimited" not in src
    assert "read-only mode" not in src
    assert "ai replies are paused" not in src
    assert "$5.99" not in src
    assert "priority support" not in src
