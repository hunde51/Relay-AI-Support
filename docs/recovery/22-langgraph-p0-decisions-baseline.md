# 22 — LangGraph rebuild, Phase P0: decisions and baseline

| | |
|---|---|
| **Date** | 2026-12-18 |
| **Branch / commit** | `recovery/relayai-stabilization` @ `a1ce931` (working tree: only new docs) |
| **Plan** | `docs/recovery/langgraph-all.md` §26 P0 |
| **Code changed** | **None.** P0 is decisions, a test baseline and read-only data checks. |

P0 has four tasks (`langgraph-all.md` §26, P0):

1. Record the decisions D1–D18.
2. Store a test baseline.
3. Run read-only data checks.
4. Confirm the Gemini account details.

Tasks 2 and 3 are complete. Tasks 1 and 4 need the project owner and are listed in §4.

---

## 1. Decision record (D1–D18)

Every decision is **proposed and awaiting the owner's approval**. The recommendation column repeats `langgraph-all.md` §28.1. P1 can start once the decisions it depends on are approved (see the last column).

| ID | Decision | Recommendation | Status | Needed before |
|---|---|---|---|---|
| D1 | Orchestrator | Keep LangGraph 1.2.2 | **Approved** (owner go-ahead for P3, 2026-12-18) | P3 |
| D2 | Checkpointing and human-in-the-loop | No checkpointer, no `interrupt()`; approvals in the database | **Approved** (owner go-ahead for P7, 2026-12-18) | P7 |
| D3 | Where persistence happens | Side-effect-free graph; one finalize transaction in a service | **Approved** (owner go-ahead for P3, 2026-12-18) | P3 |
| D4 | Routing | Deterministic `core/ai_policy.py`; LLM signals only add caution | **Approved** (owner go-ahead for P5, 2026-12-18) | P5 |
| D5 | LLM calls per run | 2 (+≤1 repair, optional grounding check) | **Approved** (owner go-ahead for P4, 2026-12-18) | P4 |
| D6 | Proposal storage | Evolve `ai_suggested_actions` in place; keep existing status values | **Approved** (owner go-ahead for P7, 2026-12-18) | P7 |
| D7 | Staleness | Message cursor + ticket status + cited document version | **Approved** (owner go-ahead for P7, 2026-12-18) | P7 |
| D8 | Execution | One transaction via non-committing ticket-service primitives | **Approved** (owner go-ahead for P8, 2026-12-18) | P8 |
| D9 | Automatic execution | Off by default; per-org opt-in; customer replies only after P9 | **Approved** (owner go-ahead for P5, 2026-12-18); P9 recommends **no sign-off yet** for customer messages (doc 31 §8), owner to confirm; **built in P10**, switched off (doc 32) | P10 |
| D10 | Edited proposals | Sent as the editing agent with `ai_assisted` metadata | **Approved** (owner go-ahead for P8, 2026-12-18) | P8 |
| D11 | Widget | Receives only customer-visible messages, no AI steps | **Approved** (owner go-ahead for P1, 2026-12-18) | **P1** |
| D12 | Channels that start AI automatically | Widget on (as today); `/v1` and email per org, default off | **Approved** (owner go-ahead for P11, 2026-12-19); built in P11 (doc 33) | P11 |
| D13 | Queues | Dedicated Celery `ai` queue and worker | **Approved** (owner, 2026-12-18) | **P2** |
| D14 | Tracing | Optional self-hosted OpenTelemetry; no LangSmith with customer data | **Approved** (owner go-ahead for P12, 2026-12-19): LangSmith refused in production; OpenTelemetry not added (doc 34 §7) | P12 |
| D15 | Migration | v2 next to v1 behind `AI_WORKFLOW_VERSION` | **Approved** (owner go-ahead for P7, 2026-12-18) | P7 |
| D16 | Retries and time limits | One retry owner per dependency; run deadline 300 s / 330 s | **Approved** (owner, 2026-12-18) | **P2** |
| D17 | Billing | `completed`, `needs_review`, `no_action` are billable; `skipped`, `failed`, `canceled` release the reservation | **Approved** (owner, 2026-12-18) | P7 |
| D18 | Tool API | Read-only. P1: controlled tools only propose; P8: write tools removed | **Approved** (owner go-ahead for P1, 2026-12-18); **done in P8** (doc 30) | **P1**, P8 |

**Minimum approvals to start P1 and P2:** D11, D13, D16, D18.

---

## 2. Test baseline

| | |
|---|---|
| Command (from `backend/`) | `venv/bin/python -m pytest -q -p no:cacheprovider -rfE` with `UPLOAD_DIR` and `QDRANT_PATH` pointed at a scratch folder (same isolation as doc 21 §12) |
| Result | **904 passed, 0 failed, 50 skipped** (8 min 30 s) |
| Skipped tests | the opt-in tests (live PostgreSQL / Redis / infrastructure and the 3 live Gemini tests), as in doc 21 |
| Stored list | [`baselines/22-p0-pytest-baseline.txt`](baselines/22-p0-pytest-baseline.txt): 954 lines, one `outcome<TAB>node id` per test |
| Local data | `backend/uploads` (227 files) and `backend/.qdrant` (3 files): identical sha256 before and after the run |

How later phases compare against it: run the same command with `--junitxml`, convert the report to the same format, then `comm -13` (new failures) and `comm -23` (fixed or removed tests) against this file. A phase passes only if there are no new failures.

Compared with doc 21's last recorded run (900 passed, 50 skipped), 4 more tests now exist. That is consistent with the commits made after doc 21.

---

## 3. Data checks (dev database, read-only)

Run against the dev database (`relayaisupport_db` on local PostgreSQL, Alembic head `e9f0a1b2c3d4`) inside a `READ ONLY` transaction. Nothing was changed.

### 3.1 AI runs

| Check | Result | Relevance |
|---|---|---|
| Runs by status | `completed` 5, `failed` 5, `queued` **19** | — |
| Active runs (`queued` / `running`) | **19**, all older than 1 hour, **none ever started** (`started_at` is null) | F-24: lost tasks are never recovered (no dispatcher or reaper) |
| Tickets with more than one active run | **2** — one ticket holds **14** queued runs, the other 5 | F-25: no limit on runs per ticket. **B4 confirmed:** the P2 unique index needs the planned data step first. |
| Queued runs, time window | all created 2026-12-17 18:03–18:16 UTC, 2 organizations | Matches the live end-to-end testing session |
| Active runs holding a quota reservation | **19**, all for period `2026-12` | These units of the monthly AI-run limit will stay reserved until P2's cleanup releases them |

### 3.2 Tokens, model and cost

| Check | Result | Relevance |
|---|---|---|
| Runs with 0 or null tokens | **29 of 29** | F-34 confirmed: tokens are never recorded |
| `model_name` on runs | `gemini-1.5-flash` on all 29 | F-34: hard-coded name, not the model actually used |
| Model actually configured | `LLM_MODEL=gemini-flash-lite-latest` (from `backend/.env`; overrides the code default `gemini-flash-latest`) | The plan assumed the code default. Both names need checking. |
| `model_prices` rows | `gemini-1.5-flash`, `gemini-1.5-pro`, `gemini-2.0-flash`, `gemini-2.0-pro`, `text-embedding-004` | **B2 confirmed:** no price for `gemini-flash-lite-latest` or `gemini-flash-latest` |
| AI usage events | `ai_run` 5 and `ai_run_failed` 4, all with 0 prompt and 0 completion tokens | Recorded AI cost is $0 |

### 3.3 Proposals and settings

| Check | Result | Relevance |
|---|---|---|
| Suggested actions | 5, all `pending`, all `requires_approval=true` | Nothing has been approved or executed in dev |
| Pending actions whose run failed | 0 | F-20 has not occurred in this data |
| Organization AI settings | 4 organizations, all defaults: `ai_enabled=true`, `auto_resolve_enabled=false`, threshold `"0.85"` | No organization depends on non-default AI settings |

---

## 4. Items that need the project owner

| # | Item | Why it matters | Blocks |
|---|---|---|---|
| O1 | Approve D1–D18, or change them (§1). At minimum D11, D13, D16 and D18. | P0 acceptance requires a recorded outcome for every decision | P1, P2 |
| O2 | Decide D12: which channels start AI automatically | Product scope and quota use | P11 |
| O3 | Decide D17: which run outcomes count toward the monthly AI-run limit | Billing behaviour | P7 |
| O4 | Gemini account: which tier is used in production, its quota, and its data-use terms | U6, U12. Customer data must not go to a tier that may use it for training. | production use |
| O5 | Price per 1M input and output tokens for the model that will be used (`gemini-flash-lite-latest` in dev today) | U5. Needed for correct cost tracking. **Resolved by the owner (2026-12-18):** the owner sets the price in the platform admin portal (existing audited endpoint, `api/platform_admin.py:1237`). The plan keeps using estimates; no price row is added by migrations. | — |
| O6 | The 19 stuck queued runs hold 19 units of December's AI-run quota in 2 organizations. P2 releases them as part of migration A; nothing is changed now. | Those organizations' remaining quota is understated until then | — |

---

## 5. P0 acceptance

| Criterion (`langgraph-all.md` §26 P0) | State |
|---|---|
| Every decision has a recorded outcome | **Partly:** D11 and D18 approved (needed for P1); the others stay proposed and are confirmed before the phase that needs them (O1–O3) |
| Baseline file stored | **Done** (§2) |
| Data-check results stored | **Done** (§3) |
| Gemini tier, quota and terms confirmed | **Open:** owner input needed (O4, O5) |

**Owner go-ahead (2026-12-18):** "if you finish p0 let go to p1". P0 is closed for P1's purposes; open items O1–O4 stay on the list and are confirmed before the phases that depend on them.
