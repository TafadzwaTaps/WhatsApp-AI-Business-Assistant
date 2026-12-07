# ENG-REQ-002: Sign-up attribution (design proposal)

Date: 2026-12-07 · Status: **Proposed. Not implemented. Needs founder approval and engineering review.**

## Problem
Marketing cannot tell which channel, campaign or post produced a sign-up. Nothing in `backend/` or `static/` reads `utm_*` parameters, and the public pages have no analytics. Without this, CAC, channel ROI and content performance stay "unavailable".

## Proposal: smallest backward-compatible change
1. **Frontend (`static/signup.html` plus a few lines in public pages):**
   - On any public page load, if the URL has `utm_source`, `utm_medium`, `utm_campaign`, `utm_content` or `utm_term`, store them **first-touch** in `localStorage` key `wb_attr` with a timestamp. Do not overwrite an existing value younger than 30 days. Do not use cookies.
   - Allowed value format: lowercase `[a-z0-9_-]`, at most 64 characters. Drop anything else.
   - On sign-up submit, add an optional `attribution` object to the existing `/auth/signup` JSON body. It contains the five UTM values plus `landing_path` and `referrer_host` (host only, never the full referrer URL).
2. **Backend (`backend/routes/auth_routes.py`):**
   - Add an optional `attribution: dict = {}` field to `SignupRequest`. Old clients that don't send it behave exactly as before.
   - Re-validate the same whitelist server-side and drop any unknown keys or bad values.
   - Save it under `features_json["signup_attribution"]` on the new business row. This reuses an existing JSON column, so **no schema migration**. Any failure is ignored, so sign-up can never fail because of attribution.
3. **Reporting:** a read-only Super Admin endpoint or CSV export that counts sign-ups by `utm_source` / `utm_campaign` per week, as aggregates only. `marketing/tools/mkt.py` can read that export.

## Privacy
No personal data in UTM values (the marketing link builder enforces this). No third-party scripts, no fingerprinting, no cross-site tracking. First-party `localStorage` holding campaign tags only is low-risk, but the privacy policy should gain one sentence describing it. Founder decision: add it to the existing cookie/consent notice if your EU/UK legal reading requires consent for localStorage. ePrivacy covers storage on the device, so the safe default is to mention it and only store after the existing consent choice, if the site has one.

## Web analytics (separate decision)
Options at $0: (a) none; rely on attribution only. (b) A cookieless, privacy-friendly analytics free tier (check its current terms before choosing). (c) Server-side counts of page views in the backend logs. Recommendation: start with (a). Choose (b) only after you approve a specific provider and its privacy terms.

## Tests
- Unit: whitelist and sanitising. Sign-up without `attribution` is unchanged. Sign-up with bad or oversized values stores only clean fields. A storage error never fails sign-up.
- Frontend: a URL carrying UTM sets `wb_attr`, and a second visit doesn't overwrite first touch.
- Existing auth and sign-up tests must still pass.

## Rollback
Remove the frontend snippet; the backend field is optional and ignored if absent. No data migration to reverse.

## Owner and review
backend-engineer (auth route), frontend-engineer (snippet), security-engineer and qa-engineer review. Not deployed without your approval.
