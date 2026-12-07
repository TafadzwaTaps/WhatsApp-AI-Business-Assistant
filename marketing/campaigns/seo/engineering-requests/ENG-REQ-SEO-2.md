Agent: marketing-seo · Date: 2026-12-07 · Task: Internal links to feature and solution pages; optional sitemap lastmod · Status: Draft (needs founder approval)
Sources: internal only (repo)

# ENG-REQ-SEO-2: Internal links and sitemap lastmod

## Problem
The home page (the page most likely to earn links) does not link to five of the topic pages that match search themes. The order-management page does not link to the two solution pages closest to its intent. The sitemap has no `lastmod`.

## Evidence
- `static/landing.html` 1059-1068: footer links to /what-is-wazibot, /features, /solutions, /whatsapp-ai, /whatsapp-marketing, /faq, /signup. Missing: /whatsapp-order-management, /whatsapp-customer-support, /whatsapp-business-automation, /inventory-management, /solutions/restaurants, /solutions/retail, /solutions/beauty.
- `static/whatsapp-order-management.html` 157-167: "Related" list links /solutions hub but not /solutions/restaurants or /solutions/retail.
- `backend/main.py` 336-378: `<priority>` and `<changefreq>` only. Google documents that it ignores these two and uses `<lastmod>` when accurate.

## Exact proposed change
Part A (HTML, required):
1. landing.html footer: add, in the existing link style, "Order management" → /whatsapp-order-management, "Customer support" → /whatsapp-customer-support, "Business automation" → /whatsapp-business-automation, "Inventory" → /inventory-management, "Restaurants" → /solutions/restaurants, "Retail" → /solutions/retail, "Salons" → /solutions/beauty.
2. whatsapp-order-management.html "Related": add `<a href="/solutions/restaurants">WhatsApp ordering for restaurants →</a><br/>` and `<a href="/solutions/retail">WhatsApp selling for retail shops →</a><br/>` using the same inline style as the existing links.

Part B (backend, optional): add an accurate `lastmod` per sitemap entry. Simplest backward-compatible approach: a 4th tuple value is risky for existing code/tests that unpack 3 values, so instead keep `_SITEMAP_PAGES` unchanged and derive lastmod from the served file's modification date, emitted as `<lastmod>YYYY-MM-DD</lastmod>`. Only do this if Render deploys preserve meaningful file mtimes; if not (every deploy resets them), skip Part B, because an inaccurate lastmod is worse than none.

## Files
Part A: `static/landing.html`, `static/whatsapp-order-management.html`. Part B: `backend/main.py` (sitemap function only).

## Risk
Part A: very low, links only; `test_seo_favicon.py` already checks internal links on public pages resolve, which these will. Part B: low, but check `test_seo_favicon.py` sitemap tests still pass and that lastmod values are real dates.

## How to verify
- `cd backend; python -m pytest -q`.
- Click each new link locally: 200.
- `/sitemap.xml` validates (XML parses; if Part B, each lastmod is a valid date).

## Rollback
Revert the commit.
