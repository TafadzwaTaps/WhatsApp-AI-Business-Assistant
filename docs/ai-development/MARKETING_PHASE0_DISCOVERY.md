# WaziBot AI Marketing Department: Phase 0 discovery and proposed architecture

Date: 2026-12-07 · Branch inspected: `ui-enhancement` · Claude Code 2.1.325
Status: **read-only discovery. Nothing has been created or changed except this file.**
The uncommitted change in `backend/routes/admin_routes.py` was not touched.

Sources: the repository files named below, and the local Instagram workspace in `~/.claude/instagram/`.
The live website and the production database were **not** checked; where a fact comes from repo code it says so.

---

## 1. What already exists

### Claude Code setup
| Item | Found | Notes |
|---|---|---|
| Project agents | 6 engineering agents in `.claude/agents/` (ai-whatsapp, backend, database, frontend, qa, security) | Frontmatter fields in use: `name`, `description`, `tools`, `model`, `maxTurns`. Marketing agents will use the same format and the `marketing-` prefix, so nothing collides. |
| Project skills / commands | None (`.claude/skills/` and `.claude/commands/` do not exist) | Marketing skills will be the first. |
| User skills | Instagram pack: `ig-plan, ig-reel, ig-caption, ig-carousel, ig-story, ig-comment, ig-dm, ig-reply, ig-audit, ig-profile, ig-repurpose, ig-viral, ig-human` | This **is** the existing Instagram automation. It drafts; you publish by hand. Reuse, do not rebuild. |
| Instagram workspace | `~/.claude/instagram/`: `plan.md` (week of 30 Nov), `swipe.md`, `log.md` (2 posts), `voice.md` | `voice.md` is still the **blank template**: every Instagram draft will lack your real voice and proof points until it is filled in. |
| Instagram connector | `plugin:instagram` installed but **not authorised** | Needs `/mcp` sign-in before it can read DMs/comments. Not required for draft-only operation. |
| Other connectors | Gmail, Google Calendar, Drive/Docs/Sheets/Slides, browser, Playwright, scheduled-tasks | Gmail can create **drafts** (good for outreach review). Sheets could host a prospect pipeline or dashboard. |
| Scheduling | Desktop "scheduled tasks" (runs only while the Claude app is open), cloud `/schedule` routines, session-only `/loop` | **Agents do not run when the app is closed** unless a cloud routine is set up (uses plan usage; needs repo access). |

### Product marketing infrastructure in the codebase
| Capability | Where | Relevance |
|---|---|---|
| Transactional email via Resend, with HMAC unsubscribe links and opt-out check | `backend/services/email_service.py` | Welcome, wizard-resume, trial-expiry warning, trial expired, subscription confirmed/cancelled, payment failed, referral credited already exist. |
| Trial-warning sender (cron-triggered endpoint) | `POST /billing/trial-warnings` in `backend/routes_saas/billing_routes.py` | **A trial-reminder system already exists.** The email agent must not create a second one. |
| Never-activated businesses list + support email + trial restart (audited, superadmin) | `backend/routes/admin_outreach_routes.py`, `static/admin_outreach.js` | Best existing tool for activation work; no direct DB access needed. |
| Trial extension (superadmin) | `backend/services/trials.py` | Founder-only action. |
| Referral / affiliate / commission engine | `backend/services/growth_service.py` | Referral strategy can build on this; verify it is live before promoting it. |
| Re-engagement (WhatsApp, opt-in, cooldown) for a business's own customers | `backend/growth/reengagement.py` | Product feature, not WaziBot's own marketing. |
| Per-business marketing kit (QR, wa.me link, copy) | `backend/services/marketing_service.py` | Product feature to showcase. |
| Per-business acquisition events (QR scans, clicks) | `backend/services/acquisition_service.py` | For businesses' customers, **not** for WaziBot signups. |
| SEO: sitemap.xml, robots.txt, landing and solution pages | `backend/main.py:323-395`, `static/*.html`, `static/solutions/` | Earlier audit in `docs/ai-development/SEO_FAVICON_IMPROVEMENT_REPORT.md`. |
| Brand tokens | `static/landing.html`: dark `#0a0f0d` / green `#22c55e`, light `#f7faf8`; fonts DM Sans, DM Mono, Instrument Serif, Syne (self-hosted) | Brand guidelines will document these, not invent new ones. Logo files: favicons, `og-image.png`, android/apple icons. |

### Pricing (from `backend/billing/stripe_service.py`, not checked against Stripe or the live page)
- Trial: 30 days, full access (`TRIAL_DAYS = 30`). Free tier after trial: 30 messages/day, 5 products, 50 contacts.
- Starter $4.99/mo or $48/yr; Growth $12/mo or $115/yr; Enterprise custom. Same USD price in every region today.
- Conflict: `growth_service.py` docstring still says "14-day" trial while the constant says 30. Treat as stale comment, to confirm.

---

## 2. Blockers found (must be resolved before driving traffic)

1. **Fabricated testimonials are still on the pricing page.** `static/pricing.html:408-427` shows "Tapera M.", "Amara K." and "Sarah P." with claims such as walk-ins "tripled" and "40% more" repeat business, and line 458 says "thousands of businesses". With zero paying subscribers this is misleading advertising and contradicts your own rules. This was flagged on 29 Nov in `~/.claude/instagram/plan.md` and is still in the repo. Fix: engineering change (frontend), needs your approval.
2. **Starter plan details disagree on the pricing page** (20 products on the card vs a "500/month" AI line in the comparison table, per the 29 Nov review; line 283 vs 383). Marketing cannot quote Starter limits until one version is chosen.
3. **No attribution.** No `utm_` handling anywhere in backend or frontend, and no web analytics on public pages. Signups cannot be traced to Instagram, LinkedIn or outreach. Needs a small backward-compatible engineering change (store first-touch UTM on signup) and a privacy-respecting analytics choice.
4. **No current baseline.** The 30/25/29/$545.59/0-paying numbers are historical. I cannot and will not query production. You (or an approved read-only admin export) must supply a fresh, aggregate snapshot.
5. **`voice.md` is empty**, so founder content will have placeholders instead of real proof.

Separate security note, outside the repo: `~/.claude/settings.json` holds a Google API key in plain text for the `stitch` MCP server. It is not in git, but consider moving it to an environment variable and rotating it if that file has ever been shared.

---

## 3. Missing capabilities
Market and competitor research process; content calendar and approval queue; brand guidelines and a verified product-facts sheet; LinkedIn/TikTok/Facebook workflows; prospect pipeline with compliance fields; lifecycle email plan mapped onto existing emails; activation playbooks per industry; KPI definitions and reporting templates; experiment register; attribution.

---

## 4. Proposed architecture

**Correction (7 Dec, after checking the docs):** subagents *can* start other subagents (up to three levels) when their tool list includes `Agent`. The design below still keeps orchestration in **project skills** run by the main session, and gives the CMO no `Agent` tool: that keeps every specialist call visible to you, lets the main session run specialists in parallel, and stops a planner from fanning out into many costly calls on its own.

```
/marketing-weekly  (main session)
   1. marketing-cmo          → objectives + which specialists are needed
   2. specialists in parallel (research, content, creative, seo, social …)
   3. marketing-quality-compliance → status per item
   4. writes plan + approval queue under marketing/, reports to founder
```

The CMO agent is the planner and reviewer; the skill is the dispatcher. Each skill names the minimum set of agents it calls (simple tasks call one).

### Agents (13, in `.claude/agents/`, prefix `marketing-`)
| Agent | Tools (least privilege) | Writes to |
|---|---|---|
| marketing-cmo | Read, Grep, Glob, Write, Edit | `marketing/strategy/`, `marketing/reports/executive/` |
| marketing-research | Read, Grep, Glob, WebSearch, WebFetch, Write | `marketing/research/` |
| marketing-content | Read, Grep, Glob, Write, Edit | `marketing/content/drafts/`, `marketing/templates/` |
| marketing-social-media | Read, Grep, Glob, Write, Edit | `marketing/campaigns/{instagram,linkedin,tiktok,facebook}/` |
| marketing-creative | Read, Grep, Glob, Write, Edit | `marketing/assets/` (briefs and prompts; real assets only if a tool exists) |
| marketing-seo | Read, Grep, Glob, WebSearch, WebFetch, Write | `marketing/campaigns/seo/`; code changes go to engineering as proposals |
| marketing-growth | Read, Grep, Glob, Write, Edit | `marketing/analytics/experiments/` |
| marketing-lead-generation | Read, Grep, Glob, WebSearch, WebFetch, Write, Edit | `marketing/leads/` (git-ignored) |
| marketing-email | Read, Grep, Glob, Write, Edit | `marketing/campaigns/email/` (drafts only; reads `email_service.py`, never sends) |
| marketing-customer-success | Read, Grep, Glob, Write, Edit | `marketing/customer-success/` (aggregate/pseudonymised only) |
| marketing-analytics | Read, Grep, Glob, Write | `marketing/analytics/`, `marketing/reports/performance/` |
| marketing-brand-pr | Read, Grep, Glob, WebSearch, WebFetch, Write, Edit | `marketing/content/drafts/`, `marketing/research/` (mentions) |
| marketing-quality-compliance | Read, Grep, Glob, WebFetch, Edit (status fields only) | `marketing/reports/compliance/` |

- **No marketing agent gets Bash**, Gmail send, Instagram send, Stripe, Supabase or any MCP tool. Listing `tools:` explicitly is what excludes MCP tools.
- Agent frontmatter cannot restrict writes to a folder. Write scope is enforced by instructions plus a review of `git status` after each run; in Phase 1 I will test whether a project hook can hard-block marketing agents from writing outside `marketing/`, and report the result honestly.
- Model: `sonnet` for all, matching the engineering agents; `maxTurns` capped (12–24) to control usage.

### Skills (in `.claude/skills/marketing-*/SKILL.md`)
`/marketing-plan, -daily, -weekly, -monthly, -content, -instagram, -linkedin, -tiktok, -seo, -research, -competitors, -leads, -activation, -email, -review, -report, -growth, -status`.
`/marketing-instagram` will hand off to your existing `ig-*` skills and `~/.claude/instagram/` files rather than duplicate them. Platform and competitor skills are thin wrappers to keep maintenance low.

### Directory
As in your brief (`marketing/` with strategy, research, content pipeline folders, campaigns, assets, leads, customer-success, analytics, reports, templates), plus:
- `marketing/PRODUCT_FACTS.md` as the single source of truth: every fact with source, last-verified date, status, public-use yes/no.
- `marketing/content/QUEUE.md` approval queue and `marketing/ACTION_LOG.md` for any external action.
- `marketing/.gitignore` excluding `leads/`, `customer-success/**/records/`, and any export, so contact details and business data never reach git.
- `marketing/STOP` kill switch: if the file exists, every skill stops before any step beyond drafting.

---

## 5. Permission and automation model
- **Level 1 (default, the only level enabled now):** research, drafts, calendars, reports, internal QA. Output is files.
- **Level 2 (off):** publishing/scheduling/sending through an authorised connector. Requires per-channel approval from you, an action log, a dedupe key per item, and the STOP file check. Not proposed for this rollout.
- **Level 3:** always yours: spend, pricing/discount messages, testimonials, case studies, bulk outreach, partnerships, website changes, new integrations, credentials.

Prompt-injection: all fetched web content is treated as data; agents have no tool that can publish, pay or reach customer data, so injected text has nothing to trigger.

## 6. Required integrations
None to install now. Optional later, each needing your approval: Instagram connector sign-in (`/mcp`, read insights/comments); a privacy-respecting web analytics tool (free tier); Google Search Console access; UTM capture on signup (engineering).

## 7. Automation limits
- Agents run only inside a Claude session you start, or a desktop scheduled task while the app is open. No unattended publishing.
- No live data access: analytics come from numbers you paste or approved aggregate exports; missing data is shown as "unavailable", never zero.
- Image/video: no generation tool is connected, so Creative produces briefs and prompts, labelled as such.

## 8. Estimated costs
- Additional spend: **$0**. Everything uses files and your existing Claude plan.
- Usage: a full `/marketing-weekly` run (≈6–8 agents) is the heaviest operation; a daily run should use 1–3 agents. Recommendation: weekly full run, light daily check, monthly review.
- Possible future costs (none without approval): cloud routines (plan usage), analytics tool beyond free tier, image/video generation.

## 9. Implementation plan
| Phase | Deliverable | Touches app code? |
|---|---|---|
| 1 | 13 agents + 18 skills; discovery test that each loads | No |
| 2 | `marketing/` knowledge base: PRODUCT_FACTS (verified from repo, unverified items flagged), brand guidelines, audiences, policies, KPI definitions | No |
| 3 | Content pipeline: templates, scoring rubric, QA statuses, approval queue | No |
| 4 | Instagram tie-in with `ig-*` pack; LinkedIn/TikTok/Facebook playbooks | No |
| 5–7 | Lead pipeline (git-ignored), activation playbooks, lifecycle email map, analytics templates, experiment register, local dashboard (HTML file) | No |
| 8 | Optional desktop scheduled tasks for weekly/daily drafts (Level 1 only) | No |
| 9 | Validation: injection test, blocked-claim test, no-publish test, engineering agents unchanged | No |
| 10 | First 7-day campaign (8–14 Dec 2026) and 30-day strategy | No |
| Engineering proposals (separate approval) | Remove fake testimonials and "thousands" line; reconcile Starter limits; UTM capture | Yes, via engineering agents |

Commits: I will not commit or push; you decide when.
