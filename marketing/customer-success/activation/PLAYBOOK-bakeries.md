Agent: marketing-customer-success · Date: 2026-12-07 · Task: Activation playbook, bakeries and cake shops · Status: Draft
Sources: internal only (PRODUCT_FACTS.md, marketing/tools/mkt.py STAGES/HELP)

# Playbook: bakeries and cake shops

Funnel stages (mkt.py): Registered > Onboarding completed > Products added > WhatsApp configured > First customer conversation > First order/booking > Weekly active > Paying.

## What "activated" looks like
Everyday items and cake options with prices are listed, the link is on status and the counter, and a real customer has ordered (for example a cake for collection) through WhatsApp.

## Setup checklist (Public use: Yes features only)
1. Finish guided onboarding.
2. Add products with prices and stock for daily items (C4).
3. Set collection/delivery details and the payment options they accept. If you ask for a deposit, choose how customers can pay it (C12, country-dependent).
4. Get the WhatsApp link and QR (C8) on the shared number (C11).
5. Test from a personal phone: "How much is a 2-tier cake?" then place a test order (C1, C2). Test orders are not activation evidence.
6. Use the live inbox for custom cake details (C6).
7. Optional: public store page (C10); broadcast "fresh today" or holiday messages, trial or Growth (C7). If they take pickup time slots, bookings are trial or Growth (C3).

## Example starter list (example only)
White loaf · Dozen rolls · Cupcakes (box of 6) · Birthday cake 20cm · Scones (pack of 4) · Custom cake (price on request)

## First thing to share with their customers
"Order fresh bread and cakes from [Business] on WhatsApp. Ask what's in today or order a cake ahead: [link]"

## Check-in drafts (founder sends personally, existing relationship)
**Day 2, no setup:** "Hi [Name], Tafadzwa from WaziBot. Thanks for signing up. Want help adding your bakes and prices? Start with what you sell most. I'm happy to walk you through it whenever suits."

**Day 7, no customer chats:** "Hi [Name], your products look lovely. Next step is telling customers they can order on WhatsApp. Shall I send a ready status post and a counter QR?"

**5 days before trial end:** "Hi [Name], your free trial ends on [date]. Happy to look at your orders together and help you choose the plan that fits your bakery. Any questions, just reply here."

## Common blockers and fixes
| Blocker | Fix |
|---|---|
| Custom cakes vary | List a "from" price; details in the inbox (C6) |
| Daily stock sells out | Update stock on daily items (C4) |
| Deposits | If you ask for a deposit, choose how customers can pay it (C12) |
| No chats yet | Status post + counter QR (C8) |

Compliance: existing customer relationship; founder's own WhatsApp or Super Admin outreach page; stop if they ask.

## QA note (marketing-quality-compliance, 2026-12-07)
Facts OK: only Yes rows used (C1-C12, C3 correctly framed as trial/Growth). Fix before use: "deposit by bank transfer or EcoCash" (step 3, blockers) must not imply a built-in deposit feature; say "if you ask for a deposit, choose how customers can pay it" (C12 lists payment options only). Channel: per `backend/routes/admin_outreach_routes.py` (docstring), the Super Admin outreach page's WhatsApp option is a wa.me link opened from the founder's own WhatsApp with the text pre-filled (not the Cloud API); email goes through the portal's support email. Sending to more than 10 businesses is Level 3, founder approval (week-plan Decision 1).
Fixes applied 2026-12-07 by marketing-customer-success.
