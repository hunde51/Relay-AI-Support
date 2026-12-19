# 26 — LangGraph rebuild, Phase P4: evidence gathering

| | |
|---|---|
| **Date** | 2026-12-18 |
| **Branch / base commit** | `recovery/relayai-stabilization` @ `2d7c5f5` (P0–P3 committed; P4 uncommitted) |
| **Plan** | `docs/recovery/langgraph-all.md` §26 P4, §12.1–12.4, §14, §15 |
| **Decisions applied** | D5 (two LLM calls per run, plus at most one repair), approved with the P4 go-ahead on 2026-12-18 |
| **Migration** | None |
| **Production impact** | None. The v2 workflow is still not used. The additive changes outside it (§2.3) keep the existing behaviour. |

P4 implements the first half of the v2 graph: `load_context` → `check_eligibility` → `analyze_ticket` ‖ `retrieve_evidence`. The second half (policy, generation, validation, approval, outcome) is still placeholders until P5–P6.

---

## 1. Nodes

| Node | What it does | On failure |
|---|---|---|
| `load_context` | Reads the ticket snapshot (with **injection markers found in the customer's own words**), the customer signals and the organization's AI policy through the ports. Each read uses one short session. | `TicketUnavailable` (another organization's or environment's ticket) is permanent and fails the run. Transient database errors are retried by the node's `RetryPolicy` (3×). |
| `check_eligibility` | Pure decision. The first failing rule is the reason: `org_inactive`, `ai_disabled`, `ticket_closed`, then `no_customer_message` (automatic triggers only: if an agent replied last, there is nothing to answer). It refuses a snapshot of another tenant. | — |
| `analyze_ticket` | One structured LLM call with the versioned prompt **`analysis_v1`** (trust boundary; escaped ticket and conversation; no documents). Model labels are normalized into closed sets: anything unexpected becomes `unknown` or `other`. The intent becomes snake_case, the language an ISO code or `und`, an out-of-range confidence `0.0`, and the missing-information list holds at most 5 items of 200 characters. | Never raises. `analysis = None`, plus an error code (`ai_timeout`, `ai_rate_limited`, `schema_invalid`, …) and the tokens spent. The journal step is `degraded`. |
| `retrieve_evidence` | Searches with **title + latest customer message** through the retrieval port (organization and environment from the run), then grades the evidence deterministically (table below). | Never raises. `failed` evidence with the error code, never confused with "no knowledge". |

Evidence grades:

| Status | Rule | Reason |
|---|---|---|
| `failed` | the search failed after the port's retry | error code (`qdrant_unavailable`, `embedding_unavailable`, `invalid_query`, …) |
| `none` | no live index for the organization and environment. **No embedding call is made.** | `kb_empty` |
| `none` | indexes exist but nothing reached `KNOWLEDGE_SCORE_THRESHOLD` (0.63) | `below_threshold` |
| `weak` | top score < `KNOWLEDGE_STRONG_SCORE` | `low_score` |
| `sufficient` | top score ≥ `KNOWLEDGE_STRONG_SCORE` and at least one result fits the context | — |

Only the results actually placed in the prompt (`build_context(...).used_results`) are kept. They are the only citable ones, and injection markers are computed over them.

The two branches run **in parallel** (fan-out after eligibility, join before policy). A failure in one branch is recorded and the other continues (§14.3).

---

## 2. Other changes

### 2.1 New settings

| Setting | Value | Why |
|---|---|---|
| `KNOWLEDGE_STRONG_SCORE` | 0.70 (**0.72 since P9**, doc 31 §5) | The line between `weak` and `sufficient`. **A placeholder until the P9 calibration**: the measured gap between relevant and irrelevant questions at 0.63 is only 0.012. |
| `QDRANT_TIMEOUT_SECONDS` | 10 | Explicit per-request timeout on the Qdrant server client. Before, the library default applied. |

### 2.2 v2 workflow

| File | Change |
|---|---|
| `workflow/markers.py` (new) | Injection markers: the v1 patterns plus the names of actions that change tickets or reach customers. The labels are stable codes, safe to log. A separate copy, so v2 imports no v1 module. |
| `workflow/state.py` | `TicketSnapshot.injection_markers`. `TicketAnalysis.language` also accepts `und` (undetermined). |
| `workflow/context.py` | `RetrievalPort.search` returns a `SearchOutcome`. `default_settings()` builds the per-run snapshot from `core.config`. |
| `workflow/nodes/context_nodes.py`, `analyze.py`, `retrieve.py` (new) | The four nodes above, the `analysis_v1` prompt and its schema |
| `workflow/nodes/__init__.py`, `graph.py` | The real nodes replace their placeholders. `GRAPH_VERSION = "2.0.0-p4"`. |
| `services/ai_workflow_ports.py` | The snapshot computes the customer-text markers. The retrieval port calls the detailed search. |

### 2.3 Additive changes outside the workflow

| File | Change | Existing behaviour |
|---|---|---|
| `services/rag_service.py` | New `search_knowledge_detailed()` returning `SearchOutcome(results, live_indexes)`. `search_knowledge()` now delegates to it. | Unchanged for every caller (same arguments, same results; the whole suite passes) |
| `ai_engine/vector_store.py` | Server client created with `timeout=QDRANT_TIMEOUT_SECONDS` | Local path mode unaffected |
| `core/config.py` | The two settings above | — |

---

## 3. Live check of `analysis_v1` (closes U3)

`test_live_analysis_v1_structured_output` (opt-in: `RUN_LIVE_LLM=1`, `LIVE_GEMINI_API_KEY`) was run once on 2026-12-18:
- **model:** `gemini-flash-lite-latest` (the configured model in `backend/.env`);
- **input:** one synthetic ticket ("charged twice for my subscription"), no customer data;
- **result:** **passed**. `with_structured_output(json_schema, include_raw=True)` returned a parsable answer, normalization produced a valid `TicketAnalysis`, and token usage (input and output) was reported.

The P3 findings on the result shape and usage are therefore confirmed against the real model.

---

## 4. Tests

New file `backend/tests/test_langgraph_p4_evidence.py`: 25 tests + 1 opt-in live test.

| Area | What is proven |
|---|---|
| Eligibility | Every rule and its precedence; manual runs answer even after an agent reply; the node refuses another tenant's snapshot |
| Analysis | Labels normalized into closed sets; the prompt keeps the trust boundary, escapes customer text and contains no documents; success returns analysis and usage; failure is recorded (`degraded`), never raised |
| Retrieval | Query = title + latest message, capped at 2,000 characters; every grade boundary (0.65 weak, 0.70 sufficient, mixed scores); injected documents marked; failure = `failed`, not `none`; organization and environment passed through |
| Real knowledge pipeline | Two companies on a real in-memory Qdrant: each sees only its own document, and **every Qdrant call carried only the run's organization filter** (recording proxy); an empty knowledge base makes **no** embedding call |
| Through the real graph | Both branches overlap (0.3 s + 0.3 s in under 0.55 s); a card number in the ticket is redacted before the prompt and the query; **no session is open while the LLM is awaited**; a closed ticket skips analysis and retrieval; another organization's ticket fails the run with no LLM call; customer-text markers land on the snapshot |

Two P3 tests were updated, because P4 changes what they relied on by design:
- the retrieval-port test now patches the detailed search;
- the placeholder test now checks the nodes that are still placeholders.

### 4.1 Full suite vs the P0 baseline

The same command and isolation as the P0 baseline (doc 22 §2) was compared with `comm` against `baselines/22-p0-pytest-baseline.txt`.

| Run | passed | failed | skipped |
|---|---|---|---|
| P0 baseline (`a1ce931`) | 904 | 0 | 50 |
| After P1 / P2 / P3 | 918 / 941 / 963 | 0 | 50 |
| After P4 | **988** | **0** | 51 (+1: the opt-in live test) |

- Baseline tests that no longer pass: **none**.
- New test ids: 85 in total (P1 14, P2 23, P3 22, P4 26 including the live test).
- `backend/uploads` and `backend/.qdrant` have the same sha256 before and after.

---

## 5. Notes for P5

- The policy needs these inputs, all now in state:
  - `analysis` (or `None`);
  - `evidence.status`, `reason` and `injection_markers`;
  - `ticket.injection_markers` and `ticket.sla_breached`;
  - the `customer` signals;
  - `policy_config` (still `unversioned` until `core/ai_policy.POLICY_VERSION` exists).
- `check_eligibility` lives in the workflow for now. P5 may move `decide_eligibility` into `core/ai_policy.py` next to the other rules.
