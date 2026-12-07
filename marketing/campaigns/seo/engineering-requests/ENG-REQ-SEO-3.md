Agent: marketing-seo · Date: 2026-12-07 · Task: Add a /guides/ section so approved articles can be published · Status: Draft (needs founder approval)
Sources: internal only (repo)

# ENG-REQ-SEO-3: A /guides/ home for articles

## Problem
The SEO plan targets problem-shaped questions (for example "how to manage orders on WhatsApp") with practical guides. The site has no blog or guides route (`backend/main.py` has none), so approved articles have nowhere to live.

## Evidence
- `backend/main.py` 500-520: static marketing pages are served with one explicit route each via `_html("<file>.html")`; `/solutions/*` uses the same pattern with files in `static/solutions/`.
- Briefs in `marketing/campaigns/seo/2026-12-07-seo-audit-and-opportunities.md` section 3 propose three guide URLs.

## Exact proposed change
Follow the existing `/solutions` pattern exactly; no new framework, no CMS, no dependencies.
1. Create `static/guides/` and, per approved article, one HTML file built from the existing marketing-page template (same head block: title, description, canonical `https://wazibothq.com/guides/<slug>`, OG/Twitter, favicon links, Article + BreadcrumbList JSON-LD with no ratings; same nav, footer, theme script).
2. In `main.py`, beside the solutions routes, add one explicit route per article, for example:
   `@app.get("/guides/manage-whatsapp-orders")`
   `def guide_manage_orders_page(): return _html("guides/manage-whatsapp-orders.html")`
3. Add each URL to `_SITEMAP_PAGES` with priority "0.6", "monthly", only when the page file exists (the earlier report found sitemap URLs that 404ed; avoid repeating that).
4. Optional hub `/guides` listing the guides, added only once there are at least two.
5. Add the new pages to the owned-pages lists in `backend/tests/test_seo_favicon.py` so favicon, canonical, unique title and one-H1 checks cover them.

Article HTML content is supplied by marketing after QA and founder approval; engineering only places it.

## Files
`backend/main.py` (routes + sitemap list), new `static/guides/*.html`, `backend/tests/test_seo_favicon.py` (extend lists).

## Risk
Low. Additive routes on a new path prefix; no existing route changes. Ensure `/guides/...` does not collide with any existing route (none found by grep for "guides" in main.py). Content risk is handled by marketing QA.

## How to verify
- `cd backend; python -m pytest -q`.
- Each new URL returns 200, has one H1, canonical correct, is listed in `/sitemap.xml`.
- After deploy: URL Inspection in Search Console, request indexing.

## Rollback
Revert the commit; remove sitemap entries with it.
