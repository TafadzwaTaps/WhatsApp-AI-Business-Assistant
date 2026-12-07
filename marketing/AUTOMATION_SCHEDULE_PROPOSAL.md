# Marketing automation: proposed schedule (NOT enabled)

Date: 2026-12-07 · Status: proposal for founder approval. No scheduled task exists yet (checked: the app's scheduled-task list is empty).

## Goal
Recurring research, planning, drafting, checks and reports happen without you starting each agent. You only (1) approve items in the queue and (2) publish.

## Options investigated

| Option | How it runs | When it runs | Reaches local files (`~/.claude/instagram`, git-ignored leads) | Cash cost | Main limits |
|---|---|---|---|---|---|
| **A. Claude desktop scheduled tasks** (recommended) | The Claude app starts a fresh session from a saved prompt on a cron schedule | Only while the app is open and the PC is awake; a missed run happens at next launch | Yes | $0 (uses your Claude plan) | PC off = no run. Each run has no memory except the files, which is fine here. May pause for a permission prompt if a step needs one. |
| B. Cloud routines (`/schedule`) | Anthropic cloud agent on your GitHub repo | Any time, PC off | No: only what is pushed to GitHub. Leads and Instagram files stay local by design | $0 cash; plan usage | Needs the marketing folder committed and pushed; results come back as a branch or PR; cannot see your private records (good for privacy, bad for activation work) |
| C. Windows Task Scheduler + `claude -p` (headless) | Windows runs the CLI on a timer | PC on, app can be closed | Yes | $0 cash; plan usage | Needs a long-lived login token stored on the PC (`claude setup-token`); permissions set by command-line flags; least visible when something fails. Your current CLI sign-in expires 10–13 Dec. |

**Recommendation:** A now. B later only for public-data jobs (research, competitor watch) if you want them to run while the PC is off. C not recommended: it adds a stored credential for little gain.

## Proposed jobs (Option A, Europe/Warsaw time)

| Job | Schedule | Commands / agents | Output you see |
|---|---|---|---|
| Daily brief | Mon–Fri 07:30 | `/marketing-daily`: checks STOP; queue and today's posts; marketing-research light news scan; marketing-lead-generation 5 prospects (Mon/Wed/Fri only); `mkt.py lint` + `dashboard` | `reports/daily/<date>.md`, refreshed dashboard, desktop notification |
| Weekly content | Sunday 17:00 | `/marketing-weekly` for the coming Mon–Sun: research, CMO plan, content, creative briefs, social packs, SEO (if planned), checker, QA | 7-day calendar, drafts, briefs, publishing packs, queue ready for your Sunday-evening approval |
| Weekly executive report | Friday 16:00 | `/marketing-report weekly` | `reports/executive/<date>-weekly.md` |
| Monthly review | 1st of month, 09:00 | `/marketing-monthly` | monthly report + next month's strategy |
| Activation (manual trigger) | when you drop a fresh export | `/marketing-activation` | private priority list + draft check-ins |

Approved-content scheduling: until a publishing integration is approved (Level 2), use each platform's own free scheduler. The weekly publishing pack gives exact times. Meta Business Suite can schedule Instagram and Facebook, and LinkedIn and TikTok have native post scheduling. You schedule them in about 10 minutes after approving.

## Permissions and safety
- Every job prompt says: draft-only; check `marketing/STOP`; no publishing, sending, spending or contacting; no changes outside `marketing/`.
- The write-guard hook on every marketing agent enforces the folder limit and the STOP file. The marketing agents have no terminal, no email, no social or MCP tools.
- Jobs run in the app's normal permission mode, not Bypass. A step that needs a permission waits for you rather than proceeding.
- Duplicate protection: content IDs are unique per date and channel; `mkt.py published` refuses an ID already published; weekly jobs write dated files and never overwrite.
- Pause everything: create `marketing/STOP` (all jobs stop at step 1), and/or switch the jobs off in the app's Scheduled tasks view.

## Usage cost (no extra cash)
Rough agent-run count per month: daily ~2 agents × 22 days ≈ 44; weekly ~8 × 4 ≈ 32; reports ~2 × 4 ≈ 8; monthly ~4. Total ≈ 90 agent runs a month. How much of your plan's usage that consumes is not something I can measure in advance. **Suggestion:** enable the weekly content and weekly report jobs first for two weeks, check usage in the app, then add the daily brief.

## What stays manual (by design)
Approving content; publishing or using platform schedulers; sending any message to a prospect or customer; providing data exports (until ENG-REQ-003 adds a one-click export); every Level 3 decision.

## Later: Level 2 publishing (separate approval)
Instagram has an installed connector that is not yet signed in. Whether it can publish posts (rather than only read and reply to messages) must be checked after you sign in via `/mcp`. Any publishing integration would need: your per-channel written approval, `ACTION_LOG.md` entries before and after each action, the content-ID dedupe, a daily cap and the STOP check (see `AUTOMATION_POLICY.md`).

## To enable
Reply "enable the weekly jobs" (or name the jobs). I will create those scheduled tasks with self-contained prompts, show you the list, and not run any of them until their first scheduled time unless you ask.
