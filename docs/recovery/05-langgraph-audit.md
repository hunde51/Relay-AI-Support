# LangGraph Audit

> **Superseded.** This describes the original pipeline, which was removed on 2026-12-19 (doc 35). See
> `langgraph-all.md` for the design and docs 22–35 for the new workflow.

**Date:** 2026-12-04  
**Files:** `backend/app/ai_engine/agents.py`, `graph.py`, `state.py`, `prompts.py`, `llm.py`, `tool_integration.py`

---

## 1. Graph State

**Definition:** `app/ai_engine/state.py` — a `TypedDict` named `AgentState`.

### State fields

| Field | Type | Set by | Notes |
|-------|------|--------|-------|
| `ticket_id` | `str` | caller | Input |
| `organization_id` | `str` | caller | Input |
| `ai_run_id` | `str` | caller | Input |
| `db` | `AsyncSession` | caller | **CRITICAL: open DB session injected into graph state** |
| `title`, `message`, `category`, `priority` | `str` | caller / node 1 | Ticket fields refreshed in node 1 |
| `customer_id`, `assignee_id` | `str \| None` | node 1 | |
| `ticket_context_loaded` | `bool` | node 1 | |
| `classified_category`, `intent`, `confidence` | `str / float` | node 2 | |
| `sentiment`, `urgency`, `sla_risk` | `str / bool` | node 3 | |
| `knowledge_results`, `has_relevant_knowledge` | `list / bool` | node 4 | |
| `tool_calls`, `tool_results` | `list / dict` | node 2 (attempted) | Partially populated |
| `repeat_issue`, `recent_escalations` | `bool / int` | node 5 | |
| `decision` | `Literal[...]` | node 6 | LLM-chosen, 6 possible values |
| `decision_confidence`, `risk_level`, `decision_reason` | `float / str` | node 6 | |
| `response`, `citations` | `str / list` | nodes 7/8/9 | |
| `validation_valid`, `validation_issues` | `bool / list` | node 10 | |
| `escalation_team`, `escalation_note` | `str` | node 9 | |
| `suggested_action_id`, `requires_approval` | `str / bool` | nodes 11/12 | |
| `steps` | `list[dict]` | every node | Accumulates step log |

### State problems

**Critical:**

1. **`db: AsyncSession` is in graph state.** An `AsyncSession` is not serializable, not thread-safe, and cannot be checkpointed. LangGraph's checkpoint mechanism serializes state to JSON between nodes. If checkpointing is ever enabled, the application will crash attempting to serialize the session object. Even without checkpointing, passing a live DB session through state is architecturally wrong — nodes should not share a single session across multiple commits. ❌

2. **State is not versioned.** There is no `graph_version`, `prompt_version`, or `model_version` field in state. If the graph schema changes, old checkpoints become unreadable with no migration path. ❌

3. **State contains mutable intermediaries.** `steps` is a list that grows with every node. This means every node reads and writes the full accumulated list, creating O(n²) memory growth for long graphs and serialization overhead. ⚠️

**Medium:**

4. **`tool_calls` and `tool_results` are partially populated.** Only node 2 (`classify_ticket`) attempts to populate `tool_calls`. Nodes 3-14 do not use these fields. The fields are defined in state but serve no purpose beyond node 2. ⚠️

5. **`decision` has type `Literal[...]` in the TypedDict but no runtime validation enforces it.** If the LLM returns an unexpected string for `decision`, the router gets an unrecognized value and falls through to `persist_ai_run` as `no_action`, silently treating a parse failure as a successful decision. ⚠️

---

## 2. Nodes

The graph has **14 nodes** (15 functions, one is the routing function not registered as a node):

### Node 1 — `load_ticket_context`
- Queries `TicketORM` and `TicketMessageORM` from DB
- Loads the last 10 messages (no org-scoped filter — queries `ticket_id` only)
- Builds `message_text` by concatenating messages
- **Missing:** No `organization_id` check on the ticket query. Any ticket ID in state could load a cross-org ticket. ❌
- **Missing:** No check whether the ticket exists or is in a valid state for AI processing ❌
- Calls `_emit` → writes `AIStepORM` to DB and streams to WebSocket

### Node 2 — `classify_ticket`
- Builds a plain-text prompt with ticket title and message
- Calls `render_and_validate(prompt, ClassifyOutput, fallback)` → Gemini LLM → JSON extraction → Pydantic validation
- Attempts `handle_llm_tool_requests()` — searches the LLM output for a `{"tool": {...}}` key. This feature is not documented in the prompt, so the LLM never produces it. The block is dead code with a bare `except: pass`. ❌
- Returns `classified_category`, `intent`, `confidence`
- **Fallback:** `{"category": state["category"], "intent": "unknown", "confidence": 0.5}` — uses ticket's existing category

### Node 3 — `detect_sentiment_and_urgency`
- LLM call with ticket title, message, priority
- Returns `sentiment`, `urgency`, `sla_risk`, `confidence`
- **Fallback:** `{"sentiment": "neutral", "urgency": "medium", "sla_risk": False, "confidence": 0.5}`
- SLA risk calculation is LLM-based (not deterministic). The architecture plan requires this to use deterministic code with ticket metadata. ❌

### Node 4 — `retrieve_knowledge`
- Calls `invoke_tool(db, ai_run_id, ticket_id, "search_knowledge", ...)` first
- If that fails, falls back to direct `search_knowledge(query, top_k=4, organization_id=...)`
- Query is `title + " " + message` (no preprocessing, no PII redaction)
- **Missing:** No relevance threshold applied at this level (threshold applied inside `search_knowledge`, default `0.5`)
- **Missing:** No explicit handling when retrieval returns zero results (returns empty list, `has_relevant_knowledge=False`)
- **Missing:** No explicit failure state — retrieval errors silently fall back to empty list ⚠️

### Node 5 — `check_customer_history`
- Queries `TicketORM` count for `customer_id` (no org filter — counts tickets across all orgs for that customer) ❌
- Queries "escalated" tickets by filtering `status == "closed"` and `priority in ("high", "critical")` — this is not what escalation means; closed high-priority tickets are not necessarily escalated tickets ⚠️
- Returns `repeat_issue`, `recent_escalations`
- Skipped (default False/0) if no `customer_id` in state

### Node 6 — `decide_next_action`
- Builds a large prompt combining all prior state
- Calls Gemini LLM for decision
- **Post-processes** the LLM output: if `classified_category in ("billing", "account")` or `sentiment in ("angry", "frustrated")`, forces `risk_level` to at least `"medium"`. This is the closest thing to a deterministic policy guard.
- **This is not a deterministic policy evaluator.** The LLM decides the action type. The architecture plan requires a pure-Python policy evaluator that the LLM cannot override. ❌
- **Fallback:** `{"decision": "escalate", ...}` — parse failures default to escalation ✅ (safe default)

### Node 7 — `draft_response`
- LLM call to write a customer-facing reply
- Writes an `AIResponseORM` record and flushes (does not commit)
- **Internal notes and customer-facing replies both go through this node.** `add_internal_note` decision routes here but the prompt is customer-facing ("Write a helpful, concise customer-facing support reply"). Internal notes written via this node will be customer-toned, not internal-toned. ❌
- Returns `response`, `citations`

### Node 8 — `draft_clarifying_question`
- LLM call for a clarifying question
- Writes `AIResponseORM` and flushes
- Returns `response`, `citations: []`

### Node 9 — `prepare_escalation`
- LLM call for escalation note (JSON output with `team`, `reason`, `internal_note`)
- Writes `AIResponseORM` with internal note body
- Returns `escalation_team`, `escalation_note`, `response`

### Node 10 — `validate_response`
- LLM call to validate the generated `response`
- Checks for invented facts, tone, unsafe promises, leaked internals
- **This is LLM-validating LLM output with the same model.** The validator has the same failure modes as the generator. ⚠️
- **No repair loop.** If validation fails (`valid: False`), `validation_issues` is populated but execution continues to `create_suggested_action` unchanged. The invalid response is still stored. ❌
- **Fallback:** `{"valid": True, "issues": []}` — parse errors silently pass validation. ❌

### Node 11 — `create_suggested_action`
- Creates `AISuggestedActionORM` with `requires_approval=False` as placeholder
- Flushes (does not commit)
- Returns `suggested_action_id`

### Node 12 — `determine_approval_required`
- **Deterministic logic** (the only truly deterministic node): requires approval if `risk_level in ("medium", "high")` or `confidence < 0.85` or `category in ("billing", "account")` or `sentiment in ("angry", "frustrated")` or `not validation_valid`
- Updates the previously created `AISuggestedActionORM.requires_approval`
- This is correct in concept but depends on upstream LLM outputs for all its inputs ⚠️

### Node 13 — `persist_ai_run` ❌ (architecture violation)
- **Commits to the database inside the graph.** This is the primary architecture violation called out in the full application plan.
- Sets `AIRunORM.status = "completed"`, `final_decision`, `confidence`, `risk_level`, `completed_at`
- Calls `await db.commit()` — the only full commit in the entire graph
- After this commit, all flushed but uncommitted records (AIStepORM rows, AIResponseORM, AISuggestedActionORM) also commit in the same transaction
- **If this node fails**, none of the flushed data is persisted, leaving the run in `"running"` status with no record of what happened

### Node 14 — `notify_frontend` ❌ (architecture violation)
- **Sends external notifications inside the graph.**
- Creates a `NotificationORM` record and commits it
- Calls `manager.broadcast_ticket(...)` — sends WebSocket message to all connected clients (not org-scoped)
- **This is a second `await db.commit()` after node 13.** Two commits in a single graph run.
- If the WebSocket broadcast raises, the second commit does not execute, leaving a notification record without it having been delivered

---

## 3. Edges

```
load_ticket_context
  ↓
classify_ticket
  ↓
detect_sentiment_and_urgency
  ↓
retrieve_knowledge
  ↓
check_customer_history
  ↓
decide_next_action
  ↓ (conditional)
  ├─ "resolve" / "draft_only" / "add_internal_note" → draft_response → validate_response → create_suggested_action
  ├─ "ask_customer"                                 → draft_clarifying_question → validate_response → create_suggested_action
  ├─ "escalate"                                     → prepare_escalation → create_suggested_action
  └─ "no_action" (default fallback)                 → persist_ai_run
                                                            ↓
                                              create_suggested_action → determine_approval_required → persist_ai_run → notify_frontend → END
```

**Edge issues:**

1. **The `no_action` path skips `create_suggested_action`, `determine_approval_required`, and `notify_frontend` normally** — it goes directly to `persist_ai_run` then `notify_frontend`. This means a `no_action` decision creates no `AISuggestedActionORM` record, which is correct. But it still calls `notify_frontend` last. ✅

2. **`prepare_escalation` skips `validate_response`.** The escalation path (`prepare_escalation` → `create_suggested_action`) has no validation step. The graph comment says "no validation needed" but no justification is given. ⚠️

3. **All paths are strictly sequential.** Nodes 2-5 (classify, sentiment, knowledge, history) run one after another. The architecture plan requires nodes 5a, 5b, 5c to run in parallel. No parallel fan-out is implemented. ❌

---

## 4. Conditional Routing

**Function:** `route_by_decision(state: AgentState) -> str`

```python
def route_by_decision(state):
    d = state["decision"]
    if d in ("resolve", "draft_only", "add_internal_note"):
        return "draft_response"
    if d == "ask_customer":
        return "draft_clarifying_question"
    if d == "escalate":
        return "prepare_escalation"
    return "persist_ai_run"   # no_action — and also any unrecognized value
```

**Problems:**
- `add_internal_note` routes to `draft_response`, which uses a customer-facing prompt. ❌
- Any unrecognized `decision` value (LLM hallucination, parse error) silently routes to `persist_ai_run` as `no_action`. This is a safe default but loses the intended behavior without raising an error. ⚠️
- The router is not registered as a node — it is a pure function used as the conditional edge. This is correct LangGraph usage. ✅

---

## 5. Checkpointing

**No checkpointing is configured.**

`build_graph()` calls `g.compile()` with no `checkpointer` argument. LangGraph supports in-memory, SQLite, and PostgreSQL checkpointers. None is set.

**Consequences:**
- If the graph fails mid-execution, there is no saved state to resume from.
- The Celery task (`process_ai_run_task`) will retry the entire graph from scratch on failure.
- Because node 13 (`persist_ai_run`) commits before the graph ends, a retry after node 13 fails will find `status = "completed"` and attempt to process an already-completed run. The Celery task does reset the status to `"running"` before starting, so this is partially handled, but the previously written `AIResponseORM` and `AISuggestedActionORM` records from the failed run will remain in the database.

Even if a checkpointer were added, the `db: AsyncSession` in state would prevent serialization, so checkpointing is currently impossible. ❌

---

## 6. Error Handling

**Graph-level error handling:**

The graph has no `try/except` wrapping at the graph level. All error handling is in the caller (`ai_service.process_ai_run`):

```python
try:
    await agent_graph.ainvoke(initial_state)
except Exception as e:
    ai_run.status = "failed"
    ai_run.error = str(e)
    ai_run.completed_at = _utc_now()
    await db.commit()
```

If any node raises, the entire graph terminates and the run is marked `failed`. ✅ (at least it's caught)

**Node-level error handling:**

- Nodes 2 and 3 use `render_and_validate(prompt, model, fallback)` — LLM parse errors return a fallback dict. ✅
- Node 4 wraps `invoke_tool` in `try/except` and falls back to direct `search_knowledge`. ✅
- Node 5 has no error handling on DB queries — a database error will propagate and kill the graph. ⚠️
- Node 6 has a parse fallback (`"escalate"` with 0.5 confidence). ✅
- Nodes 7, 8, 9 have no error handling — LLM failures propagate to the graph-level handler. ⚠️
- Node 10 has a fallback of `{"valid": True, "issues": []}` — a parse failure silently passes validation. ❌
- Nodes 11-14 have no error handling on DB operations. ⚠️

**`_emit` is called inside every node.** If `_emit` fails (e.g., DB flush error), the node fails and the graph halts. Steps are written synchronously with node execution — there is no way to continue a node after `_emit` fails.

---

## 7. Retry Behavior

**Celery-level retry (the only retry mechanism):**

```python
@celery_app.task(
    autoretry_for=(Exception,),
    retry_backoff=True,
    retry_jitter=True,
    max_retries=3,
)
def process_ai_run_task(self, ai_run_id: str):
    return asyncio.run(_process_ai_run_async(ai_run_id))
```

- Retries the entire graph from scratch up to 3 times on any exception.
- The task resets `ai_run.status = "running"` before invoking the graph, which is correct.
- **No node-level retry.** Individual nodes that fail (e.g., a Gemini API timeout) restart the entire graph.
- **No schema failure exemption.** Pydantic validation failures (which indicate a prompt or model issue, not a transient error) trigger the same retry cycle. The architecture plan requires schema failures to not be retried.
- **No cost/deadline ceiling.** There is no maximum token budget or wall-clock timeout. A graph can run indefinitely (up to 3 full restarts) burning tokens.
- **No idempotency on retry.** Each retry may create duplicate `AIResponseORM`, `AISuggestedActionORM`, and `AIStepORM` rows from previous partial runs before the commit in node 13.

---

## 8. Human Approval and Execution Boundaries

### Approval gate (what exists)

`determine_approval_required` (node 12) sets `requires_approval = True` based on deterministic rules. The `AISuggestedActionORM.requires_approval` field is updated.

The approval workflow in `ai_service.py` (`approve_action`, `reject_action`, `execute_suggested_action`) works independently of the graph — it is called from the HTTP API, not from inside the graph. This is the correct separation. ✅

### Execution boundary (what's broken)

**The graph is not proposal-only.** Two violations:

1. **`persist_ai_run` (node 13) commits the AI run result to the database inside the graph.** This is a state-changing operation that should happen outside the graph, in the authorized command service.

2. **`notify_frontend` (node 14) sends a WebSocket notification and creates a `NotificationORM` record inside the graph.** External notifications should only be sent after the corresponding DB transaction commits via the outbox pattern.

**What should happen per the architecture plan:**
- The graph produces a typed, immutable proposal and returns it.
- A separate step outside the graph commits the run result, the proposal, and an outbox event in one atomic transaction.
- The outbox worker publishes the WebSocket notification only after that transaction commits.

**What actually happens:**
- Node 13 commits the run result.
- Node 14 commits the notification and immediately broadcasts via WebSocket.
- If node 14 fails after the WebSocket send but before the DB commit, the frontend receives an event for a notification that doesn't exist in the database.
- If node 14 fails before the WebSocket send, the frontend never receives the event and the notification is not committed.

### No stale-ticket check

There is no ticket version field or stale-check before execution. If a ticket is modified between when the graph loads it (node 1) and when an action is executed (via `ai_service.execute_suggested_action`), the action executes against stale context with no detection. ❌

---

## 9. Summary of Issues

| # | Issue | Severity |
|---|-------|----------|
| 1 | `AsyncSession` injected into graph state — not serializable | Critical |
| 2 | `persist_ai_run` commits to DB inside the graph | Critical |
| 3 | `notify_frontend` sends external notifications inside the graph | Critical |
| 4 | No deterministic policy evaluator — LLM decides action type | Critical |
| 5 | Sequential pipeline — no parallel fan-out for analysis/history/knowledge | Critical |
| 6 | `validate_response` has no repair loop — invalid responses are stored unchanged | High |
| 7 | Validation fallback silently passes on parse error | High |
| 8 | `add_internal_note` routes through customer-facing draft prompt | High |
| 9 | No ticket ownership check in `load_ticket_context` | High |
| 10 | No checkpointing — graph cannot resume after failure | High |
| 11 | Retry re-runs entire graph — duplicate ORM rows on partial run | High |
| 12 | Schema/validation failures trigger same retry as transient errors | Medium |
| 13 | No token/cost/deadline ceiling | Medium |
| 14 | No stale-ticket version check before execution | Medium |
| 15 | `check_customer_history` queries tickets without org filter | Medium |
| 16 | State not versioned — schema changes break old runs | Medium |
| 17 | `tool_calls` / `tool_results` defined but unused after node 2 | Low |
| 18 | `steps` accumulation is O(n²) in state serialization | Low |
