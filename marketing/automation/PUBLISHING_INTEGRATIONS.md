# Publishing integrations: investigation (no integration enabled)

Date: 2026-12-07. Status: research only. Automation stays at Level 1 (internal drafts). Nothing here is connected, and no agent permission was widened.

| Channel | What exists today | What official publishing needs | Recommendation |
|---|---|---|---|
| Instagram | The `instagram` Claude plugin is installed but **not signed in** (needs `/mcp` → instagram → authorise). Its skills read/answer DMs and comments; sends need per-message founder approval. | Meta's official Instagram API with a Professional (Business/Creator) account. Publishing posts is a separate permission from messaging and may need Meta app review. Verify current scope in Meta's docs before enabling. | Keep manual publishing. If you sign in the connector, use it read-only first (insights, comments) to feed the Friday report. Re-assess publishing after 4 weeks of manual posting. |
| LinkedIn | No connector. | LinkedIn's official API for posting to a company page needs an approved developer app with page-posting access; personal-profile posting is restricted. | Manual. Low volume (2 to 3 posts a week) does not justify an app review. |
| TikTok | No connector. | TikTok's official Content Posting API needs a registered developer app and an audit before posts can be public. | Manual. |
| Scheduling tools (Meta Business Suite, LinkedIn native scheduler) | Free, first-party, run by you. | Nothing new. | **Best option now:** after approving an item, paste the final caption into the platform's own free scheduler. No third-party access, no cost, no platform-rule risk. |

## Rules that stay in force
- No unofficial APIs, browser automation of posting, scraping, or CAPTCHA workarounds.
- Any future connector starts read-only; publishing needs a written founder decision in `DECISIONS.md`, a change to `AUTOMATION_POLICY.md` by the founder, and logging in `ACTION_LOG.md` before and after every action.
- Agents' tool lists and the write guard are not changed by this investigation.

## Next step (founder)
Optional: sign in the Instagram connector (`/mcp`) if you want read-only insights pulled into the Friday report. Otherwise nothing to do.
