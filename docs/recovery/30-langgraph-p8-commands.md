# 30 — LangGraph rebuild, Phase P8: commands and the approval lifecycle

| | |
|---|---|
| **Date** | 2026-12-18 |
| **Branch / base commit** | `recovery/relayai-stabilization` @ `7a8dbdd` (P0–P6 committed; P7 and P8 uncommitted) |
| **Plan** | `docs/recovery/langgraph-all.md` §26 P8, §18, §19 |
| **Decisions applied** | D8 (one transaction per command, through non-committing ticket-service primitives) and D10 (an edited proposal is sent as the editing agent, marked AI-assisted). Both approved by the owner on 2026-12-18 with the P8 go-ahead. D18 (read-only tool API) is now complete. |
| **Migration** | None. P8 uses the columns migration B (doc 29) added. |
| **Production impact** | Approving, rejecting and executing now go through one service with stricter checks. The routes, request bodies and success responses the portal uses keep working. Conflicts are **409 with a code** instead of 404/400 (§6). The HTTP tool API now only reads. |

---

## 1. What changed, in one paragraph

Before P8, an AI proposal was executed by `ai_service._perform_action`. It called the
**tool API** (`send_customer_reply`, `resolve_ticket`, …). Each tool committed on its own, so a
"reply and resolve" was two commits. Nothing locked the proposal against a second click. Nothing
checked whether the conversation had moved on. Now **`app/services/ai_command_service.py` is the
only code that turns a proposal into ticket changes (C1).** Every command is one transaction:

1. lock the proposal, then the ticket (`SELECT … FOR UPDATE`);
2. re-check the person, the proposal's status and its freshness (§3);
3. apply the change;
4. mark the proposal and write the audit row.

Email, WebSocket events and webhook dispatch run **after** the commit, through the existing
doc-14 / doc-17 mechanisms.

## 2. Commands

| Route | Permission | Body | What it does |
|---|---|---|---|
| `POST /ai/actions/{id}/approve` | `ai:approve` | `{"execute": false}` (optional) | `pending → approved`. With `execute: true`, approves **and** executes in the same transaction: one click, one commit. |
| `POST /ai/actions/{id}/execute` | `ai:approve` | — (header `Idempotency-Key` optional) | `approved → executed`, applying the change below |
| `POST /ai/actions/{id}/reject` | `ai:approve` | `{"reason_code": "incorrect\|incomplete\|tone\|policy\|not_needed\|other", "comment": "…"}`, both optional | `pending/approved → rejected`. The reason is kept in `execution_result.rejection` for the evaluation set (P9). The comment is capped at 500 characters. |
| `POST /ai/actions/{id}/edit` **(new)** | `ai:approve` | `{"body": "…"}` | Creates **revision n+1**: `approved`, approved by the editor, `parent_id` set. The original becomes `superseded` (§4). |
| `POST /ai/runs/{id}/cancel` **(new)** | `ai:run` | — | `queued/running → canceled`, and the quota reservation is released (D17). A running worker's finalize then finds the run is no longer its own and saves nothing (doc 29). |

What **execute** does for each proposal type:

| `proposal_type` | Ticket change | Author |
|---|---|---|
| `customer_reply` | public message; also `resolved` when `then_status = resolved`, or when it is a v1 `resolve`. The message and the status change commit together **or not at all** (D8). | AI (`Actor.ai`, with `action_id` and `approved_by`); for an edited revision, the editing agent (D10) |
| `clarifying_question` | public message | same |
| `internal_note` | internal note | same |
| `escalation` | `escalate_tx`: priority raised as before, plus an internal note with the reason and the suggested team | same |
| `no_action`, or none (old tool-API rows with an unknown action) | refused: **409 `unsupported_proposal`** | — |

A proposal without text is refused (`proposal_failed`, reason `empty_proposal`), with two exceptions
kept from v1: a v1 `resolve` still resolves the ticket, and an `escalation` still escalates it. No
empty message is written.

A public reply on an email ticket is emailed **once, after the commit**, by the existing
`deliver_email`. If sending fails, the message is kept and marked `failed` (doc 14). The
webhook events (`ticket.resolved`, `ticket.escalated`, `ticket.updated`) are staged inside the
transaction, so a rolled-back command stages none.

### 2.1 Exactly once

- **Concurrent clicks.** The proposal row lock serialises them. The first executes and commits
  `executed`; the others then read `executed` and get **409 `proposal_already_executed`**. This
  is proven on real PostgreSQL by `test_concurrent_executes_apply_once_on_postgres`: eight
  simultaneous executes, then eight simultaneous approve+execute calls, give exactly one 200 and
  one message each time.
- **Retries.** When `execute`, or `approve` with `execute: true`, is sent again with the same
  `Idempotency-Key`, the stored result is returned with `idempotent_replay: true`, and nothing runs twice. A different key gets 409.
- **Failures.**
  - A ticket rule refusing the change (for example an invalid transition) rolls everything back.
    A separate short transaction then marks the proposal `failed` with the rule's code and
    audits `execute_failed`. The answer is **409 `proposal_failed`**, with `reason`.
  - Any other error (for example the database) rolls back, audits `execute_failed` and leaves
    the proposal `approved`, so the person can retry. The answer is a plain 500, and no error
    text leaks.

### 2.2 Who may decide

The route checks `ai:approve`, and the service **re-reads the person** inside the transaction
(F-08). They must:

- belong to the proposal's organization;
- be active and not removed;
- have a role that still has `ai:approve`.

Otherwise the answer is **403 `not_authorized`**. A proposal of another organization is
**404 `proposal_not_found`**, which is the same answer as for a proposal that does not exist.

## 3. Freshness (§18.5)

Checked at **approve, edit and execute**, under the locks. A refusal is **kept**: the
proposal's status and `error_code` are saved, the attempt is audited as `<command>_refused`,
and the portal is told over WebSocket.

| Condition | New status | `error_code` | 409 code |
|---|---|---|---|
| `expires_at` has passed | `expired` | `expired` | `proposal_expired` |
| ticket closed, or gone | `canceled` | `ticket_closed` / `ticket_unavailable` | `proposal_canceled` |
| organization not active | `canceled` | `org_inactive` | `proposal_canceled` |
| AI switched off for the organization | `canceled` | `ai_disabled` | `proposal_canceled` |
| a reply or question, and the ticket was resolved after the run | `stale` | `ticket_resolved` | `proposal_stale` |
| a newer **public** message than the one the run saw (internal notes do not count) | `stale` | `conversation_changed` | `proposal_stale` |
| a cited document was deleted, or its active version is no longer the cited one | `stale` | `evidence_changed` | `proposal_stale` |

The three `stale` checks and the expiry need data only v2 runs record (`context_ticket_status`,
`context_cursor_message_id`, the cited `references`, `expires_at`). For v1 proposals and rows from
before migration B, only the `canceled` checks apply.

The every-minute maintenance task (`ai_run_service.run_maintenance`, step 5) also:

- expires pending and approved proposals past `expires_at`;
- cancels those of closed tickets (`ticket_closed`);
- cancels those of inactive organizations (`org_inactive`).

This keeps the review lists short. The commands check the same conditions themselves.

## 4. Edit (§19.4, D10)

- The new text is checked by `validators.validate_edit`, a person's version of the P6
  validator. It **blocks**:
  - an empty or over-long body;
  - prompt or markup leakage, and secret-like strings;
  - citations outside the numbers the original proposal had.

  A blocked edit gets **422 `edit_rejected`** with `issues` (for example `block:empty_body`,
  `block:citation_out_of_range`). Warnings, such as an email address that is not in the
  conversation, or a promise of money or time, do not block the edit. They are returned as
  `warnings` and saved on the revision.
- The revision copies the original's context, expiry and versions. It records `edited_by` in its
  payload, and it is `approved` by the editor. The original becomes `superseded`, with
  `superseded_by_id` set.
- When executed, the reply is sent **as the editing agent** (`sender_type = agent`, their user
  id), not as the AI. The audit row of the execution records `ai_assisted: true`. The original
  AI text is never sent.

## 5. Other changes

| Area | Change |
|---|---|
| Tool API (D18, C1) | `/ai/tools` lists, and `/ai/tools/{name}/invoke` runs, only the read tools plus `draft_customer_reply`, which only drafts text. Any other tool gets **404 `tool_not_available`**. `invoke_tool` refuses the same tools **for every caller**, including the v1 graph's LLM-requested tool calls, which before could write an internal note without approval. The write and controlled handlers stay registered only because doc-14 rule tests call one of them directly; P13 deletes them. The controlled-tool "suggest" branch and `force_execute` are gone (no caller was left). |
| `check_policy` tool | Removed. The AI policy is `core.ai_policy` (P5). |
| `ai_service` | `approve_action`, `reject_action`, `execute_suggested_action`, `_perform_action` and `AGENT_ACTION_TO_TOOL` removed, together with their now-unused imports. |
| v1 proposals | The v1 graph now sets `proposal_type`, using the same mapping migration B used for its backfill (`models.ai.PROPOSAL_TYPE_OF`). With the default `AI_WORKFLOW_VERSION=v1`, its proposals therefore stay executable. |
| Ticket service (P8.1) | `add_message_tx` and `escalate_tx` make the same changes as `add_message` / `escalate_ticket` without committing. The old functions are now thin wrappers around them, with unchanged behaviour (the doc-14 tests pass unchanged). `deliver_email` sends a committed reply. |
| Auto-resolution metric (F-31) | `/dashboard/summary`, `/dashboard/ai-performance` and `/analytics/auto-resolution-rate` count proposals **executed automatically** (`executed`, `decision_mode = auto`), not v1 runs whose decision was "resolve", which were only suggestions. Until P10 turns on automatic execution, the number is 0. |

## 6. Frontend contract changes

The portal's existing calls keep working: extra body fields such as `actor_user_id` are
ignored, and successful responses keep their shape. The differences:

| What | Before | Now |
|---|---|---|
| Approving an approved proposal, rejecting a rejected one | 404 | **409 `proposal_already_decided`** (with `status`) |
| Executing an executed proposal | 400 (text) | **409 `proposal_already_executed`** |
| Executing a pending proposal | 400 (text) | **409 `proposal_not_approved`** |
| Executing a rejected, expired, … proposal | 400 (text) | **409 `proposal_not_executable`** (with `status`) |
| The ticket changed since the run | executed anyway | **409 `proposal_stale` / `proposal_expired` / `proposal_canceled`**, with `reason` and the new `status` |
| The change was refused by a ticket rule | partial changes possible | **409 `proposal_failed`**, with `reason`; nothing applied |
| Old tool-API proposals of an unknown type | executed through the tool | **409 `unsupported_proposal`** |
| Not allowed to decide | 403 | 403 `not_authorized`, now also when the role changed after login |
| `/ai/tools/{write tool}/invoke` | created a pending proposal | **404 `tool_not_available`** |
| Statuses the list can show | pending, approved, executed, rejected | also `superseded`, `stale`, `expired`, `canceled`, `failed` (doc 29). The ticket page shows only `pending` and `approved` today, so the new statuses are hidden there. |
| New | — | `POST /ai/actions/{id}/edit`; `POST /ai/runs/{id}/cancel`; `{"execute": true}` on approve; `reason_code` / `comment` on reject; `Idempotency-Key` on execute and on approve with `execute` |

All errors use the global envelope `{"detail": {"code", "message", …}}`, which the portal's
`client.ts` already reads.

## 7. Tests

`tests/test_langgraph_p8_commands.py` has 34 tests plus 1 PostgreSQL test (opt-in through
`RELAYAI_TEST_PG_URL`; it was run on the local server and passed):

- execution of every proposal type;
- reply and resolve committing together, and rolling back together;
- an unexpected error leaving the proposal retryable;
- email sent once, after the commit; each webhook event staged once;
- idempotent replay, for execute and for approve+execute;
- v1 resolve and escalate proposals without text;
- all decision conflicts and the reject reasons;
- every freshness condition, including all three evidence cases, and an internal note **not**
  counting as a conversation change;
- edit: an approved revision sent as the editor, and blocking issues refused;
- authorization (developer, another organization, a role changed in the database);
- run cancel and reservation release;
- the v1 graph's write-tool refusal;
- maintenance expiry and cancellation;
- the auto-resolution metric;
- a real v1-graph proposal executed end to end;
- an old tool-API row executed from its argument text.

Existing tests that described behaviour P8 deliberately removes were rewritten. Their names say
what they now check:

| Baseline test (P0) | Replaced by | Why |
|---|---|---|
| `test_phase6_approval.py::test_approve_already_approved_returns_404` | `…::test_approve_already_approved_returns_409` | the conflict is a 409 with a code (§6) |
| `test_phase6_approval.py::test_reject_already_rejected_returns_404` | `…::test_reject_already_rejected_returns_409` | same |
| `test_tool_service.py::test_invoke_controlled_tool_creates_suggested_action` | `…::test_write_and_controlled_tools_are_not_available_over_http` | D18: write tools are no longer reachable |

The other tests in `test_phase6_approval.py` keep their names. They now seed their proposals the
way a run saves them, instead of creating them through the tool API, and they expect 409 codes
instead of 400 texts. In `test_langgraph_p1_safety.py` (added in P1, not part of the baseline):

- the F-01 test became `test_tool_api_changes_nothing_even_with_confidence`;
- the two execution tests expect the 409 / 500 behaviour of §2.1;
- the failure test now patches the command service.

`test_langgraph_p7_finalize.py` now seeds the document its proposal cites, because a citation of
a missing document now makes the proposal stale.

### 7.1 Results

| Run | Result |
|---|---|
| Full suite (`venv/bin/python -m pytest -q -p no:cacheprovider -rfE`, scratch `UPLOAD_DIR`/`QDRANT_PATH`) | **1132 passed, 0 failed, 53 skipped** (run by test file in 6 parallel processes) |
| Against the P0 baseline (904 passed) | every baseline test still passes, except the 3 replaced ones above |
| New skips | the two opt-in live-model tests (P4, P6) and the PostgreSQL race test; all opt-in |
| Opt-in PostgreSQL tests (`test_auth_postgres_concurrency.py` + the P8 race test) | 34 passed |
| `backend/uploads` / `backend/.qdrant` | unchanged: `8a68ac6f0df802cf` (227 files) / `f473099bbd90920e` (3 files) |

## 8. Known limits, left for later phases

- **v1 proposals** carry no conversation cursor, cited versions or expiry, so they are never `stale`
  or `expired` (§3). This ends when v2 becomes the default (P13).
- **Automatic execution** (`decision_mode = auto`) does not exist yet. It is P10, and it will use
  this service.
- The write and controlled tool handlers are unreachable but still in the code, until P13.
- The edit warnings (`foreign_email`, `commitment_phrase`) are reported but never block, because a
  person wrote the text.
