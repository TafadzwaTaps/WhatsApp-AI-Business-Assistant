---
name: marketing-status
description: "Show the current state of the WaziBot marketing department: paused or not, queue, this week's plan progress, latest numbers, open decisions. No agents are called."
disable-model-invocation: true
---

# /marketing-status

Show the current state of the WaziBot marketing department: paused or not, queue, this week's plan progress, latest numbers, open decisions. No agents are called.

Arguments: `$ARGUMENTS`

**Agents:** none

## Steps
Run `python marketing/tools/mkt.py status` and `python marketing/tools/mkt.py dashboard`, then, without calling agents, read and summarise in under 20 lines: whether `marketing/STOP` exists; automation level from `AUTOMATION_POLICY.md`; `content/QUEUE.md` counts by status; this week's plan and what is done; date and key numbers of `analytics/BASELINE.md`; newest report; open founder decisions in `DECISIONS.md` and `PRODUCT_FACTS.md` conflicts.
