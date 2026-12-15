# 16 — Usage records business rules

Branch `recovery/relayai-stabilization`. Follows docs 10–15. Goal: usage numbers trustworthy enough to
bill on — clear definitions, exact counting under concurrency and retries, one authoritative ledger that
can be reconciled, defined billing periods, safe cost calculation, correct limits.

## 1. Audit (before changes)

### Writes

| Where | What | Committed? |
|---|---|---|
| `ticket_service.crud.create_ticket_idempotent` (all ticket entry points: portal `POST /tickets`, `/v1/tickets`, widget and Gmail/Outlook via `create_ticket`) | doc 14: `billing_service.reserve_ticket_quota` (row lock) + `usage_service.add_tickets_created` (atomic `+1`), production only | Yes, with the ticket |
| `usage_service.increment_tickets_created` | Python `+1`, flush only | Unused since doc 14 (tests only) |
| `ai_service.process_ai_run` → `usage_service.increment_ai_runs` | Python read-modify-write of `ai_runs_executed`, tokens, `llm_cost_usd` (float) + one `usage_events` row (`ai_run`) | **No** — flush only, nothing commits afterwards (Celery task returns, API path returns) → lost |
| `request_log_service.record_api_request` (every `/v1` outcome via `external._log_outcome`, incl. 403 missing scope and 429 rate limit) | `api_request_logs` row + atomic `api_requests + 1` (doc 15) | Yes, together |
| `UsageTrackingMiddleware` (portal JWT requests, status < 500) | fire-and-forget `asyncio.create_task` → `increment_api_requests` in its own session | Yes, best-effort, lossy, unordered |
| `GET /usage/summary`, `/usage/limits`, `/settings/plan`, `/dashboard…` | `get_or_create_record` → inserts an empty row | Yes (reads write) |
| `tasks.archive_old_usage_records` (beat) | **deletes** `usage_records` with period older than 24 months and `usage_events` older than 730 days | Yes |

### Reads
- `GET /usage/summary` (period: any string), `/usage/history` (months: any int), `/usage/ai-costs`
  (months), `/usage/limits`, `/usage/requests`, `/usage/requests/summary` — all roles
  (`require_portal_user`), costs included.
- `GET /settings/plan` (`usage_vs_limits`), `GET /dashboard/…` (summary + limits + request summary).
- Platform admin: overview `total_requests_this_month` (sum of `api_requests`), company detail
  `usage_this_month` (api_requests, ai_runs, llm_cost_usd), company requests list.
- Frontend: `routes/_app/usage.tsx` (request history chart, limits), `dashboard.tsx`, `settings.tsx`
  (usage + AI cost + `api_rate_limit req/min`), both `UsageSummary.tsx` copies (cost), platform-admin
  `usage.tsx` / `companies.$id.tsx`.

### Limit checks
- Monthly tickets: `reserve_ticket_quota` (locked, atomic, production only — doc 14).
  `check_ticket_limit` (unlocked) is no longer called.
- Knowledge documents: `check_knowledge_doc_limit`.
- Per-minute API rate limit: `_api_key_user` → Redis limiter (`api_rate_limit`).
- No monthly API quota exists.

### Known gaps
| Gap | Result |
|---|---|
| U1 portal tickets never counted | **Corrected** — fixed by doc 14: every entry point counts in the ticket's transaction. The old flush-only `increment_tickets_created` is dead code. |
| U2 read-modify-write counters | **Partly** — tickets (doc 14) and api_requests (doc 15) are atomic; AI runs/tokens/cost still read-modify-write. |
| U3 select-then-insert record | **Corrected** — doc 15 made it `INSERT … ON CONFLICT DO NOTHING`. |
| U4 test environment counts | **Partly** — test tickets aren't counted (doc 14); test-key `/v1` calls still increment `api_requests`. |
| U5 api_requests mixes portal and /v1; invalid key and 5xx bypass | **Confirmed.** Also: `/v1` body-validation 422s and unhandled exceptions produce no log row; invalid-key 401s are not logged anywhere but HTTP metrics. |
| U6 events only for AI, no unique key | **Confirmed.** |
| U7 limit check not atomic | **Corrected** — doc 14 (`reserve_ticket_quota`). |
| U8 float costs, hardcoded prices, silent default price, embeddings not counted | **Confirmed.** The LangChain `GoogleGenerativeAIEmbeddings` wrapper exposes no token usage. |
| U9 GETs write; period/months unvalidated | **Confirmed.** `months=40000000` overflows `timedelta` → 500; a negative months gives a future cutoff. |
| U10 archive deletes billing history | **Confirmed.** |
| U11 every role sees costs | **Confirmed.** |
| U12 monthly api_requests vs per-minute api_rate_limit | **Confirmed** (`remaining.api_requests` computed internally, then dropped). The frontend reads `limits.api_requests_per_month`, which the backend never returns, so the "% of quota" tile never showed. |
| U13 derived metrics | **Confirmed** — every chunk row (superseded/failed builds too); `active_users` ignores `removed_at`. |
| U14 negative values | **Confirmed.** |
| **U15 (new)** AI usage never persisted | `process_ai_run` flushes the increment and returns; the session closes → rollback. AI runs, tokens and costs were never recorded outside tests (that called it with an explicit commit). |
| **U16 (new)** failed runs | Nothing recorded for tokens spent by failed runs. |
| **U17 (new)** ai-costs label | Events without a model are attributed to the default model name. |

## 2. Definitions (`app/core/usage_policy.py`)

| Term | Definition |
|---|---|
| Billing period | UTC calendar month, `YYYY-MM`. A new period starts at 00:00 UTC on the 1st by writing a new `usage_records` row — no reset job. Periods before the current month are **closed**. Stripe billing-cycle alignment is out of scope. |
| `period` parameter | `^\d{4}-(0[1-9]|1[0-2])$` and not in the future, else 422 `invalid_period`. |
| `months` parameter | 1–24, else 422 `invalid_months` (non-integers → 422 `validation_error`). |
| Billable API request | `/v1` request with a valid, active **production** key, any status except 5xx and 429. Test-key requests are logged, not billable. Missing/invalid key → not attributed to an organization, no log row (HTTP metrics only). 5xx → logged, `billable = false`. |
| Portal requests | Not API usage. The middleware no longer counts them (D1). |
| Ticket | A production ticket counts once, when its creation commits (`ticket_created:<ticket_id>`). Test tickets get a non-billable ledger row and are never limited. |
| AI run | Counted once per successful run (`ai_run:<ai_run_id>`). Failed runs record their tokens as a non-billable `ai_run_failed` event (one per attempt). Runs on test tickets are non-billable. |
| `api_rate_limit` | Requests **per minute** (Redis limiter, unchanged). |
| `monthly_api_request_limit` | Billable `/v1` requests per calendar month; plan default `None` (unlimited), overridable in organization settings. When reached: 429 `monthly_quota_exceeded` with `Retry-After` = seconds until the next period. Production keys only. |

## 3. Decisions

| # | Decision | Why |
|---|---|---|
| D1 | Portal request counting is **removed**, not moved to a `portal_requests` metric: nothing reads a portal count (the audit found only `api_requests` readers), and it was best-effort fire-and-forget. `UsageTrackingMiddleware` is now the `/v1` safety net that logs outcomes the route did not log (body-validation 422, unhandled exception → 500). | Spec Stage 2; "decide after the audit". |
| D2 | **Meaning change:** `api_requests` = billable `/v1` requests (production, not 5xx, not 429). The frontend labels it "Billable API requests" / "API requests (month)" and compares it only with the monthly quota. | Spec. |
| D3 | `usage_records` holds production totals only. Test totals are computed from the ledgers (`test_environment` block, labelled "not billed"). | Spec. |
| D4 | Ledger uniqueness is `(organization_id, event_type, idempotency_key)`; inserts are `ON CONFLICT DO NOTHING RETURNING id` and the aggregate changes only when a row was inserted. | Spec; retries never double count. |
| D5 | Failed AI runs use event type `ai_run_failed` with key `ai_run_failed:<id>:<started_at>`, so a failed attempt never blocks the success of a retried run (`ai_run:<id>`). | A retry of a failed run must still count once when it succeeds. |
| D6 | The AI-run usage write is committed right after it (U15). On failure the session is rolled back only when it is unusable, and the failed-run event is written in a `try` so a usage problem never hides the run's own failure. | Only the usage call in `ai_service` was touched. |
| D7 | Writes to a closed period raise `ValueError` (never reaches a customer: every writer uses the current period) except within a 5-minute grace after the rollover (a request/ticket that started at 23:59:59 on the last day). | Closed periods change only through reconciliation. |
| D8 | Reconciliation **sets the aggregate to the ledger totals** and records one `adjustment` event (`reason`, `actor`, `deltas`, `before`, `after`, `priced_events`). Adjustments are the audit trail; they are not added again when recomputing. It also prices previously unpriced AI runs when a price now covers their time (event `cost_usd` set, `cost_status` priced, `priced_by` = the adjustment id). | Spec "never edits silently". |
| D9 | Daily beat `reconcile-usage-every-day` runs current + previous period for every organization with usage; platform admin `POST /platform-admin/api/companies/{id}/usage/reconcile?period=` runs one (platform audit `usage.reconciled`). | Spec. |
| D10 | Price lookup: the row with the latest `effective_from` ≤ event time (and `effective_to` null or later). Adding a price never edits an existing row (`effective_to` stays as stored); a newer row supersedes it. Duplicate (model, effective_from) → 409 `price_exists`; negative, >6 decimals or non-numeric → 422 `invalid_price`. Back-dated prices are allowed: they only affect events still unpriced (priced events keep their stored cost). | Spec "never edits past rows". |
| D11 | Unknown model (including a missing model name): tokens recorded, `cost_usd` NULL, `cost_status` unpriced, one warning per model per period (per process), `unpriced_runs` in the summary and AI cost breakdown. `estimate_cost` returns `None` for unknown models instead of the default price. | Spec. |
| D12 | Money: `Numeric(12, 6)` columns, `Decimal` in code (`ROUND_HALF_UP` to micro-dollars). JSON responses keep numbers (`float` of the rounded Decimal) so existing clients don't break; new `currency: "USD"`. | "Preserve existing response fields". |
| D13 | Embeddings are **not metered**: the LangChain `GoogleGenerativeAIEmbeddings` wrapper does not expose token usage. The seed price for `text-embedding-004` is 0. | Spec allows documenting this. |
| D14 | Cost visibility: new `Permission.USAGE_COSTS_READ` (`usage:costs`, admin only). Developer/viewer get every count with `llm_cost_usd: null` and `costs_visible: false` (summary, history, dashboard); `/usage/ai-costs`, `/usage/requests`, `/usage/requests/summary` → 403 for them. Fields are nulled rather than removed so the response shape stays the same. | Spec + "only add fields". |
| D15 | `GET /usage/history` returns one row per month for the requested range (zeros where nothing was used) instead of only existing rows; cutoff computed by calendar months. | "If no record exists for the period, return zeros." |
| D16 | Monthly quota check is a read before the request runs (not a lock): concurrent requests at the boundary can exceed the quota by at most the in-flight requests (bounded by the per-minute rate limit). The quota response is logged (429 → not billable). | Avoid serialising every `/v1` request on one row. |
| D17 | `PATCH /settings/plan` accepts `monthly_api_request_limit` (1 … 10⁹; `null` resets to the plan default). | Spec "overridable in organization settings". |
| D18 | Migration does not change `usage_records` totals. Where legacy rows hold negative values, the `≥ 0` CHECK is added `NOT VALID` (new writes are checked; old rows untouched) — after reconciliation it can be validated (`ALTER TABLE usage_records VALIDATE CONSTRAINT ck_usage_records_non_negative`). A negative legacy event cost becomes NULL/unpriced. | "Do not change usage_records totals" vs "CHECK ≥ 0". |
| D19 | Legacy `api_request_logs` rows with `environment` NULL (before environments existed) are treated as production. | They were production keys. |
| D20 | `check_ticket_limit` (unlocked) stays as a read-only advisory helper; enforcement is `reserve_ticket_quota(db, org, environment)` (production: insert-or-nothing, `FOR UPDATE`, 402; test: no lock, no limit). | Spec Stage 4; doc 14 already used it on every path. |
| D21 | Onboarding checklists ("first API request") use this month's usage counts for non-admins, because request logs are admin-only now. | Keeps the checklist working for developers. |

## 4. What was implemented

### Stage 2 — definitions, periods, limits
- `app/core/usage_policy.py` (definitions above, period helpers, `UsageRuleError`).
- `/usage/*` validate `period` / `months`; `/usage` added to the 422 envelope prefixes; the rule-error handler
  now passes headers (`Retry-After`).
- `billing_service`: `monthly_api_request_limit` in every plan (None) and in organization settings;
  `get_usage_vs_limits` is read-only and adds `limits.monthly_api_request_limit`, `remaining.api_requests` and
  an `items` list (`metric`, `used`, `limit`, `remaining`, `unit`) where the rate limit is
  `requests_per_minute` with `used: null`.
- `/v1`: `check_monthly_api_quota` after the rate limiter → 429 `monthly_quota_exceeded` + `Retry-After`.
- Middleware: portal counting removed; `/v1` safety-net logging.

### Stage 3 — ledger and exact counting
- `usage_events`: `environment`, `billable`, `period`, `idempotency_key`, `cost_status`, unique key, CHECKs.
- `api_request_logs.billable`, set by `usage_service.record_api_request_usage` in the log row's transaction.
- `usage_service`: `record_ticket_created`, `record_ai_run`, `record_api_request_usage`; one `_bump`
  (`UPDATE … SET x = x + :n`, integers ≥ 0 else `ValueError`); aggregate row via
  `INSERT … ON CONFLICT DO NOTHING`. Removed the read-modify-write writers `increment_tickets_created`,
  `increment_ai_runs`, `increment_api_requests`.
- Ticket creation records the ledger row inside the ticket transaction for every entry point (portal, `/v1`,
  widget, Gmail, Outlook all go through `create_ticket_idempotent`).
- `ai_service.process_ai_run`: `record_ai_run` + commit (U15); failed runs → non-billable event (U16).
- `reconcile_usage`, `ledger_totals`, daily task, platform-admin endpoint.

### Stage 4 — limits
- `reserve_ticket_quota(db, org, environment)` (doc 14 code, now environment-aware); PostgreSQL test of N
  parallel creates at limit − 1 now also checks the ledger rows.

### Stage 5 — costs and prices
- `model_prices` table (`ModelPriceORM`), seeded by the migration; `price_for`, `compute_cost` (Decimal),
  `add_price`, `list_prices`, `ensure_seed_prices` (databases built without migrations: tests, SQLite).
- `llm_cost_usd` / `cost_usd` → `Numeric(12, 6)`.
- Platform admin `GET /platform-admin/api/model-prices`, `POST /platform-admin/api/model-prices` (audit
  `model_price.added`).

### Stage 6 — reads, history, retention, permissions, derived metrics
- `get_usage_summary`, `get_usage_history`, `get_usage_vs_limits`, `check_ticket_limit` never write
  (`read_record`); zeros when no row exists. Summary adds `currency`, `costs_visible`, `unpriced_runs`,
  `closed`, `test_environment`.
- `archive_old_usage_records` deletes nothing; it reports `records_older` / `events_older` (beat entry kept).
- `Permission.USAGE_COSTS_READ`; matrix test extended.
- `knowledge_chunks` = chunks whose `index_id` is the active version's `indexed_job_id` of an `ingested`
  document; `active_users` = `is_active` and `removed_at IS NULL`.

### Frontend
- `client.ts`: `UsageSummaryData`, `UsageHistoryRow`, `AiCostRow`, `UsageLimits` (+ `items`), `billable` on
  request log rows, `PERIOD_PATTERN` / `currentPeriod` / `isValidPeriod`, `monthly_api_request_limit` in plan
  PATCH.
- `queries.ts`: `useRequestHistory(params, enabled)`, `useRequestSummary(days, enabled)`.
- Usage page: validated month picker (no future months, message when invalid); period breakdown with
  unpriced runs and a "Test environment — not billed" block; plan limits listed with units — "API rate limit
  … requests per minute" separately from "API requests this month (quota)"; request history only for admins.
- Both `UsageSummary` copies and the dashboard: quota from `monthly_api_request_limit` (was the
  non-existent `api_requests_per_month`), cost hidden for non-admins ("Admins only"), unpriced runs.
- Settings: billable requests vs quota, cost only when visible, unpriced runs, test usage (not billed).
- Onboarding checklists (D21).

## 5. Endpoints and responses

| Endpoint | Change |
|---|---|
| `GET /usage/summary` | Read-only. 422 `invalid_period`. Adds `currency`, `costs_visible`, `unpriced_runs`, `closed`, `test_environment`. `llm_cost_usd` null for non-admins. **Meaning change** of `api_requests`. |
| `GET /usage/history` | 422 `invalid_months` (1–24). One row per month (zeros), adds `closed`; `llm_cost_usd` null for non-admins. |
| `GET /usage/ai-costs` | **Admin only** (403 otherwise). 422 `invalid_months`. Rows add `unpriced_runs`, `currency`; grouped by ledger period. |
| `GET /usage/limits`, `GET /settings/plan` | Read-only. Add `limits.monthly_api_request_limit`, `remaining.api_requests`, `items`. |
| `PATCH /settings/plan` | Accepts `monthly_api_request_limit`. |
| `GET /usage/requests`, `/usage/requests/summary` | **Admin only** (403 otherwise). Rows add `billable`. |
| `GET /dashboard/summary` | `usage.llm_cost_usd` null for non-admins; usage block never writes. |
| any `/v1/*` | 429 `monthly_quota_exceeded` (+ `Retry-After`, `current`, `limit`, `period`, `retry_after`) when the quota is reached (production keys). Every authenticated request now has exactly one log row, including body-validation 422s and unhandled 500s. |
| `GET /platform-admin/api/model-prices` | **New.** `?model=`. |
| `POST /platform-admin/api/model-prices` | **New.** 201; 409 `price_exists`; 422 `invalid_price`. |
| `POST /platform-admin/api/companies/{id}/usage/reconcile` | **New.** `?period=`; 200 with `differences`, `adjustment_id`, `priced_events`, `ledger`; 404; 422 `invalid_period`. |

## 6. Migration `f4a5b6c7d8e9_usage_records_ledger` (revises `f3a4b5c6d7e8`)

**Upgrade** (no row deleted; no `usage_records` total changed):
1. `usage_events`: adds `environment` (AI-run and ticket events take their ticket's environment), `billable`
   (false for test), `period` (from `created_at`), `idempotency_key` (`ai_run:<resource_id>`,
   `ticket_created:<resource_id>`, else `legacy:<id>`), `cost_status`. Duplicate ai_run events (same
   organization + resource) keep the oldest; the others get `duplicate:<id>` and `billable = false` (count
   logged). Negative legacy costs → NULL + `unpriced` (count logged). `cost_usd` → `Numeric(12,6)`
   (`round(…, 6)`). Unique `(organization_id, event_type, idempotency_key)`, index
   `(organization_id, period)`, CHECKs (environment, ≥ 0, cost_status).
2. Backfills a `ticket_created` event for every existing ticket (production billable, test not; period from
   the ticket's `created_at`; metadata `backfilled: true`; `ON CONFLICT DO NOTHING`, so a re-upgrade never
   adds them twice) — count logged.
3. `usage_records.llm_cost_usd` → `Numeric(12,6)`; CHECK every counter ≥ 0 (`NOT VALID` when legacy rows are
   negative — count logged; D18).
4. `api_request_logs.billable` (backfill: production or NULL environment, status < 500 and ≠ 429) + index
   `(organization_id, billable, created_at)` — count logged.
5. `model_prices` table, seeded with the 5 previous `MODEL_PRICING` rows, `effective_from` 2026-06-01,
   source `https://cloud.google.com/vertex-ai/generative-ai/pricing`.
6. `organization_settings.monthly_api_request_limit` (nullable).

**Downgrade** drops everything added and converts the money columns back to float; rows stay (the old schema
can hold the backfilled events).

**Verified on a throwaway PostgreSQL database** (created and dropped) at `f3a4b5c6d7e8` with seeded legacy
rows — two organizations; tickets in both environments (one created 00:00:01 on the 1st); AI runs on a
production and a test ticket; usage events with a duplicate ai_run, a float cost with 13 decimals, a negative
cost, a test-environment event and one without a resource; usage records with a float cost and a negative
`tickets_created`; request logs with 200/404/429/500, a test key and a NULL environment.
- Upgrade logged: 1 duplicate marked, 1 negative cost cleared, 3 tickets backfilled, 1 negative record
  (CHECK `NOT VALID`), 3 requests billable.
- **29/29 checks passed**: nothing deleted (8 events = 5 + 3 backfilled, 2 records, 6 logs); keys, billable and
  environments as above; costs rounded to `Numeric(12,6)`; record totals unchanged; negative row kept but new
  negative inserts/updates refused; duplicate ledger key, negative tokens, bad environment and negative
  price refused; prices seeded; new column and indexes present.
- `alembic check`: only the existing `ix_api_request_logs_request_id` drift.
- Downgrade → `f3a4b5c6d7e8`: rows kept, added tables/columns gone, costs back to double precision.
  Re-upgrade: 0 tickets backfilled again (no double count), 29/29 checks again.
- `reconcile_usage` on the migrated legacy data (real code, PostgreSQL): corrected organization A to the
  ledger (tickets 7 → 1, AI runs 3 → 2, requests 42 → 3, cost 0.123457 → 0.000288 after pricing the
  previously negative-cost event at the gemini-1.5-pro seed price) and organization B (−1 → 0); a second run
  found no differences; `VALIDATE CONSTRAINT` then succeeded.

**Dev database** (`relayaisupport_db`): **applied** on 2026-12-15 after a backup at `~/relayai_before_f4a5.dump` (41 tables). Logged: 0 duplicates, 0 negative costs, 4 `ticket_created` events backfilled (all production, billable), 3 request logs marked billable; no negative records, so the `≥ 0` CHECK is fully validated. Row counts unchanged (4 tickets, 1 usage record, 4 request logs); 5 prices seeded; `alembic current` = `f4a5b6c7d8e9 (head)`; `alembic check` shows only the existing `ix_api_request_logs_request_id` drift. Then reconciled 2026-12 for the one organization with a usage record: `api_requests` 159 → 3 (one `adjustment` event, reason "portal requests were counted as API usage before the ledger"); tickets (2) already matched; a second run found no differences.
Read-only preview: 0 usage events, 4 tickets to backfill (all production), 1 usage record (2026-12:
tickets 2, api_requests **159**), 4 request logs (3 would be billable), no negative values. The 159 are
mostly portal page loads counted by the old middleware (U5); after the migration, reconciliation (daily, or
the platform-admin endpoint) would set 2026-12 `api_requests` to 3 with an adjustment event.

## 7. Verification

- `tests/test_usage_rules.py` (new, 39 tests):
  - definitions: billable rule unit test; production `/v1` 2xx/4xx billable, 429 and test key not billable,
    invalid / missing key not logged; unhandled `/v1` error logged as 500 non-billable and body-validation
    422 logged, exactly one row per request; portal requests not counted;
  - tickets: portal, `/v1` (with an idempotent replay), widget, Gmail, Outlook (and a re-delivered email)
    each count once and persist; the test-key ticket is recorded non-billable; ledger idempotency; limit →
    402 at the boundary with `current`/`limit`; test tickets unlimited;
  - AI runs: same id twice counted once; failed run non-billable with tokens; test-environment run not
    billed; unknown model unpriced, no default price, one warning per model per period, `unpriced_runs` in
    summary and ai-costs; price chosen by effective date; `process_ai_run` commits usage (U15) and records
    failed runs (U16);
  - validation: negative/non-integer counts, increments, costs and tokens rejected; 10 invalid
    `period`/`months` cases + a future period → 422; GET endpoints create no rows; history zero-fills;
  - limits: rate limit (`requests_per_minute`, no `used`) separate from the monthly quota; quota reached →
    429 `monthly_quota_exceeded` + `Retry-After`, test keys exempt, null restores unlimited;
  - reconciliation: missing and duplicate counts corrected with an adjustment event (reason, deltas),
    second run clean; late pricing of unpriced runs; closed period refuses direct writes and changes only
    by an adjustment;
  - permissions: admin sees costs, developer/viewer get counts with null costs and 403 on ai-costs and
    request logs;
  - derived metrics: `knowledge_chunks` counts only live-index chunks (5 seeded, 2 live);
    `active_users` excludes deactivated and removed members;
  - retention: archive task deletes nothing and reports counts;
  - isolation: summary, history, limits, ai-costs, request list and summary show only the caller's
    organization;
  - platform admin: add/list prices (old row not edited), 409/422, company users refused; reconcile
    endpoint (200, 404, 422 future period, company token refused).
- PostgreSQL concurrency (`tests/test_auth_postgres_concurrency.py`, opt-in; 3 consecutive green runs of
  the whole module, 20 tests): 8 parallel first-of-month writers → one row, exact tickets/runs/tokens/cost;
  8 × 5 parallel increments on an existing row → exact total; 8 parallel duplicate ledger events (same AI
  run, same ticket) → counted once; N parallel creates at limit − 1 → exactly one succeeds, counter = limit
  and 3 ledger rows.
- Existing tests changed:
  - `test_phase11_usage.py` — the removed read-modify-write writers are replaced by local helpers that use
    the ledger writers (`record_ticket_created`, `record_api_request`, `record_ai_run`); `estimate_cost`
    returns exact `Decimal`s; `test_estimate_cost_unknown_model_falls_back` → `…_is_unpriced` (no default
    price, by spec); expected cost compared as `Decimal`.
  - `test_phase12_billing.py` — `increment_tickets_created` helper now writes ledger rows.
  - `test_org_rbac.py::test_permission_matrix` — usage counts/costs per role.
  - `test_phase2_portal_security.py::test_role_permissions_for_developer_and_viewer` — a viewer reading
    `/usage/requests` is now 403 (request logs are admin-only); the viewer still reads `/usage/summary`.
  - `test_auth_postgres_concurrency.py::test_concurrent_creates_at_limit_minus_one_exactly_one_succeeds`
    — also asserts the ledger rows.
- Frontend: `tsc` — the 4 errors that exist at HEAD, no new ones. ESLint (default formatter) per changed
  file, HEAD → now: client.ts 24 → 19, queries.ts 30 → 30, usage.tsx 13 → 12, dashboard.tsx 30 → 30,
  settings.tsx 185 → 185, both UsageSummary 0 → 0, both OnboardingChecklist 3 → 3; only `prettier/prettier`.
- Full backend suite with live PostgreSQL and Redis opt-ins: **626 passed, 9 skipped, 0 failed** (2026-12-15). Before this change: 584 passed; +39 usage rule tests, +3 PostgreSQL concurrency tests. The first full run had 1 failure (`test_phase2_portal_security.py`, viewer reading `/usage/requests`), the intended contract change listed above; the rerun after updating it is the number given. The 9 skips are the same opt-in infrastructure tests as in docs 12–15. New warnings are only Python 3.12's SQLite datetime-adapter deprecation from raw-SQL test fixtures.

## 8. Remaining limitations

- **Stripe billing-cycle alignment**: periods are UTC calendar months; invoices on another cycle need a
  mapping.
- **Embeddings are not metered** (D13).
- **No real archiving**: usage history is kept forever; growth is roughly one `usage_events` row per ticket
  and per AI run, one `api_request_logs` row per `/v1` request, one `usage_records` row per organization and
  month. Export-then-archive is future work; the retention task reports what is older than 24 months.
- The monthly API quota is checked before the request (not locked): a burst at the boundary can pass it by
  the in-flight requests (D16).
- A `/v1` request's log row commits after the handler's own transaction; a crash between the two can leave a
  ticket without its request-log row (reconciliation then reports one request fewer, it never invents one).
- Unpriced-model warnings are de-duplicated per process, not cluster-wide.
- The `NOT VALID` CHECK on legacy negative rows has to be validated manually after reconciliation.
- Platform admin plan endpoint does not yet expose `monthly_api_request_limit` (company admins set it in
  settings).

## 9. Status

`IMPLEMENTATION_STATUS.md`: **Usage tracking** rewritten (now WORKING), **Billing and quotas** updated, update
line added. Migration `f4a5b6c7d8e9` is applied to the dev database (2026-12-15) and December was reconciled.
