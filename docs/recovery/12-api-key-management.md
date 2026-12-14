# API Key Management, Authentication & Security

**Date:** 2026-12-14
**Branch:** `recovery/relayai-stabilization` (builds on docs 10 and 11)
**Scope:** organization-owned API keys for customer backends: scopes, test/production isolation,
lifetimes, limits, status, rotation, rate limiting, usage, customer documentation.

---

## 1. Stage 1 audit — what exists today

| Area | Current state | Gap |
|---|---|---|
| Model `api_keys` | id, organization_id, name, key_prefix (8 hex lookup id), key_hash (SHA-256, unique), scopes (JSON), environment, description, is_active, last_used_at, expires_at (nullable), revoked_at, created_by_user_id | no rotation link / deadline; expiry optional |
| Secret | `relay_<8hex>_<32 chars token_urlsafe>`; only SHA-256 stored; full key returned once on create/rotate; never in list | prefix carries no environment (`relayai_test_` / `relayai_live_` required) |
| Management API | `GET /api-keys` (any member), `POST /api-keys`, `DELETE /api-keys/{id}`, `POST /api-keys/{id}/rotate` (`API_KEYS_WRITE` = admin + developer, doc 11) | no detail endpoint, no per-key usage, no status field |
| Ownership | org-owned; creator kept in `created_by_user_id`; member removal keeps keys working (doc 11) | — |
| Scopes | allowed: tickets:read/write, knowledge:read/write, customers:write; **empty/omitted scopes silently become `tickets:read, tickets:write, customers:write`** | default grant violates least privilege; `customers:write` and `knowledge:write` have no `/v1` endpoint; checks copy-pasted per route |
| `/v1` endpoints | `POST /v1/tickets` (tickets:write), `GET /v1/tickets/{id}` (tickets:read), `GET /v1/knowledge/documents`, `POST /v1/knowledge/search` (knowledge:read) | every route checks its scope, but by hand |
| Environments | label stored on the key and in request logs only | **test keys read and write production tickets and knowledge**; tickets/knowledge have no environment |
| Expiry | optional `expires_in_days` up to 3650; checked on verify | no default, no per-environment maximum; `NULL` = never expires |
| Limits | none | no active-key cap |
| Status | `is_active` + `revoked_at` | no calculated status; expired keys show "active" |
| Rotation | revokes the old key immediately, new key copies the old expiry | no grace period, no link, not concurrency-safe, revoked/expired keys can be rotated |
| Rate limiting | per-organization, per-minute, **in-process memory only** (`InMemoryOrgRateLimiter`), plan `api_rate_limit` | no per-key limit; not shared between workers |
| Usage | `api_request_logs` row per `/v1` request (org, key, env, path, status, latency) + monthly counter; `GET /usage/requests` (filter by key/env), `/usage/requests/summary` | no per-key aggregates; `last_used_at` written + committed on **every** request |
| Vector search | org filter always applied | **pre-existing bug**: filters use key `organization_id`, but `langchain_qdrant` stores metadata under `metadata.*` — real searches return nothing and vector deletion deletes nothing (verified against an in-memory Qdrant) |
| Frontend | create dialog offers `knowledge:write`; table shows "Never" for no expiry and Active/Revoked only | — |

## 2. Decisions (smallest safe solution)

1. **Environment isolation by column**, no new database: `tickets.environment` and
   `knowledge_documents.environment` (`production` default; existing rows are production). Every `/v1`
   read/write filters on organization **and** the key's environment; vector payloads carry
   `environment`, search filters on it (legacy vectors without the field count as production).
   Customers have no `/v1` path (widget/email only create production customers), so no column there.
   Portal users (org members) keep seeing both environments; tickets/documents expose `environment`.
2. **Scopes**: the nine-scope enum is defined; only scopes backed by an endpoint can be granted
   (`tickets:read`, `tickets:write`, `knowledge:read`). The others are *reserved* and rejected with
   `422 scope_not_available` until their API exists. Existing keys keep their stored scopes
   (reserved ones are inert). Scopes are required and explicit; no default grant.
3. **Key format** `relayai_live_<8hex>_<secret>` / `relayai_test_<8hex>_<secret>`; legacy
   `relay_…` keys keep working until they expire.
4. **Lifetimes**: test 30 d default / 90 d max, production 90 d default / 365 d max, server-side.
   Migration gives existing keys an expiry: never-expiring keys get *migration time + maximum
   lifetime*; keys beyond the maximum are capped to it.
5. **Rotation** is a one-for-one replacement and is exempt from the active-key cap.
6. **Rate limits**: one atomic Redis check of the organization counter (plan `api_rate_limit`) and the
   per-key counter (configurable per environment); in-process fallback when Redis is down.

## 3. Plan

| Stage | Work |
|---|---|
| 2 — Scopes | `app/core/api_scopes.py` (enums, grantable vs reserved); `require_scope()` dependency on every `/v1` route; explicit validation on create |
| 3 — Environments | migration columns; ticket create/read, knowledge list/search, AI agent + tools, ingestion payload, portal upload/search take an environment; fix the Qdrant payload key |
| 4 — Lifetime & limits | mandatory expiry with defaults/maxima; active-key cap per environment under an organization row lock |
| 5 — Status & rotation | `rotation_deadline`, `replaced_by_key_id`, `rotated_from_key_id`; computed status; rotation with 24 h production overlap enforced in authentication |
| 6 — Rate limits & usage | `app/core/api_key_rate_limit.py`; per-key usage + company/environment breakdown endpoints; throttled `last_used_at` |
| 7 — Docs | developer docs: `.env`, `.gitignore`, deployment secrets, FastAPI + Node examples, rotation, leaked-key revocation |
| 8 — Verification | tests per spec §12, PostgreSQL migration up/down, full suite, frontend type check |

## 4. What was implemented

| Stage | Result |
|---|---|
| 2 — Scopes | `app/core/api_scopes.py` defines `APIKeyScope` (9), `APIKeyEnvironment`, grantable vs reserved. `external.require_scope()` is the only scope check; each `/v1` route declares exactly one (a test walks the router and fails if a route has none). Creation needs ≥1 explicit, known, grantable scope: `422 scopes_required` / `invalid_scope` / `scope_not_available`. |
| 3 — Environments | `tickets.environment`, `knowledge_documents.environment`. `/v1` ticket create stamps the key's environment; ticket read, document list and vector search filter on org **and** environment (another environment's ticket → 404). AI agent + tools take the environment from the ticket (never from the caller). Portal upload `?environment=test`, portal list/search filters, `environment` in ticket/document responses, webhook payloads carry `environment`. Qdrant payload-key bug fixed (`metadata.*`); legacy vectors without an environment count as production. |
| 4 — Lifetime & limits | Mandatory expiry, defaults 30/90 d, maxima 90/365 d (`422 invalid_expiration`); 10 active keys per environment (`API_KEY_MAX_ACTIVE_TEST/PRODUCTION`), counted under an organization row lock (`409 api_key_limit_reached`). |
| 5 — Status & rotation | `key_status()`: revoked > rotated > rotation_pending > expired > active, used by responses, UI and authentication. Rotation: active keys only (`409 api_key_not_rotatable`), row lock, same scopes/environment, new expiry, `replaced_by_key_id` / `rotated_from_key_id`; production old key valid until min(now + 24 h, expiry), test old key invalid at once. Enforced in `verify_api_key`, no job needed. |
| 6 — Rate limits & usage | `app/core/api_key_rate_limit.py`: one atomic Redis Lua check of `relayai:rl:org:<org>:<window>` and `relayai:rl:key:<org>:<env>:<key>:<window>`, increment only when both allow (refused requests consume nothing); memory fallback. Company limit = plan `api_rate_limit`; per-key 30/min test, 300/min production (configurable). `429` adds `X-RateLimit-Scope`, `Retry-After`. `GET /api-keys/{id}/usage`, `GET /api-keys/usage` (company, per environment, per key, revoked keys included). `last_used_at` written at most once a minute. |
| 7 — Docs | Developer docs `/docs/authentication` rewritten (environments, lifetimes, scopes, `.env`, `.gitignore`, deployment secrets, FastAPI + Node examples, rotation, leaked key, rate limits); quickstart and security pages updated to the new key format. |

### Endpoints

| Endpoint | Change |
|---|---|
| `GET /api-keys` | + `status`, `masked_key`, `rotation_deadline`, `replaced_by_key_id`, `rotated_from_key_id`, `created_by_user_id`, `created_by_name`; `is_active` now means "authenticates now" |
| `GET /api-keys/{id}` | **new** — metadata |
| `GET /api-keys/{id}/usage?days=` | **new** — requests, errors, error rate, 429s, avg latency, last used |
| `GET /api-keys/usage?days=` | **new** — company total, by environment, by key |
| `POST /api-keys` | scopes required; expiry defaulted/capped; cap per environment; error envelope `{code, message, field_errors}` |
| `POST /api-keys/{id}/rotate` | optional body `{expires_in_days}`; returns the new key once plus `previous_key` |
| `DELETE /api-keys/{id}` | idempotent; also ends a rotation grace period |
| `/v1/*` | environment isolation; 401 message `Invalid, expired or revoked API key`; `X-RateLimit-Scope` on 429 |
| `GET /tickets?environment=`, `GET /knowledge/documents?environment=`, `POST /knowledge/documents/upload?environment=`, `POST /knowledge/search {environment}` | optional environment (default: all for lists, production for upload/search) |

### Migration `c9d0e1f2a3b4` (revises `b8c9d0e1f2a3`)

Rotation columns + self-FKs; `api_keys.environment` CHECK (unexpected values → `test`); mandatory
`expires_at` (never-expiring or beyond-maximum keys → migration time + 365 d production / 90 d test;
nothing revoked); `tickets.environment`, `knowledge_documents.environment` (existing rows =
production) with CHECKs; duplicate-content rule per (org, environment, checksum). Downgrade refuses
while test-environment rows exist. Verified on a throwaway PostgreSQL database (seeded legacy keys,
ticket, document): upgrade values and constraints, downgrade abort, downgrade, re-upgrade.
`alembic check`: only the pre-existing `ix_api_request_logs_request_id` drift (doc 11).
**Applied to the dev database on 2026-12-14** (0 API keys and 0 knowledge documents existed; the 2 existing tickets became `production`).

## 5. Verification

* `tests/test_api_keys.py` — 35 tests (scopes incl. route-walk; environments for tickets, documents,
  real in-memory Qdrant search and `/v1` search, vector delete regression; lifetimes; limits incl.
  revoked/expired/rotation-pending counting; rotation overlap, cut-off, expiry cap, test immediate,
  not-rotatable states, revoke during grace, audit without secrets; shared company quota, per-key
  limit, refused requests not consuming quota, usage attribution kept after revoke, throttled
  `last_used_at`; hash-only storage, one-time reveal, no secret in logs, invalid/tampered keys,
  legacy keys; admin/developer/viewer management and cross-org 404; limiter window, Redis
  outage fallback, live-Redis atomicity and key naming).
* `tests/test_auth_postgres_concurrency.py` (live PostgreSQL): 8 concurrent creations against a cap
  of 3 → exactly 3; 8 concurrent rotations of one key → exactly 1 replacement.
* Existing tests changed only where they relied on removed behaviour: keys created without scopes
  (now explicit), `relay_` prefix, immediate revocation on production rotation (now 24 h overlap),
  creating an already-expired key (now expired after creation), filter key `organization_id` →
  `metadata.organization_id` (the old assertion pinned the bug).
* Backend: **439 passed, 9 skipped** with PostgreSQL + Redis opt-ins (skips = live
  `DATABASE_URL`/`REDIS_URL`/`QDRANT_URL` infrastructure checks). Frontend: `tsc` at the 4
  pre-existing errors; ESLint unchanged versus HEAD on edited files, rewritten docs page clean.

## 6. Remaining issues / decisions for approval

1. Reserved scopes (`customers:*`, `knowledge:write`, `webhooks:*`, `usage:read`) are refused until endpoints exist; existing keys keep them, inert.
2. Portal members see both environments; dashboards/analytics count test tickets too (lists can filter). Test tickets also count toward the monthly ticket quota and the shared rate limit.
3. Webhooks fire for test tickets to the same endpoints, with `"environment": "test"` in the payload; per-environment webhook endpoints are not implemented.
4. Customers have no environment (no `/v1` customer API; widget/email create production customers).
5. Rotation is exempt from the active-key cap (one-for-one replacement).
6. Fixed one-minute windows allow a burst of up to 2× at a window boundary.
7. Every `/v1` request still writes one `api_request_logs` row (existing design, needed for per-key statistics).
8. The Qdrant filter fix means knowledge search starts returning results in deployments with a real Qdrant (it silently returned none before).
9. Legacy `relay_…` keys keep working until their (migrated) expiry; then customers must use new keys.
10. Migration `c9d0e1f2a3b4` was applied to the dev database on 2026-12-14.
