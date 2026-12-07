# WaziBot product facts (single source of truth for marketing)

Owner: founder. Marketing agents cannot edit this file (enforced by a hook); they propose changes in `reports/compliance/fact-change-requests.md`.
Last full review: 2026-12-07, by Claude from the repository on branch `ui-enhancement` (not from the live site, Stripe or the database).

**Status key**
- `Verified (repo)`: present in application code and on the public site pages in the repo. Live production not checked.
- `Verified (founder)`: confirmed by the founder, with date.
- `Conflict`: sources disagree. Not usable publicly until the founder decides.
- `Unverified`: claimed somewhere, no evidence yet. Not usable publicly.
- `Historical`: true at a past date only. Never use as current.

**Founder action:** please read the `Public use: Yes` rows once and confirm they are live in production (reply "facts confirmed" or list exceptions). Until then, QA treats them as usable but flags launch-sensitive content.

## A. Company and links
| ID | Fact | Source | Verified | Status | Public use |
|---|---|---|---|---|---|
| A1 | Company name: WaziBot | site | 2026-12-07 | Verified (repo) | Yes |
| A2 | Founder: Tafadzwa Tapera | founder brief | 2026-12-07 | Verified (founder) | Yes |
| A3 | Website https://wazibothq.com (WaziBot does **not** own wazibot.com; never link to it) | founder | 2026-11-27 | Verified (founder) | Yes |
| A4 | Sign-up https://wazibothq.com/signup · Pricing https://wazibothq.com/pricing | static/ | 2026-12-07 | Verified (repo) | Yes |
| A5 | Contact email hello@wazibothq.com | static/pricing.html footer | 2026-12-07 | Verified (repo) | Yes |
| A6 | Official social profile URLs | none found in site pages | 2026-12-07 | Unverified | No: founder to supply |
| A7 | WaziBot started in Zimbabwe | static/faq.html | 2026-12-07 | Verified (repo) | Yes |
| A8 | "Today serves businesses across many countries" | static/faq.html | 2026-12-07 | Unverified (number of countries with genuine businesses unknown) | No |

## B. Positioning (approved descriptions)
| ID | Text | Public use |
|---|---|---|
| B1 | One line: "WaziBot is an AI employee for small businesses that sell and book on WhatsApp." | Yes |
| B2 | Short: "WaziBot answers your customers on WhatsApp, takes orders and bookings, and keeps your products, customers and sales in one dashboard." | Yes |
| B3 | Not a generic chatbot: it is connected to the business's own products, prices, orders, bookings and customer records. | Yes |

## C. Features (in code and on public site pages)
| ID | Capability | Evidence | Status | Public use |
|---|---|---|---|---|
| C1 | AI replies to customers on WhatsApp using the business's own products and prices | services/ai.py, whatsapp_service.py; features.html | Verified (repo) | Yes |
| C2 | Orders, cart and checkout through WhatsApp; order status tracking | workflows/order_lifecycle.py, crud/orders.py; features.html | Verified (repo) | Yes |
| C3 | Appointments and bookings | services/booking_service.py; features.html. **Growth plan feature** (plan_guard `bookings: GROWTH`) | Verified (repo) | Yes, say "on Growth" or "in the free trial" |
| C4 | Product catalogue and inventory/stock | crud/products.py, services/inventory.py | Verified (repo) | Yes |
| C5 | Customer records (CRM) and segments | crud/customers.py | Verified (repo) | Yes |
| C6 | Live inbox and human handoff | inbox.html, workflows/human_handoff.py | Verified (repo) | Yes (plan availability: see E-conflicts) |
| C7 | Broadcast campaigns | services/campaign_service.py | Verified (repo) | Yes, as Trial/Growth feature only |
| C8 | QR codes and wa.me links to start a WhatsApp order; referral QR | services/marketing_service.py | Verified (repo) | Yes |
| C9 | Dashboard and analytics | dashboard.html, crud/analytics.py | Verified (repo) | Yes ("advanced analytics" = Growth) |
| C10 | Business website generator / storefront page | services/site_generator.py, store.html. AI website = Growth (plan_guard) | Verified (repo) | Yes, public store page on all plans; AI website on Growth |
| C11 | Shared WhatsApp number (Trial, Starter) or own dedicated number (Growth) | pricing.html FAQ, stripe_service.py | Verified (repo) | Yes |
| C12 | Customer payment options businesses can offer: EcoCash, PayPal, bank transfer, BLIK, cash on delivery/pickup; subscriptions paid by card via Stripe | faq.html; code references | Verified (repo) | Yes, as "options you can offer"; availability depends on country |
| C13 | Multiple languages (generated websites; assistant conversation) | faq.html; translation_service.py. Multi-language = Growth (plan_guard) | Verified (repo) | Yes, without listing specific languages until the list is confirmed |
| C14 | Prices shown in USD with an approximate local-currency estimate | pricing.html FAQ; fx_rates.py | Verified (repo) | Yes |
| C15 | Image understanding (customer sends a photo) | plan_guard `image_understanding: GROWTH` | Unverified (release status) | No |
| C16 | Mobile app (Expo/React Native, separate repo) | founder memory note | Unverified (store release status unknown) | No |
| C17 | "Live and taking first order within minutes of signing up" | faq.html | Unverified (no measurement) | No; use "set up without a developer" |
| C18 | Enterprise: white-label, API access, SLA, dedicated infrastructure, account manager | pricing.html | Unverified | No |
| C19 | Multiple staff members on Growth | Founder decision 2026-12-07: not offered. Removed from pages and TIERS locally (not yet deployed) | Decided: not a feature | No (never claim) |
| C20 | Priority support on Growth | Founder decision 2026-12-07: not offered. All plans list email support (hello@wazibothq.com). Fixed locally, not yet deployed | Decided: not a feature | No (never claim) |

## D. Pricing and trial (code: backend/billing/stripe_service.py; page: static/pricing.html)
| ID | Fact | Status | Public use |
|---|---|---|---|
| D1 | Free trial 30 days, full access, no card required | Verified (repo): `TRIAL_DAYS = 30`, page | Yes |
| D2 | Starter $4.99/month or $48/year (USD) | Verified (repo); Stripe not checked | Yes |
| D3 | Growth $12/month or $115/year (USD) | Verified (repo); Stripe not checked | Yes |
| D4 | Enterprise: custom pricing, contact | Verified (repo) | Yes |
| D5 | Same USD prices in every region today | Verified (repo) | Yes ("prices in USD") |
| D6 | Cancel any time from Settings → Payments (pricing.html) | Verified (repo) | Yes |
| D7 | After trial: what happens | **Conflict**: FAQ says "account becomes read-only"; code has a Free tier (30 AI messages/day, 5 products, 50 contacts) and a restriction after a 24h grace period | No |
| D8 | Starter limits | Decided 2026-12-07: 25 products, 200 AI replies/day (both enforced). Pages and TIERS fixed locally, NOT YET DEPLOYED | No until the deploy is confirmed live (then Yes); until then say only "Starter $4.99/month" |
| D9 | Starter: live inbox and human handoff | Code never gates them; pages now show ✓ for Starter locally, NOT YET DEPLOYED | No until the deploy is confirmed live (then Yes) |
| D10 | Starter: broadcast campaigns | Decided 2026-12-07: advertise only what is enforced. Starter can send broadcasts and campaigns (plan_guard STARTER); scheduled campaigns need Growth; no monthly broadcast cap. Fixed locally, NOT YET DEPLOYED | No until the deploy is confirmed live (then Yes) |
| D11 | Trial broadcasts | page "✓"; code limit 5 per month during trial | Verified (repo) | Say "broadcast campaigns" without "unlimited" |
| D12 | "Introductory pricing, may be reviewed" notice | pricing.html | Verified (repo) | Do not use in promotion; no urgency claims |
| D13 | Growth AI messages | Decided 2026-12-07: "up to 1,000 AI replies a day" (enforced); never "unlimited". Fixed locally, NOT YET DEPLOYED | No until the deploy is confirmed live (then Yes) |
| D14 | Starter product limit | Decided 2026-12-07: 25 (enforced). Fixed locally, NOT YET DEPLOYED | No until the deploy is confirmed live (then Yes) |

## E. Statistics
| ID | Fact | Status | Public use |
|---|---|---|---|
| E1 | 30 registered businesses, 25 genuine, 5 internal test, 29 enabled, 30 orders, $545.59 processed order value (GMV), 0 paying subscribers | Historical (date of founder report, before 2026-11-29) | No, internal only. Founder may approve a specific, dated build-in-public number. |
| E2 | "Thousands of businesses" (pricing page) | False against E1 | Never. Removed from pricing page locally 2026-12-07 (ENG-REQ-001 Part A, not yet deployed) |
| E3 | Testimonials on pricing page (Tapera M., Amara K., Sarah P.) | Not genuine customer testimonials | Never. Removed locally 2026-12-07 (not yet deployed) |

## F. Approved / prohibited claims
**Approved:** "Try it free for 30 days, no card needed." · "Answers customer questions and takes orders on WhatsApp, even when you are busy." · "One place for products, orders, bookings and customers." · "Use WaziBot's shared number to start, or connect your own number on Growth." · "Built by a founder from Zimbabwe for small businesses everywhere." (A7 + A2)
**Prohibited:** guarantees of sales, revenue, uptime or reply times · "never miss a message/order" · "thousands of businesses" or any user count not in this file · any testimonial or case study without recorded permission · "replaces your staff" · "free forever" · claims about competitors without a dated source · any Conflict or Unverified row above.

## G. Customer objections (approved answers)
| Objection | Answer (uses facts) |
|---|---|
| "I already reply myself." | WaziBot handles the repeat questions and order taking so you step in only when needed (C1, C2, C6). |
| "Is it expensive?" | 30-day free trial, then from $4.99/month (D1, D2). |
| "Do I need a new number?" | No, start on the shared number; connect your own on Growth (C11). |
| "Can my customers pay?" | You choose the methods you accept, such as EcoCash, PayPal, bank transfer, BLIK or cash (C12). |
| "Is it complicated?" | No developer needed; guided onboarding (C17 wording rule applies). |

## H. Open founder decisions
1. Confirm the Yes rows are live (see top).
2. Decide D7–D10, D13–D14 and C19–C20 (one truth for the pricing page and code); full comparison of page, plan API, server enforcement and dashboard in `docs/ai-development/PLAN_FACTS_VERIFICATION.md` (2026-12-07).
3. Supply official social profile URLs (A6).
4. Supply a fresh dated baseline for E1.
