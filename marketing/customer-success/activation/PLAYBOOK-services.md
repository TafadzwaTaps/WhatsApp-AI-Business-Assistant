Agent: marketing-customer-success · Date: 2026-12-07 · Task: Activation playbook, service businesses · Status: Draft
Sources: internal only (PRODUCT_FACTS.md, marketing/tools/mkt.py STAGES/HELP)

# Playbook: service businesses (cleaners, repairs, tutors, photographers and similar)

Funnel stages (mkt.py): Registered > Onboarding completed > Products added > WhatsApp configured > First customer conversation > First order/booking > Weekly active > Paying.

## What "activated" looks like
Services and starting prices are listed, the link is on status, business cards or van, and a real customer has booked a job or appointment through WhatsApp.

**Important:** bookings (C3) are available in the free trial and on Growth. If the business mainly takes bookings, raise this early.

## Setup checklist (Public use: Yes features only)
1. Finish guided onboarding.
2. Add services with prices or "from" prices (C4).
3. Set up appointments and bookings, trial or Growth (C3). Simple fixed-price jobs can also be taken as orders (C2).
4. Set payment options they accept (C12, country-dependent).
5. Get the WhatsApp link and QR (C8) on the shared number (C11).
6. Test from a personal phone: "Can you come Thursday?" (C1, C3). Test bookings are not activation evidence.
7. Use the live inbox for quotes and site-visit questions (C6). Customer records help with repeat jobs (C5).
8. Optional: public store page (C10).

## Example starter list (example only)
Home deep clean (2-bed) · Phone screen repair (from) · 1-hour tutoring session · Portrait photo session · Call-out fee · Quote visit

## First thing to share with their customers
"Need [service]? Ask for prices and book with [Business] on WhatsApp: [link]"

## Check-in drafts (founder sends personally, existing relationship)
**Day 2, no setup:** "Hi [Name], Tafadzwa from WaziBot. Thanks for signing up. Want help listing your services and prices? Even two or three is enough to start. Happy to guide you when it suits."

**Day 7, no customer chats:** "Hi [Name], your services are set up. Next step is letting customers know they can book on WhatsApp. Want a short status post and a QR for your cards or van?"

**5 days before trial end:** "Hi [Name], your free trial ends on [date]. If bookings matter to you, they're on Growth. Happy to look at your chats together and help you choose. Just reply here."

## Common blockers and fixes
| Blocker | Fix |
|---|---|
| Every job is priced differently | "From" prices plus a quote visit item; details in inbox (C4, C6) |
| Customers find them by referral | Put the link on cards and invoices (C8) |
| Bookings vs orders unclear | Fixed jobs as orders (C2); time slots as bookings, trial or Growth (C3) |

Compliance: existing customer relationship; founder's own WhatsApp or Super Admin outreach page; stop if they ask.

## QA note (marketing-quality-compliance, 2026-12-07)
Fix before use: the customer-facing line "book with [Business] on WhatsApp, any time" reads as a 24/7 availability promise; drop "any time". Otherwise passes: C3 disclosed as trial/Growth, orders vs bookings explained accurately (C2/C3), no limits. Channel: per `backend/routes/admin_outreach_routes.py` (docstring), the Super Admin outreach page's WhatsApp option is a wa.me link opened from the founder's own WhatsApp with the text pre-filled (not the Cloud API); email goes through the portal's support email. More than 10 sends is Level 3, founder approval.
Fixes applied 2026-12-07 by marketing-customer-success.
