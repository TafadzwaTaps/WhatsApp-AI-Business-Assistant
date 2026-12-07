Agent: marketing-creative · Date: 2026-12-07 · Task: Production BRIEF, Reel "Closed on Saturday? Your QR still takes the order." (IG + TikTok reuse) · Status: Draft (revised 2026-12-07 to match QA-corrected copy)

> **Founder decision 2026-12-07 (DEMO_POLICY.md):** isolated demo account and synthetic data only; any scannable QR is blurred or removed (Option B); no phone numbers, private chats, credentials, API keys or internal IDs on screen; confirm each shown feature works in production on filming day.
Sources: internal only (content/drafts/2026-12-10-MKT-20261210-IG-1.md and 2026-12-11-MKT-20261211-TT-1.md, both QA: Approved with corrections; strategy/weekly/2026-12-07-week-plan.md, BRAND_GUIDELINES.md, PRODUCT_FACTS.md C1 C2 C8 D1, static/dashboard.html "Marketing Kit" section)

# BRIEF: MKT-20261210-IG-1 (Reel) + reuse as MKT-20261211-TT-1 (TikTok)

**This is a BRIEF. No video, cover, printed QR card or graphic exists yet.**

**Revision 2026-12-07 (after QA):** the customer no longer scans a QR on the shop counter while the shop is shut. The customer scans **your QR** that they already have away from the shop (a printed menu or flyer at home; the same QR can also be shared in a WhatsApp status). Beat 2 text now matches the corrected copy exactly: headline "Scan your QR", caption "A customer scans your QR." Beat 1, props, cover and alt text updated to match. Everything else unchanged.

## 1. Spec
| Item | Value |
|---|---|
| Format | Vertical video, Instagram Reel; same exported file reused on TikTok (MKT-20261211-TT-1) |
| Dimensions | 1080×1920 (9:16), 30 fps, H.264 MP4, AAC audio |
| Duration | 22 s (allowed 20-25 s) |
| Source footage | 1 live-action shot (printed Demo store menu/flyer card with the QR, away from the shop, founder's hand only) + phone screen recordings (customer phone scanning and chatting; dashboard on phone browser) |
| Audio / captions | Founder VO or text-only; captions burned in for every spoken line. No burned-in music; in-app library audio cleared for business accounts only |
| Persistent label | "Demo store" pill for the whole video |
| Filming | Same Tue 8 Dec session as MKT-20261208-IG-1. Use its §4 setup (Demo store, second phone, Do Not Disturb, go straight to Orders, test order handled by founder afterwards) |

## 2. Brand values
Same as MKT-20261208-IG-1 §2: `#0a0f0d`, `#111a15`, `#1f3025`, `#22c55e`, `#e8f5e9`, `#6b8f71`; Syne 700 headlines, DM Sans 600 captions, DM Mono labels; logo `static/android-chrome-512x512.png` ≤200 px, unaltered. Optional accent for the word "Closed": amber `#f59e0b` (≈9:1 on `#0a0f0d`, passes AA). Use once only.

## 3. Layout and safe zones (1080×1920)
Identical to MKT-20261208-IG-1 §3: text and key UI inside x 90-900, y 250-1340. Headline band y 260-500 (Syne 700, 68 px). "Demo store" pill x 690-900, y 510-560. Captions y 1180-1340 (DM Sans 600, 46 px). Safe zones are working values (Assumption); check current Meta and TikTok guidance before export.

## 4. Props and prep
1. **QR card:** Dashboard → **Marketing Kit** → **QR Code** card → destination **WhatsApp** → **Download PNG**. Print it about 10×10 cm on a simple A5 menu/flyer card, with "Demo store" printed under it in plain text. No other brand's logos on the card or in shot.
2. **Scannable QR decision (founder):** a sharp QR on screen lets viewers scan it and message the Demo store's live WhatsApp number. Option A: keep it scannable (the demo bot will answer strangers). Option B: blur the QR modules in edit after the scan moment. **Recommend B** unless the founder wants the Demo store open to the public.
3. **Setting:** a home table or sofa arm (the customer's side, not the shop), plain background. Do **not** film the card on a shop counter. No customers, no faces, no other businesses' signage. Optional: a small handwritten "Closed Sat 12 Dec" note pinned beside the card on the flyer, to tie in the hook (it reads as the shop's notice, not a shop scene).
4. The wa.me link card in Marketing Kit shows the Demo store number: do not record that card, or blur it.
5. [[NEEDS FACT: if the Demo store has opening-hours settings that change how the AI replies when "closed", record with the real setting and do not imply a closed-hours mode that does not exist]]

## 5. Storyboard (timed beats)
| # | Time | Source / what to do | Headline (band y 260-500) | Burned caption (y 1180-1340) | Blur |
|---|---|---|---|---|---|
| 1 | 0:00-0:02 | Live action, phone held vertical, steady: the printed Demo store menu/flyer card with the QR, on a home table (not a shop counter). Slow push-in | "Closed on Saturday?" (0:00), line 2 "Your QR still takes the order." appears at 0:01 ("Closed" in `#f59e0b`) | Closed on Saturday? Your QR still takes the order. | QR modules if Option B (after beat 2 starts) |
| 2 | 0:02-0:06 | Customer phone screen recording: camera app pointed at the QR on the menu/flyer card, scan prompt appears, tap it. This is one continuous recording into beat 3 | Scan your QR | A customer scans your QR. | Any number shown in the scan prompt URL |
| 3 | 0:06-0:10 | WhatsApp opens on the Demo store chat with the ready order message (as the Marketing Kit describes); tap send | WhatsApp opens | WhatsApp opens, straight into a chat with your business. | Number in chat header; customer profile photo |
| 4 | 0:10-0:17 | Customer asks "What do you have today?"; the real AI reply lists items and prices; customer completes the real order flow. Trim gaps; add "Sped up" tag (DM Mono 26 px, x 90, y 1120) if accelerated more than 2× | Answers from your menu. Takes the order. | They ask what's available. WaziBot answers from your menu and prices, and takes the order. | Customer name, phone, any address |
| 5a | 0:17-0:19 | Dashboard **Orders**, new order at top, 4 px `#22c55e` outline | Waiting when you're back | It's waiting for you when you're back. | Names and numbers in all visible rows |
| 5b | 0:19-0:22 | End card as MKT-20261208-IG-1 beat 5: icon, "Free for 30 days, no card needed.", "Link in bio" in `#22c55e`, "wazibothq.com" DM Mono `#6b8f71` | (none) | This is our Demo store. Try it free for 30 days, no card needed. Link in bio. | n/a |
Use the AI reply exactly as sent. If it misbehaves, re-record; never retype, mock up or edit the reply text.

## 6. Cover / thumbnail concept
- Content inside the centre 1080×1440 (grid crop, Assumption) and ideally centre 1080×1080.
- Still from beat 1: the menu/flyer card with the QR on the home table, darkened 50% with `#0a0f0d`, QR blurred on the cover (whatever Option is chosen for the video).
- Text y 520-820, Syne 700, 88 px: "Closed on Saturday?" (`#e8f5e9`, "Closed" `#f59e0b`) / 60 px `#22c55e`: "Your QR still takes the order."
- "Demo store" pill bottom of the card area. No faces.

## 7. TikTok reuse (MKT-20261211-TT-1)
Same exported file, 1080×1920, captions burned in; §3 safe zone already clears TikTok's right rail and bottom caption. No TikTok text stickers over burned captions. Same cover frame. Replace only the 0:00-0:02 hook text with "Shop closed tomorrow?" / "Your QR still takes the order." (per the TikTok draft; use "on Saturday" if posted on any day other than Fri 11 Dec). Beats 2-5 inherit the corrected text above ("Scan your QR" / "A customer scans your QR.").

## 8. Accessibility checklist
- [ ] All spoken lines captioned, in sync, max 2 lines; each text held ≥1.5 s.
- [ ] Contrast per §2.
- [ ] No flashing transitions.
- [ ] Alt text: "A printed menu card with a QR code labelled Demo store lies on a table at home. A phone scans it, WhatsApp opens a chat with the Demo store, the customer asks what is available, gets an automatic reply with items and prices, orders, and the order appears in the WaziBot dashboard."
