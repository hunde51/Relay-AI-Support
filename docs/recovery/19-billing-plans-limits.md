# 19 — Billing, plans and limits

Follows docs 10–18 (doc 16: usage records and ledger; doc 18: plan catalog, entitlements, company
caps, seats). Branch `recovery/relayai-stabilization`.

## 1. Audit (before changes)

### Where plan, limits, caps, usage and subscription data are read or changed

| Data | Read | Written |
|---|---|---|
| `organizations.plan` | `billing_service.get_org_plan` / `get_limit_breakdown`; `/settings/plan`; platform company list and detail | `platform_admin.assign_plan` (resets all 5 overrides, platform audit); `stripe_webhook._set_org_plan` (resets 3 overrides, no audit, commits by itself); signup (starter) |
| Platform overrides (5 `organization_settings` limit columns) | `get_limit_breakdown` | `billing_service.set_platform_overrides` (platform `/limits` and `/plan`); `_set_org_plan` (partly) |
| Company caps (`organization_settings.self_limits`) | `get_limit_breakdown` | `billing_service.set_self_limits` (`PATCH /settings/plan`, owner only) |
| Usage counters (`usage_records`) | `usage_service.read_record`; `/usage/*`; `get_usage_vs_limits` | `_bump` from `record_ticket_created`, `record_ai_run`, `record_api_request_usage` (at log time); reconciliation |
| Subscription data | — | — (no column stores a Stripe customer, subscription or status) |

### Enforcement points and what each returns over the limit

| Limit | Where | Over the limit |
|---|---|---|
| Tickets: portal, `/v1`, widget, Gmail, Outlook | `ticket_service.create_ticket_idempotent` → `reserve_ticket_quota` (row lock on the usage row) | 402 `ticket_limit_exceeded`, the same for every channel. The widget passes the plan message ("Upgrade your plan…") to end customers. Email: the message is stored with `ticket_id = NULL` and only logged. |
| Monthly API quota | `external._api_key_user` → `usage_service.check_monthly_api_quota` (unlocked read) | 429 `monthly_quota_exceeded` + `Retry-After` |
| Rate limit | `/v1`: `api_key_rate_limit` (Redis Lua, in-memory fallback). Portal: `middleware.RateLimitMiddleware` (Redis INCR or per-process memory) | 429 |
| Knowledge documents | `knowledge.upload_document` → `check_knowledge_doc_limit` (before the upload is read, no lock) | 402 `knowledge_doc_limit_exceeded` |
| Seats | `ensure_seat_available` under `lock_organization` (doc 18) | 409 `seat_limit_reached` |
| AI runs | none | — |

### Stripe

- Endpoint: `POST /stripe/webhook` (`app/api/stripe_webhook.py`).
  - Returns 501 without `STRIPE_WEBHOOK_SECRET`.
  - Handles `checkout.session.completed`, `customer.subscription.updated` and `customer.subscription.deleted`.
- Config: `STRIPE_WEBHOOK_SECRET` and `STRIPE_PRICE_TO_PLAN` (`price:plan,…`, parsed at import, never validated). No `STRIPE_SECRET_KEY`.

### Frontend

- `routes/_app/usage.tsx`:
  - usage summary, history and request log;
  - limits from `/usage/limits` items (no AI-run limit, no entitlement or cap);
  - the AI cost is shown only when `costs_visible`.
- `settings.tsx` → `OrganizationSection` (doc 18): entitlement vs cap vs effective; no billing section.
- Platform admin: plan picker, limits panel and plans page (doc 18).
- Public pricing (`dashboards/public/content/plans.ts`, `routes/_public/pricing.tsx`):
  - ticket, rate and document limits;
  - "pricing not yet published", "self-serve Stripe checkout not finalized";
  - no seats or AI runs.

### Dev data (read-only)

- 2 organizations, both on starter; 0 overrides; 0 caps.
- 1 usage row: 3 API requests, 0 AI runs.
- 0 inbound emails without a ticket.
- `.env` has no `BILLING_MODE` or `STRIPE_*`.

### Gaps

- **B1 confirmed.** No checkout, portal, invoices or history; billing mode undecided. Public content says checkout is "not finalized".
- **B2 confirmed.**
  - `subscription.updated` applies the price's plan whatever `status` is;
  - `deleted` → starter;
  - no trial, grace or `invoice.payment_failed` handling.
- **B3 confirmed.**
  - No event table, dedupe or ordering;
  - customer and subscription ids are not stored;
  - `_resolve_price_id` reads `items[0]` only;
  - a handler returning False answers `200 {"handled": false}`, so the event is lost.
- **B4 confirmed**, and worse:
  - `_set_org_plan` resets 3 of 5 overrides, writes no audit entry and ignores status;
  - it overwrites a hand-assigned plan;
  - it also **commits on its own**.
- **B5 confirmed.** The quota check reads the counter, and the counter is bumped when the log row is written after the response.
- **B6 confirmed.**
  - The check runs before the upload is read, with no lock.
  - Test-environment documents count (the query has no environment filter).
  - New versions (`POST /documents/{id}/versions`) don't count: no limit check, same document row.
  - Sample-doc seeding (development only) bypasses the check.
- **B7 confirmed.**
  - No AI-run limit.
  - The cost is shown only with `USAGE_COSTS_READ` (doc 16).
  - The widget starts an AI run for every visitor message, including follow-ups.
- **B8 confirmed.**
  - `api_key_rate_limit` and `login_rate_limit` fall back to process memory.
  - `_assert_production_secrets` doesn't require `REDIS_URL`.
  - New: the portal `RateLimitMiddleware` has its own Redis-or-memory path (non-atomic INCR plus EXPIRE).
- **B9 confirmed.**
  - No alerts and no grace period.
  - Emails over the limit are stored with `ticket_id = NULL`, only logged and never retried. They can't be told apart from emails skipped for an invalid sender, which also have a NULL ticket.
  - The widget over the limit returns the plan's 402, including "Upgrade your plan", to the end customer.
- **B10 confirmed.** `stripe` is not installed or declared; `import stripe` inside verification fails, so every signed event → 400. No Stripe tests.
- **New — B11:** with `STRIPE_WEBHOOK_SECRET` empty, `verify_webhook_signature` returns True. The endpoint answers 501 first, but the function on its own accepts unsigned payloads.
- **New — B12:** `email_messages` has no `organization_id`; organizations are reached through `email_integrations`.

## 2. Who decides what

| Decision | Who | Where |
|---|---|---|
| Plan, entitlements and platform overrides | Platform admin | `POST /platform-admin/api/companies/{id}/plan`, `/limits` |
| Billing source (manual / stripe) | Platform admin | `POST /platform-admin/api/companies/{id}/billing/source` |
| Grace extension | Platform admin | `POST /platform-admin/api/companies/{id}/billing/grace` |
| Sync from Stripe, reconciliation | Platform admin; daily task | `POST …/billing/sync`; `billing_reconcile_task` |
| Company caps (never above the entitlement) | Company owner | `PATCH /settings/plan` |
| Checkout and billing portal (Stripe mode) | Company owner | `POST /billing/checkout`, `POST /billing/portal` |
| Plan from a subscription | Stripe, only for `billing_source = stripe` | `POST /stripe/webhook` |

Every plan change, from any source, goes through `billing_service.change_plan(db, org, plan, *,
source, actor, reason, overrides=None)`. `_set_org_plan` is deleted.

## 3. Decisions taken under the spec's defaults

**Modes and sources**
- `BILLING_MODE=manual` (default): `/stripe/webhook`, `/billing/checkout` and `/billing/portal` answer 501 `billing_not_enabled`. `stripe` requires `STRIPE_SECRET_KEY`, `STRIPE_WEBHOOK_SECRET` and a valid `STRIPE_PRICE_TO_PLAN`, otherwise the app refuses to start.
- Every existing organization is `billing_source = manual`. A completed checkout sets `stripe` (that is how a company moves to Stripe). A platform plan assignment sets `manual` again, so Stripe can't undo a platform decision; the platform can switch back explicitly.
- `STRIPE_PRICE_TO_PLAN` may only name assignable plans (starter, pro, enterprise). Legacy plans (growth, business) and unknown names are refused at startup.

**change_plan**
- Validates the plan (unknown → 422 `invalid_plan`, legacy → 422 `plan_not_assignable`).
- Resets every platform override (or applies only the ones the platform passes). Company caps are kept.
- Audit: platform changes go to `platform_audit_logs` (`company.plan_change`); Stripe and system changes go to `audit_logs` (`organization.plan_changed`, `actor_type` stripe or system) with before/after.
- Runs the over-limit evaluation. Doesn't commit; the caller does.
- Stripe applies a plan only when it differs, so repeated events don't reset overrides.

**Stripe processing**
- Events are deduplicated by `event_id`. A duplicate is answered 200 `{"status":"duplicate"}` and not stored again.
- Subscription events older than the organization's `billing_state_at` are `stale` and ignored. Invoice and checkout events have no ordering check (they don't carry the subscription state; with a secret key the state is fetched).
- With `STRIPE_SECRET_KEY` set, the subscription is fetched from Stripe and the fetched state wins. If the fetch fails, the event's own object is used.
- All subscription items are read; the highest-ranked mapped plan wins. Unknown prices are logged; with no mapped price at all the event fails with `unknown_price`.
- Organization lookup: `metadata.organization_id`, then `stripe_customer_id`, then the checkout's `client_reference_id`. A customer already linked to another organization → `customer_conflict`.
- Rule failures (unknown organization or price, missing metadata, conflict) are stored as `failed` with an error code, answered 200 (Stripe must not retry them) and listed for the platform. Transient errors (database) roll back and answer 500 `temporary_failure`, so Stripe retries.
- Status → access: trialing/active → the plan; past_due → keep the plan with a 7-day grace; unpaid, canceled, incomplete_expired, paused → starter; incomplete → no change. Suspension stays separate (`organizations.status`).
- Grace: starts at the event time, is not moved by later failures, is cleared by `invoice.paid`, and expires in the daily maintenance (→ starter, actor `grace_expiry`). The platform can extend it up to 90 days ahead, only while past_due.
- The owner is notified (in-app and email after commit) of a failed payment, a payment received, a subscription ended and the grace expiry.
- Stripe events are kept 90 days.

**Checkout and portal**
- Owner only (`BILLING_MANAGE` plus owner). `GET /billing` is open to every member (they see the grace banner); `can_manage` tells the UI.
- Checkout is refused with 409 `use_billing_portal` while a live subscription exists (trialing, active, past_due, incomplete): plan changes then go through the Stripe portal.
- Stripe call failures → 502 `stripe_unavailable`, never 500.

**Quotas**
- `/v1` requests: production keys reserve one unit when admitted (conditional `UPDATE … RETURNING`). Over the quota → 429 `monthly_quota_exceeded` with `Retry-After` until the next month. A 5xx or 429 releases the unit, and the log row doesn't count it again. Test keys and unlimited organizations count at log time as before.
- AI runs: new `monthly_ai_run_limit` (starter 1,000, pro 10,000, enterprise unlimited; legacy growth 5,000, business 20,000), with platform override and company cap. Production runs reserve at start and release on failure or if not completed. Over the limit → 402 `ai_run_limit_exceeded`. Automatic runs (widget) are skipped with an `ai_skipped` ticket event; the ticket is still created. Runs on test tickets don't count.
- AI cost alert: when an organization's monthly AI cost passes `AI_COST_ALERT_USD` (default 50), one `usage_alerts` row per period. It is shown to the platform only, never to the company.
- Knowledge documents: both environments count; versions don't. The upload takes the organization lock and re-counts before the insert (taken before resolving the default source, which also fixes parallel first uploads creating the source twice).

**Over the limit**
- Nothing is ever deleted or deactivated. Existing tickets, documents and members keep working; only new usage is refused.
- Portal and API tickets stop at the limit. Widget and email may go 10% over (at least 1; a limit of 0 has no overage).
- Past the soft limit, the widget answers 503 `support_unavailable` ("Support is temporarily unavailable…", `Retry-After: 3600`), never the plan message. Emails are stored with `quota_blocked = true`.
- Maintenance turns blocked emails into tickets oldest first when the limit allows (per organization, stopping at the first refusal).
- Alerts at 80% and 100% for tickets, API requests and AI runs, plus the soft-overage alert, are sent once per period (unique `usage_alerts` row). They notify the owner and admins in-app and by email after commit.
- After a plan or limit change, seats or documents over a non-monthly limit raise an `over_limit` alert (deduplicated per period).
- Existing emails stored with a NULL ticket stay unflagged: the cause wasn't recorded (dev has 0).

**Rate limiter**
- Production and staging refuse to start without `REDIS_URL`; this covers the API-key and login limiters.
- The runtime fallback to process memory logs at error, counts `rate_limiter_fallback_total{limiter}`, sets the `rate_limiter_fallback_active` gauge and marks readiness `degraded` (still 200, so the instance keeps serving).
- The fallback divides org and key limits, and login attempts, by `WEB_CONCURRENCY`.
- The portal `RateLimitMiddleware` is unchanged (limitation).

## 4. Status by stage

| Stage | Status | Notes |
|---|---|---|
| 1 Audit | Done | §1 |
| 2 Mode, source, change_plan | Done | config validation at startup; `_set_org_plan` deleted |
| 3 Stripe | Done | events table, dedupe, ordering, fetch, items, status table, grace, checkout/portal/GET /billing, sync, daily reconciliation, retention |
| 4 Strict API quota | Done | reserve on admission, release on 5xx/429, period from admission time |
| 5 Knowledge lock | Done | lock + recount; test docs count; versions don't |
| 6 AI runs | Done | limit, atomic reservation, auto-skip event, cost alert |
| 7 Over-limit | Done | alerts, soft overage, quota-blocked emails, friendly widget error, usage page, platform views |
| 8 Rate limiter | Done | REDIS_URL required in production; fallback metric, readiness, per-worker division |
| 9 Counting rules | Done | `billing_policy.COUNTING_RULES`, served in `GET /usage/limits`, shown on the usage page |
| 10 Migration | Done, applied to dev 2026-12-15 | `c7d8e9f0a1b2`, verified on a throwaway PostgreSQL first |

## 5. Endpoints and error codes

| Endpoint | Who | Result / errors |
|---|---|---|
| `GET /billing` | any member | billing state, `can_manage`, `purchasable_plans`, `contact` (manual), limit breakdown |
| `POST /billing/checkout {plan}` | owner | 200 `{url}`; 501 `billing_not_enabled`; 403 `owner_required` / `organization_unavailable`; 422 `plan_not_available`; 409 `use_billing_portal`; 502 `stripe_unavailable` |
| `POST /billing/portal` | owner | 200 `{url}`; 501; 403; 409 `billing_not_linked`; 502 |
| `POST /stripe/webhook` | Stripe | 200 `{status}` (processed, duplicate, stale, ignored_manual, ignored_unhandled, failed + `error_code`); 400 `invalid_signature`; 501; 500 `temporary_failure` |
| `POST /platform-admin/api/companies/{id}/plan` | platform | now via change_plan; accepts `monthly_ai_run_limit`; returns `billing_source`, `over_limits` |
| `POST …/companies/{id}/billing/source {billing_source, reason}` | platform | 422 `invalid_billing_source` |
| `POST …/companies/{id}/billing/grace {grace_until, reason}` | platform | 409 `not_past_due`; 422 `invalid_grace_until` (past or > 90 days) |
| `POST …/companies/{id}/billing/sync {reason}` | platform | `{changed, billing}`; 501; 409 `billing_not_linked`; 502 |
| `GET /platform-admin/api/billing/stripe-events?status&company_id&page&page_size` | platform | paginated |
| `GET /platform-admin/api/alerts/ai-cost?period` | platform | threshold and alerts |
| `GET /platform-admin/api/companies/{id}` | platform | adds `usage_limits` and `billing` |
| `GET /usage/limits` | members | items gain `limit_key`, `entitlement`, `cap`, `percent`, `state`; new items `ai_runs` and `seats`; `blocked_emails`; `counting_rules` |
| `PATCH /settings/plan` | owner | accepts the `monthly_ai_run_limit` cap |
| `/v1/*` | API keys | 429 `monthly_quota_exceeded` + `Retry-After` at the quota |
| `POST /ai/tickets/{id}/run` | members | 402 `ai_run_limit_exceeded` |
| `POST /widget/tickets` | visitors | 503 `support_unavailable` past the soft limit |

All errors use the `{code, message}` envelope (`/billing` added to the envelope prefixes).

## 6. Counting rules (published)

The text lives in `app/core/billing_policy.COUNTING_RULES` and is shown on the usage page ("How usage is counted"):
- Monthly limits use UTC calendar months.
- Tickets: production tickets count once at creation, from every channel; test tickets, replies, merges and deletions don't. Widget and email get the 10% overage; past that, emails wait and the widget asks visitors to try later.
- API requests: production `/v1` requests count, including 4xx; 5xx and 429 don't; test keys never count; counted at admission.
- AI runs: production runs count at start; failed or uncompleted runs give the unit back; test tickets don't count; automatic replies are skipped at the limit.
- Knowledge documents: both environments, until deleted; versions don't count.
- Seats: active members plus pending, unexpired invitations.
- Rate limit: per minute, per organization and environment.
- Lowering a plan never deletes anything.

## 7. Migration `c7d8e9f0a1b2` (revises `b6c7d8e9f0a1`)

- `organizations`:
  - `billing_source` (NOT NULL, default manual, CHECK manual|stripe);
  - `stripe_customer_id` (unique), `stripe_subscription_id`, `subscription_status` (CHECK on the 8 Stripe statuses or NULL);
  - `current_period_end`, `trial_end`, `grace_until`, `billing_state_at`.
- `organization_settings.monthly_ai_run_limit`; `ai_runs.quota_period`.
- `stripe_events`: unique `event_id`, status CHECK, indexes on organization and received_at.
- `usage_alerts`: unique (organization, period, metric, threshold); index (metric, period).
- `email_messages.quota_blocked` (NOT NULL, default false) and an index (quota_blocked, created_at).
- No row is deleted; plans, overrides and caps are unchanged. It logs the number of organizations and of existing inbound emails without a ticket (left unflagged).
- Downgrade drops all of the above.

Verified on a throwaway PostgreSQL database (`relayai_mig19_verify`, dropped afterwards):
1. Upgrade to `b6c7d8e9f0a1`.
2. Seed 5 organizations, one on every plan (starter, pro, enterprise suspended, growth, business), with overrides, seat overrides and company caps; a user, a ticket, an AI run, a usage row (12/40/3) and 2 inbound emails (one without a ticket).
3. Upgrade:
   - all 8 columns are present;
   - all 5 organizations are `manual`;
   - plans, overrides and caps are identical;
   - usage is identical;
   - both emails have `quota_blocked = false`;
   - all 6 constraints and 4 indexes are present.
   Each constraint was then exercised: billing_source 'paypal', subscription_status 'bogus', a duplicate stripe_customer_id, a duplicate event_id and the event status 'weird' were all rejected.
4. Downgrade: 0 new columns and 0 new tables remain; plans, overrides, caps and counts are identical; version `b6c7d8e9f0a1`.
5. Upgrade again: identical to the first.
6. `alembic check`: only the existing drift on `ix_api_request_logs_request_id` (from before this change).

**Applied to the dev database on 2026-12-15**, after a backup (`~/relayai_before_c7d8.dump`, `pg_dump -Fc`):
- `b6c7d8e9f0a1` → `c7d8e9f0a1b2`.
- Counts are unchanged: 2 organizations, 1 user, 1 invitation, 4 tickets, 3 audit entries, 1 usage row (2/3/0), 0 emails, 1 AI run.
- Both organizations are still starter and active, now `billing_source = manual` with no subscription; settings are unchanged (no overrides, caps or AI-run override).
- The migration log reported 0 inbound emails without a ticket.
- `stripe_events` and `usage_alerts` are empty; all 6 constraints and 4 indexes are present.
- `alembic check`: only the existing `ix_api_request_logs_request_id` drift.

## 8. Configuration

| Setting | Default | Notes |
|---|---|---|
| `BILLING_MODE` | manual | manual \| stripe |
| `STRIPE_SECRET_KEY` | empty | required in stripe mode; used for fetch, checkout, portal, sync |
| `STRIPE_WEBHOOK_SECRET` | empty | required in stripe mode |
| `STRIPE_PRICE_TO_PLAN` | empty | `price_id:plan,…`, assignable plans only |
| `BILLING_CONTACT_EMAIL` | empty | shown in manual mode |
| `AI_COST_ALERT_USD` | 50 | platform-only AI cost alert |
| `WEB_CONCURRENCY` | 1 | divides the in-memory fallback limits |
| `REDIS_URL` | — | now required in production and staging |

`stripe==17.1.0` was added to the dependencies. No live key is in the code or tests; tests monkeypatch the SDK's network calls and sign payloads with a test secret.

## 9. Frontend

- **Usage page:**
  - every limit, including AI runs and seats, shows used / effective;
  - the owner's cap and the plan entitlement show when a cap is set;
  - 80% (amber) and 100% (red) states, with what is refused;
  - a banner with the count of blocked emails;
  - an expandable "How usage is counted".
- **Settings → Billing** (`BillingSection`):
  - plan and entitlements;
  - manual mode: the contact;
  - Stripe mode: status, trial and period dates, the grace banner, and Change plan (checkout) and Manage billing (portal) for the owner only; other members see that only the owner can.
- **Settings → Organization:** an AI-run cap.
- **Platform admin:**
  - a company billing panel: source switch, subscription status, grace extension, sync, usage against every limit, that company's Stripe events;
  - an AI-runs row in the limits editor;
  - the platform usage page lists AI cost alerts and Stripe events (filter by status, paginated).
- **Checks:**
  - `tsc --noEmit`: the 4 errors that existed before, nothing new;
  - ESLint problem counts per changed file are equal to HEAD; the new files have 0.

## 10. Tests

New `tests/test_billing_rules.py` (61 tests including parametrized cases):
- mode and config: 501 in manual mode, 7 invalid configs refuse startup, price map;
- change_plan parity: platform vs Stripe give the same overrides, entitlements and caps, and are audited in the right log; legacy and unknown plans refused;
- the manual source ignores Stripe; the platform switches the source;
- over-limit evaluation after a downgrade;
- Stripe:
  - bad or missing signature;
  - a duplicate applied once;
  - a stale event;
  - all items with the highest plan winning;
  - unknown organization, price or metadata → failed, 200, listed;
  - unhandled types;
  - a transient error gives 500 and Stripe's retry then applies it;
  - the 8 statuses;
  - deleted;
  - grace start, no move, paid, expiry;
  - platform grace extension;
  - checkout links the customer, then a customer conflict;
  - owner-only checkout and portal (SDK mocked), use_billing_portal, 502;
  - GET /billing in both modes;
  - the fetched state wins, falling back to the event on fetch failure;
  - sync and reconciliation;
  - sync preconditions;
  - retention.
- API quota: strict, no double count, reconciliation clean; release on 5xx; alerts once; test keys and unlimited unchanged.
- Knowledge: both environments count, versions don't; the locked re-count refuses.
- AI: 402 at the limit, counted once, reconciliation clean; release on failure; auto-skip event; override and cap; cost alert once and platform only.
- Over-limit:
  - alerts once per period;
  - nothing deleted;
  - soft overage, the friendly widget 503 and the blocked email;
  - blocked emails released oldest first;
  - the usage page breakdown;
  - counting rules published;
  - soft-limit arithmetic.
- Rate limiter: production without REDIS_URL refuses; the fallback divides by workers and readiness is degraded.
- Separation: company routes can't change the plan, the source or entitlements.

PostgreSQL opt-in (`tests/test_auth_postgres_concurrency.py`, +4):
- 12 parallel `/v1` requests at quota 5 → exactly 5 pass;
- 8 parallel uploads at limit 3 → exactly 3;
- 8 parallel AI runs at limit 3 → exactly 3;
- the same Stripe event 8 times in parallel → 1 processed, 7 duplicate, 1 plan change.

Existing tests updated:
- `tests/test_usage_rules.py`, `test_ticket_rules.py` and `test_customer_rules.py`: the `run_ai_on_ticket` stubs accept `**kwargs`, because the function gained the `automatic` keyword.
- `test_ticket_rules.py::test_ticket_limit_on_every_path_and_test_env_not_counted`: the widget at the limit now gets one ticket in the 10% overage, then 503 `support_unavailable` (was 402), per the spec.

Full suite: see §12.

## 11. Remaining limitations

- The portal `RateLimitMiddleware` still has its own memory fallback (non-atomic INCR plus EXPIRE); only the API-key and login limiters were hardened.
- In-flight API reservations aren't part of usage reconciliation (a window of milliseconds); in-flight AI runs are.
- Existing inbound emails without a ticket can't be classified, so they stay unflagged and are not released.
- Invoice events without a secret key can only keep or clear grace; they can't change the plan (the subscription isn't in the event).
- Widget visitors over the limit see a neutral message; there is no queue on the widget side (they retry).
- AI-run reservation covers manual and widget runs; email tickets don't run AI.
- Real Stripe was never called; checkout and portal behaviour against live Stripe is untested by design.

## 12. Full-suite result

Final run on 2026-12-15, with `RELAYAI_TEST_PG_URL` and `RELAYAI_TEST_REDIS_URL` set: **810 passed, 9 skipped, 0 failed** (7 min 18 s).
- The 9 skips are the `test_infrastructure.py` checks that need a PostgreSQL `DATABASE_URL`, `REDIS_URL` or `QDRANT_URL` in the test settings. They are the same 9 as before this change.
- Before this change: 745 passed, 9 skipped (doc 18).
- The first run of this change had 2 failures in `test_ticket_rules.py`:
  - `soft_limit(0)` let one email through; fixed, since a limit of 0 means no tickets;
  - the widget test expected 402 at the limit; updated for the overage (§10).
