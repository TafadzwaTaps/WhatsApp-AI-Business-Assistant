Agent: marketing-customer-success · Date: 2026-12-07 · Task: Activation playbook, restaurants and takeaways · Status: Draft
Sources: internal only (PRODUCT_FACTS.md, marketing/tools/mkt.py STAGES/HELP)

# Playbook: restaurants and takeaways

Funnel stages (mkt.py): Registered > Onboarding completed > Products added > WhatsApp configured > First customer conversation > First order/booking > Weekly active > Paying.

## What "activated" looks like
Menu items with prices are in WaziBot, the WhatsApp link/QR is at the counter and on their status, and at least one real customer has placed an order through WhatsApp. Weekly active = orders or chats most weeks.

## Setup checklist (Public use: Yes features only)
1. Finish guided onboarding (stage: Onboarding completed).
2. Add menu items, prices and stock where it matters (C4).
3. Set delivery/pickup details and the payment options they accept (C12, country-dependent).
4. Get their WhatsApp link and QR (C8) on the shared number (C11).
5. Test: send a message from a personal phone and place a test order (C1, C2). Test orders are not activation evidence.
6. Check the live inbox to step in when needed (C6).
7. Optional: public store page (C10); broadcast campaigns, trial or Growth (C7).

## Example starter list (example only)
Chicken and chips · Beef burger · Veg wrap · Rice with stew · Soft drink 500ml · Family meal for 4

## First thing to share with their customers
"You can now order from [Business] on WhatsApp. Tap the link or scan the QR, see the menu and place your order. [link]"

## Check-in drafts (founder sends personally, existing relationship)
**Day 2, no setup:** "Hi [Name], Tafadzwa from WaziBot here. Saw you signed up, thank you. Want me to help add your menu? Send me a photo of it and I'll show you the quickest way to get it in. No rush."

**Day 7, no customer chats:** "Hi [Name], your menu looks good in WaziBot. The next step is getting customers to message you. Want a ready-made status post and a QR you can print for the counter? Happy to send both."

**5 days before trial end:** "Hi [Name], your free trial ends on [date]. Before then, want a quick look together at your orders and chats so far, and which plan would suit you? Any questions, just reply here."

## Common blockers and fixes
| Blocker | Fix |
|---|---|
| Menu too long to type | Start with the top 5 sellers; add the rest later (C4) |
| Unsure how customers pay | Pick the options they already accept (C12) |
| Link not shared | Send the status post text above and the QR (C8) |
| Worried AI gets orders wrong | Show the live inbox and handoff (C6) |

Compliance: existing customer relationship; founder's own WhatsApp or Super Admin outreach page; stop if they ask.

## QA note (marketing-quality-compliance, 2026-12-07)
Passes: claims limited to Yes rows; C7 broadcasts correctly framed as trial/Growth; test orders excluded from evidence; no limits or post-trial behaviour. Only send the Day 7 "your menu looks good" line if the menu really is set up. Channel: per `backend/routes/admin_outreach_routes.py` (docstring), the Super Admin outreach page's WhatsApp option is a wa.me link opened from the founder's own WhatsApp with the text pre-filled (not the Cloud API); email goes through the portal's support email. More than 10 sends is Level 3, founder approval (Decision 1).
Fixes applied 2026-12-07 by marketing-customer-success.
