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
