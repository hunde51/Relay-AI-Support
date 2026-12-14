# 14 — Ticket business rules

Branch `recovery/relayai-stabilization`. Follows doc 13 (knowledge documents). Scope: make
ticket logic reliable across every entry point before any LangGraph work. The LangGraph graph
itself is not changed.

## 1. Audit (before changes)

### Write paths

| Entry point | Code | Operations | Checks before | Side effects |
|---|---|---|---|---|
| Portal | `api/tickets.py` → `ticket_service` → `ticket_repository` | create, PATCH status/priority/category, assign, resolve, close, escalate, add message | org-scoped ticket lookup, RBAC `tickets:write`, monthly limit (create) | WebSocket broadcast, webhook (`trigger_webhook`), usage increment |
| `/v1` API | `api/external.py` | create | scope `tickets:write`, key environment stored on the ticket | same as portal create + request log |
| Widget | `api/widget.py` → `widget_service` | create (+ initial customer message), customer follow-up message | widget key / session token, org active | AI run queued |
| Gmail / Outlook | `email_service._process_*_message` | create (one per inbound email) | dedup by provider message id | ticket create effects; replies sent by `send_reply` |
| AI actions | `ai_service` (approved actions) | resolve, escalate, customer reply, internal note | action approval | same as portal |
| AI tools | `tool_service` handlers | status, priority, assign, resolve, internal note, customer reply | org check on every referenced id (`_assert_tool_targets_in_org`) | same as portal |

The repository functions each load the ticket by id (no org predicate, no row lock), change
it, add a `TicketEventORM` and commit.

### Known gaps: confirmed / corrected

| Gap | Result |
|---|---|
| T1 internal notes emailed | **Confirmed.** `ticket_service.add_message` calls `email_service.send_reply` for every message; `is_internal` is not passed. |
| T2 assignee not validated | **Confirmed.** Portal stores any string. Unknown ids fail the FK on PostgreSQL (500). The tool path checks the organization only (a viewer or deactivated member is accepted). No unassign; `ticket_assignments` never written. `tests/test_phase2.py` expects `USR-FAKE001` to be accepted (SQLite has no FK enforcement). |
| T3 no state machine | **Confirmed** for PATCH, resolve, close, escalate and the `update_ticket_status` tool. |
| T4 timestamps | **Confirmed.** Only `set_status` sets `resolved_at`/`closed_at`; nothing clears them. |
| T5 sender from client | **Confirmed.** Also: AI replies and AI notes are stored as `sender_type="agent"`. |
| T6 actor | **Confirmed.** Every event is `actor_type="agent"`, `actor_user_id` never set; PATCH with unchanged values still writes events. |
| T7 message/state | **Confirmed.** |
| T8 email threading | **Confirmed.** `provider_thread_id` is stored, never read. |
| T9 input limits | **Confirmed.** `/v1` builds `TicketCreate` inside the handler, so an invalid priority raises a pydantic error → 500. Email subjects/bodies are not length-checked either. |
| T10 limit / usage | **Confirmed, with detail.** On the portal path the ticket is committed first; `increment_tickets_created` only flushes and nothing commits afterwards unless a webhook endpoint exists (`create_delivery` commits), so the increment is usually rolled back. `/v1`, widget and email get it committed by a later step. The poller swallows the 402 and leaves the email unread, so it is retried every poll. |
| T11 lost updates | **Confirmed.** No `FOR UPDATE` anywhere in the ticket code. |
| T12 portal environments | **Confirmed.** |
| T13 / T14 | **Confirmed.** |
| T15 side effects | **Corrected.** Webhook deliveries are created *after* the ticket commit, each in its own commit (`create_delivery`), then queued; a failure there is swallowed (`except: pass`), so a committed change can silently have no webhook. Close fires `ticket.updated` and no WebSocket event; assign fires no webhook. |
| T16 | **Confirmed.** Ticket ids: `TKT-` + 6 hex. |

### Additional findings

- Widget tickets store the visitor's text twice (ticket `message` and a first customer
  message). Left as is (the widget UI shows the message list).
- `api/ai.py` tool invocation and `ai_service` actions pass ticket ids that were already
  org-checked; the service now re-checks with the organization anyway.

## 2. Decisions

Defaults from the spec were applied without stopping; these are the choices the spec left open.

| # | Decision | Why |
|---|---|---|
| D1 | The portal list `GET /tickets` defaults to `environment=production`; `?environment=test` shows test tickets. Portal-created tickets are always production. | Test traffic from `relayai_test_…` keys no longer mixes into the agent queue. |
| D2 | Test-environment tickets do **not** count toward `monthly_ticket_limit` or `usage_records.tickets_created`. | Test keys exist for integration work; billing them would punish testing. |
| D3 | No new webhook event names. Status, assignment and escalation changes are sent as `ticket.updated` with a `change` field (`status_changed`, `closed`, `reopened`, `assigned`, `unassigned`, `escalated`, `fields`); `ticket.resolved` and `ticket.created` are unchanged. | The webhook endpoint schema only allows the existing event names, so existing subscribers keep working. |
| D4 | A **role change to viewer** also unassigns the member's unfinished tickets (like deactivation and removal). | Viewers can't be assignees, so leaving them assigned breaks the rule. |
| D5 | New `GET /tickets/assignees` (admin and developer) lists active admins and developers for the picker. | `/members` is admin-only, so developers couldn't fill the picker. |
| D6 | The 422 `validation_error` envelope (`{code, message, field_errors}`) applies only to `/tickets…` and `/v1/tickets…`; every other route keeps FastAPI's default list. | The spec says not to change unrelated response shapes. |
| D7 | `/v1` writes use the message sender `agent` (no user); the event `actor_type` is `api_key` and the key id goes in event metadata. | `ticket_messages.sender_type` stays agent/customer/ai/system (spec), while the timeline still shows that a key acted. |
| D8 | When the ticket limit is reached for an inbound email, the email is stored in `email_messages` with `ticket_id = NULL`. It is marked read and a warning is logged. | The poller deduplicates on `email_messages`, so the email is not retried forever and stays visible for follow-up. |
| D9 | `PATCH status` may reopen a **resolved** ticket (to open or in_progress). A **closed** ticket can only be reopened with `POST /reopen`. | This follows the transition table; reopening a closed ticket is a deliberate action with a window. |
| D10 | Idempotency keys are purged by the existing 5-minute `knowledge_maintenance_task` (beat). | The spec says to use an existing task; this one already runs every 5 minutes. |
| D11 | `delivery_status` is a stored column (`sent` / `failed` / NULL) and not just part of the response. | The failure must still show after a page reload. |
| D12 | The idempotency key scope is (organization, environment, key) for both portal users and API keys; the request hash includes the body, `customer_id` / `customer_email`, and the environment. | This is the spec's unique index. A portal user and a production key in one organization share the scope, which is what a client retrying a request expects. |
| D13 | Reopen permission matches the other write actions (admin and developer, `tickets:write`). | The permission matrix is unchanged. |
| D14 | An inbound email to a **closed** thread opens a new ticket whose `ticket_created` event metadata has `previous_ticket_id`. A **resolved** thread is reopened by the reply (a customer reply on a resolved ticket goes to `open`). | These are the spec's message rules. |
| D15 | Escalating a ticket that is already `critical` and `in_progress` is a no-op (200, no event). Escalating a resolved or closed ticket returns 409 `invalid_status_transition`. | Same-state no-op rule. |
| D16 | `MessageCreate.sender_type` is still accepted and ignored (deprecated). The frontend no longer sends it. | Backward compatibility. |
| D17 | Widget tickets keep storing the visitor's text twice (ticket `message` plus the first customer message). | It is out of scope, and the widget UI reads the message list. |

## 3. What was implemented

### One rule module — `app/core/ticket_policy.py`
This module holds the statuses and the transition table, the reopen window (30 days), priorities, categories and sources, the SLA hours, the input limits, the sender and internal-note rules, the assignable roles, the ticket id format, and the idempotency settings. It also defines:
- the `Actor` value object, which records who is acting: agent, customer, ai, system or api_key;
- `TicketRuleError`, which renders as `{"detail": {code, message, …extra, request_id}}`.

Every ticket write goes through `app/services/ticket_service`: portal, `/v1`, widget, Gmail/Outlook ingest, `ai_service` actions, `tool_service` handlers and membership changes. Each write takes an `organization_id` and an `Actor`.

### Stage 2 — state machine and timestamps
- `core.apply_status` is the only place a status changes. PATCH, resolve, close, reopen, escalate, message side effects and AI tools all call it.
- A refused transition returns 409 `invalid_status_transition` with `from` and `to`. A closed ticket older than 30 days returns 409 `ticket_closed_final`.
- A request for the current status is a no-op: no event, no webhook.
- Timestamps:
  - entering resolved sets `resolved_at`;
  - entering closed sets `closed_at`, and `resolved_at` if it was empty;
  - a reopen clears both and writes a `ticket_reopened` event.
- New endpoint `POST /tickets/{id}/reopen`. It accepts only resolved or closed tickets.

### Stage 3 — assignment
- The assignee must belong to the same organization, be active and not removed, and have the role admin or developer. Otherwise the response is 422 `invalid_assignee`, which is the same for unknown ids and other organizations' ids.
- `assignee_id: null` unassigns. Assigning the current assignee is a no-op.
- `ticket_assignments` history is now written: the previous active row gets `is_active = false`, and a new row records `assigned_by_user_id` (the table has no `unassigned_at` column; the time is in the timeline event).
- `membership_service` unassigns a member's unfinished tickets in the same transaction when the member is deactivated, removed or demoted to viewer. The `unassigned` event has `actor_type = system` and a reason in its metadata.

### Stage 4 — messages, sender identity, first response, email
- The sender comes from the actor and never from the request body:
  - portal: `agent` with `sender_user_id`;
  - widget and inbound email: `customer` with `sender_customer_id`;
  - AI service and tools: `ai`;
  - automatic changes: `system`.
- A customer can't write an internal note (422 `internal_not_allowed`). Internal notes are never emailed, and the widget already filters them out.
- `first_response_at` is set only by the first customer-visible agent or AI message.
- Status side effects (recorded as `system` events with `trigger` metadata):
  - an agent reply on open or in_progress moves the ticket to `waiting_on_customer`;
  - a customer reply on `waiting_on_customer` moves it to `in_progress`;
  - a customer reply on `resolved` moves it to `open`.
- A message on a closed ticket returns 409 `ticket_closed`.
- Email threading: `email_service.ingest_inbound_email` (shared by Gmail and Outlook) finds the ticket by integration and provider thread. It adds the email to that ticket, or opens a new ticket with `previous_ticket_id` if the thread's ticket is closed.
- Email delivery: the message is committed first, then `send_reply` runs. A failure or False result is logged and stored as `delivery_status = "failed"` with a `message_delivery_failed` event. The API still returns 201.

### Stage 5 — creation
- Input limits use shared schema types: titles 1–200 and bodies 1–20,000 characters (trimmed), search at most 200. A violation returns 422 `validation_error` with `field_errors`.
- `/v1` priority and category are enums, so an invalid value returns 422 instead of 500.
- Customer link:
  - portal `customer_id` must belong to the same organization, otherwise 422 `invalid_customer`;
  - `/v1` accepts `customer_email` and `customer_name` and upserts the customer (email trimmed and lowercased, race-safe). An invalid email returns 422 `invalid_customer`.
- Quota and usage, in one transaction:
  1. lock the period's usage row (`INSERT … ON CONFLICT DO NOTHING`, then `SELECT … FOR UPDATE`);
  2. check `monthly_ticket_limit`;
  3. insert the ticket;
  4. `UPDATE usage_records SET tickets_created = tickets_created + 1`;
  5. commit.
  This is the same for portal, `/v1`, widget and email. Over the limit returns 402 `ticket_limit_exceeded` with `current`, `limit` and `plan`.
- Idempotency: the `Idempotency-Key` header (1–255 characters) on `POST /tickets` and `POST /v1/tickets`.
  - Same key and same request within 24 h: the original ticket, status 200, header `Idempotent-Replay: true`.
  - Same key with a different request: 409 `idempotency_key_reused`.
  - Concurrent duplicates are settled by the unique index (rollback, then replay).
- Ticket ids: `TKT-` plus 10 hex characters, with up to 3 attempts. If all fail, 503 `ticket_id_unavailable`.

### Stage 6 — concurrency, audit trail, side effects
- Every mutation loads the ticket with `SELECT … FOR UPDATE` (`populate_existing`), scoped to the organization. A missing or foreign ticket returns 404 `ticket_not_found`.
- Events record the real actor (see the Actor model above). Unchanged values produce no events.
- Webhook delivery rows are staged inside the ticket transaction (`webhook_service.stage_deliveries`). Celery dispatch and WebSocket broadcasts run only after the commit (`ticket_service.core.Effects`); failures are logged, not swallowed. A rolled-back change leaves no delivery rows.
- Assign and close now send webhooks and broadcasts, consistent with the other actions.

### Stage 7 — SLA and escalation
- `sla_due_at` is `created_at` plus the priority's hours (critical 4, high 24, medium 72, low 120). It is set on create, recomputed when the priority changes or on escalation, and left unchanged on resolve and close.
- Responses include `sla_breached` and `sla_remaining_seconds`. Both are null or false once the ticket is resolved or closed.
- Escalate does four things:
  - raises the priority one level;
  - moves open or waiting tickets to `in_progress`;
  - recomputes the SLA;
  - records a `ticket_escalated` event (old and new priority, status change in metadata) and sends a `ticket.updated` webhook with `change: escalated`.

### Stage 8 — migration
See §5.

### Frontend (`tickets.$id.tsx`, `client.ts`, `queries.ts`)
- 409 and 422 messages from the envelope are shown as toasts.
- A Reopen button appears for resolved and closed tickets.
- The assignee picker is a dropdown from `/tickets/assignees`, with an Unassign option.
- The ticket shows the SLA due time and the time left or breached.
- A failed email delivery shows an "email not delivered" badge.
- There is an Internal note toggle. The reply box is disabled on closed tickets.
- `sender_type` is no longer sent.
- `tsc` still has the 4 errors that exist at HEAD. **Correction (doc 15):** the ESLint comparison first reported here used the `unix` formatter, which is not installed, so it counted nothing. Re-run with the default formatter: the only new findings are `prettier/prettier` formatting in `tickets.$id.tsx` (108 → 121; the file was never prettier-formatted); no other rule. `client.ts` and `queries.ts` formatting was cleaned up in doc 15.

## 4. Endpoints and error codes

| Endpoint | Change |
|---|---|
| `POST /tickets` | `Idempotency-Key` header and optional `customer_id`. 201 for a new ticket, 200 with `Idempotent-Replay: true` for a replay. Errors: 402 `ticket_limit_exceeded`, 409 `idempotency_key_reused`, 422 `validation_error`, `invalid_customer`, `invalid_idempotency_key`, 503 `ticket_id_unavailable`. |
| `GET /tickets` | `environment` defaults to `production`. `search` is at most 200 characters. |
| `GET /tickets/assignees` | **New.** Active admins and developers: `[{id, name, email, role}]`. |
| `PATCH /tickets/{id}` | Goes through the state machine: 409 `invalid_status_transition` or `ticket_closed_final`. No-op when nothing changes. |
| `POST /tickets/{id}/messages` | The sender comes from authentication (`sender_type` is ignored). 409 `ticket_closed`. The response adds `delivery_status`. |
| `POST /tickets/{id}/assign` | `assignee_id` may be null. 422 `invalid_assignee`. |
| `POST /tickets/{id}/resolve`, `/close` | 409 `invalid_status_transition`. Closing a closed ticket is a no-op. |
| `POST /tickets/{id}/reopen` | **New.** 200, or 409 `invalid_status_transition` or `ticket_closed_final`. |
| `POST /tickets/{id}/escalate` | Raises the priority. 409 on resolved or closed tickets. |
| all `/tickets/{id}…` | 404 `ticket_not_found` for other organizations' tickets. |
| `POST /v1/tickets` | `Idempotency-Key`, `customer_email` and `customer_name`; priority and category are enums. Same codes as the portal. |
| `POST /widget/tickets`, widget messages | 402 at the limit; 409 `ticket_closed`. |
| Ticket and message responses | New fields: `sla_breached` and `sla_remaining_seconds` on tickets, `delivery_status` on messages, `metadata` on timeline events. |

## 5. Migration `e2f3a4b5c6d7_ticket_business_rules` (revises `d1e2f3a4b5c6`)

**Upgrade:**
- Normalises legacy values before adding constraints:
  - status, priority, category and source are trimmed and lowercased; unknown values become `open` / `medium` / `general` / `manual`;
  - an unknown message `sender_type` becomes `agent` if `sender_user_id` is set, otherwise `system`.
- Fills `resolved_at` and `closed_at` from `updated_at` where the status needs them, and clears them where it doesn't.
- Backfills `sla_due_at` where it is NULL.
- Adds the CHECK constraints `ck_tickets_status`, `ck_tickets_priority`, `ck_tickets_category`, `ck_tickets_source` and `ck_ticket_messages_sender_type`.
- Adds the column `ticket_messages.delivery_status`.
- Creates the table `ticket_idempotency_keys` with unique `(organization_id, environment, key)` and an index on `created_at`.
- Creates `ix_tickets_org_status` if it doesn't exist.
- No rows are deleted.

**Downgrade:** drops what the upgrade added. The normalised values and backfilled timestamps stay.

**Verified** on a throwaway PostgreSQL database (created and dropped by the script):
- seeded legacy rows (bad casing, unknown values, missing timestamps);
- upgrade → values normalised, constraints reject bad inserts, SLA backfilled, idempotency unique index enforced;
- downgrade → objects gone, data intact;
- upgrade again: all 12 checks passed.

`alembic check` after the upgrade shows only the existing `ix_api_request_logs_request_id` drift, which this change didn't introduce.

**Applied to the dev database** (`relayaisupport_db`) on 2026-12-14, after a backup at `~/relayai_before_e2f3.dump`. Before and after, the row counts are unchanged (4 tickets, 0 messages, 6 events). All 4 tickets got SLA due dates (high 24 h, medium 72 h), the resolved ticket has `resolved_at`, and all 5 CHECK constraints, the idempotency table, the `delivery_status` column and `ix_tickets_org_status` exist. `alembic current` shows `e2f3a4b5c6d7 (head)`. `alembic check` still shows only the existing `ix_api_request_logs_request_id` drift.

## 6. Verification

- `tests/test_ticket_rules.py` (new, 42 tests) covers:
  - every PATCH transition (5×5), the reopen window, timestamps, no-ops and AI tool transitions;
  - assignee rules, history, and unassignment on deactivate, remove and demote;
  - sender forcing, internal-note rules, first response, waiting and reopen side effects, closed-ticket 409;
  - email threading, a closed thread opening a new ticket, no echo of inbound email, internal notes never emailed, send failure, email at the limit;
  - input limits, `/v1` enum 422, customer link and upsert, the portal production default;
  - 402 on portal, `/v1` and widget; test tickets not counted; `tickets_created` persisted on every path;
  - idempotency replay, reuse, per-environment scope, expiry and purge; id collision retry;
  - actors on events, webhooks staged in the transaction, no rows on rollback, dispatch after commit;
  - SLA by priority and recomputation, `sla_breached`, escalation rules;
  - 404 on all 10 ticket endpoints for another organization.
- PostgreSQL concurrency tests (`tests/test_auth_postgres_concurrency.py`, opt-in), stable over 3 repeated runs:
  - concurrent status and priority PATCHes: no lost update, one event each;
  - close and waiting at the same time: either sequence is valid, the final state is closed;
  - 8 concurrent creates at limit−1: exactly one 201, `tickets_created` equals the limit;
  - 8 identical `Idempotency-Key` requests, portal and `/v1` test environment: one ticket each.
- Existing tests changed:
  - `test_phase2.py::test_ticket_assign` encoded the old behaviour (a fake assignee id accepted). It now expects 422 `invalid_assignee`, then assigns a real member from `/tickets/assignees`.
  - `test_api_keys.py::test_ticket_environment_isolation`: the portal list now defaults to production (D1), so the test asserts that the test ticket is not listed by default.
- Full backend suite: with live PostgreSQL and Redis opt-ins: **548 passed, 9 skipped, 0 failed** (2026-12-14). The 9 skips are the same opt-in infrastructure tests skipped in docs 12 and 13. SQLite-only run before the new tests were added: 487 passed, 24 skipped.

## 7. Remaining limitations

- SLA is a resolution target only; there is no separate first-response SLA and no business-hours calendar. `sla_breached` is computed when read; nothing raises an alert or escalates automatically on breach.
- Reopening a closed ticket is limited by `closed_at`. Tickets closed before this change got `closed_at = updated_at` from the migration.
- `delivery_status` is set only for email tickets. A failed send isn't retried automatically; the agent sees the badge and can resend.
- Webhooks are still not split by environment (existing limitation from doc 12). Test-environment ticket events reach the same endpoints, and their payload includes `environment`.
- Idempotency is supported on ticket creation only, not on messages or other actions.
- The inbound email body is cut to 20,000 characters and the subject to 200. Attachments aren't handled (unchanged).
- The pre-existing beat-schedule name mismatch for Gmail and Outlook polling (see IMPLEMENTATION_STATUS, Celery) is not fixed here, so polling still has to be triggered some other way.
