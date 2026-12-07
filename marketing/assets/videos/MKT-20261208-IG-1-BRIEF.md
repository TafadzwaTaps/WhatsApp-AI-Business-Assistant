Agent: marketing-creative · Date: 2026-12-07 · Task: Production BRIEF, Reel "Christmas cake orders, taken while you bake" (IG + TikTok reuse) · Status: Draft

> **Founder decision 2026-12-07 (DEMO_POLICY.md):** isolated demo account and synthetic data only; any scannable QR is blurred or removed (Option B); no phone numbers, private chats, credentials, API keys or internal IDs on screen; confirm each shown feature works in production on filming day.
Sources: internal only (content/drafts/2026-12-08-MKT-20261208-IG-1.md, strategy/weekly/2026-12-07-week-plan.md, BRAND_GUIDELINES.md, PRODUCT_FACTS.md C1 C2 C4 D1, static/dashboard.html section names)

# BRIEF: MKT-20261208-IG-1 (Reel) + reuse as MKT-20261209-TT-1 (TikTok)

**This is a BRIEF. No video, cover or graphic exists yet.** The founder records and edits from this brief.

## 1. Spec
| Item | Value |
|---|---|
| Format | Vertical video, Instagram Reel; same exported file reused on TikTok (MKT-20261209-TT-1) |
| Dimensions | 1080×1920 (9:16), 30 fps, H.264 MP4, AAC audio |
| Duration | 23 s (allowed 20-25 s) |
| Source footage | Phone screen recordings only: (a) "customer" phone in WhatsApp, (b) dashboard on a phone browser. No people on camera |
| Audio | Founder voice-over (script in draft). If no VO: text-only, and use only audio from the platform's in-app library that is cleared for business accounts, or none. Do not burn a music track into the file |
| Captions | Burned into the video for every spoken line (muted viewing). Do not rely on auto-captions |
| Persistent label | "Demo store" pill on screen for the whole video (see §3) |

## 2. Brand values
- Background/panels `#0a0f0d` · surface `#111a15` · border `#1f3025` · brand green `#22c55e` · text `#e8f5e9` · muted `#6b8f71`.
- Headline: **Syne 700**. Captions: **DM Sans 600**. Labels: **DM Mono 500** (DM Mono weights: check `static/fonts/syne-dm-mono.css`; use the regular if 500 is absent).
- Logo: existing `static/android-chrome-512x512.png` only, shown no larger than 200 px wide. Do not redraw, recolour or add effects. (No SVG master in the repo yet.)
- Contrast (calculated from hex, approximate): `#e8f5e9` on `#0a0f0d` ≈ 17:1; `#22c55e` on `#0a0f0d` ≈ 8:1; `#0a0f0d` on `#22c55e` ≈ 8:1. All pass WCAG AA.

## 3. Layout and safe zones (1080×1920)
Working values chosen to clear both Instagram Reels and TikTok overlays (Assumption, not checked against platform pages today; check current Meta and TikTok guidance before export).
- Keep all text and key UI inside **x 90-900, y 250-1340**. Nothing important in the top 250 px, the bottom 580 px (caption, username, audio line) or the right 180 px (like/comment/share rail).
- **Headline band:** y 260-500, left-aligned at x 90, Syne 700, 68 px, `#e8f5e9`, max 2 lines, on a `#0a0f0d` panel at 85% opacity with 24 px padding, 16 px radius. One key word may be `#22c55e`.
- **"Demo store" pill:** directly under the headline band, right-aligned, **x 690-900, y 510-560**: DM Mono 30 px, text `#22c55e`, fill `#111a15`, 2 px border `#1f3025`, radius 28 px.
- **Subtitle captions:** y 1180-1340, centred, DM Sans 600, 46 px, `#e8f5e9` on a `#0a0f0d` box at 80% opacity, max 2 lines, max ~32 characters per line.
- **Footage:** full-bleed. Punch in (scale 120-150%) so the message or order being discussed sits in the middle band y 580-1160.

## 4. Before recording (setup, shared with MKT-20261210-IG-1, same session Tue 8 Dec morning)
1. Founder confirms Decision 4 (C1, C2, C4 live). Record on production only so that the footage shows real behaviour.
2. Use the production **Demo store** account. [[NEEDS FACT: exact Demo store business name and WhatsApp display name, and confirmation it is a demo/test account, not a customer]]
3. Demo store products (Products section): add "Christmas cake" with a price and stock, plus 2-3 other bakery items (e.g. "Cupcakes, box of 6"). Prices in USD. No real business's prices.
4. Customer phone: founder's second phone. Rename the Demo store contact to the store's display name; enable Do Not Disturb; clear the status bar (no other notifications, full battery icon not required).
5. Dashboard: open on a phone browser so it records vertically. Go straight to **Orders** (do not open Overview, which shows Total Orders and Revenue cards that viewers could read as results).
6. Check whether checkout offers collection/pickup. [[NEEDS FACT: does the Demo store checkout show a collection/pickup option?]] If not, beat 3 becomes "they place the order" and the VO/caption line "for collection" must be removed (Content to update).
7. Afterwards: the order created is a test order. Founder marks or handles it per normal practice so it is never counted in metrics. Agents do not touch production data.

## 5. Storyboard (timed beats)
| # | Time | Source / what to do | Headline (band y 260-500) | Burned caption (y 1180-1340) | Blur |
|---|---|---|---|---|---|
| 1 | 0:00-0:02 | Customer phone, Demo store chat open. Send "Hi, how much is the Christmas cake?" Start the clip as the bubble lands | Christmas cake orders. Taken while you bake. ("bake" in `#22c55e`) | Christmas cake orders, taken while you bake. | Phone number in chat header if shown; profile photo if it is a real person |
| 2 | 0:02-0:07 | Same chat. The real AI reply with the price arrives. Punch in on the reply. Use the reply exactly as sent; if it is wrong or too long, re-record, never retype or fake it | Answers from your own prices | A customer asks the price on WhatsApp. WaziBot answers from the bakery's own price list. | Same as beat 1 |
| 3 | 0:07-0:13 | Customer continues through the actual cart/checkout flow in the chat (one order, Christmas cake, collection if available). Trim waiting gaps. If footage is sped up more than 2×, add a small DM Mono 26 px "Sped up" tag at x 90, y 1120 | Order taken in the chat | They want one for collection, so they order it right there in the chat. | Customer name, phone, any address typed in checkout |
| 4 | 0:13-0:18 | Phone browser, dashboard **Orders** section; the new order at the top. Light highlight: 4 px `#22c55e` outline around the row (added in edit) | Order lands in your dashboard | And the order is in the dashboard, ready when you've washed your hands. | Customer name and phone column; any other orders' names/numbers |
| 5 | 0:18-0:23 | End card on `#0a0f0d`: logo icon (≤200 px) centred at y ~600; line 1 Syne 700 60 px "Try it free for 30 days, no card needed."; line 2 DM Sans 600 44 px `#22c55e` "Link in bio"; line 3 DM Mono 32 px `#6b8f71` "wazibothq.com" | (none, end card text replaces it) | This is our Demo store. Try WaziBot free for 30 days, no card needed. Link in bio. | n/a |
Blur method: solid gaussian blur or a `#111a15` box; must be unreadable at full resolution. Check every frame, including transitions.

## 6. Cover / thumbnail concept
- 1080×1920 frame, with all content inside the centre **1080×1440** (profile-grid 3:4 crop, Assumption to verify) and ideally the centre 1080×1080.
- Background: still from beat 1, darkened 60% with `#0a0f0d`; the price-question bubble sharp in the centre (y ~900).
- Text at y 520-800: Syne 700, 84 px, `#e8f5e9`: "Christmas cake orders" / line 2 `#22c55e`: "taken while you bake".
- "Demo store" pill under the bubble. No faces, no stock photos, no cake stock imagery.
- TikTok: pick the same frame as cover; TikTok cover text optional, same wording.

## 7. TikTok reuse (MKT-20261209-TT-1)
Same exported file, unchanged: 1080×1920, captions burned in. The safe zone in §3 already clears TikTok's right rail and bottom caption area. Upload without TikTok's own text stickers over the burned captions. The TikTok-native first line lives in the TikTok caption (Content's job), not in the video.

## 8. Accessibility checklist
- [ ] Every spoken line captioned, in sync, max 2 lines.
- [ ] Each on-screen text held at least 1.5 s.
- [ ] Contrast per §2 on all overlays.
- [ ] No flashing transitions (no more than 3 flashes per second).
- [ ] Alt text (IG accessibility field): "Screen recording on WaziBot's Demo store: a customer asks the price of a Christmas cake on WhatsApp, gets an automatic reply with the price, orders in the chat, and the order appears in the WaziBot dashboard."
