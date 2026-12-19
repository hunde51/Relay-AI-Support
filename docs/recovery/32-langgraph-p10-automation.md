# 32 — LangGraph rebuild, Phase P10: opt-in automatic execution

| | |
|---|---|
| **Date** | 2026-12-19 |
| **Branch / base commit** | `recovery/relayai-stabilization` @ `3873514` (P0–P8 committed; P9 and P10 uncommitted) |
| **Plan** | `docs/recovery/langgraph-all.md` §17.6, §18.5, §26 P10 |
| **Decision applied** | D9: off by default, opt-in per organization, never for sensitive requests, customer messages only after sign-off |
| **Migration** | None. P7 (doc 29) already added the columns. |
| **Production impact** | **None until switched on.** Two switches are off, and the v2 workflow itself is still behind `AI_WORKFLOW_VERSION`. |

## 1. What it does

The AI can now carry out its own low-risk proposals without a click. All of these must be true:

1. the platform switch `AI_AUTO_EXECUTION_ENABLED` is on (default **off**);
2. the organization turned on "Let AI act without approval" (default **off**);
3. the organization selected that type: **internal notes** or **escalations** (default **none**);
4. every policy rule passes: low risk, not sensitive, no injection marker, enough confidence;
5. the ticket did not change meanwhile, and had fewer than 3 automatic actions in 24 hours.

Anything else waits for a person, exactly as before. **Messages to customers are refused by the
settings API and by the policy** until `AI_CUSTOMER_REPLY_AUTOMATION_SIGNED_OFF` is set (§4).

## 2. How it works

1. `finalize_run` asks `ai_command_service.auto_refusal`. A "no" saves the proposal as "needs approval"
   with the reason `auto:<code>` and notifies the organization. So `requires_approval = false` means
   exactly "will run on its own", and turning a switch on later never releases an old proposal.
2. A "yes" queues `execute_proposal_task` (queue `ai`).
3. `execute_auto` locks the proposal and the ticket, checks freshness, and **asks every rule again with
   the current settings**. Then it uses the same code as a human execution, in one transaction.
4. The proposal, the audit row (`decision_mode: auto`, no user) and the ticket event
   (`automatic: true`) record that no person was involved.

| What goes wrong | Result |
|---|---|
| The message is delivered twice, or a person clicks at the same time | One execution; the others do nothing |
| The broker is down, or the worker dies before running it | `ai_maintenance_task` sends it again after 2 minutes |
| A switch, the types, or the threshold changed meanwhile | Handed to a person (`auto:not_opted_in`, `auto:low_confidence`, …) |
| An unexpected error | Rolled back and handed to a person; **never retried** on its own |
| A ticket rule forbids it | `failed`, and the organization is notified |
| A proposal from before P10 | Handed to a person (`auto:not_automatable`) |

## 3. Turning it on

With docker-compose, the switches only work since P12: the switches were not passed to the containers (doc 34 §1).

1. Nothing to switch on: since P13 (doc 35) every run uses the new workflow. Proposals made before it are never automatic.
2. Set `AI_AUTO_EXECUTION_ENABLED=true` for the API **and** the workers, then restart both.
3. An organization opens Settings → AI agents, turns on "Let AI act without approval" and picks the types.

**Emergency stop:** set `AI_AUTO_EXECUTION_ENABLED=false` and restart. Waiting ones go to a person.

Start with internal notes for one organization, and watch `GET /analytics/ai-reopen-rate?days=30`
(tickets the AI resolved that were reopened, automatic against approved) once replies are allowed.

## 4. The check before a customer message

`verify_grounding` is a second model call that compares a finished reply with the documents. It runs only when
the reply would otherwise be automatic. Without a clear "yes", a person decides. Measured with
`gemini-flash-lite-latest`:

| Replies | Result |
|---|---|
| 31 good replies | 31 passed |
| 7 with an invented or contradicting fact, written by hand | **7 rejected** |
| 6 that claim "we do not offer that" from silence | **1 rejected, 5 missed** |
| 1 that does not really answer the question | missed |

**It does not solve the main weakness from doc 31 §6.** The recommendation stays: **do not sign
off automatic customer messages.** What could change that: a stronger model for this one check, or a
list of "things we do not offer" in the knowledge base. Both are measured with the same command.

## 5. Other changes

- `AI_GROUNDING_CHECK` is now `true` by default. It costs nothing while customer messages are not automatic.
- `auto_resolved` on the dashboards counts only tickets that were really resolved. An automatic internal
  note would otherwise have counted as a resolution.
- `GET /settings/ai` also returns `auto_execution_available`, so the portal can say when the platform
  switch is off.
- The portal toggle "Auto-resolve" is now "Let AI act without approval", with one toggle per type.
- `GRAPH_VERSION` is `2.1.0`.

## 6. Tests

- **Backend: 1218 passed, 0 failed** (1202 in the main suite, 16 in the evaluation gate), and the
  opt-in tests are skipped. Against the P0 baseline only the 3 tests that P8 replaced are missing.
- New in `test_langgraph_p10_auto.py`: 30 tests. They cover the defaults, both switches, one execution only,
  the check failing, sensitive / angry / injection / weak tickets, settings changed meanwhile, stale tickets, the daily
  limit, failures, recovery and the metric.
- **On real PostgreSQL:** three task deliveries and two clicks at the same moment, 5 times → one
  execution each time.
- Frontend: no type errors in the changed files. The screen was **not** checked in a browser, and no
  automatic action was run through a real worker.
