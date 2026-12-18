# 25 — LangGraph rebuild, Phase P3: workflow foundation

| | |
|---|---|
| **Date** | 2026-12-18 |
| **Branch / base commit** | `recovery/relayai-stabilization` @ `f8549a5` (P0–P2 committed; P3 staged, not committed) |
| **Plan** | `docs/recovery/langgraph-all.md` §26 P3, §9.5, §11, §13, §16, §24.5 |
| **Decisions applied** | D1 (keep LangGraph) and D3 (side-effect-free graph, persistence in the service), approved with the P3 go-ahead on 2026-12-18 |
| **Migration** | None |
| **Production impact** | **None.** Production still runs the v1 graph. A test proves that `app.main` imports nothing from the v2 package, and the v2 package imports nothing from v1. |

P3 builds the infrastructure the v2 graph runs on: state, runtime context, ports, LLM gateway, prompt registry, redaction, run journal, routing, and the graph topology. The nodes themselves arrive in P4–P6.

---

## 1. Library spike (U3), result

Checked in the installed `langchain-google-genai` 4.2.4 source (`chat_models.py`):

| Question | Answer |
|---|---|
| What does `with_structured_output(schema, method="json_schema", include_raw=True)` return? | `{"raw": AIMessage, "parsed": …, "parsing_error": …}` (`chat_models.py:3591-3598`) |
| How is usage reported? | `usage_metadata.input_tokens` and `output_tokens`. **`output_tokens` already includes Gemini's thinking tokens**, which are repeated under `output_token_details.reasoning` (`chat_models.py:1244-1270`). The gateway records them separately and never adds them twice. |
| What is the max-output parameter called? | `max_output_tokens` (alias `max_tokens`, `_common.py:362`) |

**Not yet confirmed against the live model.** That check stays an opt-in live test (like `test_rag_live.py`), to be run in P4 when the first real prompt exists.

---

## 2. What was added

All new; nothing in v1 changed except moving the error helpers (§2.1).

| Module | Contents | Design ref |
|---|---|---|
| `app/ai_engine/errors.py` | `safe_run_error` and `run_error_code`, moved from `ai_service` so the v2 package needs nothing from v1. `ai_service` re-exports both names, so existing imports and tests are unchanged. | §21.2 |
| `ai_engine/workflow/state.py` | Frozen Pydantic sub-models (`TicketSnapshot`, `Turn`, `CustomerSignals`, `OrgAIPolicy`, `TicketAnalysis`, `Evidence`, `PolicyPlan`, `ProposalDraft`, `Validation`, `ApprovalDecision`, `NodeError`, `Usage`, …). `RunInput`, `WorkflowState` (with `usage` and `errors` reducers) and `WorkflowOutput`. The writer map `WRITERS`. | §13.2–13.3 |
| `ai_engine/workflow/context.py` | `WorkflowContext` (runtime context, never state), the port protocols, `WorkflowSettings`, `ContextBudget`, `assert_same_tenant`, and the exceptions `TicketUnavailable`, `RetrievalUnavailable` and `TenantMismatch` | §13.7 |
| `ai_engine/workflow/redaction.py` | Masks RelayAI API and widget keys, JWT and bearer tokens, Luhn-valid card numbers and `password:`-style values. Records only the count of masked values. | §22.3 |
| `ai_engine/workflow/prompts.py` | Prompt registry: versioned ids; a re-registered id with different content is refused. **Revised base prompt**: no "execute an action", "tool results" or "create a note" rules. Trust rules covering `<ticket>`, `<conversation>`, `<turn>`, `<document>` and `<reply>`; grounding rules only for grounded prompts; escaped renderers. No real prompts yet (they arrive in P4, P6 and P10). | §16.3–16.4, §16.10 |
| `ai_engine/workflow/llm_gateway.py` | `GeminiGateway.structured()`: structured output, usage capture, **one** schema retry, the per-run `TokenBudget`, safe error codes, `ai.llm.call` log lines without content. Transient provider errors stay with the client's own retries (D16). | §16.2, §16.7, §16.9 |
| `services/ai_workflow_ports.py` | `DbTicketContextPort`, `DbPolicyConfigPort` and `RagRetrievalPort` (details below) | §13.7 |
| `ai_engine/workflow/journal.py` | `DbRunJournal`: one `ai_steps` row per node with real start and end time, attempt, duration and error code. The summary is limited to numbers and short codes (`safe_summary`). Steps are streamed to **portal** sockets only, and journal failures never stop a run. `instrumented()` checks the tenant and the writer map, times the node and records `completed`, `degraded` or `failed`. `STEP_NAMES` is the published step contract for the portal. | §24.5, §13.3 |
| `ai_engine/workflow/routing.py` | The pure routing functions of §11.5. `REPAIRABLE` issue codes, at most one repair. `grounding_wanted` is off until P10. | §11.2, §11.5 |
| `ai_engine/workflow/nodes/__init__.py` | Placeholder nodes, each naming the phase that implements it (P4/P5/P6/P10); they refuse to run. `is_transient_db_error` is the retry predicate. | §12 |
| `ai_engine/workflow/graph.py` | `build_workflow()`: the full topology (12 nodes, fan-out after eligibility, join before policy, one repair loop). `context_schema` / `input_schema` / `output_schema`; a 150 s node timeout; `RetryPolicy` on `load_context` only; no checkpointer. `GRAPH_VERSION = "2.0.0-p3"`, plus `run_config()`. | §11.1–11.4 |
| `tests/ai_fakes.py` | `FakeGateway` (scripted by **prompt id**, not prompt text), `FakeChatClient`, `SessionSpy`, `RecordingJournal` | §25.1 |

### 2.1 Ports

- **`DbTicketContextPort.load`:**
  - Reads the ticket scoped by organization **and** environment, and re-checks both on the row. Otherwise it raises `TicketUnavailable`.
  - Reads only public messages: the newest 20, each clipped to 2,000 characters, kept newest first up to 8,000 characters, then returned oldest to newest with their role.
  - Redacts the text. Records how many earlier messages were omitted and the id of the newest message (`context_cursor`).
  - Falls back to the ticket's own text when there is no message row (true for every portal-created ticket).
  - Computes the SLA breach from `sla_due_at` rather than asking the LLM.
  - Computes customer signals for the last 90 days in the same organization and environment: prior tickets, open tickets, `ticket_escalated` and `ticket_reopened` events, and identity unverified for widget tickets.
  - Uses **one short session**, closed before returning.
- **`DbPolicyConfigPort.load`** reads the organization status and AI settings:
  - an unreadable legacy threshold becomes **1.00 (never automatic)**, and in-range values are clamped to [0.80, 1.00];
  - unknown `auto_allowed_types` are dropped, and the TTL is clamped to 1–720 hours;
  - an unknown organization counts as `closed`;
  - the policy version is `unversioned` until P5.
- **`RagRetrievalPort.search`** calls `rag_service.search_knowledge` unchanged, with organization and environment and a short session. It retries once for transient failures (connection, embedding unavailable, Qdrant). An invalid query or a rejected embedding fails at once. Failures come out as `RetrievalUnavailable(code, retryable)`.

---

## 3. Tests

New file `backend/tests/test_langgraph_p3_foundation.py`: 22 tests.

| Area | What is proven |
|---|---|
| State | Bounds (turn length, intent pattern, threshold range); frozen models; `Usage` reducer; writer map allows only owners |
| Redaction | Six kinds of secret masked and counted; a non-Luhn order number and normal text untouched |
| Prompts | No execution or tool wording; trust rules always present, grounding only when grounded; `</turn>` injection escaped; versioned registry refuses a silent change |
| Gateway | Parsed output + usage (thoughts not double-counted); one schema retry, then `schema_invalid`; `ai_timeout` is retryable; the token budget blocks the next call; logs carry no content |
| Ports | Scoped (other organization or environment → `TicketUnavailable`); no internal notes; newest-first budget, chronological order, omitted count, cursor; redaction; one session, closed; fallback to the ticket text; customer signals inside 90 days and scope; conservative policy parsing; retrieval retry once, no retry for a bad query |
| Journal | Real timing, attempt, error code; text dropped from the summary; streamed to the portal only; a failing journal never raises |
| Instrumentation | `completed`, `degraded` and `failed` statuses; writer violation; tenant mismatch rejected before the node runs |
| Routing | Every edge of §11.2 |
| Graph | Topology matches the design; placeholders refuse to run; **mini end-to-end run through the real topology** with test nodes |
| Isolation | In a fresh process, v2 imports nothing from v1 and `app.main` imports nothing from v2. `ai_service` re-exports the moved error helpers. |

The mini end-to-end run uses the real ticket port and a fake LLM that waits 0.3 s, with a 0.3 s retrieval branch. It proves that:
- both branches run in parallel (total under 0.55 s);
- the join runs once;
- the `usage` and `errors` reducers merge;
- the output schema returns only `outcome`, `usage` and `errors`;
- **no database session is open while the LLM is awaited** (F-18 fixed by construction).

### 3.1 Full suite vs the P0 baseline

The same command and isolation as the P0 baseline (doc 22 §2) was compared with `comm` against `baselines/22-p0-pytest-baseline.txt`.

| Run | passed | failed | skipped |
|---|---|---|---|
| P0 baseline (`a1ce931`) | 904 | 0 | 50 |
| After P1 | 918 | 0 | 50 |
| After P2 | 941 | 0 | 50 |
| After P3 | **963** | **0** | 50 |

- Baseline tests that no longer pass: **none**.
- New test ids: 59 (14 from P1, 23 from P2, 22 from P3).
- `backend/uploads` and `backend/.qdrant` have the same sha256 before and after.

---

## 4. Notes for P4

- The first real prompt (`analysis_v1`) should be checked once against the live model (opt-in), to close U3.
- `KNOWLEDGE_STRONG_SCORE` is still a placeholder (0.70) in `WorkflowSettings`. Grading uses it from P4; calibration comes in P9.
- Model-facing output schemas should stay simple (lists rather than tuples, no regex `pattern`), because Gemini's JSON-schema mode supports only part of JSON Schema. Nodes then convert the model output into the frozen state models.
