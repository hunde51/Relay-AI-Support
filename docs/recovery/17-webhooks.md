# 17 — Webhooks business rules

Branch `recovery/relayai-stabilization`. Follows docs 10–16. Scope: outgoing webhooks
(`app/api/webhooks.py`, `app/services/webhook_service.py`, `app/models/webhook.py`,
`deliver_webhook_task`, the doc 14 transactional staging used by the ticket service `Effects`).

## 1. Audit (before changes)

### 1.1 Where deliveries are staged, dispatched and sent

| Place | What it does |
|---|---|
| `ticket_service/core.py` `Effects.webhook` | builds a flat payload `{event, ticket_id, environment, **extra}` and calls `stage_deliveries` inside the ticket transaction (doc 14) |
| `ticket_service/core.py` `Effects.run` | after commit calls `dispatch_deliveries(db, ids)` |
| `webhook_service.stage_deliveries` | one `pending` row per active endpoint subscribed to the event; flush, no commit |
| `webhook_service.dispatch_deliveries` | `deliver_webhook_task.delay(id)`; on any Celery error delivers **inline** (any environment) |
| `webhook_service.deliver_webhook` | loads delivery + endpoint, POSTs with `httpx` (10 s, redirects not followed by default), sets `delivered`/`failed`, returns bool, never raises |
| `background/tasks.deliver_webhook_task` | `autoretry_for=(Exception,)`, `max_retries=3` — never fires because `deliver_webhook` returns False instead of raising |
| `api/webhooks.test_endpoint` | `create_delivery` (commits) then `deliver_webhook` **synchronously inside the HTTP request** |
| `webhook_service.trigger_webhook`, `create_delivery` | `trigger_webhook` unused; `create_delivery` used only by the test endpoint (commit per row) |

### 1.2 Events emitted today and their payloads

All ticket payloads: `{"event", "ticket_id", "environment", ...extra}`.

| Event | Emitted from | Extra keys |
|---|---|---|
| `ticket.created` | `crud.create_ticket` (every entry point: portal, `/v1`, widget, Gmail/Outlook) | — |
| `ticket.updated` | `crud.update_ticket` (fields) | changed fields, `status`, `change: "fields"` |
| `ticket.updated` | `core.apply_status` (any status change except → resolved) | `status`, `change` (`reopened`, `closed`, `status_changed`) |
| `ticket.updated` | `assign.assign_ticket` | `assignee_id`, `change` (`assigned`/`unassigned`) |
| `ticket.updated` | `status.escalate_ticket` | `status`, `priority`, `change: "escalated"` |
| `ticket.resolved` | `core.apply_status` (→ resolved) | `status` |
| `webhook.test` | `api/webhooks.test_endpoint` | `{"event", "organization_id"}` only |

Not emitted although offered by the frontend picker (`settings.tsx` `AVAILABLE_EVENTS`):
`ticket.escalated`, `ai.action_suggested`, `ai.action_executed`.

### 1.3 Permissions

Every `/webhooks/*` route uses `require_permission(Permission.WEBHOOKS_MANAGE)` → admin and
developer; viewer → 403. Scoping by `current_user["organization_id"]`. `webhooks:read` /
`webhooks:write` are reserved API scopes (not grantable, no `/v1` routes).

### 1.4 Frontend

`routes/_app/settings.tsx` Webhooks section: create (URL + checkbox picker over a hard-coded
list), list (`is_active`), test button, delete button, "Recent deliveries" (first 5 of the plain
array). `client.ts` `api.webhooks.*` (list/create/delete endpoints, list deliveries, test);
`queries.ts` hooks. Customer docs (`_public/docs/*`) mention webhooks only as reserved scopes
and in passing.

### 1.5 Gaps W1–W11

| Gap | Result |
|---|---|
| W1 URLs not validated, SSRF; test sends inside the request | **Confirmed.** `url: str`, no scheme/host/IP checks, no DNS check, no pinning. |
| W2 Any event strings | **Confirmed.** Including `[]` (the existing test even creates one with `events: []`). |
| W3 No retry policy | **Confirmed.** `deliver_webhook` returns False → Celery autoretry never fires; no `next_attempt_at`, no claim (two copies of the task both send). |
| W4 Signature without timestamp/ids, no payload version, ordering undocumented | **Confirmed.** `sha256=` HMAC over the body only. |
| W5 No pause/resume/edit/rotate/retry; plaintext secret | **Confirmed.** Secret stored in `webhook_endpoints.secret` as plain hex. |
| W6 Delete with deliveries → FK 500; no retention | **Confirmed.** `db.delete(ep)` with deliveries referencing it fails on PostgreSQL (`webhook_deliveries_endpoint_id_fkey`, no cascade). |
| W7 Delivery list capped at 100, no filters/attempt detail | **Confirmed.** |
| W8 No limits | **Confirmed.** No endpoint count, URL length, description, payload or response limits (`resp.text[:500]` after reading the whole body). |
| W9 Endpoints not split by environment | **Confirmed.** Test-key ticket events go to every endpoint; only the payload's `environment` key tells them apart. |
| W10 Suspended/closed organizations keep delivering; closure purge ignores webhooks | **Confirmed.** Neither `deliver_webhook` nor `purge_closed_organizations` / `customer_service.erase_closed_organizations` look at webhooks. |
| W11 Dead code | **Confirmed**, with a correction: `create_delivery` is still used (by the test endpoint), `trigger_webhook` and `_require_admin` are unused. |

New findings:

- **W12** — inline fallback in `dispatch_deliveries` runs in every environment, so in tests
  (no broker) a committed ticket change performs a real HTTP call to whatever URL is
  registered.
- **W13** — the frontend event picker offers three events that are never emitted.
- **W14** — the response body is read completely (`resp.text`) before being truncated, so a
  large or endless response body is held in memory.
- Dev database (read-only): 0 endpoints, 0 deliveries.

## 2. Rules (what the code now enforces)

All constants live in `app/core/webhook_policy.py`.

### 2.1 URL safety (W1, W8)

Checked on create, on URL change, on resume, on the test action and **before every delivery**:

- `https` only; `http` only when `ENVIRONMENT == "development"` **and** `WEBHOOK_ALLOW_INSECURE=true`.
- No `user:password@`; at most 2048 characters; a host is required.
- The host (or bare IP) is resolved; if **any** address is loopback, private (RFC 1918), link-local
  (incl. 169.254.169.254), CGNAT 100.64/10, multicast, reserved, unspecified, not globally
  routable, IPv6 ULA `fc00::/7`, IPv6 link-local, or an IPv4-mapped / NAT64 / 6to4 / Teredo form
  of those, the URL is refused.
- `WEBHOOK_ALLOW_PRIVATE_TARGETS=true` lets local development target localhost; ignored when
  `ENVIRONMENT == "production"`.
- Error: 422 `invalid_webhook_url` with `reason` = `scheme` | `credentials` | `too_long` |
  `invalid` | `resolves_to_private` | `unresolvable`.

Sending (`webhook_service.make_client` / `pinned_request`): the connection goes to the IP that was
just validated (DNS rebinding can't switch the target) with the original `Host` header and TLS SNI
(`sni_hostname` extension, so certificate checks use the host name); `follow_redirects=False`
(3xx = failure); connect timeout 5 s, total 10 s (`asyncio.wait_for`); proxies from the
environment are ignored; at most 64 KB of the response is read and 1 KB stored.

Limits per organization: 10 endpoints that are not deleted (409
`webhook_endpoint_limit_reached`, the organization row is locked while counting); events 1–7,
unique; description ≤ 200; serialized payload ≤ 256 KB (else the delivery is recorded `failed`
with `payload_too_large`, logged, never sent).

### 2.2 Event catalog and payload v1 (W2, W4, W9)

Catalog (`GET /webhooks/events`): `ticket.created`, `ticket.updated`, `ticket.resolved`,
`ticket.closed`, `ticket.reopened`, `ticket.assigned`, `ticket.escalated`. The four new events
are emitted by the ticket service **next to** `ticket.updated`, which keeps firing for every
change it covered (resolution keeps emitting only `ticket.resolved`, as before).
`webhook.test` is internal. Unknown/duplicate → 422 `invalid_webhook_event`; empty → 422
`webhook_events_required`.

| Change | Events |
|---|---|
| create | `ticket.created` |
| fields / customer | `ticket.updated` |
| assign / unassign | `ticket.updated` + `ticket.assigned` |
| escalate | `ticket.updated` + `ticket.escalated` |
| → resolved | `ticket.resolved` |
| → closed | `ticket.updated` + `ticket.closed` |
| reopen | `ticket.updated` + `ticket.reopened` |
| other status change | `ticket.updated` |

Payload v1: `id` (EVT-…, one per event: shared by all endpoints and every retry), `type`,
`api_version` `2026-12-15`, `created_at`, `organization_id`, `environment`,
`data.ticket` (id, title, status, priority, category, source, environment, customer_id,
assignee_id, sla_due_at, created_at, updated_at, resolved_at, closed_at), `data.changes`
(`{field: {from, to}}`), plus every legacy top-level key (`event`, `ticket_id`, `status`, and the
old extras such as `change`, `priority`, `assignee_id`). **No message bodies, no customer name or
email.** Delivery order is **not** guaranteed: receivers compare `data.ticket.updated_at`.

Environment routing: endpoint `environment` = `production` (default for new endpoints) | `test`
| `all`. An event goes to endpoints whose environment equals the event's or is `all`.

### 2.3 Signatures and secrets (W4, W5)

Headers: `X-RelayAI-Event`, `X-RelayAI-Event-Id`, `X-RelayAI-Delivery-Id` (stable across retries),
`X-RelayAI-Attempt`, `X-RelayAI-Timestamp`, `X-RelayAI-Signature-V2` =
`t=<ts>,v1=<HMAC-SHA256(secret, "<ts>." + body)>`, and the legacy `X-RelayAI-Signature`
(`sha256=` over the body, **deprecated**). Receivers verify V2, reject timestamps older than
5 minutes and dedupe on the event id (snippet in the customer docs, `docs/security`).

Secrets: `whsec_` + 32 random bytes, Fernet-encrypted at rest (`encrypt_webhook_secret`, same root
key as email tokens but HKDF label `relayai-webhook-secret`); returned only on create and
rotation. `POST …/rotate-secret` keeps the old secret valid for 24 h (two `v1=` values, new
first); audited without the secret.

### 2.4 Delivery (W3)

Statuses `pending → delivering → delivered | retrying | failed`, plus `canceled`; CHECK
constraint. At-least-once.

- **Claim**: `UPDATE … SET status='delivering', attempts=attempts+1 WHERE id=:id AND status IN
  ('pending','retrying') AND next_attempt_at <= now RETURNING attempts` — committed before the
  HTTP call; a second copy of the task gets no row and returns `skipped`.
- **Result**: written only `WHERE status='delivering' AND attempts=:n`, so a late result from a
  worker whose claim was given up is dropped.
- **Schedule** after a failed attempt: 1 min, 5 min, 30 min, 2 h, 6 h, 12 h, 24 h → 8 attempts,
  then `failed`. Retryable: network errors, timeouts, DNS failure at send time, 408, 429, 5xx.
  Not retryable: other 4xx, 3xx, `invalid_webhook_url`, `payload_too_large`.
- **Durability**: `next_attempt_at` stored; the next attempt is queued with a countdown, and the
  `webhook-maintenance-every-1m` beat re-dispatches anything due (30 s grace), so a lost Celery
  message only delays delivery. `deliver_webhook_task` has no `autoretry_for`.
- **Stale claims**: `delivering` for more than 2 minutes → `retrying` (or `failed` when no
  attempts remain), recorded as attempt `worker_lost`.
- **Attempt history**: `webhook_delivery_attempts` (attempt, started_at, duration_ms,
  response_status, error_code, response_excerpt ≤ 1 KB); the delivery row keeps the latest values.
- **Auto-disable**: an active endpoint with ≥ 20 consecutive failed attempts and failing for
  ≥ 3 days becomes `disabled`; its open deliveries are canceled (`endpoint_disabled`); audit
  `webhook.endpoint_disabled`; one organization notification (`webhook_endpoint_disabled`).
- **Suspended organization**: nothing is sent; deliveries stay pending (re-checked every 15 min)
  and are canceled after 72 h (`organization_inactive`).
- **Paused / disabled / deleted endpoint**: no new deliveries; open ones canceled
  (`endpoint_paused` / `endpoint_disabled` / `endpoint_deleted`).
- **Test action**: validates the URL, stages a `webhook.test` delivery and dispatches it like any
  other; 202 `{delivery_id, status}`. Inline sending only when Celery is unavailable **and**
  `ENVIRONMENT == "development"` (W12).

### 2.5 Lifecycle, history, retention (W5, W6, W7, W10, W11)

Endpoint status `active | paused | disabled | deleted` (CHECK); `is_active` kept in step
(CHECK `is_active = (status = 'active')`). Soft delete: status `deleted`, secret cleared, open
deliveries canceled, hidden, repeat → 204, history kept. Retention (maintenance): finished
deliveries and their attempts older than 30 days are deleted; a deleted endpoint is removed
once it has no deliveries. Organization closure (30 days, same rule as docs 13/15): endpoints,
deliveries and attempts deleted by `webhook_service.purge_closed_organizations`, run from the
knowledge maintenance task next to the customer erasure. Dead code removed: `trigger_webhook`,
`create_delivery`, `_require_admin`.

## 3. Decisions (defaults applied without asking)

| # | Decision |
|---|---|
| D1 | The four new events are emitted in this change (catalog = 7 events). `ticket.assigned` also fires on unassignment (`to: null`). Resolution keeps emitting only `ticket.resolved` (doc 14 behaviour, unchanged). |
| D2 | Legacy payload keys kept in full (not only `event`/`ticket_id`/`status`): the old extras (`change`, `priority`, `assignee_id`, changed fields) stay at top level; `status` is added to every payload. |
| D3 | Body serialization unchanged (`json.dumps` defaults) so the legacy signature semantics don't move. |
| D4 | `is_active` column kept and constrained to match `status` (safer for downgrade and raw readers). |
| D5 | DNS failure **at send time** is retryable (`dns_error`); a private/blocked address or a bad scheme at send time fails at once (`invalid_webhook_url`). Unresolvable at create → 422. |
| D6 | The connection is pinned to the first validated address; no port restriction; environment proxies ignored. |
| D7 | Retry-After is honoured for 429 and 503: delay = max(schedule, min(Retry-After, 1 h)). |
| D8 | Manual retry needs an **active** endpoint (paused/disabled: resume first; deleted: refused) and refuses `payload_too_large`. Bonus window = 3 attempts (now, +1 min, +5 min), implemented with a `max_attempts` column. |
| D9 | Auto-disable counts failed **attempts** (any success resets); a `failing_since` column marks the start of the streak; `payload_too_large` doesn't count. |
| D10 | The notifications table has no role targeting: one organization-wide notification instead of one per admin. |
| D11 | Suspended organization: 72 h counted from the delivery's creation. |
| D12 | Stale claim: the lost attempt counts against the schedule (`worker_lost`). |
| D13 | Pause only from `active` (idempotent when paused); a disabled endpoint can only be resumed (409 `webhook_endpoint_not_active`). Test only for active endpoints. |
| D14 | Rotating again within 24 h drops the older previous secret (at most two valid secrets). |
| D15 | Retention removes only finished deliveries; open ones are never purged. |
| D16 | The endpoint limit counts active + paused + disabled; deleting frees a slot. |
| D17 | Delivery history includes deliveries of deleted endpoints. The detail's attempt list is `attempt_history` because `attempts` is the existing integer field. |
| D18 | `/webhooks` added to the error-envelope prefixes: request validation errors there are now `{"code": "validation_error", ...}` instead of FastAPI's list. |
| D19 | New secrets are `whsec_` + `token_urlsafe(32)`; legacy hex secrets keep working; the HMAC key is the whole secret string. |
| D20 | New `GET /webhooks/events` so the frontend picker shows the server's catalog. |
| D21 | Migration: legacy pending deliveries older than 72 h are canceled (`legacy_expired`) rather than fired late; unknown statuses → `failed` (`legacy_status`). |
| D22 | Webhooks stay portal-only; `webhooks:read`/`webhooks:write` remain reserved API scopes (customer docs already say so). |
| D23 | Frontend: the settings section moved into `components/developer/WebhooksSection.tsx`; the Integrations page (a second caller of the delivery list) was updated in the same change. |

## 4. Endpoints (all WEBHOOKS_MANAGE = admin, developer; viewer 403; another organization 404)

| Method | Path | Result / errors |
|---|---|---|
| GET | `/webhooks/events` | **new** `{events, api_version}` |
| GET | `/webhooks/endpoints` | array (unchanged shape, + fields); deleted hidden |
| POST | `/webhooks/endpoints` | 201 + `secret` once; 422 `invalid_webhook_url` / `invalid_webhook_event` / `webhook_events_required` / `invalid_webhook_description` / `validation_error`; 409 `webhook_endpoint_limit_reached` |
| GET | `/webhooks/endpoints/{id}` | **new**; no secret; 404 `webhook_endpoint_not_found` |
| PATCH | `/webhooks/endpoints/{id}` | **new**; url (re-validated), events, description, environment |
| POST | `/webhooks/endpoints/{id}/pause` | **new**; cancels open deliveries; 409 for disabled |
| POST | `/webhooks/endpoints/{id}/resume` | **new**; paused/disabled → active; URL re-validated (422) |
| POST | `/webhooks/endpoints/{id}/rotate-secret` | **new**; new secret once; old valid 24 h |
| DELETE | `/webhooks/endpoints/{id}` | 204, soft delete, repeat 204 (was: hard delete, FK 500 with history) |
| POST | `/webhooks/endpoints/{id}/test` | 202 `{delivery_id, status}` (no longer sends in the request); 409 not active; 422 URL |
| GET | `/webhooks/deliveries` | **contract change**: `{items, total, page, page_size, pages}`; filters `endpoint_id`, `status`, `event_type`, `created_from`, `created_to`; page_size 1–100 (25) |
| GET | `/webhooks/deliveries/{id}` | **new**; payload, attempt_history, next_attempt_at, error_code; 404 `webhook_delivery_not_found` |
| POST | `/webhooks/deliveries/{id}/retry` | **new**; 202; 409 `delivery_not_retryable` (`reason`: status / endpoint_* / payload_too_large) |

Endpoint responses add `status`, `environment`, `description`, `consecutive_failures`,
`last_delivery_at`, `last_success_at`, `disabled_at`, `secret_rotated_at`,
`previous_secret_expires_at`, `updated_at`. Delivery items add `event_id`, `max_attempts`,
`error_code`, `next_attempt_at`, `last_attempt_at`, `completed_at`.

## 5. Files

- New: `app/core/webhook_policy.py`, migration `a5b6c7d8e9f0_webhooks_lifecycle_delivery.py`,
  `tests/test_webhook_rules.py`, `frontend/src/components/developer/WebhooksSection.tsx`, this doc.
- Backend changed: `app/models/webhook.py` (+ `WebhookDeliveryAttemptORM`, registered in
  `app/models/__init__.py`, `app/db/models.py`), `app/services/webhook_service.py` (rewritten),
  `app/api/webhooks.py` (rewritten), `app/core/encrypt.py` (webhook helpers),
  `app/core/config.py` (2 settings), `app/main.py` (envelope prefix),
  `app/background/tasks.py` (task without autoretry, maintenance task, closure purge),
  `app/background/celery_app.py` (beat), `app/services/ticket_service/{core,crud,assign,status}.py`
  (payload v1, changes, new events).
- Tests changed: `tests/conftest.py` (autouse `webhook_sandbox`), `tests/test_phase3_webhooks.py`,
  `tests/test_auth_postgres_concurrency.py` (+2).
- Frontend changed: `lib/api/client.ts`, `lib/queries.ts`, `routes/_app/settings.tsx`,
  `routes/_app/integrations.tsx`, `routes/_public/docs/security.tsx`.

## 6. Migration `a5b6c7d8e9f0` (revises `f4a5b6c7d8e9`)

See the module docstring. Verified on a throwaway PostgreSQL database
(`relayai_migverify_a5b6`, dropped afterwards) seeded with: 4 endpoints with plaintext secrets
(one inactive, one with only an unknown event, one with an unknown + a duplicate event), 5
deliveries (delivered, failed, recent pending, 6-week-old pending, unknown status `queued`).

- Upgrade logged: 4 secrets encrypted; 3 unknown/duplicate names removed from 2 endpoints;
  1 endpoint left without events paused; 1 pending kept (due), 1 old pending canceled
  (`legacy_expired`), 1 unknown status → failed. **25/25 checks** (row counts kept, statuses,
  `environment = all`, events cleaned, plaintext column gone, every secret a Fernet token and
  none containing the plaintext, last_delivery/last_success backfilled, event ids, completed_at,
  CHECKs refuse bad status / is_active mismatch / bad environment / negative failures, indexes,
  attempts table + unique + FK).
- The application decrypted all 4 secrets back to their original values.
- `alembic check`: only the known `ix_api_request_logs_request_id` drift (unrelated, pre-existing).
- Downgrade: 4 secrets decrypted back into the plaintext column, columns/table dropped,
  canceled → failed; then re-upgrade: **25/25** again (round-aware checks: the downgrade drops
  `error_code`, so D5 keeps `failed` without its code and D4 stays `failed`).
- Dev database (`relayaisupport_db`): **applied** on 2026-12-15 after a backup at `~/relayai_before_a5b6.dump` (42 tables). The database had 0 endpoints and 0 deliveries, so the migration logged 0 secrets encrypted, 0 events removed, 0 deliveries changed. Other row counts unchanged (4 tickets, 3 audit logs, 5 usage events); 6 webhook CHECKs, 2 indexes and the attempts table exist; the plaintext `secret` column is gone; `alembic current` = `a5b6c7d8e9f0 (head)`; `alembic check` shows only the existing `ix_api_request_logs_request_id` drift.

## 7. Verification

- `tests/test_webhook_rules.py`: 77 passed (URL rules incl. 16 blocked ranges, DNS rebinding,
  pinning/SNI, redirects, response limits, events, environment routing, payload v1, specific
  events, V2 + legacy signatures, rotation overlap, encryption, schedule, Retry-After, 8 attempts,
  claim under a concurrent duplicate, lost message, stale claim, payload too large, pause/resume,
  auto-disable, delete, patch, manual retry, suspended organization, closure purge, history,
  retention, viewer 403, cross-organization 404 on every route, ticket rollback/commit).
- PostgreSQL opt-in (`test_auth_postgres_concurrency.py`): 8 workers claiming one delivery →
  exactly one HTTP send; 8 parallel creates at 8/10 → exactly 2 succeed. Module 22/22 in 3 of 3
  runs.
- Existing tests updated: `test_phase3_webhooks.py` — `events: []` is now 422 (used a real event),
  deliveries list is paginated (read `items`).
- Frontend: `tsc` — only the 4 errors already at HEAD. ESLint (HEAD → now): client.ts 19→19,
  queries.ts 30→30, settings.tsx 185→159, integrations.tsx 18→17, docs/security.tsx 3→0
  (formatted), WebhooksSection.tsx new 0.
- Full backend suite with live PostgreSQL and Redis opt-ins: **705 passed, 9 skipped, 0 failed** (2026-12-15; before: 626 passed; +77 webhook rule tests, +2 PostgreSQL concurrency tests). The 9 skips are the same opt-in infrastructure tests as in docs 12–16.

## 8. Limitations

- No ordering guarantee (documented); receivers must compare `updated_at`.
- At-least-once only: a receiver that answers 2xx after our 10 s timeout gets the event again.
- No API access to webhooks (`webhooks:*` reserved).
- No published outbound IP allow-list; sending is pinned per attempt but comes from whatever
  egress the workers use.
- Connection pinned to the first resolved address only (no fallback to the other addresses).
- Auto-disable notification is organization-wide, not addressed to admins only.
- Payload contains IDs only; receivers needing customer details must call the API.
- Downgrading the migration loses error codes, attempt history and lifecycle state (paused vs
  disabled vs deleted all become `is_active = false`).
- The Celery `.delay` call blocks ~20 s when the broker is unreachable (pre-existing, affects
  every task); webhook dispatch then falls back to the maintenance task.

## 9. Status

`IMPLEMENTATION_STATUS.md`: Webhooks entry rewritten, update line added. Migration
`a5b6c7d8e9f0` applied to the dev database on 2026-12-15.
