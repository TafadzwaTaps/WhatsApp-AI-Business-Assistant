# WaziBot marketing department: founder's operating guide

Draft-only AI marketing team inside Claude Code. It researches, writes, plans, checks and reports. **You** approve and publish. Nothing is posted, sent or paid for by the agents.

## Start here (first week)
1. Read and confirm `PRODUCT_FACTS.md` (section H lists four decisions).
2. Fill in `~/.claude/instagram/voice.md` (or send Claude three of your captions and say "write my voice.md from these").
3. Give a fresh baseline: in Claude, run `/marketing-plan` and paste current numbers when asked.
4. Run `/marketing-weekly` once a week (suggested: Sunday).

## Everyday commands (type in this project's Claude Code session)
| You want to… | Type |
|---|---|
| Start the team / set strategy | `/marketing-plan` (or `/marketing-plan quarter`) |
| Get today's plan | `/marketing-daily` |
| Generate the week's content | `/marketing-weekly` |
| Prepare Instagram posts | `/marketing-instagram this week` or `/marketing-instagram <idea>` |
| Prepare LinkedIn posts | `/marketing-linkedin this week` |
| TikTok versions | `/marketing-tiktok this week` |
| Any single piece of copy | `/marketing-content <what, for whom, platform>` |
| Find qualified prospects | `/marketing-leads restaurants Harare 5` |
| Activate existing customers | `/marketing-activation` (have a current export ready) |
| Lifecycle emails | `/marketing-email <workflow 1-8 or newsletter>` |
| Review performance | `/marketing-report weekly` or `/marketing-monthly` |
| SEO | `/marketing-seo audit` |
| Market or competitor research | `/marketing-research <question>`, `/marketing-competitors` |
| Experiments | `/marketing-growth review` |
| Check status | `/marketing-status` |

## Approving content
1. `/marketing-review` shows the queue (`content/QUEUE.md`).
2. Reply "approve MKT-20261208-IG-1" (or "approve with edit: …", or "reject: …"). Only your own words count.
3. Approved files move to `content/approved/`. You publish by hand, then say "published MKT-…" so it moves to `content/published/`.

## Tools you (or Claude) can run directly
From the project folder in PowerShell:
```powershell
python marketing/tools/mkt.py status
```
```powershell
python marketing/tools/mkt.py approve MKT-20261208-IG-1 --by founder
```
```powershell
python marketing/tools/mkt.py published MKT-20261208-IG-1 --url https://www.instagram.com/p/...
```
```powershell
python marketing/tools/mkt.py dashboard
```
- `lint` checks drafts for banned claims, unapproved facts, wrong domain and broken tracking links.
- `utm` builds a valid tracking link.
- `activation <export.csv>` turns a business export into a funnel and priority list (see `customer-success/activation/EXPORT_SPEC.md`).
- `dashboard` writes `marketing/dashboard/index.html`; open it in a browser. Unknown numbers show as "unavailable".
- Approve refuses items QA blocked or the checker fails; publish refuses unapproved or already-published items (no duplicates).
- Tests: `python -m pytest marketing/tools -q`.

## This week
- Plan: `strategy/weekly/2026-12-07-week-plan.md` (8–14 Dec 2026)
- Publishing packs: `campaigns/instagram/2026-12-07-week-pack.md`, `campaigns/linkedin/2026-12-07-week-pack.md`
- Filming briefs: `assets/videos/`, `assets/carousels/`, `assets/images/`
- Queue: `content/QUEUE.md`
- Activation playbooks: `customer-success/activation/PLAYBOOK-*.md`, `customer-success/retention/TRIAL_TO_PAID.md`

## Proposals waiting for you
- Founder voice: `assets/brand/VOICE_PROPOSED.md`
- Scheduling (automation): `AUTOMATION_SCHEDULE_PROPOSAL.md`
- Plan facts to decide: `docs/ai-development/PLAN_FACTS_VERIFICATION.md`
- Engineering requests: `ENGINEERING_REQUESTS.md`

## Pausing everything
```powershell
New-Item "marketing\STOP" -ItemType File
```
Every command and agent checks for this file and stops; marketing agents also cannot write files while it exists. Delete it to resume. If you set up desktop scheduled tasks later, turn those off in the Claude app too.

## Changing priorities
Say it to Claude, e.g. "focus marketing on salons in South Africa for the next two weeks", then run `/marketing-plan`. The CMO records the change in `DECISIONS.md`.

## What runs automatically
Nothing yet. Agents run only when you type a command in an open Claude session. Optional later: desktop scheduled tasks (run only while the Claude app is open) for daily/weekly drafts. See `AUTOMATION_POLICY.md`.

## Map
- Team and who does what: `MARKETING_TEAM.md`
- How the department works: `MARKETING_PLAYBOOK.md`
- Rules: `AGENT_RULES.md`, `APPROVAL_POLICY.md`, `AUTOMATION_POLICY.md`
- Facts, brand, audience, metrics: `PRODUCT_FACTS.md`, `BRAND_GUIDELINES.md`, `TARGET_AUDIENCE.md`, `KPI_DEFINITIONS.md`
- Private records (never committed): `leads/`, `customer-success/**/records/`
