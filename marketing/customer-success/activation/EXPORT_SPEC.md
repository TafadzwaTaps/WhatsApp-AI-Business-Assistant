# Activation export: what to give the marketing team

Used by `/marketing-activation` and `python marketing/tools/mkt.py activation <file.csv>`.
Save the CSV anywhere under `marketing/customer-success/activation/records/` (git-ignored). **Never commit it.**

Minimum fields only. Use a reference instead of the business name if you prefer (`B01`, `B02`…); keep the mapping yourself.

| Column | Meaning | Example |
|---|---|---|
| business_ref | Your reference or business name | B07 |
| industry | Category | restaurant |
| country | ISO code | ZW |
| signup_date | YYYY-MM-DD | 2026-11-12 |
| onboarding_done | yes/no | yes |
| products | Number of products/services | 12 |
| whatsapp_configured | Shared-number keyword live or own number connected: yes/no | yes |
| customer_convos_7d | Real customer conversations, last 7 days | 3 |
| customer_convos_30d | Same, last 30 days | 9 |
| orders_or_bookings_30d | Real orders + bookings, last 30 days | 2 |
| trial_ends | YYYY-MM-DD | 2026-12-12 |
| plan | trial / free / starter / growth | trial |
| is_test | yes for your own or internal test accounts | no |

Where to get it: Super Admin (businesses list and the "never activated" outreach view) or a read-only database query you run yourself. Marketing never queries the database. If a column is hard to get, leave it empty; the tool treats empty as "no/0" and says so.

A one-click Super Admin CSV export with exactly these columns would remove the manual step. It would be a small engineering request (ENG-REQ-003, not yet raised).
