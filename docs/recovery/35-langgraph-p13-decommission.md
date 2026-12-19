# 35 — LangGraph rebuild, Phase P13: the old AI pipeline is removed

| | |
|---|---|
| **Date** | 2026-12-19 |
| **Branch / base commit** | `recovery/relayai-stabilization` @ `fd0666c` (P0–P12 committed; P13 uncommitted) |
| **Plan** | `docs/recovery/langgraph-all.md` §26 P13 (F-37, rest of F-14 and F-19) |
| **Migration** | None |

## 1. What changes when this is deployed

- **Every AI run uses the new workflow ("v2").** Until now the default was the old one, unless
  `AI_WORKFLOW_VERSION=v2` was set. The switch no longer exists; a leftover line in an `.env` is ignored.
- People will see different results: proposals are replies, questions, escalations or internal notes; risky or unclear
  tickets go to a person with a note; a run can end as `needs_review`, `no_action` or `skipped`.
- **When Gemini fails**, the call is tried twice and then the ticket goes to a person with a note. The old pipeline
  failed the run and started it again up to 3 times. Crashes, database errors and time limits are still retried.
- Automatic actions stay off (`AI_AUTO_EXECUTION_ENABLED`, doc 32).
- Queued runs are processed by the new workflow. Old runs and proposals stay readable, and old pending proposals can still
  be approved: `ai_command_service` keeps the rules for them.

**The new workflow has not handled real customer tickets yet.** The owner chose to remove the old one now. Watch the
first days (doc 34 §6), especially the proposals people reject.

## 2. Going back

There is no switch any more. Undo the P13 commit with `git revert <P13 commit>` and rebuild the images. No database step is
needed, because P13 has no migration. (Do not go back to `fd0666c` itself: its frontend image cannot be built, doc 34 §8.)

## 3. Removed

| Removed | Replaced by |
|---|---|
| `ai_engine/graph.py`, `agents.py`, `state.py`, `prompts.py`, `llm.py`, `tool_integration.py` | `ai_engine/workflow/` |
| `services/agent_service.py` | nothing: it returned a fixed answer and never ran the AI |
| Setting `AI_WORKFLOW_VERSION` (code, `docker-compose.yml`, `.env.example`) | – |
| Six tool handlers that changed tickets (`send_customer_reply`, `resolve_ticket`, …) | approved proposals, `ai_command_service`. They could not be called since P8. |
| `api.agent` in the frontend client | unused |

`POST /agent/process/{id}` and `GET /agent/logs/{id}` answer **410** with the address to use instead. Delete `api/agent.py` and
its router in `main.py` one release later.

## 4. Kept on purpose

- **The table `ai_tool_definitions`.** No code uses it. Dropping it needs a migration, and then going back (§2) would need a
  database step too. Drop it once nobody wants to go back.
- The names `run_v2` and `graph_version` 2.x, and the original `action_type` names the portal shows.

## 5. Tests

- **Backend: 1,258 tests pass**, 55 opt-in tests skipped. The full run had one failure, a webhook test that still ran the old
  pipeline; it was rewritten and passes. 35 concurrency tests pass on real PostgreSQL.
- **Real Gemini:** two companies, one refund question each, real knowledge search: both became an escalation for a person, with no
  errors and no data of the other company.
- Tests that only covered old code are deleted (JSON parsing of free text, the old tool calls, the old risk function). Tests of
  behavior that still matters now run the new workflow: tenant isolation, internal notes, prompt injection, billing limits,
  retries, cancellation.
- `test_langgraph_p13_decommission.py`: the old modules are gone, nothing refers to them, an old switch is ignored, the old
  endpoints answer 410, every tool only reads.
- Both Docker images build and load the new code.
- **Not tested:** the new workflow on real customer tickets.
