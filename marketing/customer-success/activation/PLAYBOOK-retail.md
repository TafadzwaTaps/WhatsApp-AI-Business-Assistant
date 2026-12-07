Agent: marketing-customer-success · Date: 2026-12-07 · Task: Activation playbook, retail and boutiques · Status: Draft
Sources: internal only (PRODUCT_FACTS.md, marketing/tools/mkt.py STAGES/HELP)

# Playbook: retail shops and boutiques

Funnel stages (mkt.py): Registered > Onboarding completed > Products added > WhatsApp configured > First customer conversation > First order/booking > Weekly active > Paying.

## What "activated" looks like
Best-selling products with prices and stock are in WaziBot, the WhatsApp link is in their bio/status and by the till, and a real customer has asked about a product and placed an order on WhatsApp.

## Setup checklist (Public use: Yes features only)
1. Finish guided onboarding.
2. Add products, prices and stock levels (C4).
3. Set delivery or collection details and payment options they accept (C12, country-dependent).
4. Get the WhatsApp link and QR (C8) on the shared number (C11).
5. Test from a personal phone: ask "do you have this in medium?" and place a test order (C1, C2). Test orders are not activation evidence.
6. Share the public store page link (C10).
7. Use the live inbox to step in on fit or custom questions (C6). Customer records build up as people order (C5).
8. Optional: broadcast new stock, trial or Growth (C7).

## Example starter list (example only)
Cotton T-shirt (S/M/L) · Denim jeans · Summer dress · Leather handbag · Sandals · Gift card

## First thing to share with their customers
"Browse and order from [Business] on WhatsApp. Ask about sizes, prices and stock on WhatsApp. Tap to chat: [link]"

## Check-in drafts (founder sends personally, existing relationship)
**Day 2, no setup:** "Hi [Name], Tafadzwa from WaziBot. Thanks for signing up. Want help adding your first products? Even five best-sellers is enough to start. I can walk you through it whenever suits you."

**Day 7, no customer chats:** "Hi [Name], your products are in. Next is letting customers know they can order on WhatsApp. Want a short post for your status or Instagram bio, plus a QR for the till? I can send both today."

**5 days before trial end:** "Hi [Name], your free trial ends on [date]. Happy to go through your chats and orders with you and help you pick the plan that fits, or answer any questions. Just reply here."

## Common blockers and fixes
| Blocker | Fix |
|---|---|
| Too many products | Start with top sellers (C4) |
| Stock changes daily | Update stock on the few lines that move fast (C4) |
| Customers already DM on Instagram | Put the WhatsApp link in the bio (C8) |
| No chats yet | Status post + till QR (C8) |

Compliance: existing customer relationship; founder's own WhatsApp or Super Admin outreach page; stop if they ask.

## QA note (marketing-quality-compliance, 2026-12-07)
Fix before use: the customer-facing line "Ask about sizes, prices and stock any time" reads as a 24/7 promise (the week plan bans "24/7"); use "Ask about sizes, prices and stock on WhatsApp". Step 7 "questions the AI should pass on" implies automatic topic routing; C6 supports inbox and handoff only, so say "use the live inbox to step in on fit or custom questions". Channel: per `backend/routes/admin_outreach_routes.py` (docstring), the Super Admin outreach page's WhatsApp option is a wa.me link opened from the founder's own WhatsApp with the text pre-filled (not the Cloud API); email goes through the portal's support email. More than 10 sends is Level 3, founder approval.
Fixes applied 2026-12-07 by marketing-customer-success.
