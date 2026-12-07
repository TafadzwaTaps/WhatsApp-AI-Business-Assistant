# KPI definitions

Rule: a metric with no data source is reported as **unavailable**, never 0. Each report names the source and date of every number.

## Funnel
| Stage | Definition | Current source |
|---|---|---|
| Website visitor | Unique visitor to wazibothq.com public pages in period | **Unavailable**: no web analytics installed |
| Qualified prospect | Prospect record meeting the fit criteria in `TARGET_AUDIENCE.md` | `marketing/leads/prospects/` |
| Registration | New business account created in period, excluding internal/test accounts | Founder-supplied admin export |
| Onboarding completed | Onboarding wizard finished | Admin export (field to confirm with engineering) |
| WhatsApp configured | Business can receive customer messages (shared-number keyword set up, or dedicated number connected) | Admin export |
| First customer conversation | First inbound message from a real (non-owner, non-test) customer | Admin export |
| First business outcome | First real order or booking from a customer | Admin export |
| Weekly active business (WAB) | Business with ≥ 1 real customer conversation **and** owner dashboard activity in the last 7 days | Admin export |
| Paying subscriber | Business with an active, paid Stripe subscription (not trial, not free) | Stripe / admin export |
| Retained customer | Paying subscriber still paying 30/60/90 days after first payment | Stripe |

## Revenue and cost
| Metric | Definition |
|---|---|
| MRR | Sum of monthly-equivalent subscription fees of paying subscribers (annual ÷ 12). **Never** includes order value processed for businesses (GMV). |
| GMV | Value of orders businesses processed through WaziBot. Product-usage metric only. |
| Trial-to-paid conversion | Trials that became paying within 14 days of trial end ÷ trials that ended in period |
| Activation rate | Registrations in cohort reaching "first customer conversation" within 14 days ÷ registrations in cohort |
| Churn (logo) | Paying subscribers who cancelled or lapsed in month ÷ paying subscribers at start of month |
| Marketing spend | Cash spent on marketing in period (default $0). Claude plan usage noted separately. |
| CAC | Marketing spend ÷ new paying subscribers. If spend is $0, report "$0 cash (time not costed)". |
| Payback period | CAC ÷ (average MRR per subscriber). Unavailable while there are no subscribers. |

## Social and content
Reach, impressions, profile visits, saves, shares, comments, link clicks, followers: from platform insights the founder pastes or (later) an authorised connector. Registrations attributed to a channel: **unavailable until UTM capture exists** (see engineering request ENG-REQ-002).

## UTM convention
```
https://wazibothq.com/signup?utm_source=<source>&utm_medium=<medium>&utm_campaign=<campaign>&utm_content=<content-id>
```
- source: instagram, linkedin, tiktok, facebook, youtube, email, partner-<name>, directory-<name>, google
- medium: organic_social, paid_social, email, referral, outreach, directory, bio_link
- campaign: lowercase_snake, `<theme>_<yyyymm>`, e.g. restaurant_automation_202612
- content: the content ID, e.g. mkt-20261208-ig-1
Lowercase only, no spaces, no personal data in any parameter.
