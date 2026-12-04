# Backend Audit

**Date:** 2026-12-04
**Scope:** `backend/app/api/`, `backend/app/services/`, `backend/app/models/`, `backend/app/repositories/`, `backend/app/background/`

---

## 1. Are API routes calling service layers?

**Mostly yes — but inconsistently.**

Routes that follow the correct pattern (router → service → repository):
- `tickets.py` — every endpoint calls `ticket_service.*`. No ORM access in the router. ✅
- `api_keys.py` — calls `api_key_service.*` for all mutations. ✅
- `ai.py` — calls `ai_service.*` for runs, approvals, and execution. ✅
- `settings.py` — calls `widget_key_service`, `billing_service`. ✅
- `external.py` — calls `ticket_service`, `rag_service`, `api_key_service`, `request_log_service`. ✅
- `invitations.py` — calls `invitation_service.*`. ✅
- `platform_admin.py` — calls `platform_admin_service.*`. ✅

Routes that **bypass the service layer and write directly to the database**:
- `customers.py` — `create_customer` builds and adds `CustomerORM` directly in the router.
  No service, no repository. Business logic (e.g., duplicate-email guard, usage increment) is absent. ❌
- `analytics.py` — all five endpoints build raw SQLAlchemy queries inside the router function body. ❌
- `dashboard.py` — `get_summary` and `get_developer_overview` contain long raw query blocks inline.
  Partially compensated by calling `get_usage_summary`, `get_usage_vs_limits`, `get_api_request_summary` from services. Mixed. ⚠️
- `knowledge.py` — source CRUD (`create_source`, `delete_source`) writes ORM objects directly in the router.
  Document upload builds `KnowledgeDocumentORM` in the router. Only ingestion delegates to `rag_service`. ⚠️
- `settings.py` — `patch_workspace`, `patch_ai`, `patch_notifications` apply `setattr` on ORM objects and commit inside the router. ⚠️
- `webhooks.py` — CRUD creates/updates `WebhookEndpointORM` directly in the router. No service layer. ❌

**Summary:** 7 of 17 routers bypass the service layer for mutations. This creates untestable business logic, inconsistent validation, and missing usage side-effects (e.g., `customers.py` never increments usage on customer creation).

---

## 2. Are services using repositories consistently?

**No. Two different access patterns coexist and are not reconciled.**

The repository layer (`app/repositories/ticket_repository/`) exists only for tickets. Every other domain accesses the database directly from the service or router.

**Using repositories:**
- `ticket_service/crud.py` calls `ticket_repository.create`, `get_all`, `get_by_id`, `update`. ✅
- `ticket_service/status.py`, `assign.py`, `message.py`, `timeline.py` call their respective repository modules. ✅

**Bypassing repositories — services query ORM directly:**
- `ai_service.py` — uses `select(AIRunORM)`, `select(AISuggestedActionORM)`, `db.get(TicketORM)` directly. ❌
- `platform_admin_service.py` — raw `select(OrganizationORM)`, `select(ApiKeyORM)` queries. ❌
- `api_key_service.py` — raw `select(ApiKeyORM)` queries. ❌
- `invitation_service.py` — raw `select(InvitationORM)` queries. ❌
- `rag_service.py` — raw `select(KnowledgeChunkORM)` queries. ❌
- `usage_service.py` — raw `select(UsageRecordORM)`, `select(UsageEventORM)`. ❌
- `billing_service.py` — raw `select(OrganizationORM)`, `select(OrganizationSettingsORM)`. ❌

**Impact:** No single place enforces that every query on a model carries the `organization_id` predicate. If a service adds a new query path, it may accidentally omit the tenant filter without any structural guard.

---

## 3. Are database models and schemas consistent?

**Partially. Several inconsistencies exist.**

**Positive:**
- All ORM models extend `Base` from `app.models.base` and use `utc_now()` for timestamps. ✅
- `organization_id` is present on all tenant-scoped models. ✅
- Pydantic schemas exist in `app/schemas/ticket.py` and are used by `tickets.py`. ✅

**Inconsistencies found:**

a) **Two model import paths exist and are used interchangeably.**
   - `app.models.*` (e.g., `from app.models.org import OrganizationORM`)
   - `app.db.models` (e.g., `from app.db.models import CustomerORM`) — this is a re-export shim in `app/db/models.py`
   Both point to the same ORM classes, but inconsistent imports make it unclear which is canonical.
   `customers.py`, `analytics.py`, `dashboard.py` import from `app.db.models`.
   `tickets.py`, `api_keys.py`, `knowledge.py` import from `app.models.*`.

b) **Pydantic response models are missing for most domains.**
   Only tickets have full `TicketResponse`, `MessageResponse` Pydantic models in `app/schemas/`.
   Customers, analytics, dashboard, webhooks, and knowledge return raw `dict` from router functions.
   This means FastAPI cannot validate or document response shapes for those endpoints.

c) **`OrganizationORM` has a silent auto-create fallback in `settings.py`.**
   `_get_org()` creates a new `OrganizationORM` with a default slug if the org is not found.
   This should never happen in a correctly authenticated request and masks misconfiguration as silent success.

d) **`app/db/models.py` re-exports models but also defines some legacy classes** (`AIToolCallORM`, `NotificationORM`) that may differ from or duplicate definitions in `app/models/ai.py`. Needs reconciliation.

---

## 4. Are there duplicate business rules?

**Yes. Several rules are implemented more than once in different places.**

a) **Organization isolation check is duplicated across routers and services.**
   - `tickets.py` does `ticket.organization_id != organization_id` in `_get_org_ticket_or_404`.
   - `external.py` does `ticket.organization_id != current_user["organization_id"]` inline.
   - `ai.py` does `run.organization_id != org_id` in `_assert_run_access`.
   These are three separate implementations of the same guard. Any one could be subtly wrong or omitted in a future route.

b) **API key scope checking is done ad-hoc in each external endpoint.**
   `external.py` checks `"tickets:write" not in scopes`, `"tickets:read" not in scopes`, `"knowledge:read" not in scopes` with an inline `if` block per endpoint. There is no centralized scope-enforcement dependency.

c) **Role authorization lists are repeated per router.**
   `_TICKET_WRITE_ROLES`, `_KB_WRITE_ROLES`, `_KEY_WRITE_ROLES`, `_AI_WRITE_ROLES` are defined separately in four files with overlapping but not identical role sets (e.g., `"agent"` appears in ticket and AI roles but not knowledge roles). No shared authoritative role taxonomy.

d) **`auto_resolution_rate` is calculated identically in both `analytics.py` (`auto_resolution_rate` endpoint) and `dashboard.py` (`get_summary` and `get_ai_performance`).** Three copies of the same formula.

e) **Ticket quota check (`check_ticket_limit`) is called from `ticket_service/crud.py` but not from `external.py`'s `external_create_ticket`.** The external API skips the quota check, allowing API key callers to bypass ticket limits.

---

## 5. Are authentication and authorization implemented correctly?

**Auth is structurally sound. Authorization has gaps.**

**What works correctly:**
- `AuthMiddleware` decodes the portal JWT and attaches `current_user` to `request.state`. ✅
- `require_portal_user` verifies the JWT is backed by a live `UserORM` and active `OrganizationORM`. ✅
- `require_portal_roles(*roles)` wraps `require_portal_user` and checks `role in roles`. ✅
- `require_platform_admin` validates a separate platform-admin JWT with its own secret and audience. ✅
- `_api_key_user` in `external.py` validates `X-API-Key`, checks org suspension, and derives `organization_id` from the key — not from the caller body. ✅
- Password hashing uses bcrypt. ✅
- API key secrets are hashed at rest. ✅

**Gaps found:**

a) **Dev token endpoint (`POST /auth/token`) is not production-gated at startup.**
   The route is conditionally active based on `settings.ENVIRONMENT != "production"`, but `ENVIRONMENT` defaults to `"development"` if not set. A misconfigured deployment silently exposes this bypass. There is no startup check that rejects a production deployment if `ENVIRONMENT` is unset or weak.

b) **`approve_action` and `reject_action` in `ai_service.py` re-query the user's role from the DB** (`user.role not in ("admin", "manager")`). This role check is in the service layer, not the router's dependency. The router already enforces `require_portal_roles(*_AI_APPROVAL_ROLES)`. The double-check is harmless but inconsistent — it means the service layer is implicitly assuming it may be called without the router guard, which is correct defensively but should be documented.

c) **`execute_suggested_action` in `ai_service.py` does not recheck org ownership of the ticket** before performing mutations. It uses the `action.ticket_id` directly. If a corrupted action record referenced a cross-org ticket, the execute path would mutate it without a tenancy guard.

d) **WebSocket endpoint (`/ws`) authentication is not visible in `websockets.py`.** The connection manager does not appear to verify that the connected client belongs to the organization whose ticket events it receives.

e) **`settings.py`'s `PATCH /settings/plan`** allows the customer org's own admin to change their plan and limits fields directly. The plan field on `OrganizationORM` should only be changed by the platform admin, not by a customer admin. This is a privilege escalation path.

---

## 6. Are there endpoints with placeholder responses?

**Yes. Several endpoints return stubs or static values.**

a) **`GET /ai/metrics`** — returns a count of `AuditLogORM` grouped by action. This is not an AI metrics endpoint in any meaningful sense; it re-uses audit log data as a proxy. The actual metrics required (latency, token usage, proposal acceptance rate, cost per run) are not returned.

b) **`GET /notifications`** (`notifications.py`) — returns an empty list or a stub. The notification inbox model exists but is not populated by the backend in a durable way.

c) **`POST /knowledge/ingest-docs`** — calls `rag_service.ingest_documents()` which ingests sample docs from `app/ai_engine/sample_docs/`. This is a development fixture endpoint exposed without an environment gate. It is accessible to any org admin in production.

d) **`GET /analytics/agent-performance`** — returns `final_decision` grouped counts from `AIRunORM`. The field `final_decision` is set by the LangGraph `persist_ai_run` node. When the graph has not run, this returns an empty list rather than a defined empty response with metadata.

e) **`GET /dashboard/summary`** — `avg_first_response_minutes` returns `None` if no tickets have `first_response_at` set. `first_response_at` is never set anywhere in the codebase — the field exists on the model but no code populates it. This metric will always return `null`.

---

## 7. Are exceptions handled consistently?

**No. Exception handling is inconsistent across the codebase.**

**Observed patterns (all present simultaneously):**

a) **`raise HTTPException(status_code=..., detail="string")`** — most common pattern. ✅ (acceptable)

b) **`raise HTTPException(status_code=..., detail={"code": ..., "message": ...})`** — used in a few places (e.g., `auth.py`). Different shape from plain strings.

c) **Service functions returning `None` with no exception** — e.g., `approve_action` returns `None` if the action is not found or the user lacks role. The router then raises `HTTPException(404, "Action not found or unauthorized")`, losing the distinction between "not found" and "unauthorized".

d) **Service functions returning `{"error": "..."}` dicts** — `execute_suggested_action`, `run_ai_on_ticket`, `process_ai_run` all return error dicts instead of raising exceptions. The router checks `result.get("error")` and raises `HTTPException(400, ...)`. This is an asymmetric pattern — callers must remember to check for error keys.

e) **Bare `except Exception as e: ... return {"error": str(e)}`** in background tasks and AI service — raw exception messages from internal code, database errors, and provider SDKs may leak implementation details to callers.

f) **No standard error envelope.** The architecture plan specifies `{code, message, field_errors, request_id}` as the error format. No endpoint returns this shape. Error responses vary in structure between endpoints.

g) **`AuthMiddleware` silently swallows JWT decode errors** — a malformed or expired JWT sets `current_user = None` without logging the reason. Routes that call `get_current_user` receive a 401, but there is no audit trail of failed auth attempts.

---

## 8. Are database transactions handled correctly?

**Partially. Several transaction boundary problems exist.**

**What is handled correctly:**
- FastAPI's `get_db` dependency uses an async context manager that commits on success and rolls back on exception. ✅
- `create_ticket` in `ticket_service/crud.py` delegates to the repository which handles the commit. ✅
- `execute_suggested_action` in `ai_service.py` explicitly calls `await db.rollback()` on failure and re-commits the error audit in a separate transaction. ✅

**Problems found:**

a) **`knowledge.py`'s `upload_document` uses `db.flush()` without a wrapping transaction boundary.**
   It flushes the source creation, then saves the file to disk, then commits. If the file save succeeds but the subsequent commit fails, the file is on disk but the DB record is absent (or vice versa). No rollback cleans up the orphaned file.

b) **`knowledge.py`'s `ingest_document` has a split commit path.**
   When Redis is available, it commits the job record and fires the Celery task before the task has acknowledged. If the Celery broker is unavailable, it catches the exception, falls back to synchronous ingestion with a fresh commit. The logic is correct but fragile — a crash between the first commit and the Celery dispatch leaves a job in `queued` with no worker processing it. No recovery mechanism exists.

c) **`ticket_service/crud.py`'s `create_ticket` calls three side effects after the repository commit:** `manager.broadcast_ticket`, `_fire_webhook`, `increment_tickets_created`. These are not in the same transaction. If `increment_tickets_created` fails, usage is under-counted. If the webhook fires but the ticket commit later fails (hypothetically), the external system receives an event for a ticket that does not exist.

d) **`ai_service.py`'s `approve_action` uses `await db.flush()` before the audit log insert**, then commits both. If the flush succeeds but the subsequent audit insert raises (e.g., constraint violation), the approval status is committed without an audit record. The order should be: insert audit row → commit → then flush approval status changes in the same transaction.

e) **`platform_admin_service.py` audit records:** suspension and restoration each write an audit log. The audit is added with `db.add(audit)` and committed in the same `await db.commit()` as the org status change. This is correct. ✅

f) **`settings.py` `_get_org` creates a default org if the org is not found.** This creation happens inside a GET request handler with no explicit transaction scope, risking concurrent requests creating duplicate org records if the guard check and insert race.

---

## 9. Are background jobs actually connected to their services?

**Yes, but with one significant structural problem.**

**Connected correctly:**
- `process_document_ingestion_task` → `rag_service.ingest_document_file` ✅
- `deliver_webhook_task` → `webhook_service.deliver_webhook` ✅
- `poll_gmail_task` → `email_service.poll_gmail` ✅
- `poll_outlook_task` → `email_service.poll_outlook` ✅
- `archive_old_usage_records` → direct `delete` queries (no service, acceptable for a maintenance task) ✅

**Problem:**
- `process_ai_run_task` → `ai_service.process_ai_run` → `agent_graph.ainvoke(initial_state)`.
  The graph's `persist_ai_run` node directly commits to the database inside the graph execution.
  The Celery task wraps this with `asyncio.run()`, which creates a new event loop per task.
  The `db` session passed into `initial_state["db"]` is opened inside `_process_ai_run_async` and injected as a plain value into the LangGraph state dict. LangGraph state is meant to be serializable for checkpointing — an open SQLAlchemy `AsyncSession` is not serializable, not thread-safe, and not safe to pass through state. If LangGraph checkpointing is ever enabled, this will silently corrupt state. ❌

**Missing connections:**
- No periodic task triggers AI runs on tickets that have been waiting beyond a threshold.
- No scheduled task retries failed ingestion jobs — a job stuck in `queued` with no active Celery worker will stay there forever.
- No health-check task verifies that the Celery worker itself is alive.

---

## 10. Are organization boundaries enforced?

**Enforced in most read paths. Several write paths have gaps.**

**Where enforcement is correct:**
- `tickets.py` — `_get_org_ticket_or_404` checks `ticket.organization_id != organization_id` before any read or write. ✅
- `customers.py` — `_get_or_404` includes `CustomerORM.organization_id == organization_id` in the query predicate. ✅
- `knowledge.py` — every query includes `organization_id == org_id`. ✅
- `api_keys.py` — passes `org_id` to service; service includes it in all queries. ✅
- `external.py` — `organization_id` is derived exclusively from the verified API key, never from the request body. ✅
- `platform_admin.py` — queries `OrganizationORM` by `id` from path parameter, not from a JWT. The admin identity is separately validated. ✅

**Where enforcement is missing or weak:**

a) **`analytics.py`** — all five endpoints filter by `org_id = current_user["organization_id"]`. ✅ However, `AIRunORM` queries filter by `AIRunORM.organization_id == org_id`. This field is populated by the graph's `persist_ai_run` node. If a run is created before the graph sets `organization_id` (e.g., during a failed run), the query may silently exclude it. ⚠️

b) **`ai.py`'s `execute_suggested_action`** — `_perform_action` calls `ticket_service.resolve_ticket(db, ticket_id)` and `ticket_service.add_message(db, ticket_id, ...)` using only the `ticket_id` from the action payload, without re-verifying that the ticket belongs to the caller's org at execution time. If the action record's `ticket_id` is ever wrong (via a bug or corrupt data), execution proceeds without a tenancy check. ❌

c) **`settings.py`'s `_get_org`** — creates a new `OrganizationORM` row if the org_id from the JWT is not found. An authenticated user with a stale or invalid `org` claim in their JWT could inadvertently create a ghost org record. ❌

d) **`dashboard.py`'s `get_recent_activity`** — joins `TicketEventORM` to `TicketORM` and filters by `TicketORM.organization_id == org_id`. Correct. But the join uses `TicketEventORM.ticket_id == TicketORM.id` without also filtering `TicketEventORM.organization_id` directly — relies entirely on the join condition to scope events to the org. If `TicketEventORM` ever has orphaned rows not matching any ticket, they would be excluded, but it is safer to filter both sides. ⚠️

e) **WebSocket channel** — `manager.broadcast_ticket` in `ws_manager.py` broadcasts to all connected clients, not filtered by `organization_id`. A user from org A connected to the WebSocket can receive real-time events for org B's ticket mutations. ❌

---

## Summary of Critical Issues

| # | Issue | Severity |
|---|-------|----------|
| 1 | WebSocket broadcasts are not organization-scoped | Critical |
| 2 | `settings.py` auto-creates org on missing org_id — ghost org risk | Critical |
| 3 | `execute_suggested_action` does not recheck ticket ownership at execution time | Critical |
| 4 | Dev token endpoint not gated at startup in production | Critical |
| 5 | Customer `PATCH /settings/plan` allows customers to change their own plan | High |
| 6 | `ticket_service/crud.py` side-effects (webhook, usage) are outside the ticket commit | High |
| 7 | DB session injected into LangGraph state — not serializable | High |
| 8 | File saved to disk before DB commit in document upload — orphan risk | High |
| 9 | External API (`/v1/tickets`) skips ticket quota check | High |
| 10 | No standard error envelope across endpoints | Medium |
| 11 | `customers.py` and `analytics.py` bypass service layer entirely | Medium |
| 12 | `first_response_at` is never populated — dashboard metric always null | Medium |
| 13 | `POST /knowledge/ingest-docs` sample fixture endpoint exposed without env gate | Medium |
| 14 | Duplicate role-list constants across four router files | Low |
| 15 | Two ORM import paths coexist (`app.models.*` vs `app.db.models`) | Low |
 