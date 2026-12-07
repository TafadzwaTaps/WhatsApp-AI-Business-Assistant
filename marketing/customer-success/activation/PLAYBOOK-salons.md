Agent: marketing-customer-success · Date: 2026-12-07 · Task: Activation playbook, beauty salons · Status: Draft
Sources: internal only (PRODUCT_FACTS.md, marketing/tools/mkt.py STAGES/HELP)

# Playbook: beauty salons

Funnel stages (mkt.py): Registered > Onboarding completed > Products added > WhatsApp configured > First customer conversation > First order/booking > Weekly active > Paying.

## What "activated" looks like
Services with prices are listed, the WhatsApp link is on their status and at reception, and a real client has booked an appointment through WhatsApp.

**Important:** bookings (C3) are available in the free trial and on Growth. Tell the salon this early so there is no surprise when choosing a plan.

## Setup checklist (Public use: Yes features only)
1. Finish guided onboarding.
2. Add services with prices (C4). Retail products (oils, treatments) can be added too.
3. Set up appointments and bookings, trial or Growth (C3).
4. Set payment options they accept, for example pay in salon. If you ask for a deposit, choose how customers can pay it (C12, country-dependent).
5. Get the WhatsApp link and QR (C8) on the shared number (C11).
6. Test from a personal phone: ask for a price, then book a slot (C1, C3). Test bookings are not activation evidence.
7. Use the live inbox for special requests (C6).
8. Optional: broadcast quiet-day reminders, trial or Growth (C7).

## Example starter list (example only)
Wash and blow-dry · Box braids · Gel manicure · Pedicure · Eyebrow shaping · Lash extensions

## First thing to share with their customers
"You can now see our prices and book with [Business] on WhatsApp. Tap the link or scan the QR at reception: [link]"

## Check-in drafts (founder sends personally, existing relationship)
**Day 2, no setup:** "Hi [Name], Tafadzwa from WaziBot. Thanks for joining. Want help adding your services and prices? Send me your price list and I'll show you the quickest way in. Whenever suits you."

**Day 7, no customer chats:** "Hi [Name], your services look great. Next step is getting clients to book on WhatsApp. Want a status post and a reception QR I've drafted for you? Happy to send them."

**5 days before trial end:** "Hi [Name], your free trial ends on [date]. Bookings are part of the Growth plan, so let's check together whether that fits your salon. Any questions, just reply."

## Common blockers and fixes
| Blocker | Fix |
|---|---|
| Prices vary by hair length | List a "from" price and let the inbox handle details (C6) |
| Clients still call | Put the WhatsApp link on status and reception QR (C8) |
| Unsure about plan for bookings | Explain C3 is trial or Growth (D3) |

Compliance: existing customer relationship; founder's own WhatsApp or Super Admin outreach page; stop if they ask.

## QA note (marketing-quality-compliance, 2026-12-07)
Passes: bookings (C3) disclosed early as trial/Growth; Growth price not misquoted; no limits or post-trial behaviour. "Pay in salon" is within C12 (cash on pickup). The trial-end message correctly avoids saying what happens after the trial (D7 Conflict). Channel: per `backend/routes/admin_outreach_routes.py` (docstring), the Super Admin outreach page's WhatsApp option is a wa.me link opened from the founder's own WhatsApp with the text pre-filled (not the Cloud API); email goes through the portal's support email. More than 10 sends is Level 3, founder approval.
Fixes applied 2026-12-07 by marketing-customer-success.
