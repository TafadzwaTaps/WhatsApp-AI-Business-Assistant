# Deployment plan: December 2026 change groups (PREPARATION ONLY, nothing deployed)

Date: 2026-12-07. Nothing in this document has been committed, pushed or deployed. Each step needs the founder's explicit go-ahead.

## Repository state (verified 2026-12-07)
- Working branch: `ui-enhancement`, **2 commits ahead of `origin/ui-enhancement`, not pushed**:
  - `c31f458` Remove placeholder testimonials and user-count claim from pricing page (Part A + `backend/tests/test_pricing_claims.py` + proposal doc)
  - `98f289d` Add draft-only AI marketing department (agents, commands, knowledge base)
- `origin/main` on GitHub has moved to `74e2f4c` (local ref still `eee14c7`, last merged PR #22). Merge base with this branch is `d445c08`. A fresh `git fetch` and a normal merge (no rebase, no force-push) of `origin/main` into the branch is needed before opening a PR.
- Live site check: `wazibothq.com/pricing` still shows the removed testimonials, confirming Part A is not deployed.
- `backend/routes/admin_routes.py` has the **founder's own uncommitted changes**. They are not part of any group below and must not be staged by accident (stage files by name, never `git add -A`).

## Change groups
Commit each group separately so each can be reverted on its own.

### Group A: pricing truthfulness (Part A + Part B + SEO-1/SEO-2)
Already committed: `c31f458` (Part A).
Uncommitted, to commit together:
- `static/*.html` public pages (pricing, landing, signup, faq, features, about, contact, solutions, industry pages): Part B wording (Starter 25 products, Growth "up to 1,000 AI replies a day" never "unlimited", broadcasts only as enforced, Growth multi-staff and priority support removed), SEO-1/SEO-2 claim corrections.
- `backend/billing/stripe_service.py`: `TIERS` **display** values only (what `/billing/tiers` and subscription status show). No price IDs, amounts or enforcement changed.
- `backend/services/email_service.py`: email template wording/prices aligned.
- `backend/tests/test_pricing_claims.py`: regression tests for claims.
- Docs: `docs/ai-development/PLAN_FACTS_VERIFICATION.md`.
Risk: copy only; low. No entitlement changes. **Pre-deploy gate: founder verifies Stripe live prices in the Stripe Dashboard (Products → Starter, Growth) match what the pages and TIERS show ($4.99 / $12 USD per PLAN_FACTS). Claude cannot see Stripe.**

### Group B: marketing department (internal tooling, never served)
Already committed: `98f289d`. Uncommitted follow-ups: `.claude/agents/marketing-*.md`, `.claude/skills/marketing-*/SKILL.md`, everything under `marketing/` (git-ignored private records excluded automatically), `docs/ai-development/TRIAL_LIFECYCLE_AUDIT.md`, this file.
Risk: none to production (not under `static/` or `backend/`). Render does not serve these.

### Group C: ENG-REQ-002 sign-up attribution
- `backend/services/attribution.py` (new), `backend/routes/auth_routes.py` (optional `attribution` field on `/auth/signup`, ignored if absent: backward compatible), `backend/routes/admin_outreach_routes.py` (new read-only `GET /admin/attribution/summary`, superadmin only, aggregates only), `backend/tests/test_signup_attribution.py`, frontend snippet (`static/signup.html` script, `static/attribution.js`) once built.
- Storage: `features_json.signup_attribution` on the business row. **No schema migration.**
Risk: low-medium (touches signup). Rollback: revert the commit; stored keys are harmless.

### Group D: founder's `admin_routes.py`
Founder's own work. Not reviewed or touched by this effort. The founder decides when and how to commit it.

## Not in any group (needs separate approval)
- Trial enforcement changes (see `TRIAL_LIFECYCLE_AUDIT.md`): design only.
- Mobile app bookings toast (`Wazibot-Mobile/frontend/app/bookings.tsx:125`).

## Safe deployment sequence (when approved)
1. `git fetch origin`, then on `ui-enhancement`: `git merge origin/main` (resolve conflicts, never rebase/force-push).
2. Commit groups A, B, C as separate commits, staging files by name. Leave `admin_routes.py` unstaged.
3. Run the full backend suite locally (`cd backend; python -m pytest -q`) and `python -m pytest marketing/tools -q`. All must pass.
4. Founder verifies Stripe live prices (Group A gate).
5. Push `ui-enhancement` (normal push) and open a PR to `main`. Review the diff for accidental deletions.
6. Merge the PR; Render auto-deploys `main` (confirm the Render service's auto-deploy setting before merging).
7. Post-deploy smoke checks: `/pricing`, `/landing`, `/signup` render; `/billing/tiers` JSON matches the page; a test sign-up on a test account with `?utm_source=test` records attribution; `GET /admin/attribution/summary` as superadmin returns counts only; Render logs clean for 30 minutes.
8. Only then publish marketing content that links to the corrected pages.

## Rollback
- Copy/TIERS: revert the Group A commit and redeploy (or Render "Rollback to previous deploy").
- Attribution: revert Group C; no data cleanup needed.
- Marketing tooling: not deployed; nothing to roll back.
