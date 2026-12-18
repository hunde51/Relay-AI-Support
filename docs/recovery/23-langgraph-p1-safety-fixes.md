# 23 — LangGraph rebuild, Phase P1: safety fixes on the current pipeline

| | |
|---|---|
| **Date** | 2026-12-18 |
| **Branch / base commit** | `recovery/relayai-stabilization` @ `a1ce931` (changes uncommitted) |
| **Plan** | `docs/recovery/langgraph-all.md` §26 P1 |
| **Decisions applied** | D11 (widget gets no AI steps) and D18 (the tool API cannot execute actions), approved with the P1 go-ahead (doc 22) |
| **Migration** | None |

P1 closes the high-risk defects in the running v1 graph with small, independent changes. The graph's shape, the API routes and the response shapes are unchanged.

---

## 1. What changed

| # | Finding | Change | Files |
|---|---|---|---|
| 1 | F-01 approval bypass | Controlled tools (`send_customer_reply`, `resolve_ticket`, `update_ticket_status`, `update_ticket_priority`, `assign_ticket`) never execute from `POST /ai/tools/{tool}/invoke`. They always create a pending action that needs approval. A client-supplied `confidence` is ignored. Only the approved-action executor passes `force_execute`. | `services/tool_service.py`, `api/ai.py` |
| 2 | F-02 widget leak (D11) | `stream_ai_step` sends to portal AI sockets only. A committed, customer-visible reply on a widget ticket (agent or AI) is sent to the visitor's widget as `ticket_message_added`. That is the shape `widget.js` already handles; before, widget visitors never received replies at all. Internal notes are never sent. | `core/ws_manager.py`, `services/ticket_service/core.py` (`Effects.widget`), `services/ticket_service/message.py` |
| 3 | F-03 unscoped reads | `process_ai_run` loads the ticket scoped by the **run's** organization, and the graph state's `organization_id` comes from the run, not the ticket. `load_ticket_context` re-loads the ticket scoped by organization and environment and raises `TicketUnavailable` otherwise. Customer-history counts are filtered by organization and environment. | `services/ai_service.py`, `ai_engine/agents.py` |
| 4 | F-04 context | Only public messages are read (internal notes never reach a prompt): the newest 20, each clipped to 2,000 characters, at most 8,000 in total, in chronological order with `[role]` labels. Without messages, the ticket's own text is the single customer turn. New state key `latest_customer_message`. | `ai_engine/agents.py` (`build_conversation`), `ai_engine/state.py` |
| 5 | F-09 retrieval query | Query = title + latest customer message, instead of the joined history. | `ai_engine/agents.py` |
| 6 | F-06 free-text labels | `category`, `sentiment` and `urgency` are closed sets. An invented label becomes `"unknown"`, and an out-of-range confidence becomes `0.0`. `unknown` category or sentiment raises the risk floor to medium and requires approval. Classifier and sentiment fallbacks are `unknown`. | `ai_engine/prompts.py`, `ai_engine/agents.py` |
| 7 | F-05 trust boundary | Classification, sentiment, clarifying question, escalation note and validator prompts now use the system/user split with escaped `<ticket>` / `<reply>` blocks. `trusted_system_prompt(task, grounded=False)` leaves out the "answer only from documents" rule for prompts that have no documents. | `ai_engine/prompts.py`, `ai_engine/agents.py` |
| 8 | F-10 validator | An unparseable validator answer is `{"valid": false, "issues": ["validator_unavailable"]}`, which forces approval. | `ai_engine/agents.py` |
| 9 | F-11 approval placeholder | `create_suggested_action` inserts `requires_approval=True`. `determine_approval_required` then writes the computed value. | `ai_engine/agents.py` |
| 10 | F-30 settings | `PATCH /settings/ai` accepts `human_approval_threshold` only as a number from 0.80 to 1.00, stored as two-decimal text (`"0.9"` → `"0.90"`). Anything else gets `422 invalid_threshold` in the standard error envelope. Every changed field is written to `audit_logs` (`ai_settings_update`, from → to). | `api/settings.py` |
| 11 | F-26 / F-33 execution | Approve, reject and execute lock the action row. Execute **claims** the action first: it moves to `executing` in its own commit before any ticket change, so a concurrent request gets `400 Action is already being executed`. On failure the previous status is restored and `execute_failed` is audited. `approved_by_user_id` / `approved_at` keep the approver; the executor is in the audit rows. | `services/ai_service.py` |

### 1.1 Deviations from the plan (and why)

1. **Execution claim instead of a plain row lock.** The plan said "lock the action `with_for_update()`". That alone is not enough: `_perform_action` calls ticket-service functions that commit internally, and the first commit releases the lock, so a second request could still send the reply twice. The `executing` claim gives at-most-once execution now. If the process dies between the claim and the end of execution, the action stays `executing` and needs manual reset, which is safer than a duplicate reply. P8 replaces this with one transaction.
2. **The run is authoritative for the tenant** (not listed as a P1 task, but part of F-03). `_build_initial_state` took `organization_id` from the ticket, so a run pointing at another organization's ticket would have scoped itself to that organization. Fixed, with a test.
3. **The widget now receives committed replies** (D11's second half). Removing AI steps from the widget socket would otherwise have left visitors with no reply at all, because the widget does not poll and nothing sent messages to it.
4. **Reply text of tool-API actions.** `_perform_action` read only `payload["response"]`, but actions created through the tool API keep the text in `payload["arguments"]["body"]`. Before P1 those replies executed immediately through the `confidence` bypass. Now that they are pending, the approve → execute path must work, so `_perform_action` reads either place.
5. **The failure path no longer reads expired attributes.** The old `except` branch read `action.*` after `db.rollback()`. Against the unchanged code, the new failure test gets a 500 there.

---

## 2. Tests

New file `backend/tests/test_langgraph_p1_safety.py`: 14 tests. The graph runs for real against the test database, with a fake LLM that records every prompt. Nothing calls Gemini.

| Test | Proves |
|---|---|
| `test_controlled_tool_with_confidence_only_creates_a_pending_action` | A developer sending `confidence: 1.0` gets a pending action; no message, ticket still open; the developer cannot execute (403) |
| `test_ai_steps_never_reach_widget_sockets` | AI steps go to portal sockets only |
| `test_widget_receives_committed_public_replies_only` | The widget gets the public reply and not the internal note |
| `test_context_is_newest_public_messages_and_query_uses_latest_question` | 27 messages incl. an internal note: no prompt contains the note; the newest 20 are kept and the oldest dropped; the retrieval query is the latest question |
| `test_run_cannot_load_another_organizations_ticket` | A forged run (org A, org B's ticket) fails with no LLM call and no action |
| `test_load_ticket_context_refuses_a_ticket_outside_the_state_tenant` | The node itself refuses a ticket outside its organization |
| `test_invented_labels_are_unknown_and_raise_the_risk_floor` | `"Payments"` / `"upset"` become `unknown`; confidence 95 becomes 0.0; unknown → medium risk |
| `test_unparseable_validation_requires_approval` (×2) | A garbage validator answer requires approval; the control case (valid) does not |
| `test_trust_boundary_wraps_every_prompt` | All 5 prompts carry the trust rules; a `</ticket>` injection is escaped |
| `test_approval_threshold_is_validated_and_changes_are_audited` | `abc`, `0.5`, `1.5` and empty → 422 `invalid_threshold`; `0.9` → `0.90` with an audit row |
| `test_execution_keeps_the_approver_and_is_not_repeated` | Executed once; the second call gets 400; the approver and approval time are unchanged |
| `test_an_action_being_executed_cannot_be_executed_again` | `executing` blocks a second execution and no message is sent |
| `test_failed_execution_restores_the_previous_status` | A failing execution goes back to `approved` and is audited |

**The tests catch the bugs.** Run against the unchanged code (`a1ce931`) in a temporary copy, 13 of the 14 fail. The one that passes is the control case, which should pass on both versions.

**Not covered here:** a true concurrent double-execute on PostgreSQL. The SQLite suite tests the claim sequentially; a PostgreSQL concurrency test belongs with P8's single-transaction execution.

### 2.1 Full suite vs the P0 baseline

The same command and isolation as the P0 baseline (doc 22 §2) was compared with `comm` against `baselines/22-p0-pytest-baseline.txt`.

| Run | passed | failed | skipped |
|---|---|---|---|
| P0 baseline (`a1ce931`) | 904 | 0 | 50 |
| After P1 | **918** | **0** | 50 |

- Baseline tests that no longer pass: **none**.
- New tests: 14 (this file).
- `backend/uploads` and `backend/.qdrant` have the same sha256 before and after.

---

## 3. Behaviour changes to know about

- **Tool API.** `POST /ai/tools/{controlled tool}/invoke` always returns `{"suggested_action_id": …}`. It never executes, whatever `confidence` says. Integrations that relied on immediate execution must approve and execute (unknown whether any exist: U7 in `langgraph-all.md`).
- **More runs need approval.** `unknown` labels, classifier or sentiment failures, and validator failures now all require approval. This is intended (fail closed).
- **Widget.** Visitors no longer see "Escalating to … team" or decision steps. They now receive the actual reply when an agent or an approved AI action sends it.
- **New action status `executing`.** It is transient during execution. The portal's pending and approved lists ignore it.
- **Threshold format.** Valid thresholds are stored as two-decimal text (`"0.90"`).
