Agent: marketing-creative · Date: 2026-12-07 · Task: Production BRIEF, carousel "Holiday hours message: copy, paste, pin" (7 slides) · Status: Draft

> **Founder decision 2026-12-07 (DEMO_POLICY.md):** isolated demo account and synthetic data only; any scannable QR is blurred or removed (Option B); no phone numbers, private chats, credentials, API keys or internal IDs on screen; confirm each shown feature works in production on filming day.
Sources: internal only (content/drafts/2026-12-09-MKT-20261209-IG-1.md and the date sources listed there, BRAND_GUIDELINES.md, PRODUCT_FACTS.md C8 D1 and section F line)

# BRIEF: MKT-20261209-IG-1 (Instagram carousel, 7 slides)

**This is a BRIEF. No slide files exist yet.** Copy is taken word for word from the Content draft; any copy change goes back to Content and QA.

## 1. Spec
- 7 slides, **1080×1350** (4:5), PNG or high-quality JPG, sRGB.
- Margins: 96 px left/right, 120 px top, 140 px bottom. Text never closer than 96 px to any edge (Instagram overlays dots and may crop the grid view to 3:4 at roughly 1080×1440 of a 9:16 frame; 4:5 shows almost in full. Assumption, verify current grid crop).
- Background `#0a0f0d` on all slides. Surface cards `#111a15` with 2 px `#1f3025` border, radius 28 px.
- Type: headings **Syne 700** (cover 88 px, slide headings 64 px), body **DM Sans 400/500** 40-44 px, line height 1.35, labels and placeholders **DM Mono** 34-36 px.
- Colours: text `#e8f5e9`, muted `#6b8f71`, brand green `#22c55e`, placeholder accent amber `#f59e0b` (used only for the [brackets] on slide 3).
- Contrast (calculated, approximate): `#e8f5e9`/`#0a0f0d` ≈17:1, `#22c55e`/`#0a0f0d` ≈8:1, `#f59e0b`/`#111a15` ≈8:1, `#6b8f71`/`#0a0f0d` ≈5:1. All pass WCAG AA at these sizes.
- Persistent elements: slide counter "n/7" DM Mono 28 px `#6b8f71` top-right (x 984 right-aligned, y 120); small logo icon `static/android-chrome-512x512.png` at 64 px, bottom-left (x 96, y 1146-1210) on slides 1 and 7 only. Do not redraw or recolour the icon.
- No product screens, no people, no flags (country names written out).

## 2. Slide layouts
| Slide | Layout | Copy (from draft) | Visual details |
|---|---|---|---|
| 1 (cover) | Heading block top-left at y 260; sub-line below; large decorative chat bubble outline bottom-right (2 px `#22c55e`, no fill), partially off-canvas | **Holiday hours message: copy, paste, pin** / A free template for your WhatsApp customers | Heading Syne 700 88 px, "copy, paste, pin" in `#22c55e`. Sub-line DM Sans 500 44 px `#6b8f71`. Icon bottom-left |
| 2 | Quote bubble centred (y 380-700), answer text below | "Are you open on the 25th?" / You will get this question. Answer it once, before anyone asks. | Bubble: `#111a15` fill, `#1f3025` border, left-pointing tail, text DM Sans 500 56 px `#e8f5e9`. Answer DM Sans 400 44 px; "Answer it once" in `#22c55e` |
| 3 (the template) | One large message card (x 96-984, y 220-1150) styled as a chat message, not a copy of WhatsApp's own UI | Hi from [Business]! / Our holiday hours: / Closed: [dates] / Last orders: [date, time] / Open again: [date] / Order ahead: [link] / Thank you for this year! | Card `#111a15`, border `#1f3025`. Labels ("Closed:", "Last orders:" etc.) DM Sans 500 42 px `#e8f5e9`. All [bracket] placeholders DM Mono 40 px `#f59e0b`. Small tag above card, DM Mono 28 px `#22c55e`: "COPY THIS". Use brand colours, not WhatsApp's green |
| 4 | Heading top; three rows, each a thin `#1f3025` divider line | **Dates to plan around** / Kenya: Jamhuri Day, Sat 12 Dec / South Africa: Day of Reconciliation, Wed 16 Dec / Zimbabwe: Unity Day, Tue 22 Dec | Country DM Sans 500 44 px `#e8f5e9`; holiday name DM Sans 400 40 px `#6b8f71`; date DM Mono 40 px `#22c55e`, right-aligned at x 984 |
| 5 | Two rows as slide 4, then a call-out card | **Poland:** last shopping day Wed 23 Dec. Most shops closed 24-27 Dec. / **Everywhere:** Christmas Day, Fri 25 Dec. / Set your last-orders date before these. | Same row style. Call-out card `#111a15` with 6 px `#22c55e` left bar, DM Sans 500 42 px |
| 6 | Heading top; numbered list, large numerals | **Where to put it** / 1. Your WhatsApp status / 2. Pinned in your customer group / 3. Your away message / 4. Your Instagram bio | Numerals Syne 700 72 px `#22c55e`; items DM Sans 500 44 px. 64 px gap between items |
| 7 (CTA) | Centred block | Want orders to keep coming in before you close? / WaziBot: one place for products, orders, bookings and customers. / Free for 30 days, no card needed. Link in bio. | Question Syne 700 60 px. Line 2 DM Sans 400 42 px `#e8f5e9`. Line 3 in a pill: `#22c55e` fill, `#0a0f0d` DM Sans 600 40 px text (≈8:1). Icon bottom-left. **No QR on this slide** (see §3) |

## 3. Notes and decisions
- The draft suggests an optional QR thumbnail on slide 7. A real Demo store QR would be scannable and open the live demo number; a fake QR would mislead. **Recommend no QR.** If the founder wants one, use the real Demo store QR from Marketing Kit, labelled "Demo store", after deciding it may be public.
- Dates are reproduced exactly as in the draft. QA should confirm the Poland line (draft notes press sources, statute text not checked) before design is finalised.
- Save prompt: slide 1 has no "save" text by design; the caption carries it.

## 4. Alt text (one per slide, for Instagram's accessibility field)
1. "Title slide: Holiday hours message: copy, paste, pin. A free template for your WhatsApp customers."
2. "A chat bubble asks: Are you open on the 25th? Text below: You will get this question. Answer it once, before anyone asks."
3. "Template message: Hi from [Business]! Our holiday hours: Closed: [dates]. Last orders: [date, time]. Open again: [date]. Order ahead: [link]. Thank you for this year!"
4. "Dates to plan around: Kenya, Jamhuri Day, Saturday 12 December. South Africa, Day of Reconciliation, Wednesday 16 December. Zimbabwe, Unity Day, Tuesday 22 December."
5. "Poland: last shopping day Wednesday 23 December, most shops closed 24 to 27 December. Everywhere: Christmas Day, Friday 25 December. Set your last-orders date before these."
6. "Where to put it: 1, your WhatsApp status. 2, pinned in your customer group. 3, your away message. 4, your Instagram bio."
7. "Want orders to keep coming in before you close? WaziBot: one place for products, orders, bookings and customers. Free for 30 days, no card needed. Link in bio."

## 5. QA visual checklist
- [ ] Copy matches the approved draft exactly; no em dashes.
- [ ] Only the listed hex colours and the four brand fonts used.
- [ ] Nothing within 96 px of an edge; counter consistent on all slides.
- [ ] Logo icon unaltered, ≤64 px.
