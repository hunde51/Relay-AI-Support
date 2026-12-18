# 24 — LangGraph rebuild, Phase P2: AI run lifecycle and worker reliability

| | |
|---|---|
| **Date** | 2026-12-18 |
| **Branch / base commit** | `recovery/relayai-stabilization` @ `202aa7f` (P0 and P1 committed; P2 changes uncommitted) |
| **Plan** | `docs/recovery/langgraph-all.md` §26 P2, §10.3, §20, §21 |
| **Decisions applied** | D13 (dedicated `ai` queue and worker) and D16 (one retry owner, 300 s / 330 s deadline), approved by the owner on 2026-12-18 |
| **Migration** | `f6b7c8d9e0a1_ai_run_lifecycle` ("migration A"). Dry-run on a throwaway copy, then **applied to the dev database on 2026-12-18** after a backup (§4). |

P2 makes every AI run take effect exactly once, recover from crashes, have at most one active run per ticket, and run on its own worker. The graph itself is unchanged (that is P3–P7).

---

## 1. What changed

### 1.1 Run lifecycle

A run moves `queued → running → completed | failed | skipped`. The values `needs_review`, `no_action` and `canceled` are allowed by the new status CHECK but not used until P7.

| Step | Rule | Where |
|---|---|---|
| **Enqueue** (one transaction) | See the list below the table. | `services/ai_run_service.enqueue` |
| **Claim** | `UPDATE … SET status='running', attempt=attempt+1, lease_expires_at=now+360 s WHERE id=:id AND status='queued'`. A duplicate broker delivery, or a message for a run that already finished, changes nothing. In the worker, a claim over `AI_MAX_CONCURRENT_RUNS_PER_ORG` (3) waits and is re-sent after 20 s. | `ai_run_service.claim` |
| **Run** | As before (v1 graph). | `ai_service.process_ai_run` |
| **Finish** | `persist_ai_run` completes the run only `WHERE status='running' AND attempt=<this attempt>`. If the run was canceled or reaped meanwhile, the attempt's rows are rolled back and the run keeps its new state. | `ai_engine/agents.py` |
| **Failure** | Nothing the failed attempt flushed is kept (rollback). In the worker, a **retryable** error (`ai_timeout`, `ai_unavailable`, `ai_rate_limited`, transient database error, soft time limit) puts the run back to `queued` while attempts remain (3), with a 30 s / 60 s delay. Anything else, or the last attempt, ends the run as `failed` and releases the reservation. Inline runs (no broker) never retry. | `process_ai_run`, `run_error_code` |
| **Rerun** | When a run with `rerun_requested` completes, a new `rerun` run is enqueued for the ticket. | `enqueue_rerun` |

Enqueue rules, in order:

1. **Automatic triggers are skipped when the run would be pointless.** The cases are: the organization is inactive, AI is disabled, the ticket is closed, or the ticket already had 6 automatic runs in the past hour (`AI_MAX_AUTO_RUNS_PER_TICKET_PER_HOUR`). Each skip writes an `ai_skipped` ticket event with its reason and reserves no quota.
2. **One active run per ticket.** If the ticket's run is still `queued`, the new trigger joins it, since that run will read the newest message anyway. If it is `running`, `rerun_requested` is set. Either way the response carries `coalesced: true`. A partial unique index enforces this against concurrent requests.
3. **A manual request with an `Idempotency-Key` that was already used** returns the run it created (`idempotent_replay: true`).
4. **Otherwise** one unit of the monthly AI-run limit is reserved and a `queued` run is inserted. The run records `trigger`, `requested_by_user_id` and `model_name = settings.LLM_MODEL`.
5. **The run is sent to the `ai` queue.** If the broker is unreachable, the run stays `queued` and the dispatcher sends it later. Runs are never processed inside the request when Redis is configured. Without Redis (development and tests only, since production refuses to start without `REDIS_URL`), the run is processed inline.

### 1.2 Maintenance (`ai_maintenance_task`, every minute)

| Step | Action |
|---|---|
| Inactive organizations | Queued and running runs → `failed` (`org_inactive`), reservation released |
| Backlog | Automatic runs queued longer than 15 min (`AI_MAX_QUEUE_AGE_SECONDS`) → `skipped` (`queue_backlog`), reservation released, `ai_skipped` event. The answer would be stale. |
| Expired leases (worker died) | → `queued` and re-sent while attempts remain, otherwise `failed` (`lease_expired`) with the reservation released |
| Lost messages | Runs `queued` for more than 2 min (`AI_DISPATCH_AFTER_SECONDS`) are re-sent to the broker. A duplicate is harmless because of the claim. |

### 1.3 Worker and deployment (D13, D16)

- `process_ai_run_task` runs with `acks_late=True`, `reject_on_worker_lost=True`, `soft_time_limit=300` and `time_limit=330`. The blind `autoretry_for=(Exception,)` is gone; retries are decided per error and re-sent with a countdown.
- The old reset of a `failed` run back to `running` in `_process_ai_run_async` is removed.
- `task_routes` sends `process_ai_run_task` to the **`ai`** queue. `docker-compose.yml` gets a new `celery_ai_worker` service (`--queues=ai --concurrency=4`). **Deploy the routing and the worker together, or AI runs are never processed.**
- The lease (360 s) outlives the hard time limit (330 s), so a run is never reaped while a worker may still be running it.

### 1.4 Other changes

| Change | Why | Where |
|---|---|---|
| Suspension also stops **running** runs, not only queued ones | The old comment said "running ones stop at their next check", but no such check existed. The finish compare-and-set now discards their result. | `organization_lifecycle_service._stop_background_work` |
| `ai_runs` rows created by the portal tool API start as `skipped` (trigger `tool_api`, `error_code='tool_invocation'`) | They only group tool calls and are not AI runs. Before, they stayed `queued` forever. With P2 they would have blocked the ticket's active-run slot, and the dispatcher would have run the whole graph on them with no quota reserved. | `services/tool_service.invoke_tool` |
| The widget service builds its response before starting the AI run | A failed attempt now rolls the session back, which expires every loaded object | `services/widget_service.py` |
| `POST /ai/tickets/{id}/run` accepts an optional `Idempotency-Key` (1–255 visible characters) and records who asked | — | `api/ai.py` |
| Failed-attempt usage rows use the attempt number as their key | Before, all attempts shared `started_at` and collapsed into one row | `process_ai_run` |

### 1.5 Settings (`core/config.py`)

| Setting | Default |
|---|---|
| `AI_RUN_SOFT_TIME_LIMIT_SECONDS` / `AI_RUN_TIME_LIMIT_SECONDS` | 300 / 330 |
| `AI_RUN_LEASE_SECONDS` | 360 |
| `AI_RUN_MAX_ATTEMPTS` | 3 |
| `AI_MAX_AUTO_RUNS_PER_TICKET_PER_HOUR` | 6 |
| `AI_MAX_CONCURRENT_RUNS_PER_ORG` | 3 (a soft cap: two exactly simultaneous claims can both pass) |
| `AI_MAX_QUEUE_AGE_SECONDS` | 900 |
| `AI_DISPATCH_AFTER_SECONDS` | 120 |

---

## 2. Migration `f6b7c8d9e0a1` (migration A)

- **Columns on `ai_runs`:** `attempt`, `max_attempts`, `lease_expires_at`, `available_at`, `trigger`, `requested_by_user_id` (FK users), `idempotency_key`, `rerun_requested`, `error_code`, `canceled_at`.
- **Data step, before the index:**
  - active runs that are older than 10 minutes, or not the newest active run of their ticket, become `failed` (`reaped_on_migration`);
  - their reservation is given back, the same way `usage_service.release_ai_run` does it.
- **Constraints:**
  - `ck_ai_runs_status`;
  - `uq_ai_runs_one_active_per_ticket` (partial, `status IN ('queued','running')`);
  - `uq_ai_runs_org_idempotency_key` (partial);
  - `ix_ai_runs_status_lease`.
- **Downgrade** drops all of it. The data step is not undone.

**Dry run** on a throwaway copy of the dev database (`pg_dump` → `relayai_p2_dryrun`, dropped afterwards):

| Check | Result |
|---|---|
| Head | `e9f0a1b2c3d4` → `f6b7c8d9e0a1` |
| Active runs | 19 → **0**. All 19 failed with `reaped_on_migration`; these are the stuck runs found in P0 (doc 22 §3.1). |
| December reservations of the two affected organizations | 17 → 3 and 7 → 2: exactly 19 units released |
| Indexes and CHECK | present. The unique index rejects a second active run on the same ticket. |
| `alembic downgrade -1`, then `upgrade head` | both succeed |

---

## 3. Tests

New file `backend/tests/test_langgraph_p2_run_lifecycle.py`, 23 tests. The broker is replaced by a recorder and the graph by fakes.

| Area | Tests |
|---|---|
| Enqueue | coalescing (5 triggers → 1 run, 1 dispatch, 1 reservation; running → `rerun_requested`); trigger, requester and real model recorded; per-ticket hourly cap with `ai_skipped`; skipping on disabled AI and closed tickets (no reservation); broker down → stays queued → dispatcher re-sends; `Idempotency-Key` replay; portal run joins an active run; tool-API rows never become active runs |
| Claim and processing | duplicate delivery runs the graph once; claim sets attempt and lease and cannot happen twice; organization concurrency cap defers the claim; retryable errors retry (30 s, 60 s), then fail and release; permanent errors fail at once; inline runs never retry; an attempt cannot complete a run canceled while it ran |
| Maintenance | expired leases re-queued, then failed and released; stale automatic runs skipped with an event; runs of suspended organizations stopped; suspension stops running runs |
| Celery wiring | `ai` queue routing, `acks_late`, `reject_on_worker_lost`, time limits, no autoretry, lease longer than the time limit, beat entry; the task re-sends `retry_in` / `requeue_in` with a countdown |

**Existing tests adjusted**, because the behaviour changed by design:

| Test | Change |
|---|---|
| `test_rag.py::test_failed_ai_run_stores_non_empty_safe_error`, `test_usage_rules.py::test_process_ai_run_commits_usage` | Seed the run as `queued`, because `process_ai_run` now claims it. A `running` run is treated as a duplicate delivery. |
| `test_auth_postgres_concurrency.py::test_parallel_ai_runs_at_the_ai_run_limit_never_exceed_it` (opt-in, PostgreSQL) | Uses one ticket per concurrent request. On a single ticket, concurrent runs now coalesce into one by design, so the quota race needs separate tickets. |

### 3.1 Full suite vs the P0 baseline

The same command and isolation as the P0 baseline (doc 22 §2) was compared with `comm` against `baselines/22-p0-pytest-baseline.txt`.

| Run | passed | failed | skipped |
|---|---|---|---|
| P0 baseline (`a1ce931`) | 904 | 0 | 50 |
| After P1 | 918 | 0 | 50 |
| After P2 | **941** | **0** | 50 |

- Baseline tests that no longer pass: **none**.
- New test ids: 37 (14 from P1 + 23 from P2).
- `backend/uploads` and `backend/.qdrant` have the same sha256 before and after.

---

## 4. Not done in P2 (and why)

| Item | Status |
|---|---|
| **Apply migration A to the dev database** | **Done 2026-12-18** with the owner's go-ahead. Backup: `~/relayai_before_f6b7.dump` (pg_dump custom format, 357 entries, readable with `pg_restore -l`). Result as in the dry run: head `f6b7c8d9e0a1`, 19 stuck runs `failed` (`reaped_on_migration`), December reservations 0 / 3 / 2. To undo: `alembic downgrade -1` (schema only) or restore the backup. |
| Price row for the production model | The owner sets it in the platform admin (doc 22, O5) |
| PostgreSQL concurrency test of the unique index | Covered by the dry run and by the SQLite partial index in the suite. A dedicated opt-in PostgreSQL race test can be added with P8's execution tests. |
| Stopping a running attempt at once on suspension | The attempt finishes its current LLM call, then its result is discarded at the compare-and-set. Cooperative cancellation inside the graph comes with the v2 graph (P3+). |
