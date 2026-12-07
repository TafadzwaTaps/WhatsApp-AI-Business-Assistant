# ENG-REQ-001: Pricing page trust and accuracy fix (proposal)

Date: 2026-12-07 · Status: **Part A applied locally on 2026-12-07 (not committed, not deployed). Part B awaiting decisions.** · File: `static/pricing.html` only · Owner if approved: frontend-engineer, reviewed by qa-engineer.

## Problem
`static/pricing.html` makes claims that are not true today and contradicts itself and the billing code. With zero paying subscribers, it shows three five-star testimonials with specific results and says "Join thousands of businesses". Under consumer-protection and advertising rules in WaziBot's markets (for example the UK CMA/ASA rules on fake reviews, EU unfair-commercial-practices rules that apply in Poland, the South African Consumer Protection Act), fake or founder-written reviews presented as customer reviews are a serious risk. They also undermine every honest marketing effort that sends people to this page.

## Part A: remove false claims (no decision needed, recommended now)
| # | Line(s) | Now | Change to |
|---|---|---|---|
| A1 | 401–430 | "Trusted by businesses everywhere" heading + 3 testimonial cards (Tapera M., Amara K., Sarah P.) | Delete the block. Optional replacement with no claims: heading "Built in public by a small-business founder" and one line "WaziBot is new. We'd rather show you than tell you: try it free for 30 days." |
| A2 | 159, 211, 212 | `.testimonials` CSS | Leave in place (harmless) or remove only if A1's block is deleted; zero-risk either way |
| A3 | 458 | "Join thousands of businesses already using WaziBot." | "Set up your WhatsApp assistant today." (rest of the line unchanged) |
| A4 | 463 | `© 2025 WaziBot` | `© 2026 WaziBot` (or the dynamic year used elsewhere on the site, if any) |

## Part B: make plan details match the code (needs your decision)
The billing code (`backend/billing/stripe_service.py` TIERS, `backend/core/plan_guard.py`) is what customers actually get. Proposal: the page follows the code, unless you tell me the code is wrong.

| # | Topic | Plan card | Comparison table | Code | Proposed page text |
|---|---|---|---|---|---|
| B1 | Starter AI messages | 200 AI messages/day (l.~286) | 500/month (l.383) | `messages_per_day: 200` | "200/day" in both |
| B2 | Starter products | Up to 20 (l.283) | 100 (l.384) | `products_limit: 20` | "20" in both |
| B3 | Starter live inbox | ✗ (l.290) | ✓ (l.386) | never gated (`live_inbox` free) | ✓ in both |
| B4 | Starter human handoff | not listed | ✗ (l.388) | never gated (`human_handoff` free) | ✓ in table, or decide to gate it in code (engineering change) |
| B5 | Starter broadcasts | ✗ (l.289) | ✗ (l.385) | TIERS `campaigns: False`, `broadcasts_per_month: 2`; plan_guard `broadcast: STARTER` | **Decide**: either "2 broadcasts/month" on Starter, or fix plan_guard to Growth |
| B6 | Growth "Multiple staff members" | ✓ (l.322) | "Multiple" (l.389) | `multi_agent: False` | **Decide**: remove from page, or confirm the feature exists through another path |
| B7 | Growth "Priority support" | ✓ (l.325) | "Priority" | `priority_support: False` | **Decide**: keep only if you will actually provide faster support; otherwise remove |
| B8 | Trial broadcasts | ✓ | ✓ | `broadcasts_per_month: 5` | "5 broadcasts" |
| B9 | After trial (FAQ, l.436) | "Account becomes read-only" | – | 24h grace then restricted; Free tier defined (30 AI msgs/day, 5 products) | **Decide** what customers see after trial, then make FAQ match |
| B10 | Enterprise: white-label, SLA guarantee, dedicated infrastructure, account manager | ✓ | ✓ | none in code | Keep only items you can deliver on request; consider "Custom setup: talk to us" |

## Risk
Static HTML text only (Part A; Part B unless you choose code changes). No API, route, schema, billing or Stripe change. `backend/tests/test_seo_favicon.py` already asserts solution pages contain no testimonials; pricing is not covered there.

## Tests
- Existing: run `backend/tests/test_seo_favicon.py` and `backend/tests/test_stage6_pricing.py`.
- New (small): assert `/pricing` contains no "testimonial" cards, no "thousands of businesses", and that Starter shows the same product and message limits as `TIERS["starter"]`.
- Manual: view `/pricing` on mobile and desktop, both themes.

## Rollback
Revert the single commit; static file only.

## Deploy
Not without your explicit approval.
