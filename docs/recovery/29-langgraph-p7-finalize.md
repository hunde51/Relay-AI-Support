# 29 — LangGraph rebuild, Phase P7: saving v2 outcomes and the switch from v1 to v2

| | |
|---|---|
| **Date** | 2026-12-18 |
| **Branch / base commit** | `recovery/relayai-stabilization` @ `7a8dbdd` (P0–P6 committed; P7 uncommitted) |
| **Plan** | `docs/recovery/langgraph-all.md` §26 P7, §19, §20 |
| **Decisions applied** | D2 (no checkpointer; approvals in the database), D6 (evolve `ai_suggested_actions` in place), D7 (staleness), D15 (v2 next to v1 behind `AI_WORKFLOW_VERSION`), D17 (billing). All approved by the owner on 2026-12-18 with the P7 go-ahead. |
| **Migration** | **Migration B** `a7b8c9d0e1f2` (after `f6b7c8d9e0a1`). Dry run on a copy passed (§2.2); the dev database was then backed up and migrated with the owner's go-ahead (§2.3). |
| **Production impact** | None by default: `AI_WORKFLOW_VERSION` defaults to `v1`. The API changes are additive only. |

With P7 the new workflow can be switched on: with `AI_WORKFLOW_VERSION=v2`, every AI run uses the evidence → policy → proposal graph of P3–P6 and saves its result in **one transaction**. The existing approve and execute buttons work on v2 proposals unchanged; the P8 command layer replaces them.

---

## 1. How a v2 run works

`ai_service.process_ai_run` behaves as before (P2): it claims the run, then checks the ticket, the organization and the AI switch. Then, if the setting is `v2`, it calls `ai_workflow_runner.run_v2`:

1. **No database session is held while the model is called.** The worker's session is committed first; the graph's ports, journal and knowledge search open their own short sessions.
2. The graph runs: context → eligibility → analysis ‖ knowledge search → policy → proposal → validation / repair / template handoff → approval → outcome. It writes nothing except its step journal.
3. **`finalize_run`** saves everything in one transaction:

| Step | What |
|---|---|
| Ownership check | `running(attempt) → final status`, compare-and-set. A run canceled, reaped or taken over by a newer attempt keeps its state, and **nothing of this attempt is saved** (`RunNoLongerActive`). |
| Run | status, decision, confidence, risk, model, **real tokens** (input, output, thinking), duration, graph / policy / prompt versions, the message cursor, and a text-free `outcome` record (reason codes, evidence ids and scores, validation and error codes) |
| Proposal | one `ai_suggested_actions` row (§3) and one `ai_responses` row, with the same text and citations |
| Supersede | older **pending** proposals of the ticket become `superseded` (with `superseded_by_id`) |
| Staleness (D7) | if a newer public message arrived, or the ticket status changed, while the run worked, the proposal is saved as **`stale`** (`error_code = stale_at_finalize`) and a new run is requested |
| Usage (D17) | `completed`, `needs_review` and `no_action` are billable: one ledger row with the real tokens, priced if the owner has set a price for the model. `skipped` gives the quota reservation back. |
| Notification | one organization-level **"An AI proposal needs review"** notification, only when a proposal needs approval and is not stale. Before, v1 wrote one on **every** run. It names the proposal type and ticket, never customer text. |

4. After the commit: the portal event `ai_run_completed`, with the same shape as v1.

If anything in finalize fails, the whole transaction is rolled back. The run then fails, or is retried if the error is retryable, exactly like a v1 failure, and the tokens spent are recorded as non-billable.

### 1.1 Run status (§20.5)

| Graph outcome | Run status | Billing |
|---|---|---|
| `proposed` (a model-written proposal passed validation) | `completed` | billable |
| `handoff` (template note or escalation) | `needs_review` | billable |
| `no_action` (spam) | `no_action` | billable |
| `skipped` (not eligible, e.g. closed ticket) | `skipped` | reservation released, no ledger row |
| the graph raised | `failed`, or `queued` for a retry | reservation released when failed; tokens recorded as non-billable |

### 1.2 The switch (D15)

| `AI_WORKFLOW_VERSION` | Effect |
|---|---|
| `v1` (**default**) | the original graph, unchanged |
| `v2` | the rebuilt workflow |

- Switching needs no migration and can be reverted at any time.
- `shadow` mode (v2 runs next to v1 without saving proposals) was optional in the plan. It is **not built**: the v2 tests run every scenario end to end, and a shadow mode would double the model cost of every run.
- Turning v2 on is the owner's decision, after reviewing this phase. Plan task 5 is "switch the default to v2 after acceptance".

---

## 2. Migration B (`a7b8c9d0e1f2`)

### 2.1 Changes

| Table | New columns |
|---|---|
| `ai_runs` | `graph_version`, `prompt_version`, `policy_version`, `context_cursor_message_id`, `thought_tokens`, `duration_ms`, `outcome` (JSON, codes only) |
| `ai_suggested_actions` | `organization_id` (NOT NULL, from the run), `environment` (from the ticket), `proposal_type` (from `action_type`), `approval_reasons`, `context_cursor_message_id`, `context_ticket_status`, `expires_at`, `revision`, `parent_id`, `superseded_by_id`, `decision_mode`, `executed_by_user_id`, `executed_at`, `execution_result`, `error_code`, `policy_version`, `prompt_version`, `model_name`. Also a CHECK on `approval_status` and the index `(organization_id, approval_status, created_at)`. |
| `ai_steps`, `ai_tool_calls`, `ai_responses` | `organization_id` (NOT NULL, from the run, indexed); `ai_steps` also `attempt`, `duration_ms` |

- **Proposal statuses (§19.2):**
  - existing, unchanged meaning: `pending`, `approved`, `executing`, `executed`, `rejected`;
  - new: `expired`, `superseded`, `stale`, `canceled`, `failed`.
- `action_type` keeps the v1 names (`draft_only`, `ask_customer`, `add_internal_note`, `escalate`), so the portal and the existing executor work unchanged (D6).
- Rows whose run no longer exists cannot be given a tenant. The migration counts and deletes them; there were 0 in the dev database.
- Downgrade drops everything added.
- Every place that creates these rows now sets `organization_id`: the v1 graph, the v2 journal, the tool API and `finalize_run`.

### 2.2 Dry run (copy of the dev database, PostgreSQL 16)

| Check | Result |
|---|---|
| Upgrade `f6b7c8d9e0a1 → a7b8c9d0e1f2` | OK |
| AI rows before → after (steps, tool calls, responses, proposals) | 72, 7, 5, 5 → 72, 7, 5, 5 (none lost) |
| Rows without an organization afterwards | 0 |
| Proposals whose organization differs from their run's | 0 |
| Backfilled proposal types | 3 `customer_reply`, 2 `escalation`; all `production`, all `pending` |
| Downgrade, then upgrade again | OK, rows unchanged |
| `alembic check` on an empty database at head | no drift in the AI tables. One older, unrelated difference (`ix_api_request_logs_request_id`) is logged as **X-06** in `langgraph-all.md` Appendix A. |

The copy was dropped afterwards.

### 2.3 Dev database migrated (owner go-ahead, 2026-12-18)

| Step | Result |
|---|---|
| Backup | `~/relayai_before_a7b8.dump` (`pg_dump -Fc`, 346 entries) |
| Upgrade | `f6b7c8d9e0a1 → a7b8c9d0e1f2`; `alembic heads` = `a7b8c9d0e1f2 (head)` |
| AI rows before → after (steps, tool calls, responses, proposals, runs) | 72, 7, 5, 5, 29 → 72, 7, 5, 5, 29 |
| Rows without an organization | 0 |
| Proposals | 3 `customer_reply`, 2 `escalation`, all `pending` |

Restore if needed: `pg_restore --clean -d relayaisupport_db ~/relayai_before_a7b8.dump`.

---

## 3. The proposal row

| Field | v2 value |
|---|---|
| `action_type` / `proposal_type` | `draft_only` / `customer_reply`, `ask_customer` / `clarifying_question`, `add_internal_note` / `internal_note`, `escalate` / `escalation` |
| `payload` | `response`, `citations` (chunk ids), `references` (document, version, chunk, score), `escalation_team`, `escalation_note`, `validation_issues` (codes), `then_status`, `generated_by`. The v1 keys keep their meaning. |
| `requires_approval`, `approval_reasons` | from the P5 policy (with the defaults, always required: `A1:not_automated`) |
| `risk_level` | from the policy |
| `approval_status` | `pending`, or `stale` (finalize, §1) |
| `expires_at` | creation time + the organization's `proposal_ttl_hours` (default 72). Expiry is enforced by P8. |
| `context_cursor_message_id`, `context_ticket_status` | what the run saw; used for the staleness checks at approval and execution in P8 |
| `prompt_version`, `model_name` | the prompt id and model; `template` and none for template handoffs |
| `revision`, `parent_id`, `superseded_by_id` | 1, none, set when a newer proposal replaces it (edits come in P8) |

---

## 4. API (additive only)

| Endpoint | Change |
|---|---|
| `GET /ai/tickets/{id}/runs`, `GET /ai/runs/{id}` | plus `trigger`, `attempt`, `error_code`, `graph_version`, `policy_version`, `model_name`, `outcome` (null for v1 runs) |
| `GET /ai/tickets/{id}/suggested-actions`, `GET /ai/runs/{id}/suggested-actions` | plus `proposal_type`, `approval_reasons`, `expires_at`, `revision`, `parent_id`, `superseded_by_id`, `decision_mode`, `error_code` |
| the same four, plus `/ai/runs/{id}/steps` | the queries also filter on the caller's organization (before, they relied on the run or ticket check alone) |

- Approve and execute refuse proposals that are not `pending` / `approved`, as before. So `superseded` and `stale` proposals cannot be approved or executed.
- The P8 command layer adds the dedicated 409 codes.

## 5. Other changes

| File | Change |
|---|---|
| `services/ai_workflow_runner.py` (new) | `run_v2`, `finalize_run`; `workflow_gateway` / `workflow_retrieval` are the seams the tests replace |
| `services/ai_service.py` | the v2 branch in `process_ai_run`; failed v2 attempts record their tokens; the AI query helpers accept the organization; `_get_action_org_id` reads the row's organization |
| `ai_engine/workflow/state.py`, `nodes/proposal.py` | the run outcome also carries the ticket status seen, the proposal lifetime and the validation codes |
| `ai_engine/workflow/journal.py` | step rows carry `organization_id`, `attempt`, `duration_ms` |
| `services/organization_lifecycle_service.py` | closing a company deletes AI rows by `organization_id` (and by run, as a safety net) |
| `core/config.py` | `AI_WORKFLOW_VERSION: "v1" \| "v2"` = `v1` |
| `models/ai.py` | mirrors migration B |
| `tests/test_phase8_audit.py` | its hand-built proposal now sets `organization_id` (required) |

---

## 6. Tests

New file `backend/tests/test_langgraph_p7_finalize.py`: 13 tests. Each is a v2 run through the real `process_ai_run` on the test database, with only the model and the knowledge search faked.

| Test | Proves |
|---|---|
| v1 is the default | the switch is off unless set |
| complete run | **one run row** with tokens (200 / 40 from two model calls), model, versions and a **text-free** outcome · **one proposal** with organization, environment, type, v1 action type, approval reasons, 72 h expiry and context · **one response** · step rows with organization and attempt · **one** review notification without customer text · **one billable ledger row** with the real tokens, and the reservation kept as the run's unit |
| API shape | all v1 keys still present, plus the new fields; response body and citations from the v2 run |
| existing approve + execute | a v2 proposal is approved and executed by today's endpoints, and the reply appears on the ticket |
| handoff | `needs_review`, template note, prompt `template`, no model; billable |
| spam | `no_action`, no proposal, billable |
| closed ticket | `skipped`, reservation given back, no ledger row, **no model call** |
| supersession | the first proposal becomes `superseded` by the second and can no longer be approved |
| staleness | a customer message during the run → proposal `stale`, no notification, and a new `rerun` run is queued and dispatched |
| takeover | a run canceled while working keeps its `canceled` status; no proposal, response or ledger row is saved |
| **atomicity** | the ledger write fails inside finalize → **nothing** is saved (no proposal, no response, no outcome or versions on the run), the run fails and its reservation is given back |
| crash | a bug inside the workflow fails the run without a proposal |
| purge | closing the company deletes its runs, steps, proposals and responses |

Test note: in the test database (SQLite on one shared in-memory connection), a crash next to a parallel branch cancels that branch's journal write. SQLAlchemy then discards the connection, which closes the whole in-memory database. The crash test therefore fails a node that runs alone. On PostgreSQL only the one connection is discarded.

### 6.1 Full suite vs the P0 baseline

The same command and isolation as the P0 baseline (doc 22 §2) was compared with `comm` against `baselines/22-p0-pytest-baseline.txt`.

| Run | passed | failed | skipped |
|---|---|---|---|
| P0 baseline (`a1ce931`) | 904 | 0 | 50 |
| After P1 / P2 / P3 / P4 / P5 / P6 | 918 / 941 / 963 / 988 / 1051 / 1085 | 0 | 50 / 50 / 50 / 51 / 51 / 52 |
| After P7 | **1098** | **0** | 52 (the two opt-in live tests) |

- Baseline tests that no longer pass: **none**.
- New test ids: 196 (P1 14, P2 23, P3 22, P4 26, P5 63, P6 35, P7 13).
- `backend/uploads` and `backend/.qdrant` have the same sha256 before and after.

---

## 7. Not in P7 (by plan)

- **P8:**
  - expiry of proposals;
  - staleness checks at approval and execution;
  - edits as revisions, reject reasons;
  - the 409 codes;
  - one-transaction execution;
  - removing write tools from the tool API.
- **P9:** calibrating `KNOWLEDGE_STRONG_SCORE` and the approval threshold.
- **Owner, at any time:**
  - set the model price in the platform admin; until then, ledger rows are recorded unpriced;
  - decide when to set `AI_WORKFLOW_VERSION=v2`.
