# Approval policy

## Pipeline
```
Draft (content/drafts/) → Score ≥ 80 → QA (marketing-quality-compliance) → Founder approval → approved/ → you publish by hand → published/ + log
```
Nothing skips a step. A draft below 80/100 is revised before QA. Any factual, legal, privacy or compliance issue blocks the item whatever its score.

## QA statuses
| Status | Meaning | Next |
|---|---|---|
| Approved | Passes all checks | Founder approval queue |
| Approved with corrections | QA fixed small issues (spelling, link, CTA); list of changes recorded | Founder approval queue |
| Requires founder review | Accurate but sensitive: pricing, discount, named person/business, competitor mention, founder story, anything public about customers | Founder decides |
| Rejected | Misleading, off-brand, low quality, or not worth fixing | `content/rejected/` with reason |
| Blocked pending verification | Uses a fact that is Unverified/Conflict, or contains `[[NEEDS FACT]]` | Stays in drafts until the fact is verified |

## The approval queue: `marketing/content/QUEUE.md`
One row per item: ID, title, channel, planned date, score, QA status, founder decision, file path.
**Founder approves** by writing `Approved` (or `Approved: <edits>` / `No: <reason>`) in the Founder column, or by telling Claude "approve MKT-xxx". Only then may a skill move the file to `content/approved/`.

## Content IDs
`MKT-YYYYMMDD-<channel>-<n>`, for example `MKT-20261208-IG-1`. Channel codes: IG, LI, TT, FB, YT, EM (email), BL (blog/SEO), OUT (outreach), PR.

## Scoring rubric (internal editorial guide, not a prediction of engagement)
| Criterion | Points |
|---|---|
| Hook strength | 20 |
| Audience relevance | 20 |
| Clarity | 15 |
| Practical value | 15 |
| Brand consistency | 10 |
| Call to action | 10 |
| Originality | 10 |
Threshold: 80. Score is recorded with a one-line reason per criterion.

## Always founder approval (Level 3)
Advertising spend · any paid tool or subscription · bulk outreach (more than 10 messages in one campaign) · any message to a named prospect · public statements on sensitive matters · testimonials · identifiable case studies · pricing announcements · discounts or offers · partnership commitments · influencer agreements · website changes · new integrations · credential changes · production data access.

## Outreach compliance note (required on every outreach draft)
- Channel and why it is appropriate (published business contact, inbound enquiry, existing relationship, partner channel).
- Jurisdiction check: B2B cold email rules differ. UK (PECR) and EU (ePrivacy/GDPR, e.g. Poland) restrict unsolicited marketing to individuals and sole traders; South Africa (POPIA) generally requires consent for electronic direct marketing to new contacts; Nigeria (NDPA), Kenya (DPA 2019), Ghana, Zambia and Zimbabwe have data-protection laws. When unsure, mark `Requires founder review` and propose a consent-friendly channel (public contact form, a comment on the business's own public post asking permission, a referral).
- WhatsApp: no unsolicited business-initiated WhatsApp to people who have not opted in (Meta policy). Instagram/Facebook DMs: one personal, non-automated message at most, no follow-up spam.
- Opt-out line on every email.
This note is a checklist, not legal advice. Unclear cases go to the founder.
