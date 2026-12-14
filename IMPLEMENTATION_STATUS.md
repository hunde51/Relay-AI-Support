# RelayAI Implementation Status

**Generated:** 2026-12-04
**Project:** Relay-AI-Support
**Test run:** 15 passed, 87 errors (all errors are DB-connection failures in test setup, not logic failures)
**Update 2026-12-14 (Step 4 — authentication hardening, see `docs/recovery/10-authentication-hardening.md`):** backend suite 354 passed, 16 skipped (skips = opt-in infra / live-PostgreSQL / live-Redis tests; those were also run and pass against local PostgreSQL + Redis). Only the entries marked *(updated 2026-12-14)* were re-verified; other entries still reflect the 2026-12-04 snapshot.

Status key:
- **WORKING** — implemented and verified with tests
- **PARTIAL** — some functionality works, but requirements are incomplete
- **BROKEN** — exists but fails
- **NOT IMPLEMENTED** — doesn't exist

---

## Public Website & Foundation

- [PARTIAL] **Landing page** — route and components exist (`_public/index.tsx`, `PublicNavbar`, `PublicFooter`, `HeroApiDemo`, `FaqAccordion`). Content is scaffolded but API documentation accuracy is unverified against the live backend.
- [WORKING] **Authentication** *(updated 2026-12-14)* — emails trimmed/lowercased and globally unique (DB index `ix_users_email_unique`); shared validators (`app/core/identity.py`: 12-char minimum, 72-byte maximum, no silent bcrypt truncation) used by signup, invitation acceptance and password reset. Login: generic `401 invalid_credentials` (dummy bcrypt verify for unknown emails), suspended organization → `403 organization_suspended` only after valid credentials, no tokens issued. Sessions: 15-min access JWT with `ver`/`sid`/`typ` validated against `users.token_version` in `require_portal_user` (no extra query); opaque rotating refresh tokens stored as SHA-256 (`refresh_sessions`), reuse detection revokes all sessions, refresh re-checks user + org status; `POST /auth/refresh`, `POST /auth/logout`; password reset revokes all sessions. Failed-login throttling: 5 failures / 15 min per (email, IP) → 15-min lock, `429` + `Retry-After`, atomic Redis Lua script with in-process fallback. Tests: `test_auth_identity.py`, `test_auth_business_rules.py`, `test_auth_sessions.py`, `test_auth_rate_limit.py`, `test_auth_postgres_concurrency.py`. Remaining gaps: dev token (`POST /auth/token`) is still gated only at request time by `ENVIRONMENT`; WebSockets validate the JWT signature but not `ver`; no MFA; tokens are kept in `localStorage`.
- [PARTIAL] **Registration** *(updated 2026-12-14)* — `POST /organizations` creates org + owner user + settings + first refresh session in one transaction. Duplicate email / organization name → `409 email_already_registered` / `409 organization_exists`, including the concurrent case (unique-index `IntegrityError` → rollback → 409, verified with 8 truly concurrent requests on PostgreSQL); invalid email/password → `422` envelope. Onboarding state tracking and clear resumption flow are missing.
- [WORKING] **Organization creation** — org, owner user, and settings are created atomically in `auth.py`. Covered by `test_phase7_production.py::test_org_signup_atomic_creates_settings` (passes when DB is available).
- [PARTIAL] **Tenant isolation** — every service function accepts `organization_id` and scopes queries by it. The `AuthMiddleware` decodes the JWT and attaches `organization_id` to `request.state`. However, there are no automated cross-tenant denial tests verifying that company A cannot read company B data.
- [PARTIAL] **Role-based access control** — `role` field (owner/admin/member) is stored on `UserORM`. `require_portal_user` checks org membership. Fine-grained route-level role checks are inconsistent — some routes check `role == "admin"`, others do not.

---

## Developer Portal & API

- [PARTIAL] **API key management** — create, list, and revoke are implemented (`api_keys.py`, `api_key_service.py`, `ApiKeyORM`). Keys are hashed at rest. Scopes are stored. One-time reveal and key rotation endpoints are missing. Scope enforcement across external API routes is incomplete.
- [PARTIAL] **Knowledge management** — upload, list, get, delete, and per-document status are implemented (`knowledge.py`, `KnowledgeDocumentORM`, `KnowledgeSourceORM`). Document replacement (atomic delete + re-ingest) and chunk inspection endpoints are missing.
- [PARTIAL] **Document ingestion** — Celery task (`process_document_ingestion_task`) drives a staged pipeline: queued → running → ingesting → ingested/failed. Text extraction, chunking, and embedding are handled by `rag_service.ingest_document_file`. Re-ingestion does not atomically remove old vectors before creating new ones, leaving stale chunks possible.
- [PARTIAL] **RAG retrieval** — `rag_service.search_knowledge` queries Qdrant with an `organization_id` filter and returns ranked chunks. Relevance threshold and explicit "failed retrieval" state are not enforced. Cross-tenant retrieval isolation has no automated tests.
- [PARTIAL] **AI support API** — `POST /ai/run` triggers an AI run via Celery (`process_ai_run_task`). Run status and result retrieval endpoints exist. Proposal approval/rejection endpoints exist in `test_phase6_approval.py` but the approval command service is incomplete — no idempotency or stale-ticket version check.
- [BROKEN] **LangGraph workflow** — a 14-node sequential graph is defined and compiles. Critical architecture violations make it unsuitable for production: `persist_ai_run` and `notify_frontend` nodes mutate the database and send WebSocket messages inside the graph, violating the architecture requirement that the graph only produces proposals. Execution is not sequential in the required sense — analysis, history, and knowledge retrieval are sequential rather than parallel. No deterministic policy evaluator exists; the LLM makes routing decisions. No typed proposal schemas, no repair-retry on validation failure, no cost/token bounds.
- [PARTIAL] **Ticket management** — CRUD endpoints exist (`tickets.py`). Status field is updated via `PATCH`. Ticket message creation and retrieval work. Status transition validation (open → in-progress → resolved → closed), internal vs public message distinction at the API level, and per-transition audit events are incomplete.
- [PARTIAL] **Usage tracking** — `UsageEventORM` and `UsageRecordORM` models exist. `UsageTrackingMiddleware` records per-request events. Monthly rollup query in `usage_service.py` works. Quota enforcement at request time (blocking requests when quota is exceeded) is not implemented. Concurrent quota decrement is not atomic.
- [PARTIAL] **Team management** — invitation create, validate, list, and accept endpoints are implemented (`invitations.py`, `invitation_service.py`, `InvitationORM`). Invitation expiry enforcement on accept and role-assignment validation are incomplete.
- [PARTIAL] **Webhooks** — CRUD for webhook configurations and delivery tracking exist (`webhooks.py`, `webhook_service.py`). Delivery retries use Celery with exponential backoff (max 3). SSRF protection (blocking private/link-local IPs), payload signing, and secret rotation are not implemented.
- [PARTIAL] **Billing and quotas** — `billing_service.py`, `BillingPlanORM`, and `stripe_webhook.py` exist. Plan limits are stored and read. Stripe webhook signature validation is stubbed but not enforced. Subscription state reconciliation from Stripe events is incomplete. Quota exhaustion does not block API requests.

---

## Platform Administration

- [PARTIAL] **Admin authentication** — `POST /platform-admin/api/auth/login` and `POST /platform-admin/api/bootstrap` are implemented. `PlatformAdminORM` is separate from `UserORM`. A distinct JWT audience (`platform-admin`) is validated by `require_platform_admin`. MFA is not implemented. The bootstrap endpoint has no production guard preventing re-use.
- [PARTIAL] **Organization management** — list companies (with search/pagination), get company detail, suspend, and restore are all implemented in `platform_admin.py` and `platform_admin_service.py`. Suspension blocks API key requests. Suspension reason is required. Plan assignment endpoints exist. Emergency API key revocation works. Support-access workflow (time-limited, audited, read-only) is not implemented.
- [PARTIAL] **User management** — platform admin can view user counts and membership per org via the company detail endpoint. Direct user CRUD (deactivate, impersonate, force-reset password) from the admin portal is not implemented.
- [PARTIAL] **Platform analytics** — `GET /platform-admin/api/overview` returns company count, active company count, total API requests, and total knowledge documents. Per-company usage breakdown is in `GET /platform-admin/api/companies/{id}`. Metric definitions, time windows, and empty/error behavior are not documented or displayed.
- [PARTIAL] **System monitoring** — `/health` returns `{"status": "ok"}`. `/metrics` serves a Prometheus endpoint with request duration. Readiness check (verifying DB, Redis, Qdrant, and migration state) is not implemented. Queue depth, worker health, and AI provider status are not surfaced.

---

## Infrastructure

- [PARTIAL] **PostgreSQL** — SQLAlchemy async sessions (`AsyncSession`) with `aiosqlite` for local dev and `asyncpg` for Postgres. Connection pool configured. All models use `Base` with `metadata`. Production uses PostgreSQL as defined in `docker-compose.yml`. No connection-pool health check or retry on startup.
- [PARTIAL] **Redis** — `celery_app.py` configures Redis as the Celery broker. `RateLimitMiddleware` has an `aioredis` path for distributed rate limiting but falls back to in-process if `aioredis` is unavailable (`aioredis` is not installed, so that path is currently never used). Redis health check at startup is missing. *(2026-12-14)* The login throttle (`app/core/login_rate_limit.py`) uses `redis.asyncio` directly and is verified against a live Redis.
- [PARTIAL] **Celery workers** — five task types are defined: AI run, document ingestion, webhook delivery, Gmail polling, Outlook polling, and usage archival. All use `autoretry_for`, `retry_backoff`, and `retry_jitter`. Task timeout enforcement and dead-letter handling are missing. Concurrent task limits are not configured.
- [PARTIAL] **Qdrant** — `vector_store.py` connects to a Qdrant server when `QDRANT_URL` is set, and raises `RuntimeError` when `ENVIRONMENT=production` without a URL. In development it falls back to a local file path (`.qdrant`). The `knowledge_base` collection is created on first use. No organization-filter validation test exists.
- [WORKING] **Alembic migrations** — 12 migrations form a linear chain from the initial tickets table through platform-admin and audit log. Alembic is configured via `alembic.ini`. Migrations have not been tested against a fresh PostgreSQL database or from a previous snapshot.
- [PARTIAL] **Logging** — `StructuredLogMiddleware` logs method, path, status, and duration for every request. `organization_id` and `user_id` are attached when available. Log format is JSON-compatible. Secret redaction is not enforced. Request ID is generated per-request but not propagated into downstream service logs.
- [PARTIAL] **Error handling** — *(2026-12-14: authentication, signup and invitation endpoints now return the `{code, message, field_errors, request_id}` envelope inside `detail` via `app/core/errors.py::api_error`; other endpoints unchanged.)* FastAPI default exception handlers return JSON. `AuthMiddleware` catches JWT errors silently. Service-layer exceptions bubble up as 500s without a standard error envelope (`{code, message, field_errors, request_id}`). Stack traces are not exposed, but provider error messages may leak in some paths.
- [BROKEN] **Docker configuration** — `docker-compose.yml` defines six services (backend, db, redis, celery_worker, qdrant, frontend) with health checks and dependency ordering. Both `backend/Dockerfile` and `frontend/Dockerfile` are referenced but do not exist. The compose file cannot start.
- [BROKEN] **Automated tests** — 22 test files exist covering auth, platform admin, API keys, usage, invitations, billing, webhooks, email, widget, RAG, tickets, and tool service. 15 tests pass. 87 tests error with `sqlalchemy.exc.OperationalError` because the test database is not being created before tests run (seed import issue — `DEFAULT_ORG_ID` was removed from `seed.py`). No frontend tests exist.
