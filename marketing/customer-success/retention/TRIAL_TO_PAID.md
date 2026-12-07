Agent: marketing-customer-success · Date: 2026-12-07 · Task: Trial-to-paid and retention playbook · Status: Draft
Sources: internal only (PRODUCT_FACTS.md, marketing/tools/mkt.py STAGES/HELP)

# Trial to paid, and keeping paying customers

Stages covered (mkt.py): Weekly active > Paying. Trial is 30 days, full access, no card (D1).

## Last 7 days of trial: what to show
Founder-led, one short call or message thread, using the business's own dashboard (C9):
1. Their chats, orders or bookings so far (C1, C2, C3). Use only their real numbers; never compare with other businesses.
2. Their customer records built up during the trial (C5).
3. The live inbox and handoff, so they see they stay in control (C6).
4. Their link/QR and store page still in use (C8, C10).
5. Ask: "What would you miss if this stopped?" Their answer tells you which plan fits.

Do not describe what happens after the trial ends: D7 is a Conflict. Do not quote plan limits: D8 to D10 are under review. If asked, say: "I'll confirm and come back to you."

Internal note (not for customers): [[NEEDS FACT: post-trial behaviour and plan limits]]

## Starter or Growth
Prices (USD, D2/D3): Starter $4.99/month or $48/year; Growth $12/month or $115/year.

Growth-only features to check against what they used:
- Appointments and bookings (C3)
- AI website (C10; the public store page is on all plans)
- Multiple languages (C13)

Simple rule: if they used bookings, an AI website, or more than one language, Growth fits. Otherwise start with Starter. Also mention: shared number on Starter, own number on Growth (C11). Cancel any time from Settings > Payments (D6). No discounts or urgency (D12; offers need founder approval).

## Exit survey (businesses that do not convert)
1. What was the main reason you did not continue? (price / did not get customer chats / setup took too long / missing feature / other)
2. How far did you get? (added products / shared link / got chats / got orders or bookings)
3. What one thing would have made WaziBot worth paying for?
4. May we contact you again if we fix that? (yes / no)

Record answers pseudonymised in `customer-success/retention/` analyses; raw replies stay in `records/`.

## Retention check-ins for paying customers
- **Week 1 after paying:** "Thanks for staying with WaziBot. Anything not working how you expected?"
- **Monthly:** quick look at their chats/orders; offer help with one thing (new products, a status post, a broadcast if on Growth, C7).
- **Quarterly:** short feedback request. Testimonial or case-study request only with a separate written permission request explaining exact use (APPROVAL_POLICY Level 3).
- **Warning signs:** no chats for two weeks, products not updated, cancellation started. Reach out personally, ask why, log the reason.

Compliance: existing customer relationship; founder sends personally; stop if they ask.

## QA note (marketing-quality-compliance, 2026-12-07)
Passes: prices match D2/D3 (USD), D6 cancel line OK, Growth-only list matches C3/C10/C13, no discounts or urgency, testimonial requests gated by written permission, exit-survey Q4 records contact consent. Fix: the holding line in "Last 7 days" embeds the `[[NEEDS FACT]]` marker inside words the founder would say; the spoken line should be only "I'll confirm and come back to you" (keep the marker as a separate internal note). D7-D10 remain Conflict: founder decision needed before trial-end conversations (week-plan Decision 2).
Fixes applied 2026-12-07 by marketing-customer-success.
