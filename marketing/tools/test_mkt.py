"""Tests for marketing/tools/mkt.py. Run: python -m pytest marketing/tools -q"""
import datetime as dt
import os
import shutil
import sys

import pytest

sys.path.insert(0, os.path.dirname(__file__))
import mkt  # noqa: E402

FACTS = """| ID | Capability | Evidence | Status | Public use |
|---|---|---|---|---|
| C1 | AI replies | x | Verified (repo) | Yes |
| C2 | Orders | x | Verified (repo) | Yes |
| C19 | Multiple staff | x | Conflict | No |
| D1 | Trial 30 days | x | Verified | Yes |
"""

GOOD = """Agent: marketing-content · Date: 2026-12-08 · Task: t · Status: Draft

# MKT-20261208-IG-1: Orders while you cook
- Audience: restaurant owners
- Objective: registrations
- Platform / format: Instagram Reel
- Hook: An order comes in while you are frying chips.
- Verified capability (PRODUCT_FACTS IDs): C1, C2, D1
- CTA + UTM link: https://wazibothq.com/signup?utm_source=instagram&utm_medium=organic_social&utm_campaign=restaurant_orders_202612&utm_content=mkt-20261208-ig-1

## Copy
Your phone buzzes while the pan is hot. WaziBot answers and writes the order down. Try it free for 30 days.

## QA
"""


@pytest.fixture
def mk(tmp_path, monkeypatch):
    root = tmp_path
    m = root / "marketing"
    for d in ("content/drafts", "content/approved", "content/published", "content/rejected",
              "content/scheduled", "analytics", "customer-success/activation/records"):
        (m / d).mkdir(parents=True)
    (m / "PRODUCT_FACTS.md").write_text(FACTS, encoding="utf-8")
    (m / "content" / "QUEUE.md").write_text(
        "# Q\n\n| ID | Title | Channel | Planned date | Score | QA status | Founder | File |\n|---|---|---|---|---|---|---|---|\n"
        "| MKT-20261208-IG-1 | Orders | IG | 2026-12-08 | 86 | Approved |  | marketing/content/drafts/x.md |\n"
        "| MKT-20261208-IG-2 | Bad | IG | 2026-12-09 | 70 | Blocked pending verification |  | marketing/content/drafts/y.md |\n",
        encoding="utf-8")
    (m / "DECISIONS.md").write_text("| Date | Decision | By | Notes |\n|---|---|---|---|\n", encoding="utf-8")
    (m / "ACTION_LOG.md").write_text("| t |\n", encoding="utf-8")
    (m / "content" / "drafts" / "2026-12-08-MKT-20261208-IG-1.md").write_text(GOOD, encoding="utf-8")
    (m / "content" / "drafts" / "2026-12-09-MKT-20261208-IG-2.md").write_text(GOOD.replace("IG-1", "IG-2"), encoding="utf-8")
    monkeypatch.setattr(mkt, "ROOT", str(root))
    monkeypatch.setattr(mkt, "MKT", str(m))
    return m


# UTM
def test_build_utm_ok():
    u = mkt.build_utm("instagram", "organic_social", "restaurant_orders_202612", "MKT-20261208-IG-1")
    assert u == ("https://wazibothq.com/signup?utm_source=instagram&utm_medium=organic_social"
                 "&utm_campaign=restaurant_orders_202612&utm_content=mkt-20261208-ig-1")


@pytest.mark.parametrize("args", [
    ("Instagram", "organic_social", "x"),
    ("myspace", "organic_social", "x"),
    ("instagram", "banner", "x"),
    ("instagram", "organic_social", "has space"),
    ("email", "email", "jo@example.com"),
    ("email", "email", "call_0771234567"),
])
def test_build_utm_rejects(args):
    with pytest.raises(mkt.UTMError):
        mkt.build_utm(*args)


def test_partner_source_allowed():
    assert "utm_source=partner-harare-chamber" in mkt.build_utm("partner-harare-chamber", "referral", "launch_202612")


def test_check_url():
    assert mkt.check_url("https://wazibot.com/signup")  # wrong domain
    assert mkt.check_url("https://wazibothq.com/signup")  # no utm
    assert not mkt.check_url(mkt.build_utm("linkedin", "organic_social", "founder_202612"))
    assert not mkt.check_url("https://example.org/article")


# Lint
def test_lint_good(mk):
    e, w = mkt.lint_text(GOOD)
    assert e == [] and w == []


@pytest.mark.parametrize("bad,expect", [
    ("Join thousands of businesses.", "unsupported user count"),
    ("Never miss an order again.", "'never miss' claim"),
    ("Sales guaranteed.", "guarantee"),
    ("Our customers tripled sales.", "result claim"),
    ("Grow 40% more orders.", "percentage result claim"),
])
def test_lint_blocks_claims(mk, bad, expect):
    e, _ = mkt.lint_text(GOOD.replace("Try it free for 30 days.", bad))
    assert any(expect in x for x in e)


def test_lint_blocks_unapproved_fact_and_needs_fact(mk):
    e, _ = mkt.lint_text(GOOD.replace("C1, C2, D1", "C1, C19"))
    assert any("C19" in x for x in e)
    e, _ = mkt.lint_text(GOOD.replace("Try it", "[[NEEDS FACT: price]] Try it"))
    assert any("NEEDS FACT" in x for x in e)


def test_lint_warns_style(mk):
    _, w = mkt.lint_text(GOOD.replace("Try it free", "Unlock a seamless trial — free 🚀🔥"))
    assert any("unlock" in x for x in w) and any("em dash" in x for x in w) and any("emoji" in x for x in w)


def test_lint_wrong_domain_blocks(mk):
    e, _ = mkt.lint_text(GOOD.replace("wazibothq.com", "wazibot.com"))
    assert any("wazibot.com" in x for x in e)


def test_lint_missing_fields(mk):
    e, _ = mkt.lint_text("## Copy\nhello")
    assert any("Audience" in x for x in e)


# Queue
def test_approve_requires_founder(mk):
    with pytest.raises(SystemExit):
        mkt.cmd_decide("MKT-20261208-IG-1", "approve", "cmo", "")


def test_approve_moves_and_records(mk):
    mkt.cmd_decide("MKT-20261208-IG-1", "approve", "founder", "")
    assert (mk / "content" / "approved" / "2026-12-08-MKT-20261208-IG-1.md").exists()
    assert "| Approved |" in (mk / "content" / "QUEUE.md").read_text(encoding="utf-8")
    assert "Approved MKT-20261208-IG-1" in (mk / "DECISIONS.md").read_text(encoding="utf-8")


def test_blocked_item_cannot_be_approved(mk):
    with pytest.raises(SystemExit):
        mkt.cmd_decide("MKT-20261208-IG-2", "approve", "founder", "")


def test_publish_only_approved_and_no_duplicates(mk):
    with pytest.raises(SystemExit):
        mkt.cmd_published("MKT-20261208-IG-1", "")  # not approved yet
    mkt.cmd_decide("MKT-20261208-IG-1", "approve", "founder", "")
    mkt.cmd_published("MKT-20261208-IG-1", "https://instagram.com/p/x")
    assert (mk / "content" / "published" / "2026-12-08-MKT-20261208-IG-1.md").exists()
    with pytest.raises(SystemExit, match="duplicate"):
        mkt.cmd_published("MKT-20261208-IG-1", "")
    assert "MKT-20261208-IG-1" in (mk / "ACTION_LOG.md").read_text(encoding="utf-8")


def test_reject_needs_reason_via_cli(mk):
    with pytest.raises(SystemExit):
        mkt.main(["reject", "MKT-20261208-IG-2", "--by", "founder"])


# Activation
def test_activation_stages_and_excludes_tests():
    rows = [
        {"business_ref": "B1", "onboarding_done": "no", "is_test": "no"},
        {"business_ref": "B2", "onboarding_done": "yes", "products": "4", "whatsapp_configured": "yes", "is_test": "no",
         "trial_ends": str(dt.date(2026, 12, 10))},
        {"business_ref": "B3", "customer_convos_7d": "3", "customer_convos_30d": "9", "orders_or_bookings_30d": "2", "is_test": "no"},
        {"business_ref": "B4", "plan": "starter", "is_test": "no"},
        {"business_ref": "T1", "plan": "growth", "is_test": "yes"},
    ]
    r = mkt.analyse_activation(rows, today=dt.date(2026, 12, 7))
    assert r["genuine"] == 4 and r["excluded_test"] == 1
    assert r["funnel"]["Registered"] == 4 and r["funnel"]["Paying"] == 1 and r["funnel"]["Weekly active"] == 2
    stages = {i["ref"]: i["stage"] for i in r["priorities"]}
    assert stages == {"B1": "Registered", "B2": "WhatsApp configured", "B3": "Weekly active", "B4": "Paying"}
    assert r["priorities"][0]["ref"] == "B3" and r["priorities"][-1]["ref"] == "B4"


# Dashboard
def test_dashboard_shows_unavailable_not_zero(mk):
    (mk / "analytics" / "BASELINE.md").write_text(
        "| Metric | Value | As of | Source | By |\n|---|---|---|---|---|\n| Weekly active businesses | unavailable | | | |\n", encoding="utf-8")
    h = mkt.render_dashboard()
    assert "Weekly active businesses" in h and 'class="na">unavailable' in h
    assert "MKT-20261208-IG-1" in h


# Bulk approval
def test_bulk_approve_partial(mk, capsys):
    rc = mkt.main(["approve", "MKT-20261208-IG-1", "MKT-20261208-IG-2", "--by", "founder"])
    out = capsys.readouterr().out
    assert rc == 1 and "1 approved, 1 refused" in out
    assert (mk / "content" / "approved" / "2026-12-08-MKT-20261208-IG-1.md").exists()
    assert (mk / "content" / "drafts" / "2026-12-09-MKT-20261208-IG-2.md").exists()


# Scheduled-job guard
SUN = dt.datetime(2026, 12, 13, 17, 5)   # Sunday
FRI = dt.datetime(2026, 12, 11, 16, 5)   # Friday


def test_job_targets():
    assert mkt.job_target("weekly-content", SUN)[0] == "2026-W51"
    assert mkt.job_target("weekly-content", SUN + dt.timedelta(days=1))[0] == "2026-W51"   # late Monday
    assert mkt.job_target("weekly-content", SUN + dt.timedelta(days=3))[0] is None          # Wednesday: too late
    assert mkt.job_target("weekly-report", FRI)[0] == "2026-W50"
    assert mkt.job_target("weekly-report", FRI + dt.timedelta(days=1))[0] == "2026-W50"     # Saturday catch-up
    assert mkt.job_target("weekly-report", FRI + dt.timedelta(days=4))[0] == "2026-W50"     # Tuesday catch-up


def test_job_dedupe_lock_and_stop(mk):
    r = mkt.job_start("weekly-content", now=SUN)
    assert r["action"] == "run" and r["week"] == "2026-W51"
    # a second trigger while running is refused by the lock
    assert mkt.job_start("weekly-content", now=SUN + dt.timedelta(minutes=10))["action"] == "skip"
    mkt.job_finish("weekly-content", "2026-W51", "done", now=SUN + dt.timedelta(hours=1))
    # once done, the same week never runs twice
    r2 = mkt.job_start("weekly-content", now=SUN + dt.timedelta(hours=20))
    assert r2["action"] == "skip" and "already done" in r2["reason"]
    (mk / "STOP").write_text("", encoding="utf-8")
    assert "STOP" in mkt.job_start("weekly-report", now=FRI)["reason"]
    log = (mk / "automation" / "RUN_LOG.md").read_text(encoding="utf-8")
    assert "| started |" in log and "| done |" in log and "duplicate prevented" in log


def test_job_failed_run_can_retry_and_stale_lock(mk):
    assert mkt.job_start("weekly-report", now=FRI)["action"] == "run"
    mkt.job_finish("weekly-report", "2026-W50", "failed", "agent error", now=FRI)
    assert mkt.job_start("weekly-report", now=FRI + dt.timedelta(hours=1))["action"] == "run"
    # a crashed run leaves a lock; after 6h it is treated as failed and a new run may start
    later = FRI + dt.timedelta(hours=8)
    r = mkt.job_start("weekly-report", now=later)
    assert r["action"] == "run"
    assert "stale-lock" in (mk / "automation" / "RUN_LOG.md").read_text(encoding="utf-8")


def test_job_cli_exit_codes(mk):
    (mk / "STOP").write_text("", encoding="utf-8")
    assert mkt.main(["job", "start", "weekly-report"]) == 3


# Activation messages
def test_activation_messages_exclusions_and_limit():
    rows = [
        {"business_ref": "B1", "business_name": "Mama's Kitchen", "owner_first_name": "Rudo", "industry": "restaurant", "contact": "+263 77 123 4567", "is_test": "no"},
        {"business_ref": "B2", "business_name": "Mama's Kitchen 2", "industry": "restaurant", "contact": "0771234567", "is_test": "no"},  # same phone -> duplicate
        {"business_ref": "B3", "industry": "salon", "products": "3", "is_test": "no", "marketing_opt_out": "yes"},
        {"business_ref": "B4", "industry": "bakery", "products": "5", "whatsapp_configured": "yes", "is_test": "no",
         "trial_ends": "2026-12-10"},
        {"business_ref": "T1", "is_test": "yes"},
        {"business_ref": "P1", "plan": "growth", "is_test": "no"},
        {"business_ref": "D1", "duplicate_of": "B1", "is_test": "no"},
    ]
    r = mkt.prepare_activation_messages(rows, today=dt.date(2026, 12, 7))
    refs = [m["ref"] for m in r["messages"]]
    assert set(refs) == {"B1", "B4"} or set(refs) == {"B2", "B4"}
    assert r["excluded"]["opted_out"] == 1 and r["excluded"]["duplicate"] == 2 and r["excluded"]["paying"] == 1 and r["excluded"]["test"] == 1
    b4 = next(m for m in r["messages"] if m["ref"] == "B4")
    assert b4["segment"] == "WhatsApp configured" and "trial ends on 2026-12-10" in b4["message"]
    for m in r["messages"]:
        low = m["message"].lower()
        assert "guarantee" not in low and "unlimited" not in low and "—" not in m["message"]
        assert len(m["message"].split()) <= 85
    assert len(mkt.prepare_activation_messages(rows * 1, limit=1)["messages"]) == 1
