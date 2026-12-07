# The marketing team

All agents live in `.claude/agents/marketing-*.md`, use the `sonnet` model, have no terminal, no publishing or sending tools, no MCP tools, and a hook that blocks any file write outside `marketing/` or while `marketing/STOP` exists.

| Agent | Job | Tools | Writes to |
|---|---|---|---|
| marketing-cmo | Strategy, priorities, assignment, executive reports | Read, Grep, Glob, Write, Edit | strategy/, reports/executive/, DECISIONS.md |
| marketing-research | Markets, competitors, trends, personas (cited) | + WebSearch, WebFetch | research/ |
| marketing-content | Copy for all channels, calendars | Read, Grep, Glob, Write, Edit | content/drafts/, templates/ |
| marketing-social-media | Platform plans, publishing packs, reply drafts | Read, Grep, Glob, Write, Edit | campaigns/<platform>/, content/scheduled/ |
| marketing-creative | Visual briefs, storyboards, prompts | Read, Grep, Glob, Write, Edit | assets/ |
| marketing-seo | SEO audit, keywords, article plans, engineering requests | + WebSearch, WebFetch | campaigns/seo/ |
| marketing-growth | Funnel, experiments, conversion | Read, Grep, Glob, Write, Edit | analytics/experiments/, analytics/monthly/ |
| marketing-lead-generation | 5–10 qualified prospects/day, outreach drafts | + WebSearch, WebFetch | leads/ (git-ignored) |
| marketing-email | Lifecycle sequences on the existing email system | Read, Grep, Glob, Write, Edit | campaigns/email/ |
| marketing-customer-success | Activation playbooks, check-ins, testimonials with permission | Read, Grep, Glob, Write, Edit | customer-success/ |
| marketing-analytics | Real-data reports and KPIs | Read, Grep, Glob, Write | analytics/, reports/performance/ |
| marketing-brand-pr | Positioning, founder content, PR, mentions | + WebSearch, WebFetch | content/drafts/, research/trends/, campaigns/partnerships/ |
| marketing-quality-compliance | Gate: facts, claims, privacy, brand, score | + WebFetch | QA blocks, content/QUEUE.md, reports/compliance/ |

## Who runs the team
The slash commands (`.claude/skills/marketing-*`) run in your main Claude session. They ask the CMO for a plan, run only the specialists needed (in parallel where possible), always pass output through Quality & Compliance, and report back to you. The CMO has no ability to start agents itself, so you see every step.

## Commands → agents
| Command | Agents |
|---|---|
| /marketing-plan | cmo (+ research, analytics if needed) |
| /marketing-daily | cmo-light + ≤ 2 specialists |
| /marketing-weekly | analytics?, research, cmo, content, creative, social-media, seo?, quality |
| /marketing-monthly | analytics, growth, cmo, research? |
| /marketing-content | content, creative?, quality |
| /marketing-instagram | ig-* skills, content, social-media, quality |
| /marketing-linkedin | brand-pr, quality |
| /marketing-tiktok | social-media, creative, content?, quality |
| /marketing-seo | seo, content?, quality? |
| /marketing-research, /marketing-competitors | research |
| /marketing-leads | lead-generation, quality |
| /marketing-activation | analytics, customer-success, growth, email |
| /marketing-email | email, quality |
| /marketing-review | quality |
| /marketing-report | analytics, cmo |
| /marketing-growth | growth, analytics? |
| /marketing-status | none |

The engineering agents (`backend-engineer`, `frontend-engineer`, etc.) are separate and unchanged. Marketing hands website or app changes to them only through engineering requests you approve.
