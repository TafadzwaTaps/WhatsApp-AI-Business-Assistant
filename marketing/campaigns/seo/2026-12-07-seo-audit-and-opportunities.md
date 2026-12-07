Agent: marketing-seo · Date: 2026-12-07 · Task: Repo SEO audit, keyword evidence and 3 article briefs for campaign week 8-14 Dec 2026 · Status: Draft
Sources: repo (`static/*.html`, `static/solutions/*.html`, `backend/main.py` lines 323-397 and 500-520, `docs/ai-development/SEO_FAVICON_IMPROVEMENT_REPORT.md`), `marketing/PRODUCT_FACTS.md`, `marketing/TARGET_AUDIENCE.md`; 9 web searches listed in section 2 (all accessed 2026-12-07).

# SEO audit and opportunities, week of 8-14 Dec 2026

Scope note: repo only, branch `ui-enhancement`, uncommitted pricing-page changes included. The live site, Search Console and real Google results pages were **not** checked. No ranking, impression or traffic data exists in this file because none was supplied.

## 1. Technical and on-page audit (new findings only)

Already covered by `SEO_FAVICON_IMPROVEMENT_REPORT.md` and not repeated: favicons, canonicals, OG/Twitter, noindex on private pages, solution pages created, H1 fixes, `/static/*.html` internal link clean-up, JSON-LD price offers.

What is in good shape (repo): 21 sitemap URLs, all with matching routes and files; every public marketing page has a unique title, description, canonical and exactly one H1; robots.txt disallows private app areas and references the sitemap.

| # | Finding | Evidence (file) | Impact | Effort | Owner | Action |
|---|---|---|---|---|---|---|
| 1 | "Live in minutes" / "within minutes of signing up" appears on about, contact, faq (visible text and FAQPage JSON-LD), features, solutions hub, what-is-wazibot, whatsapp-ai, whatsapp-business-automation, whatsapp-customer-support, whatsapp-marketing, whatsapp-order-management, inventory-management, landing ("Live in minutes" badge). PRODUCT_FACTS C17 is Unverified, Public use: No. Google can show FAQ JSON-LD text as a snippet. | grep "in minutes" in `static/` | High (trust, and copy in structured data) | Low | Engineering, founder approves | ENG-REQ-SEO-1 |
| 2 | Inventory page meta/OG/JSON-LD description: "so customers never order something you don't actually have". An absolute claim of the kind the brand rules ban. | `static/inventory-management.html` lines 13, 16, 22, 30 | Medium | Low | Engineering | ENG-REQ-SEO-1 |
| 3 | Landing page has its **own** pricing block, separate from `/pricing`: Growth labelled "Most popular" (no evidence; E1 says 0 paying subscribers), Enterprise lists "SLA guarantee", "White-label option", "API access" (C18 Unverified), Starter shows "✗ Live inbox" (D9 Conflict), Growth shows "Unlimited AI auto-replies" ([[NEEDS FACT: is Growth AI reply volume unlimited in code?]]). `/pricing` also lists "SLA guarantee". ENG-REQ-001 Part B must cover landing too, or the two pages will disagree. | `static/landing.html` lines 975-1031; `static/pricing.html` lines 359, 405 | High (accuracy on the most-linked page) | Low | Founder decision, then engineering | ENG-REQ-SEO-1 (links to ENG-REQ-001 Part B) |
| 4 | "24/7" appears in landing hero badge, stats row and both JSON-LD descriptions, signup meta description, what-is-wazibot. Not in PRODUCT_FACTS. It reads close to an uptime promise. | `static/landing.html` 43, 61, 781, 799; `static/signup.html` 13, 16, 25 | Medium | Low | Founder decision | Decision D-2 below |
| 5 | Salon page and solutions hub promise "automatic reminders" and "double-booking protection". Code has reminder logic (`backend/services/booking_service.py`, 63 matches for "reminder") but PRODUCT_FACTS has no row for it, so marketing cannot reuse it. Page also does not say bookings are a Growth feature after the trial (C3 rule). | `static/solutions/beauty.html` 14, 146, 153; `static/solutions.html` 140 | Medium | Low | Founder (fact row), engineering (copy) | Fact-change request + ENG-REQ-SEO-1 |
| 6 | Landing hero says "connects to your WhatsApp Business account", but Trial and Starter use WaziBot's shared number (C11). Slightly misleading for the search intent "do I need the WhatsApp Business API". | `static/landing.html` 789 | Low | Low | Engineering | ENG-REQ-SEO-1 |
| 7 | Internal linking gaps. Landing footer links to /solutions but not to /whatsapp-order-management, /whatsapp-customer-support, /whatsapp-business-automation, /inventory-management or the three solution spokes. The order-management page does not link to /solutions/restaurants or /solutions/retail (its closest commercial pages). These pages have few internal links from the strongest page (home). | `static/landing.html` 1059-1068; `static/whatsapp-order-management.html` 157-167 | Medium | Low | Engineering | ENG-REQ-SEO-2 |
| 8 | Sitemap has `priority` and `changefreq` only, no `lastmod`. Google says it ignores priority/changefreq and uses lastmod when it is accurate. | `backend/main.py` 336-378 | Low | Low | Engineering | ENG-REQ-SEO-2 (optional part) |
| 9 | No place for articles. There is no blog or guides route, so the briefs in section 3 cannot be published without a small engineering change. | `backend/main.py` routes 500-520 (static page pattern) | High for content plan | Low-Med | Engineering, founder approves | ENG-REQ-SEO-3 |
| 10 | Titles of feature pages are short and generic ("WhatsApp Marketing \| WaziBot", "WhatsApp Customer Support \| WaziBot"). They do not mention small business or the use case searchers type (section 2). Low priority until Search Console shows impressions. | `static/whatsapp-*.html` line 12 | Low | Low | SEO (proposal later) | Revisit after 4 weeks of Search Console data |
| 11 | `/directory` is in the sitemap with `daily` and priority 0.8, and its description says "Discover real businesses". Whether it shows genuine, complete businesses (not test accounts) was not checked; thin or test listings hurt quality. | `backend/main.py` 355; `static/marketplace.html` 13 | Medium | Low (check) | Founder / engineering | Decision D-3 |

Search Console: no export supplied. Owner actions from the previous report (verify property, submit sitemap) remain open as far as this agent knows.

## 2. Keyword evidence

**Method and limits.** No autocomplete tool, People Also Ask box or volume tool was available. Evidence below is the make-up of the search results for each query: how many results are pages dedicated to that exact topic (vendor landing pages, guides, freelancer gigs). Many dedicated commercial pages suggest real demand and real competition; they do **not** give a volume. "Demand evidence" labels are judgements from that, not measurements. Competitor names appear here for research only and must not appear in public content without founder review.

| Theme | Query searched (2026-12-07) | What ranks (Confirmed from results) | Demand evidence | Competition (assumption) | WaziBot page today |
|---|---|---|---|---|---|
| WhatsApp ordering for restaurants | "WhatsApp ordering system for restaurants"; "WhatsApp chatbot for restaurant menu orders Africa" | 5+ Fiverr gigs selling custom builds, vendor pages (Infobip, uEngage, Trengo, TimelinesAI, SleekFlow, Verloop), Product Hunt listing; Africa query returns KFC South Africa WhatsApp ordering (CM.com case study, IOL 2021), a Kenyan restaurant chatbot (TechCabal), Swoop (TechPoint Africa, sponsored) | Medium | High from large vendors; gigs show owners pay for this | /solutions/restaurants |
| WhatsApp order management | "WhatsApp order management for small business"; "how to take orders on WhatsApp Business without losing track" | Guides from Zoko, Picky Assist, Kyte ("From WhatsApp to Payment: Organize the Flow Without Losing Orders"), Qiscus ("WhatsApp Order Management Breaks After the Order Is Placed"), Take.app, Slashdot category page, whatsappbusiness.com blog | Medium | Medium; many results are how-to guides, so an honest guide can compete | /whatsapp-order-management |
| WhatsApp appointment booking for salons | "WhatsApp appointment booking for salons"; "can WhatsApp Business app book appointments automatically" | Zoho Bookings, SleekFlow, AiSensy, Chatwoot, Spoki, Whatsform, n8n template, schedulingkit; question query returns Infobip, Kommo, Respond.io, Trengo, Interakt. Results agree the free Business app cannot book automatically | Medium | High | /solutions/beauty |
| AI assistant for small business on WhatsApp | "AI assistant for small business WhatsApp" | Meta's own "Business AI on WhatsApp for small businesses" (about.fb.com, May 2026, India launch) and "Meta Business Agent" page dominate; plus Replai (G2), Haptik, Kore.ai, freelancer gigs | Medium-high interest (platform launch) | Very high; Meta is now a direct alternative | /whatsapp-ai, /what-is-wazibot |
| WhatsApp business automation (small business) | "WhatsApp business automation small business" | Broad guides: ClickUp, Sprout Social, Respond.io, SleekFlow, Chatbase, 2chat ("What to Automate First (and What Not To)"), WATI PDF playbook, dev.to posts | High (many publishers target it) | Very high; generic head term | /whatsapp-business-automation |
| WhatsApp catalogue and stock | "WhatsApp catalogue stock inventory management small business" | WhatsApp's own "Introducing catalogs for small businesses" (2019), Zoho Commerce catalog docs, WATI and QuickReply catalog guides. Results note manual updates in the free app and that stock sync needs an integration | Low-medium for the stock angle (results answer "catalog" not "stock") | Medium | /inventory-management, /solutions/retail |

**What this suggests (assumption):**
1. Head terms ("WhatsApp business automation", "AI assistant") are dominated by large publishers and now by Meta itself. A new domain with no backlinks is unlikely to compete there soon.
2. Problem-shaped long-tail queries ("take orders on WhatsApp without losing track", "can WhatsApp Business book appointments automatically", "stock on WhatsApp catalogue") return how-to guides, which a small site can match with a more specific, honest answer.
3. Africa-specific restaurant results are press stories about large chains, not guides for small restaurants. A practical guide for small restaurants in WhatsApp-heavy markets is a gap (assumption; verify with Search Console once live).
4. Meta's Business AI (India launch, May 2026) is a strategic point for the founder, not an SEO tactic. Decision D-4.

**Source URLs (all accessed 2026-12-07):**
- https://www.infobip.com/whatsapp-orders · https://trengo.com/blog/whatsapp-order-system · https://timelines.ai/create-whatsapp-food-order-system · https://uengage.in/spotlight/whatsapp-ordering-for-restaurants · https://sleekflow.io/blog/whatsapp-business-restaurants · https://verloop.io/blog/whatsapp-business-restaurants/ · https://www.producthunt.com/products/cravin-food · https://fiverr.com/tunmise_dev/l-build-a-whatsapp-food-ordering-system-for-your-restaurant
- https://www.cm.com/en-za/about-cm/our-customers/kfc/ · https://iol.co.za/business-report/companies/2021-08-11-kfc-south-africa-launches-whatsapp-ordering-service/ · https://techcabal.com/?p=116182 · https://techpoint.africa/?p=357738
- https://www.zoko.io/post/whatsapp-order-management-guide · https://pickyassist.com/blog/whatsapp-order-management/ · https://www.kyteapp.com/post/from-whatsapp-to-payment · https://www.qiscus.com/en/blog/whatsapp-order-management/ · https://www.take.app/features/orders · https://slashdot.org/software/order-management/for-whatsapp/ · https://whatsappbusiness.com/blog/ecommerce-order-management/
- https://www.zoho.com/bookings/explore/whatsapp-appointment-booking.html · https://sleekflow.io/blog/whatsapp-for-beauty · https://m.aisensy.com/blog/whatsapp-for-spa-and-salons/ · https://www.chatwoot.com/industries/beauty-wellness · https://whatsform.com/blog/whatsapp-for-salons/ · https://n8n.io/workflows/8698-ai-powered-salon-appointment-booking-system-with-whatsapp-and-google-sheets/ · https://www.infobip.com/whatsapp-business/appointment-booking · https://www.kommo.com/blog/whatsapp-booking-automation/ · https://respond.io/blog/whatsapp-appointment-booking · https://trengo.com/blog/bookings-whatsapp-business
- https://about.fb.com/news/2026/05/introducing-business-ai-on-whatsapp-for-small-businesses-in-india/ · https://whatsappbusiness.com/resources/resource-library/meta-business-agent-whatsapp/ · https://www.g2.com/sellers/replai · https://www.haptik.ai/blog/ai-for-all-whatsapp-ai-agents
- https://clickup.com/blog/whatsapp-business-automation/ · https://sproutsocial.com/insights/whatsapp-marketing-for-small-business/ · https://respond.io/blog/whatsapp-automation · https://blog.2chat.co/whatsapp-automation-for-small-business/ · https://www.chatbase.co/blog/whatsapp-automation
- https://blog.whatsapp.com/introducing-catalogs-for-small-businesses · https://www.zoho.com/commerce/help/whatsapp-integration/whatsapp-catalog/ · https://www.wati.io/blog/whatsapp-catalog · https://www.quickreply.ai/blog/how-to-create-a-whatsapp-business-catalog

Vendor claims seen in results (for example "cuts no-shows by 60-80%", "20-30% delivery app commission") are unverified marketing claims and must not be reused.

## 3. Article briefs (draft for marketing-content)

All three depend on ENG-REQ-SEO-3 (a `/guides/` home) to be published. Until then they can be drafted. Rules for the writer: facts only from PRODUCT_FACTS `Public use: Yes` rows; no competitor names; no statistics from the vendor pages above; no "live in minutes" (C17); British English; no em dashes; CTA links to `/signup` (internal link, no UTM needed for organic).

### Brief 1. How to take WhatsApp orders without losing track (a guide for small businesses)
- Target query: "how to manage orders on WhatsApp" / "WhatsApp order management for small business". Demand evidence: medium.
- Search intent: informational with buying intent later. Reader takes orders in chats today.
- Proposed URL: `/guides/manage-whatsapp-orders`
- Title (under 60 chars): "How to Manage WhatsApp Orders Without Losing Track"
- Meta description: "A practical guide for small businesses that take orders on WhatsApp: what to record, how to track payment and status, and when to use a system."
- Outline:
  1. Why orders get lost in chat threads (scrolling, unpaid orders, who ordered what).
  2. Step 1, by hand: the five details to record for every order (items, quantity, customer, payment method, status).
  3. Step 2, simple tools: labels and a shared list in the free WhatsApp Business app (describe generally; no feature claims about Meta beyond what Meta documents).
  4. Step 3, when a system helps: signs you have outgrown manual tracking (described qualitatively, no order-count thresholds).
  5. How WaziBot does it: AI builds the order in the chat, order and status tracking in one dashboard, payment options you choose (C1, C2, C12 as "options you can offer").
  6. FAQ: Do I need a new number? (C11) Can customers pay in the chat? (C12) How much does it cost? (D1, D2)
- Internal links: /whatsapp-order-management, /solutions/restaurants, /solutions/retail, /inventory-management, /pricing, /signup.
- CTA: "Try WaziBot free for 30 days, no card needed." button to `/signup`.
- Needs: none beyond approved facts.

### Brief 2. Can the WhatsApp Business app book appointments automatically? (for salons and barbers)
- Target query: "WhatsApp appointment booking for salons" / "can WhatsApp Business book appointments automatically". Demand evidence: medium.
- Intent: question; results agree the free app needs manual replies, which is an honest opening.
- Proposed URL: `/guides/whatsapp-appointment-booking-salons`
- Title: "WhatsApp Appointment Booking for Salons: What Works"
- Meta description: "Can the WhatsApp Business app book appointments on its own? What the free app does, what it does not, and how salons and barbers automate bookings."
- Outline:
  1. The after-hours booking problem for salons and barbers (persona: appointment owner).
  2. What the free WhatsApp Business app can do (away messages, quick replies) and what it cannot (no automatic calendar). Cite Meta help pages only after the writer checks them; otherwise state it as general and qualitative.
  3. Options: manual replies, booking link, an AI assistant connected to your services and hours.
  4. How WaziBot handles bookings (C3: "on Growth, and in the free trial"). Reminders and double-booking protection: [[NEEDS FACT: booking reminders and double-booking check, public use?]].
  5. Checklist before you switch: services list, working hours, how customers pay (C12).
  6. FAQ: price (D1, D3, Growth required for bookings), own number (C11).
- Internal links: /solutions/beauty, /features, /whatsapp-customer-support, /pricing, /signup.
- CTA: "Test bookings free for 30 days." to `/signup`.

### Brief 3. Taking restaurant orders on WhatsApp: a practical setup guide
- Target query: "WhatsApp ordering system for restaurants". Demand evidence: medium. Angle: small independent restaurants and takeaways, not chains (results are chain press stories).
- Proposed URL: `/guides/whatsapp-ordering-restaurants`
- Title: "WhatsApp Ordering for Small Restaurants: Setup Guide"
- Meta description: "How small restaurants and takeaways can take orders on WhatsApp: menu questions, order details, payment and pickup or delivery, step by step."
- Outline:
  1. Why customers already message to order (busy cook-owner persona).
  2. What a good WhatsApp order flow needs: menu answers, confirming items, payment choice, pickup or delivery, status updates.
  3. Doing it manually vs with an assistant (honest pros and cons, no commission or savings statistics).
  4. Getting customers to message you: QR code and wa.me link on menus and packaging (C8).
  5. How WaziBot fits: menu and price answers from your own products (C1, B3), orders and status (C2), stock (C4), payment options you offer such as EcoCash, PayPal, bank transfer, BLIK or cash (C12, availability depends on country).
  6. FAQ: shared vs own number (C11), cost (D1, D2, D3), prices in USD with a local estimate (C14).
- Internal links: /solutions/restaurants, /whatsapp-order-management, /whatsapp-marketing (QR codes), /pricing, /signup.
- CTA: "Start your free 30-day trial." to `/signup`.

## 4. Backlink and directory ideas (legitimate, not started)
Listing requires sign-up and accepting terms, so the founder must do it. Candidates to research next week: SaaS review/listing sites with free vendor profiles, startup directories, Product Hunt launch (founder decision on timing), local chambers of commerce or SME associations in initial markets. No paid links, no link exchanges.

## 5. Decisions for the founder
- D-1. Approve ENG-REQ-SEO-1 (remove unverified claims: "live in minutes", "never order", "Most popular", Enterprise SLA/white-label/API on landing and pricing) together with ENG-REQ-001 Part B.
- D-2. Keep or drop "24/7"? If kept, add a PRODUCT_FACTS row with the exact wording allowed (for example "replies at any hour, subject to service availability").
- D-3. Is `/directory` showing genuine, complete businesses only? If not, set it to noindex or remove it from the sitemap until it is.
- D-4. Meta now offers its own Business AI for WhatsApp small businesses (India, May 2026). Positioning response belongs to marketing-research and the founder; SEO will not mention it publicly.
- D-5. Approve ENG-REQ-SEO-3 (`/guides/` section) so articles can go live.
- D-6. Add PRODUCT_FACTS rows for booking reminders and double-booking check if they are live.
