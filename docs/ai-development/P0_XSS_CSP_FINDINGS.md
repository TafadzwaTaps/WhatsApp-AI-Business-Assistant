# P0 XSS / CSP findings

Scope: static/*.js and static/*.html (every innerHTML / handler interpolation reviewed), CSP section of backend/main.py.
Method: scripted scan of every `${...}` expression in templates that is not wrapped in escHtml/jsArg/safeUrl, then manual source verification of each hit. No production access.

## Findings

| # | Location | Class | Result |
|---|----------|-------|--------|
| 1 | dashboard.js `b.messages`, `b.requests`, `b.ai_requests_today/limit` (superadmin usage panels) | Potential (server numeric, no proof it is coerced) | Fixed: escHtml |
| 2 | dashboard.js `d/t.webhook_invalid_signature` and sibling security-history counters, `failed_attempts`, campaign/cohort counters, broadcast `sent/failed/total`, CRM `order_count`, `window_days` | Potential | Fixed: escHtml |
| 3 | dashboard.js raw `${x.id}` / `${x.business_id}` inside inline onclick/onchange/data attrs (business, risk flag, order, product, booking, kanban) | Potential (ids are SQL Integer; breakout only if server value is ever non-numeric) | Fixed: `_nid()` numeric coercion; `is_active` coerced with `!!` |
| 4 | dashboard.js `window.location.href = resp.url` (billing checkout) | Potential open-redirect / javascript: URL from server response | Fixed: safeUrl |
| 5 | inbox.js `ORDER-${order.id}` in banner innerHTML | Potential | Fixed: escHtml |
| 6 | admin_outreach.js `href=esc(whatsapp_link/email_link)` and raw `i.id` in onclick | Potential (esc does not stop javascript: scheme) | Fixed: https/mailto-only `safeLink`, numeric `nid` |
| 7 | Business currency symbol (dashboard.js ~444) | False positive | `getCurrencySymbol()` already strips `<>"'&\\``; store.js escapes via `esc()`; regression test added |
| 8 | Customer names, WhatsApp message text, product names, handoff reasons, booking notes, referral names, business name | False positive | All render through escHtml/textContent/jsArg (verified chat bubbles, CRM, conversation list, drawers, store.js) |
| 9 | store.js product/business fields | False positive | `esc()` escapes quotes; image URL restricted to http(s); logo uses DOM node |
| 10 | Remaining unescaped `${}` hits (ternary class names, plural suffixes, counters from client arithmetic, toast/confirm/textContent strings) | False positive | Not HTML sinks or client-computed |
| 11 | Enforced CSP `script-src 'self' 'unsafe-inline'` | Production-config / residual risk | Cannot be removed yet (see plan). Inline handlers are the only reason. |

No confirmed exploitable stored XSS was found: prior phases had already escaped all free-text customer/tenant fields. Items 1-6 are hardening of trusted-but-unverified server values (defence in depth).

## CSP
Already present in the enforced policy: object-src 'none', base-uri 'self', form-action 'self', frame-ancestors 'self'.
Added: `upgrade-insecure-requests` (skipped when Host is localhost/127.0.0.1 to keep http dev working).
Kept: enforced `script-src 'self' 'unsafe-inline'`. The strict Report-Only policy (`script-src 'self'; script-src-attr 'none'`, report-uri /csp-report, switch off with CSP_REPORT_ONLY=0) stays in place and drives the migration.

## Inline-handler migration plan (counts of `on*=` attributes, grep)
| File | Count |
|------|-------|
| dashboard.html | 349 |
| dashboard.js (templated markup) | 122 |
| inbox.html | 49 |
| onboarding.html | 11 |
| pricing.html | 10 |
| signup.html | 9 |
| multidash.html | 7 |
| admin_outreach.js | 6 |
| inbox.js | 6 |
| marketplace.html | 5 |
| landing.html | 2 |
| csp-actions.js | 1 (mechanism itself) |

Plus 1 inline `<script>` in most pages (3 in landing.html).
Stages: (1) static pages (landing, pricing, signup, marketplace, multidash, onboarding, ~44 handlers) to data-action via csp-actions.js, then move their inline scripts to external files; (2) inbox.html + inbox.js (55); (3) admin_outreach.js and dashboard.js templates (128), using `data-action` + `data-arg` with delegated listeners (args from `_nid`/jsArg-equivalent data attributes); (4) dashboard.html (349), section by section; (5) when /csp-report shows zero script/script-src-attr violations for a release cycle, drop `'unsafe-inline'` from script-src and promote the Report-Only policy. style-src 'unsafe-inline' (~1300 style attributes) is a separate later step.

## Tests
backend/tests/p0_xss_check.js run via backend/tests/test_p0_xss_js.py: hostile payloads (img onerror, script breakout, quote breakout, javascript:/data:/protocol-relative URLs) through dashboard/inbox/store escapers, `_nid`, `safeUrl`, `safeLink`, currency-symbol sanitiser, plus guards that fixed raw sinks are not reintroduced and CSP hardening directives are present.
