# P0: Graph API default moved from v18.0 to v25.0 (2026-12-13)

Status: **changed in the working tree and tested with mocks. Not committed, not deployed. No authenticated or live Meta call was made.**

## Sources (official pages, fetched 2026-12-13 through a summarising fetcher)
- https://developers.facebook.com/docs/graph-api/changelog/versions
- https://developers.facebook.com/docs/graph-api/changelog
- https://developers.facebook.com/docs/graph-api/guides/versioning
- https://developers.facebook.com/documentation/business-messaging/whatsapp/changelog
- https://developers.facebook.com/docs/whatsapp/cloud-api/changelog

## Verified from those pages
- v18.0: released 12 Sep 2023, expired **26 Jan 2026**. Calls to an expired version are "defaulted to the next oldest, usable version".
- Expiry of other versions: v19.0 21 May 2026, v20.0 24 Sep 2026, v21.0 21 Jan 2027, v22.0 20 May 2027, v23.0 8 Oct 2027, v24.0 18 Feb 2028, v25.0 **29 Jul 2028**.
- Latest is v27.0 (4 Nov 2026) on the changelog page. The versions table fetched the same day stopped at v26.0.
- Version-gated WhatsApp entries above v18: v21.0 (authentication-template `supported_apps`; `data_localization_region` removed from `/register`), v23.0 (error 132018), v24.0 (status webhooks omit `conversation` outside free-entry-point windows; portfolio messaging limits; error 131059). None found for v25.0.

## Not verified
- That the changelog summaries are complete (the fetcher condenses long pages).
- Actual responses, token permissions, template behaviour and webhook payloads on v25.0.
- The Meta app dashboard's API version (webhook payload versions are configured there, not by `WA_GRAPH_VERSION`).
- The value of `WA_GRAPH_VERSION` in Render.

## Impact on fields WaziBot uses
No change found that affects them. The code reads `statuses[].id/status/errors[].code/title` (not `conversation` or `pricing`), `messages[0].id`, `error.*`, and media `url/mime_type/file_size`. It sends text, image (link), document (id) and template messages, and uploads media. It sends no interactive messages, registers no numbers, manages no templates through the API and has no Embedded Signup.

## Inventory
All Graph URLs go through `backend/core/wa_version.py::graph_url`: `main.py` (send), `integrations/whatsapp.py` (send, media upload, document), `services/whatsapp_service.py` (media lookup, voice and image), `services/whatsapp_catalog.py`, `services/wa_templates.py`, `growth/reengagement.py`, `growth/cart_recovery.py`, `routes/admin_routes.py` and `routes/business_routes.py` (phone-number lookup). No literal version was found in `static/` or in the mobile app (`Wazibot-Mobile/frontend`).

## Staged rollout (each step needs owner approval)
1. Before deploying, read `WA_GRAPH_VERSION` in Render. **If it is set, it overrides the new default** and can keep production on an old version. If ABSENT, deploying this change moves production to v25.0 at once.
2. To stage safely: set `WA_GRAPH_VERSION=v18.0` in production before the deploy (keeps current behaviour).
3. On staging with a test number (default, so v25.0): send text, product image and invoice PDF; receive text, image, voice note and a button/list reply; check sent/delivered/read/failed statuses; send an approved template; run both diagnostics routes; test a dedicated and a shared number, opt-out, handoff, order notification and a scheduled campaign.
4. In a quiet period remove the production override (or set `v25.0`). Watch `wa.failed`, "WhatsApp delivery failed", media warnings and message status updates for at least an hour.

## Rollback
Set `WA_GRAPH_VERSION=v24.0` (usable until 18 Feb 2028). Setting `v18.0` restores the previous request URLs, but that version is expired and relies on Meta redirecting it. The value is read per call; applying an environment change on Render may still restart the service.
