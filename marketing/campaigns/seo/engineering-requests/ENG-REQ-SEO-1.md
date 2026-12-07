Agent: marketing-seo · Date: 2026-12-07 · Task: Remove unverified claims from public page copy and structured data · Status: Draft (needs founder approval)
Sources: internal only (repo files listed below, `marketing/PRODUCT_FACTS.md`)

# ENG-REQ-SEO-1: Remove unverified claims from public pages

## Problem
Public marketing pages, including meta descriptions and FAQ JSON-LD that Google can show as snippets, contain claims that `PRODUCT_FACTS.md` marks Unverified or Conflict, or that read as guarantees.

## Evidence (repo, branch ui-enhancement, 2026-12-07)
| Claim | Where | Fact status |
|---|---|---|
| "Live in minutes" / "can be live in minutes" / "within minutes of signing up" | about.html 148; contact.html 135; faq.html 118 (FAQPage JSON-LD), 220, 225; features.html 202; solutions.html 159; what-is-wazibot.html 214, 236; whatsapp-ai.html 162, 179; whatsapp-business-automation.html 153, 170; whatsapp-customer-support.html 170; whatsapp-marketing.html 163; whatsapp-order-management.html 170; inventory-management.html 166; landing.html 880 ("Live in minutes" badge) | C17 Unverified, Public use: No |
| "so customers never order something you don't actually have" | inventory-management.html 13, 16, 22, 30 | Absolute claim; not in facts |
| Growth card "Most popular" | landing.html 995 | No evidence (E1) |
| Enterprise "SLA guarantee", "White-label option", "API access" | landing.html 1025-1027; pricing.html 359, 405 | C18 Unverified |
| Starter "✗ Live inbox & chat"; Growth "Unlimited AI auto-replies" | landing.html 987, 1002 | D9 Conflict; unlimited not in facts |
| "Automatic reminders", "double-booking protection"; no mention that bookings need Growth after the trial | solutions/beauty.html 14, 17, 26, 34, 146, 153; solutions.html 140 | Not in facts (code has reminder logic); C3 requires "on Growth" |
| "connects to your WhatsApp Business account" | landing.html 789 | Trial/Starter use shared number (C11) |

## Exact proposed change (text only, no layout/CSS/JS change)
1. Replace every "Live in minutes" / "can be live in minutes" with: "No developer needed. Set up from your dashboard." In FAQ answer (faq.html 118 JSON-LD and 220 visible, keep both identical): "You can set up without a developer: add your products, choose how customers pay, and connect to WhatsApp from your dashboard." Landing badge 880: "No developer needed".
2. inventory-management description (all 4 places, keep identical): "Keep your stock levels connected to your WhatsApp conversations, so your assistant offers what you actually have in stock."
3. landing.html 995: remove the "Most popular" tag element (or change text to "Full features"; founder choice).
4. Enterprise lists on landing and pricing: apply the same decision as ENG-REQ-001 Part B. Until decided, remove "SLA guarantee", "White-label option", "API access" lines, keep "Custom pricing, contact us".
5. Landing Starter/Growth lists: make them match whatever ENG-REQ-001 Part B decides for /pricing; replace "Unlimited AI auto-replies" with "AI auto-replies" unless the founder confirms unlimited.
6. beauty.html: after the founder adds a fact row for reminders and double-booking checks, keep or remove those lines accordingly; add to the "Getting started" paragraph (line 153): "Bookings are part of the Growth plan after the trial."
7. landing.html 789: "WaziBot connects to WhatsApp and handles customer enquiries, takes orders and sends promos. Start on our shared number; connect your own on Growth."

## Files
`static/about.html`, `contact.html`, `faq.html`, `features.html`, `solutions.html`, `what-is-wazibot.html`, `whatsapp-ai.html`, `whatsapp-business-automation.html`, `whatsapp-customer-support.html`, `whatsapp-marketing.html`, `whatsapp-order-management.html`, `inventory-management.html`, `landing.html`, `pricing.html`, `solutions/beauty.html`. Do **not** touch `maintenance.html` or `store.html`.

## Risk
Low. Text-only. A grep of `backend/tests` found no assertions on these phrases. `test_seo_favicon.py` checks titles/descriptions are unique and present; inventory description stays unique. The landing title/description tested by that file are unchanged. `pricing.html` has uncommitted ENG-REQ-001 edits: sequence this after them, same owner.

## How to verify
- `cd backend; python -m pytest -q` passes.
- `grep -ri "in minutes\|never order\|Most popular\|SLA guarantee" static/*.html static/solutions/` returns nothing (dashboard/internal pages excluded).
- faq.html JSON-LD still parses (Rich Results Test after deploy).
- Visual check of landing pricing block at 375/1440 px.

## Rollback
Revert the commit.
