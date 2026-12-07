# Plan facts verification (for founder decision)

Date: 2026-12-07. Read-only check. No subscription, code or configuration was changed.

Sources compared:
- **Live page**: https://wazibothq.com/pricing (fetched 2026-12-07). It still shows the old testimonials and the "thousands of businesses" line, because Part A is local only and not deployed.
- **Public plan API**: https://wazibothq.com/billing/tiers (live JSON from `TIERS` in `backend/billing/stripe_service.py`).
- **Enforced**: what the server actually allows. Sources: `backend/core/plan_guard.py` (`PLAN_PRODUCT_LIMITS`, `PLAN_AI_REQUEST_LIMITS`, `require_plan`) and the routes that use it.
- **Dashboard**: `static/dashboard.html` and `static/dashboard.js`.
- **Stripe**: **not verifiable.** The price IDs come from environment variables I may not read, and I have no Stripe access. Only you can confirm the four live Price amounts in the Stripe dashboard.

## A. Facts for your confirmation

| # | Fact | Evidence | Confirm? |
|---|---|---|---|
| 1 | The Starter price is $4.99 a month or $48 a year, and the Growth price is $12 a month or $115 a year, in USD | Page, `/billing/tiers`, code | Check that Stripe charges these amounts |
| 2 | The trial is 30 days, needs no card, and gives full access | Code (`TRIAL_DAYS=30`). During an active trial the server applies PRO-level access with no limits | Yes / No |
| 3 | Core features are live in production: WhatsApp AI replies, orders, catalogue/inventory, CRM, live inbox, handoff, QR/wa.me links, dashboard, store page, shared or dedicated number | In code and on the site; production use not observed by me | Yes / exceptions |
| 4 | Bookings, multi-language, AI website and image understanding are Growth-only | `plan_guard` feature map | Yes / No |
| 5 | Official social profile URLs | None on the site | Send them |
| 6 | Current baseline: registrations, genuine businesses, weekly active, paying subscribers, MRR | Historical figures only | Send a dated snapshot |

## B. Conflicting subscription details

| Detail | Pricing page | Plan API (`TIERS`) | Server enforces | Dashboard shows | Stripe | Recommended correction | Change type |
|---|---|---|---|---|---|---|---|
| **Starter products** | Card says 20, table says **100** | 20 | **25** (`PLAN_PRODUCT_LIMITS`) | Product-limit message comes from the server | n/a | Pick one number. Simplest: **20**, which matches the card and API. Set enforcement to 20 and the table to 20. | Page text + one constant in `plan_guard.py` |
| **Starter AI messages** | Card says 200/day, table says **500/month** | 200/day | 200/day | Server message | n/a | Table → "200/day" | Page text only |
| **Growth AI messages** | "Unlimited AI conversations" | -1 (unlimited) | **1,000/day** | Server message | n/a | Either say "Up to 1,000 AI replies a day" or remove the cap. A cap protects your AI costs; I would keep it and change the page. | Page text (keep cap) or constant (remove cap) |
| **Free tier after trial** (products / AI) | Not shown | 5 products, 30 messages/day | **10 products, 50/day** | n/a | n/a | Decide whether a Free tier exists publicly. If not, keep it internal and only align the numbers. | Constant(s) |
| **After the trial ends** | FAQ: "account becomes read-only" | n/a | 24-hour grace, then restricted: Growth tools, handoff, reminders, conversations, inbox and campaigns are locked | Red banner: features locked and "your WhatsApp bot is no longer accepting new orders"; data kept | n/a | FAQ → "After a 24-hour grace period, your account is paused: your data is kept, but the bot stops taking new orders and most tools are locked until you choose a plan." | Page text only |
| **Starter broadcasts / campaigns** | Card and table: ✗ | `campaigns: false`, `broadcasts_per_month: 2` | **Allowed**: broadcast and campaign-send need Starter (`require_plan("STARTER")`). No monthly count was found being enforced. Scheduled campaigns need Growth. | Campaigns menu shown to Starter | n/a | Decide: **(a)** sell "2 broadcasts/month" on Starter and enforce the count, or **(b)** keep ✗ and change the two routes to Growth | (a) page + small code change; (b) code change |
| **Starter live inbox** | Card ✗, table ✓ | no field | **Allowed** (never gated) | Live Inbox shown | n/a | Card → ✓ | Page text only |
| **Starter human handoff** | Table ✗ | no field | **Allowed** (never gated) | Handoff shown | n/a | Table → ✓ (or gate it in code if you want it as an upgrade reason) | Page text (or code) |
| **Growth "Multiple staff members"** | ✓ / "Multiple" | `multi_agent: false` | **No staff or team feature found** | No staff screen | n/a | Remove from Growth card and table until it exists | Page text only |
| **Growth "Priority support"** | ✓ / "Priority" | `priority_support: false` | Not a software feature | n/a | n/a | Keep only if you will really answer Growth customers first; otherwise remove | Page text (your promise) |
| **Starter staff = 1** | Table: 1 | n/a | No staff feature | n/a | n/a | Remove the row until a staff feature exists | Page text only |
| **Enterprise** (white-label, API, SLA, dedicated infrastructure, account manager) | Listed | `multi_agent`, `api_access`, `priority_support` true | No enforcement or feature evidence | n/a | n/a | Replace with "Custom setup, volume pricing: talk to us" until delivered | Page text only |
| **Support level** (Trial/Starter "Community") | Table | n/a | No community forum found | n/a | n/a | "Email support" (hello@wazibothq.com) | Page text only |

Marketing will not use any row in section B publicly until you decide it. The marketing department only quotes prices (row A1), the 30-day trial (A2) and the core features (A3).
