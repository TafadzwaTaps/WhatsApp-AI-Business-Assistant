Agent: marketing-customer-success · Date: 2026-12-07 · Task: Activation playbook, barbershops · Status: Draft
Sources: internal only (PRODUCT_FACTS.md, marketing/tools/mkt.py STAGES/HELP)

# Playbook: barbershops

Funnel stages (mkt.py): Registered > Onboarding completed > Products added > WhatsApp configured > First customer conversation > First order/booking > Weekly active > Paying.

## What "activated" looks like
Cuts and prices are listed, the WhatsApp link/QR is on the mirror or door, and a real client has booked a slot through WhatsApp. Weekly active = bookings or chats most weeks.

**Important:** bookings (C3) are available in the free trial and on Growth. Say this early.

## Setup checklist (Public use: Yes features only)
1. Finish guided onboarding.
2. Add services and prices (C4); hair products for sale too if they stock them.
3. Set up appointments and bookings, trial or Growth (C3).
4. Set payment options they accept, such as cash in shop (C12, country-dependent).
5. Get the WhatsApp link and QR (C8) on the shared number (C11).
6. Test from a personal phone: "Any slot Saturday morning?" (C1, C3). Test bookings are not activation evidence.
7. Use the live inbox when a client wants a specific barber or custom cut (C6).

## Example starter list (example only)
Haircut · Skin fade · Beard trim · Haircut and beard · Kids cut · Line-up

## First thing to share with their customers
"Book ahead on WhatsApp for your next cut at [Business]. Tap the link or scan the QR by the mirror: [link]"

## Check-in drafts (founder sends personally, existing relationship)
**Day 2, no setup:** "Hi [Name], Tafadzwa from WaziBot. Thanks for signing up. Want help putting your cuts and prices in? Send me your price board photo and I'll guide you."

**Day 7, no customer chats:** "Hi [Name], your services are in. Next is getting clients to book on WhatsApp. I've got a short status post and a QR for the mirror ready if you'd like them."

**5 days before trial end:** "Hi [Name], your free trial ends on [date]. Bookings are part of Growth, so happy to look at your bookings together and help you decide. Any questions, just reply."

## Common blockers and fixes
| Blocker | Fix |
|---|---|
| Walk-in culture | Position WhatsApp as "book ahead on WhatsApp" (C1, C3) |
| Several barbers | Handle barber requests in the inbox (C6); do not promise multi-staff features (C19 is Conflict) |
| No chats yet | Mirror QR + status post (C8) |
| Plan question | Bookings are trial or Growth (C3, D3) |

Compliance: existing customer relationship; founder's own WhatsApp or Super Admin outreach page; stop if they ask.

## QA note (marketing-quality-compliance, 2026-12-07)
Fix before use: Day 2 "Takes a few minutes" is a setup-time claim (C17 Unverified); remove it. "Check the queue" (blockers) and "Skip the wait" (customer post) imply a live queue feature that is not in PRODUCT_FACTS; use "book ahead on WhatsApp". Good: C19 multi-staff correctly not promised. Channel: per `backend/routes/admin_outreach_routes.py` (docstring), the Super Admin outreach page's WhatsApp option is a wa.me link opened from the founder's own WhatsApp with the text pre-filled (not the Cloud API); email goes through the portal's support email. More than 10 sends is Level 3, founder approval.
Fixes applied 2026-12-07 by marketing-customer-success.
