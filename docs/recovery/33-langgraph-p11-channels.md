# 33 — LangGraph rebuild, Phase P11: channels, AI webhook events and `/v1` messages

| | |
|---|---|
| **Date** | 2026-12-19 |
| **Branch / base commit** | `recovery/relayai-stabilization` @ `7368241` (P0–P10 committed; P11 uncommitted) |
| **Plan** | `docs/recovery/langgraph-all.md` §26 P11 (finding F-32) |
| **Decision applied** | D12: the widget starts AI as before; email and API are off until an organization turns them on |
| **Migration** | None. The setting lives in `organization_settings.settings["ai_policy"]` (doc 27). |
| **Production impact** | The widget keeps working as today. New: two webhook events and one `/v1` endpoint. |

## 1. Which channels start AI

Settings → AI agents has one toggle per channel (`auto_trigger_channels` in `PATCH /settings/ai`).

| Channel | Starts a run when | Default |
|---|---|---|
| `widget` | a visitor opens a ticket or writes again | **on** |
| `email` | an inbound email becomes a ticket or a reply, also when it was held and is released later | off |
| `api` | `POST /v1/tickets` creates a ticket (not on an `Idempotency-Key` replay) | off |

- A person can always start AI on a ticket. A channel that is off leaves no event on the ticket.
- The existing limits apply: monthly AI runs, one active run per ticket, 6 automatic runs per ticket per hour.
- **New limit for test tickets.** Tickets from test API keys use no monthly quota, so nothing limited
  their model cost. `AI_MAX_TEST_AUTO_RUNS_PER_ORG_PER_DAY` (default 50) now does, for automatic runs.
- Starting AI never fails the request or the email: `ai_run_service.start_automatic` uses its own
  database session and only logs a problem. Otherwise an email could be read twice.

## 2. Webhook events

| Event | Sent when | Not sent when |
|---|---|---|
| `ai.proposal.created` | a run saves a proposal, or a person edits one (new id, `parent_id` set) | the proposal was already stale |
| `ai.proposal.executed` | it was applied, by a person or automatically | it was refused or failed |

`data.proposal` holds `id`, `ticket_id`, `ai_run_id`, `type`, `status`, `requires_approval`, `revision`,
`parent_id`, `decision_mode`, `message_id` and `executed_at`. It never holds the text, the ticket title or
personal data.

- Each event is saved in the same transaction as the change, so it exists exactly when the change does.
- The environment comes from the ticket: a test ticket never reaches a production endpoint.
- `message_id` is only set for a message the customer can see.
- `requires_approval` is the state when the event was made.
- Endpoints receive the new events only after someone selects them. v1 proposals are announced too.

## 3. `GET /v1/tickets/{id}/messages`

Scope `tickets:read`; parameters `page` and `page_size` (1–100, default 25); oldest first. It returns what the
customer sees: `id`, `ticket_id`, `sender_type`, `body`, `created_at`. Internal notes and staff ids are never
returned. Tickets of other organizations or environments answer 404.

**Existing keys with `tickets:read` can use it at once.** They could already read the ticket and its opening text,
so no new scope was added.

## 4. Known limits

- **There is no `/v1` endpoint to add a customer's follow-up message.** It was not in the plan. An API customer
  can open a ticket and read replies, but not answer. The trigger `api_message` is ready for it.
- Out-of-office and other automatic emails also start a run when email is on. They cannot loop, because
  AI replies are never sent without approval, but they use quota.
- `ai.proposal.*` has no event for rejected, expired or stale proposals.

## 5. Tests

- **Backend: 1249 passed, 0 failed**, 55 opt-in tests skipped. Against the P0 baseline only the 3 tests that
  P8 replaced are missing.
- New in `test_langgraph_p11_channels.py`: channels on and off per organization, replays, held
  emails, AI trouble, quotas, the test-ticket limit, each event once, rollback, environments, no text or personal
  data in payloads, paging, scopes and isolation.
- The two race tests on real PostgreSQL were run again, because executing a proposal now also saves an event.
- Frontend: no new type errors. The screens were **not** checked in a browser, and no real mailbox or
  webhook receiver was used.
