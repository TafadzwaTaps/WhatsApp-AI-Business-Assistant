# Automation policy

Current level: **Level 1 only (draft mode).** Changing this line requires the founder.

## Level 1: automatic internal work (enabled)
Public research, brainstorming, drafts, calendars, internal reports, competitor research, analysis of data the founder supplies, internal QA. Output = files under `marketing/`.

## Level 2: controlled external actions (disabled)
Publishing or scheduling approved posts, sending approved lifecycle emails, replying to routine comments, updating external marketing records.
Before any Level 2 channel is switched on, the founder must approve in writing, per channel:
- the integration and the exact tool used (official API or connector only);
- an action log entry in `ACTION_LOG.md` written **before** and **after** each action (attempted / done / failed);
- a dedupe key (the content ID): an ID already marked `done` is never sent again;
- a daily cap;
- the STOP check below.

## Level 3: founder only
See `APPROVAL_POLICY.md`.

## Emergency stop
Create an empty file `marketing/STOP`. Every marketing skill and agent checks for it first and stops. Delete the file to resume.
From PowerShell:
```powershell
New-Item "marketing\STOP" -ItemType File
```
To pause recurring desktop tasks as well, turn them off in the Claude app (Scheduled tasks).

## What runs when
Claude Code agents run only inside a session you start, or as a desktop scheduled task **while the Claude app is open and the computer is awake**. Nothing runs when the app is closed unless a cloud routine is configured (not configured). Reports never claim otherwise.

## Engineering boundary
Marketing never changes the app. Anything that needs code (tracking, website copy, emails in `email_service.py`, admin dashboard) is written as an engineering request and goes through the engineering agents and the founder.

## Existing systems marketing must not duplicate
- Trial-expiry emails: `POST /billing/trial-warnings` (backend/routes_saas/billing_routes.py) and `send_trial_expiry_warning` / `send_trial_expired` in backend/services/email_service.py.
- Welcome and wizard-resume emails (email_service.py).
- Super Admin outreach page for never-activated businesses (backend/routes/admin_outreach_routes.py).
- Instagram skill pack (`ig-*`) and `~/.claude/instagram/` (plan, swipe, log, voice).
