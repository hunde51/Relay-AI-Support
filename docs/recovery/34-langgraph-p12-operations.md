# 34 — LangGraph rebuild, Phase P12: observability, cost and the runbook

| | |
|---|---|
| **Date** | 2026-12-19 |
| **Branch / base commit** | `recovery/relayai-stabilization` @ `b79d1a5` (P0–P11 committed; P12 uncommitted) |
| **Plan** | `docs/recovery/langgraph-all.md` §24, §26 P12 (F-34, F-35, X-01) |
| **Decision applied** | D14: no LangSmith with customer data. OpenTelemetry is **not** added (§7). |
| **Migration** | None |

**Something is wrong right now? Go to §6.**

## 1. What changed for production

- **`docker-compose.yml` passed none of the AI switches to the containers.** `AI_WORKFLOW_VERSION`,
  `AI_AUTO_EXECUTION_ENABLED`, `LLM_MODEL` and others in the root `.env` had no effect. They are passed on now,
  only when set. This corrects doc 32 §3.
- The step journal `ai_steps` is **deleted after 90 days** (§5).
- Production refuses to start if a LangSmith tracing variable is on, because it would send
  customer text to a third party. `AI_ALLOW_EXTERNAL_TRACING=true` allows it after approval.
- A temporary outage at Google (HTTP 5xx) has its own code, `ai_unavailable`. Before, it looked like a wrong API key.
- Database errors no longer contain row values, such as message texts, in logs or `ai_runs.error`.

## 2. Logs

Every line of the API **and the workers** is one JSON object. Workers used Celery's own format before, which
dropped all fields.

- `request_id` is now 32 characters. The old 8-character ids could collide (X-01).
- It travels with the task to the worker. So one search finds the request, the run and its steps.
- Every line of a run has `run_id`, `attempt`, `org`, `ticket_id`, `task_id`.

| Event | Says |
|---|---|
| `ai.run.enqueued` / `coalesced` / `skipped` / `claimed` / `finalized` / `failed` | the life of a run |
| `ai.node.completed` / `failed`, `ai.llm.call`, `ai.retrieval`, `ai.policy.decision` | what happened inside |
| `ai.proposal.decided` / `executed` / `refused` / `failed` | what people and the automation did |
| `ai.run.maintenance`, `ai.steps.purged` | recovery and cleanup |

Only an allow-list of ids, codes and numbers is written. A test checks that no title, message, document or reply
text appears.

## 3. Metrics

The API serves its numbers on `/metrics`, each worker on port 9100 inside the compose network. Both add up all their
processes. Before this, worker numbers were lost, and the API showed one of its two processes at random.

Names start with `relayai_ai_`; the list is `backend/app/core/metrics.py`. No metric names an organization or a customer.

```bash
docker compose --profile monitoring up -d     # Prometheus on http://localhost:9090
```

- **Nobody is notified yet.** Prometheus shows firing alerts under "Alerts"; connect an Alertmanager to be told.
- There is no Grafana dashboard yet.
- `/metrics` on port 8000 has no login. **Block it at the public proxy.**
- `relayai_ai_runs_total` now also has a `trigger` label. No query in this repository used it.

## 4. Speed and cost (measured)

Model `gemini-flash-lite-latest`, which answered as `gemini-3.5-flash-lite` on 2026-12-19, v2 workflow, invented tickets.

| | Value | From |
|---|---|---|
| Model calls per run | 1.9 | 94 recorded cases |
| Tokens per run | 1,153 in, 180 out | 94 recorded cases |
| **Cost per 1,000 runs** | **about $0.79** (p95 $0.96) at $0.30 in / $2.50 out per 1M tokens | public price list, 2026-12-19 |
| Extra check before automatic customer messages | + $0.25 per 1,000 | not used: not signed off |
| **Time per run** | **p50 3.5 s, p95 12.8 s**, max 14.8 s | 23 live runs, one at a time, below the rate limit. A small sample: p95 is rough |
| Knowledge search, embedding part | about 0.4–0.8 s, max 1.25 s | 24 live calls |

- The time is for the graph and the model. It excludes the database, the queue and the embedding.
- The tickets are short. Long conversations cost more; the prompt is limited to 8,000 characters of conversation.
- **The price in the platform admin decides what the product shows.** Enter it for the exact `LLM_MODEL` name.
- **`-latest` can change model and price without a deploy.** Pin `LLM_MODEL=gemini-3.5-flash-lite` for stable cost,
  and run the evaluation (doc 31) before changing it.
- **The current API key has a low limit.** At 3 runs in parallel, 39 of 94 cases hit the rate limit. One run needs
  about 2 calls, so a key limited to 15 calls a minute can do about 7 runs a minute. Check the key's plan before real traffic.

## 5. Retention

Once a day, `ai_retention_task` deletes `ai_steps` rows older than `AI_STEP_RETENTION_DAYS` (90; 0 = never).
Runs, proposals, messages, audit and usage are kept. Old runs then show no step list in the portal.

## 6. Runbook

**Find a run:** `docker compose logs celery_ai_worker | grep AIR-…`, or the `ai_runs` row (`status`, `error_code`, `outcome`).

### Stop the AI

| Need | Do |
|---|---|
| Stop automatic actions only | `AI_AUTO_EXECUTION_ENABLED=false`, then recreate (below). Waiting ones go to a person. |
| Back to the old workflow | Only by undoing the P13 commit (doc 35 §2). No migration. |
| Stop AI for one company | Settings → AI agents → "AI enabled" off. Works at once. |
| Stop all AI now | `docker compose stop celery_ai_worker`. Automatic runs waiting more than 15 minutes are skipped; manual ones wait. |

```bash
docker compose up -d backend celery_worker celery_ai_worker celery_beat    # after a change in .env
```

### When an alert fires

| Alert | Look at | Do |
|---|---|---|
| `AIRunsFailing` | `ai.run.failed` → `error_code` | see the codes below |
| `AIProviderConfigurationError` | `GEMINI_API_KEY`, `LLM_MODEL` | fix and recreate, then run the AI again on the affected tickets by hand |
| `AIProviderRateLimited` | the key's quota at Google | raise it, or lower `AI_MAX_CONCURRENT_RUNS_PER_ORG` |
| `AIQueueSlow` | is `celery_ai_worker` up? | start it, or add one: `docker compose up -d --scale celery_ai_worker=2` |
| `AIWorkerDied` | worker logs, memory | nothing is lost: runs restart within about 6 minutes, at most 3 times |
| `AIKnowledgeSearchFailing` | Qdrant, embedding quota | fix it; until then tickets get an internal note, never a reply |
| `AIMaintenanceStopped` | `celery_beat`, `celery_worker` | restart them; without it lost runs are not recovered |
| `AIApprovalBacklog` | the query below | ask the company to review |
| `AIProposalsUnused` | stale or expired proposals | reviews are too slow, or the lifetime (72 h) is too short |
| `RelayAITargetDown` | `docker compose ps` | restart the service |

**When Gemini fails** (limit, outage, wrong key), the run does not fail: after 2 tries the ticket goes to a person with a note,
and `ai_runs.outcome` → `errors` has the code. Run the AI again by hand if you want a draft.

`error_code` of a failed run: `ai_timeout`, `db_unavailable`, `ai_run_deadline` are retried up to 3 times.
`ai_provider_error`, `ai_run_failed` are not. `lease_expired` = the worker died. `queue_backlog` = skipped, too old.

```sql
-- Waiting proposals by company
SELECT organization_id, count(*), min(created_at) FROM ai_suggested_actions
WHERE approval_status = 'pending' AND requires_approval GROUP BY 1 ORDER BY 3;
-- Failed runs today by reason
SELECT error_code, count(*) FROM ai_runs WHERE status = 'failed' AND created_at > now() - interval '1 day' GROUP BY 1;
```

**A run that hangs** recovers by itself after 6 minutes. To stop it at once: `POST /ai/runs/{id}/cancel`.

## 7. Left out on purpose

- **OpenTelemetry (D14).** It needs five more packages and a collector to run. The ids in the logs already connect
  a request to its run.
- **The request id is not a column of `ai_runs`.** The log line `ai.run.enqueued` holds both ids.
- `AIProposalsUnused` starts at 30%, a guess. Set it after a few weeks of real use.

## 8. Docker fixes

- **The backend image contained `backend/.env` with its real keys**, uploads and local databases. `.dockerignore` files
  now keep them out of both images. An image built before this change must not be shared.
- **Containers take settings only from `docker-compose.yml` and the root `.env`** now. `LLM_MODEL` was only set in
  `backend/.env`: add it to the root `.env`, or the default `gemini-flash-latest` is used, which costs more.
- **The Qdrant health check always failed** (it used `curl`, which that image does not have), so the backend never started
  with docker-compose. It uses `bash` now.
- **A new build crashed at start, with 88 package versions nobody had tested.** Nothing fixed the versions, and a newer
  SQLAlchemy no longer brings `greenlet`. The image now installs exactly the tested versions (`backend/constraints.txt`).
- **Inbound email was never read.** The minute-by-minute polls of Gmail and Outlook were scheduled under task names that
  do not exist, so every worker threw them away. From now on, connected mailboxes are really polled.
- **The frontend image could not be built or used.** Its bun 1.1 cannot read `bun.lock` (now 1.3), nothing sent the CSS and
  JavaScript files (now `frontend/serve.mjs`), and its health check needed `curl`, which the image does not have.
- `BILLING_MODE`, `STRIPE_SECRET_KEY` and the OAuth redirect addresses are passed on when set.
- The folders of the volumes now exist in the image and belong to the app user, so uploads can be written.

## 9. Tests

- **Backend: 1272 passed, 0 failed**, 55 opt-in tests skipped. Against the P0 baseline only the 3 tests that
  P8 replaced are missing. One older test (`test_secret_never_logged`) failed by chance when a random key had an
  underscore near its end; it now checks the whole secret. The two race tests on real PostgreSQL pass.
- New in `test_langgraph_p12_operations.py`: ids on every log line, no content in logs, every metric, backlog,
  retention, the tracing guard, retries.
- **A real Celery worker** with two processes and its own Redis: metrics of both, JSON logs, request ids across the queue.
- The API with two processes: `/metrics` adds them up.
- The alert rules pass `promtool`, with tests for a healthy and a broken system (`ops/prometheus/alerts_test.yml`).
- **The whole stack in Docker**, as a separate project with throwaway data and no Gemini key: all migrations on an empty
  database, all services healthy, one ticket from the API through the queue to the AI worker (handed to a person), the same
  `request_id` in both logs, all three Prometheus targets up. PostgreSQL ran outside Docker, because its image could not be
  downloaded.
- The frontend image, with the whole stack from the published PostgreSQL image: pages, all their files, health check.
- **Not tested:** a real mailbox, and a Gemini call from inside Docker.
