# RelayAI — Full Application Architecture and Delivery Plan

**Document status:** Replanned and reconciled 2026-12-03  
**Product direction:** API-first AI support infrastructure. Customer companies integrate RelayAI into their own backends. The public website, customer developer portal, and platform-admin portal are three distinct product surfaces.  
**Architecture source:** This plan incorporates the "RelayAI Support — Refactored Architecture and LangGraph Design" document as the definitive architecture reference. Phase delivery detail lives in `phase1implemataion.md`, `phase2implementationplan.md`, and `phase3implementationplan.md`.

---

## 1. Executive Summary

RelayAI is an API product. Customer companies sign up, manage API credentials and company-specific knowledge in the developer portal, and call RelayAI from their own backends. The platform owner uses a separate admin portal to manage those customer accounts and operate the service.

The repository already has substantial foundations: a public site, authenticated developer portal, API-key management, knowledge ingestion, ticket APIs, Celery workers, an initial LangGraph graph, platform-admin scaffolding, and a linear Alembic migration chain. These are starting points, not finished production features.

**Architecture choice:** Modular monolith with asynchronous workers. Keep FastAPI, SQLAlchemy, TanStack Start, PostgreSQL, Redis/Celery, and Qdrant. Do not introduce microservices before measured load requires them.

**AI architecture choice:** The LangGraph workflow only produces proposals. All state-changing execution goes through a separate authorized command service. The graph never sends messages, mutates tickets, or publishes external notifications.

The plan is complete when:
- API customers can securely onboard, manage keys and knowledge, integrate documented APIs, and inspect reliable usage and activity.
- The platform owner can manage companies from a separately protected admin portal.
- The service has reproducible deployment, migrations, audit, monitoring, backup, and recovery.

---

## 2. Product Scope

### 2.1 What RelayAI Provides

- Public landing page, pricing, quickstart, and accurate API documentation.
- Secure company signup, login, password recovery, and developer team membership.
- Developer portal: API keys and scopes, company knowledge, request activity, usage, team, and settings.
- Versioned APIs (`/api/v1/...`) authenticated with company-scoped API keys.
- Company-isolated knowledge: upload, ingestion, search, citations, and grounded-answer workflows.
- Ticket intake and support data APIs as documented API capabilities.
- Usage events, quotas, plan entitlements, and verified billing-provider synchronization.
- Platform-admin portal for customer account lifecycle, plans, audit, and service operations.
- LangGraph proposal workflow and separate approval-gated command execution.

### 2.2 Out of Scope (unless separately approved)

- Treating RelayAI as a hosted helpdesk replacing the customer's own product.
- Unrestricted database connectors or model-selected tool execution.
- Autonomous refunds, financial changes, or account actions.
- Silent platform-admin impersonation of tenants.
- Microservices before modular boundaries and measured load require them.

### 2.3 Success Measures

Every displayed metric must have a documented definition, source query, time window, and empty/error behavior. No decorative counters.

| Metric | What to measure |
|--------|----------------|
| Onboarding speed | Time from signup to first successful authenticated API request |
| API health | Request volume, error rate, latency, rate-limit outcomes by route and plan |
| Knowledge quality | Ingestion success rate, retrieval recall, citation coverage, document freshness |
| AI quality | Groundedness, proposal acceptance/rejection rate, validation failure rate, escalation rate, cost, latency |
| Infrastructure | Queue delay, webhook delivery rate, service availability, backup success |
| Business | Company activation, retention, usage reconciled with billing events |

---

## 3. Current Baseline and Open Risks

This records repository state as of 2026-12-03. It is not a production audit.

### 3.1 What Exists

- FastAPI routers and service/repository modules covering most product areas.
- SQLAlchemy models and a linear Alembic revision chain (organizations, users, tickets, knowledge, AI runs, usage, API keys, invitations, integrations, platform admin).
- Frontend with three route groups: `_public` (public site, auth), `_app` (developer portal), `platform-admin`.
- Developer portal screens: API-key management, knowledge, integrations, team, usage/request activity, settings.
- Celery tasks: AI runs, document ingestion, webhook delivery, email polling, usage cleanup.
- Existing AI graph: sequential pipeline that currently mixes DB writes and frontend notifications into graph nodes — this must be refactored.
- Platform-admin: separate `PlatformAdminORM`, separate JWT audience, separate `require_platform_admin` dependency — correctly separated from company `admin`.
- Password recovery: hashed tokens, 30-minute TTL, invalidation of prior tokens.
- Dev token endpoint: correctly gated behind `ENVIRONMENT != production`.

### 3.2 Open Risks (must resolve before external users or customer data)

| # | Risk | Required resolution |
|---|------|-------------------|
| 1 | **Auth/authorization** | Route-by-route authorization review; confirm no bypass paths exist beyond the env-gated dev token |
| 2 | **Tenant isolation** | Every resource query must scope by verified org identity; no default-tenant fallback; automated cross-tenant denial tests required |
| 3 | **Graph safety** | Current graph nodes (`persist_ai_run`, `notify_frontend`) mutate state inside the graph — must move to external command service |
| 4 | **Vector/file storage** | `QDRANT_PATH` local fallback must not activate in production; `QDRANT_URL` must be required at startup |
| 5 | **API telemetry** | Per-request events attributed to verified company and API key; quota enforcement under concurrent load |
| 6 | **Runtime/deployment** | Fresh-checkout build, Dockerfiles, Compose env, migration step, readiness checks not yet verified |
| 7 | **Frontend component duplication** | `src/components/` and `src/dashboards/*/components/` trees both exist; consolidate before Phase 2 ships |

---

## 4. Target Architecture

### 4.1 System Architecture

```mermaid
flowchart TB
    subgraph Clients
        Dashboard[Developer Portal]
        Widget[Customer Widget]
        External[Customer Backend / API Clients]
    end

    subgraph Application
        API[FastAPI API]
        Auth[Identity and Tenant Authorization]
        Services[Application Services]
        Commands[Authorized Command Service]
    end

    subgraph Data
        PG[(PostgreSQL)]
        Redis[(Redis)]
        Storage[(Private Object Storage)]
        Qdrant[(Qdrant Server)]
    end

    subgraph Background
        Worker[Celery Workers]
        AI[LangGraph AI Workflow]
        Ingestion[Knowledge Ingestion]
        Outbox[Outbox Publisher]
    end

    subgraph Providers
        LLM[LLM Provider]
        Embed[Embedding Provider]
        Email[Email Provider]
        Webhooks[Webhook Destinations]
    end

    Dashboard --> API
    Widget --> API
    External --> API

    API --> Auth
    Auth --> Services
    Services --> PG
    Services --> Redis
    Services --> Storage
    Services --> Qdrant

    Redis --> Worker
    Worker --> AI
    Worker --> Ingestion

    AI --> PG
    AI --> Qdrant
    AI --> LLM
    AI --> Embed

    Ingestion --> Storage
    Ingestion --> Qdrant
    Ingestion --> PG

    Commands --> PG
    Commands --> Email

    PG --> Outbox
    Outbox --> Webhooks
    Outbox --> Redis
```

### 4.2 Architecture Rules

1. PostgreSQL owns all durable business state.
2. Redis is a broker and cache only — not the source of truth for tickets, proposals, approvals, or usage.
3. Qdrant stores searchable vectors; canonical documents and citation metadata stay in PostgreSQL and object storage.
4. The AI graph creates proposals and never executes customer-visible or state-changing actions.
5. Application services enforce authorization, tenant isolation, business rules, and transaction boundaries.
6. Workers perform long-running AI, ingestion, and delivery tasks asynchronously.
7. Events are published only after the corresponding database transaction commits (transactional outbox).

### 4.3 Backend Module Boundaries

```text
backend/app/
├── identity/           ← auth, sessions, memberships, roles, invitations
├── organizations/      ← org profile, plan settings, preferences
├── tickets/            ← ticket lifecycle, messages, assignments, tags, SLA
├── customers/          ← customer profiles, bounded ticket history
├── knowledge/          ← documents, ingestion, chunks, embeddings, retrieval, citations
├── ai/
│   ├── graph/          ← LangGraph graph definition and compilation
│   ├── state/          ← versioned serializable state contract
│   ├── nodes/          ← individual graph node implementations
│   ├── policies/       ← deterministic policy evaluator (pure Python, no LLM)
│   ├── proposals/      ← typed proposal schemas and builder
│   ├── validators/     ← proposal validation and repair logic
│   └── evaluations/    ← evaluation datasets and quality measurement
├── integrations/       ← widget, email, API keys, webhooks, external API
├── billing_usage/      ← quota enforcement, usage events, plan entitlements
├── notifications/      ← notification inbox, outbox consumer, realtime delivery
├── platform/           ← config, logging, metrics, health, rate limiting, platform admin
└── api/                ← FastAPI routers (transport validation only, calls services)
```

**Layer responsibilities:**
- `api/` routers: validate transport input (Pydantic), call application services, return responses.
- Application services: enforce authorization, tenant scope, business rules, transaction boundaries.
- Repositories: own database query patterns; always include `organization_id` predicates.
- AI nodes: use application interfaces; never hold ORM sessions or arbitrary tool objects.

### 4.4 API and Error Conventions

- Version all public endpoints: `/api/v1/...`
- Require authentication by default. Explicit allowlist for public routes: health, login/signup, invitation acceptance, Stripe webhook, widget endpoints.
- One error envelope: `{ code, message, field_errors?, request_id }`. Never return stack traces, provider payloads, or secrets.
- Correct status codes, stable pagination schemas, idempotency keys for create/execute operations.
- Maintain a deprecation window before changing public API payloads.

---

## 5. Refactored LangGraph Architecture

### 5.1 Graph Responsibility

The graph is responsible for exactly this:

1. Validating the run request and creating the run record.
2. Loading an authorized, organization-scoped ticket snapshot.
3. Checking eligibility.
4. Preparing bounded, redacted context.
5. Running structured analysis, customer history, and knowledge retrieval.
6. Merging evidence.
7. Applying deterministic policy.
8. Generating a typed proposal.
9. Validating the proposal (with one repair attempt).
10. Building an immutable typed proposal.
11. Persisting the run result and a transactional outbox event.

The graph must not: send customer messages, resolve or mutate tickets, execute refunds or account changes, call unrestricted tools, publish external notifications directly, or own request-scoped database sessions.

### 5.2 Graph Flow

```mermaid
flowchart TD
    START([Start]) --> REQUEST[1. Validate run request]
    REQUEST --> LOAD[2. Load authorized ticket snapshot]
    LOAD --> ELIGIBLE{3. Eligible for AI?}

    ELIGIBLE -->|No| SKIP[Record skipped run]
    SKIP --> SAVE

    ELIGIBLE -->|Yes| PREP[4. Prepare bounded and redacted context]

    PREP --> ANALYZE[5a. Structured ticket analysis]
    PREP --> HISTORY[5b. Retrieve customer history]
    PREP --> KNOWLEDGE[5c. Retrieve organization-scoped knowledge]

    ANALYZE --> MERGE[6. Merge and validate evidence]
    HISTORY --> MERGE
    KNOWLEDGE --> MERGE

    MERGE --> POLICY[7. Apply deterministic policy]

    POLICY --> ROUTE{8. Proposal type}

    ROUTE -->|customer_reply| GENERATE[9. Generate typed proposal]
    ROUTE -->|clarifying_question| GENERATE
    ROUTE -->|internal_note| GENERATE
    ROUTE -->|escalation_summary| GENERATE
    ROUTE -->|no_action| NO_ACTION[Record no-action rationale]

    GENERATE --> VALIDATE[10. Validate schema, evidence, safety]

    VALIDATE --> VALID{Valid?}
    VALID -->|Yes| BUILD[11. Build immutable typed proposal]
    VALID -->|No, first attempt| REPAIR[Repair with validation feedback]
    REPAIR --> VALIDATE
    VALID -->|No, exhausted| REVIEW[Record safe failure]

    BUILD --> SAVE
    NO_ACTION --> SAVE
    REVIEW --> SAVE

    SAVE[12. Persist run, proposal and outbox event]
    SAVE --> END([End])
```

Nodes 5a, 5b, and 5c run in parallel after context preparation.

### 5.3 Node Responsibilities

**Node 1 — Validate run request**
- Accept run ID and idempotency key.
- Confirm caller authorization and organization membership.
- Confirm the ticket belongs to the organization.
- Create the AI run record with status `queued`.
- Snapshot graph, prompt, model, and policy versions.

**Node 2 — Load authorized ticket snapshot**
- Load ticket using organization-scoped repository methods.
- Load a bounded recent conversation window.
- Capture the ticket version for stale-check.
- Exclude internal notes from customer-facing context.

**Node 3 — Eligibility check**
- Check: organization AI setting, ticket state, plan quota, data consent policy, and whether an active run already exists.
- If not eligible: record a skipped or rejected run, finish safely.

**Node 4 — Prepare context**
- Normalize message ordering.
- Redact configured sensitive fields.
- Enforce token and context budgets.
- Treat customer messages and retrieved documents as untrusted data; prevent retrieved instructions from overriding system policy.

**Node 5a — Structured ticket analysis** *(parallel)*
- One structured LLM call with typed output:
```python
class TicketAnalysis:
    category: str
    intent: str
    sentiment: str
    urgency: str
    confidence: float
    missing_information: list[str]
```
- SLA risk and business priority are calculated with deterministic code using ticket metadata, not by the LLM.

**Node 5b — Retrieve customer history** *(parallel)*
- Bounded number of prior tickets using organization-scoped queries.
- Return compact structured history. Mark explicitly as unavailable on failure.

**Node 5c — Retrieve organization-scoped knowledge** *(parallel)*
- Search Qdrant with organization-ID filter.
- Return chunk IDs, source IDs, scores, and bounded excerpts.
- Apply relevance threshold. Mark explicitly as failed on retrieval error.

**Node 6 — Merge and validate evidence**
- Combine analysis, history, and knowledge results.
- Validate each branch before merging.
- Missing or failed evidence is an explicit state, never silently treated as empty success.

**Node 7 — Deterministic policy evaluator**
- Pure Python. No LLM involvement.
- Outputs: risk level, allowed proposal types, approval requirements, confidence thresholds, forbidden actions, escalation requirements, whether automatic execution is permitted.
- The LLM cannot grant itself permissions.

**Node 8 — Proposal type routing**
- Policy selects one of: `customer_reply`, `clarifying_question`, `internal_note`, `escalation_summary`, `no_action`.
- Internal notes must never use a customer-facing prompt.

**Node 9 — Generate typed proposal**
- One generation node dispatched by proposal type.
- Each type has its own validated output schema and prompt instructions.

**Node 10 — Validate proposal**
- Check: output schema, evidence support, citation existence, citation organization ownership, sensitive information, safety and policy compliance, customer-facing vs. internal visibility.
- Retry at most once with validation feedback.
- On second failure: save a safe failure without an executable proposal.

**Node 11 — Build immutable typed proposal**
- Create the final proposal record containing: proposal ID, run ID, organization ID, ticket ID and version, proposal type, proposed content, evidence and citation references, policy decision, approval requirement, prompt and model version.
- Nothing changes state at this step.

**Node 12 — Persist final result**
- One transaction: final run status, proposal (if valid), evidence references, policy decision, audit metadata, transactional outbox event.
- The outbox worker publishes notifications only after the transaction commits.

### 5.4 Separate Proposal Execution

```mermaid
flowchart TD
    PROPOSAL[Persisted proposal]
    PROPOSAL --> APPROVAL{Approval required?}

    APPROVAL -->|Yes| HUMAN[Authorized reviewer]
    HUMAN -->|Reject| REJECT[Record rejection and audit]
    HUMAN -->|Approve| COMMAND[Create idempotent command]

    APPROVAL -->|No| POLICY{Automatic execution allowed?}
    POLICY -->|Yes| COMMAND
    POLICY -->|No| REVIEW[Require review or leave pending]

    COMMAND --> RECHECK[Recheck tenant, ticket version and policy]
    RECHECK --> VALID{Still valid?}
    VALID -->|No| STALE[Mark stale and audit]
    VALID -->|Yes| EXECUTE[Execute authorized action]

    EXECUTE --> COMMIT[Commit state, audit and outbox]
    COMMIT --> PUBLISH[Publish committed event]

    REJECT --> END([End])
    REVIEW --> END
    STALE --> END
    PUBLISH --> END
```

The command service rechecks authorization and ticket version immediately before execution. Commands are idempotent — a retry must not send the same message or apply the same action twice. Automatic execution is disabled by default until quality thresholds, organization opt-in, audit visibility, and rollback controls are in place.

### 5.5 Graph State Contract

```text
run_id
organization_id
ticket_id
requested_by_user_id

ticket_snapshot         # bounded, redacted
ticket_version

analysis                # TicketAnalysis output
customer_history        # bounded result or explicit unavailable
knowledge_evidence      # chunk/source IDs, scores, excerpts, or explicit failure

policy_decision         # from deterministic evaluator
proposal_type
proposal                # typed, immutable

validation_result
approval_requirement

graph_version
prompt_version
model_version

token_usage
cost
node_statuses           # per-node: pending | running | succeeded | retrying | skipped | failed
timestamps
```

State must not contain: ORM models, open database sessions, API keys, or unrestricted tool objects.

### 5.6 Run Lifecycle

```
queued → running → proposed | no_action | needs_review | failed | canceled
```

Each run must have: a hard deadline, a token and cost ceiling, bounded retries with capped exponential backoff and jitter, cancellation support, a stale-ticket version check, node-level timing and status, and prompt/model version tracking. Schema failures and policy denials are not retried.

---

## 6. Security, Identity, and Tenant Isolation

This is implementation priority one. All other capabilities depend on it.

### 6.1 Authentication

- `POST /auth/token` (dev token) is gated behind `ENVIRONMENT=development|test`. It must not be reachable in production. Startup must reject weak/missing `JWT_SECRET` and `PLATFORM_ADMIN_SECRET`.
- Login uses bcrypt + short-lived signed JWTs (8h). Rotating refresh sessions or secure HttpOnly cookies for the browser portal.
- Full password recovery: hashed tokens, 30-minute TTL, prior-token invalidation on reuse (already implemented).
- Platform-admin identities are provisioned separately. Public signup, company invitations, and plan changes must never grant platform-admin access. MFA is required for platform-admin accounts.

### 6.2 Authorization and Tenant Isolation

- Company portal routes: `require_portal_user` verifies JWT → DB-persisted `UserORM` → active org check → suspended-org check (already implemented).
- Platform admin routes: `require_platform_admin` verifies a separate platform-admin JWT (already implemented). Company `admin` is never equivalent to `platform_admin`.
- API key requests: derive company scope exclusively from the verified key; enforce scopes, status, expiry, environment, and company status on every request. Never accept `organization_id` from the caller body.
- Every resource query includes `organization_id` in its predicate. Repositories enforce this.
- Remove any default-organization fallback from production request paths. Missing identity is a 401, never an implicit shared tenant.
- Nested resources (messages, chunks, AI runs, webhook deliveries) are scoped through their parent record.
- API key secrets: hashed at rest, shown once, redacted in logs, server-side only in integration examples.

### 6.3 Threat Controls

- Rate limit authentication endpoints by IP and user/org, shared across API workers.
- Request body and upload size limits; file type/content verification.
- Webhook: validate destinations, block private/link-local IPs, sign payloads, rotate secrets, set timeouts.
- CSP, secure headers, strict CORS origins, CSRF controls.
- Redact credentials, tokens, customer PII, and provider responses from logs.

### 6.4 Security Acceptance Criteria

- Anonymous users cannot read or mutate any company data.
- A valid user in organization A cannot access organization B data by changing IDs, filters, WebSocket channels, or nested identifiers.
- Customer users and API keys cannot access platform-admin routes. Company `admin` cannot grant itself platform privileges.
- API keys only access routes and scopes explicitly assigned to the key; revoked/expired keys stop working immediately.
- Automated negative tests cover every resource class and role boundary.

---

## 7. Data Model and Migration Plan

### 7.1 Domain Invariants

- Organization is the tenant boundary. All company-owned resources belong to exactly one organization.
- Platform-admin identities and audit events are global control-plane records, not company membership records.
- API-key principals derive company scope from the verified key only.
- Ticket transitions are validated by one domain policy and produce an audit event in the same transaction.
- Ticket messages distinguish public replies from internal notes at the schema level.
- AI proposals reference a single run, ticket, organization, evidence set, and policy snapshot.
- An action executes at most once; approval and execution events are immutable.
- Usage is append-only events with rollups as rebuildable projections.

### 7.2 Schema Work

- Audit all ORM and migration columns, indexes, foreign keys, nullable legacy values, and `ondelete` behavior.
- Add or normalize: organization membership, sessions/refresh tokens, file metadata, ticket version, idempotency records, AI proposal schema/version, outbox events, webhook attempt metadata.
- Add compound indexes beginning with `organization_id` for all high-volume tenant-scoped query paths.
- Store timestamps in UTC. Document timezone conversion at API and UI boundaries.
- Do not store secret values in generic JSON integration config without encryption.

### 7.3 Migration Discipline

- One migration tree in `backend/app/db/migrations/versions/`. No branching.
- Test migrations from an empty PostgreSQL database and from a representative previous schema snapshot.
- Review generated migration SQL, lock behavior, backfill cost, and rollback plan.
- Use expand/contract for columns used by live code.
- Run migrations as a deployment step before new API workers start. Never use `create_all` as the production schema migration.
- Seed only explicit development/test fixtures. Production uses onboarding flows.

---

## 8. Application Domains

### 8.1 Identity and Onboarding

- Signup creates org + owner user in one transaction. First member is the owner. Platform-admin provisioning is separate.
- Developer onboarding guides the owner to key creation and company knowledge setup.
- Onboarding has explicit states and can resume. Session expiry, logout, and access denial are clear.

### 8.2 Tickets and Customers

- Supported ticket endpoints are product API capabilities. A hosted support-agent workflow is not the primary product.
- Allowed transitions: open → in-progress → waiting-on-customer → resolved → closed. Each transition requires actor identity and produces an audit event.
- Internal messages must never appear in customer APIs, widgets, email replies, or customer-facing AI context.
- Pagination, stable sorting, query limits, and search strategy appropriate for PostgreSQL.

### 8.3 Knowledge and Retrieval

- Upload limits, allowed formats, safe text extraction. Reject empty/unsupported/corrupt content with useful job errors.
- Staged ingestion states: `queued → running → indexing → completed | failed | canceled`.
- Document re-ingestion atomically removes old vectors/chunks to prevent stale citations.
- Per-organization Qdrant filters on every retrieval; automated tests prove no cross-tenant retrieval.
- Deletion removes DB chunks, vectors, and stored source files consistently.

### 8.4 Integrations

- **API keys:** scoped, hashed, one-time reveal, server-side only, rotatable, revocable.
- **Widget:** key rotation, allowed-origin policy, visitor session expiry, public/private message rules.
- **Email:** OAuth token encryption/rotation, idempotent message ingestion, thread mapping, disconnect cleanup.
- **Webhooks:** event catalog/schema versions, SSRF controls, signatures, delivery retries, attempt history, replay.
- **Stripe:** validate signature against raw body, idempotent event handling, reconcile subscriptions, never let unverified request bodies modify plan state.

### 8.5 Billing and Usage

- Plans and quota units defined with explicit owner and reset rules. Limits enforced atomically.
- Append-only usage events as billing evidence; monthly rollups are rebuildable projections.
- Subscription state comes from verified billing-provider events, not company-editable fields.
- Quota exhaustion produces predictable API/UI behavior with no partial writes.

---

## 9. Frontend Architecture

### 9.1 Stack and Structure

Keep TanStack Start, file-based routing, React Query, TypeScript, shadcn/Radix component system.

Three distinct route groups with separate layouts and access rules:

| Group | Path prefix | Access |
|-------|-------------|--------|
| Public site | `_public` | No auth |
| Developer portal | `_app` | Verified company membership |
| Platform admin | `platform-admin` | Verified platform-admin identity |

### 9.2 Developer Portal

The `_app` group is the developer portal. Its visual baseline (sidebar/topbar, card/table patterns, badges, charts) is established and must be preserved for new screens.

Consolidate the duplicate component structure: pick `src/dashboards/developer/components/` as the canonical location for developer portal components and remove the parallel `src/components/` versions. Apply the same to `admin` and `public`.

Ticket and customer views remain in the portal only where they serve API debugging and integration use cases, not as the default product identity.

### 9.3 Auth and Session

- Use the secure human-session approach consistently. Do not trust browser-stored role or company claims.
- Route-level auth/loading/forbidden states, with backend authorization remaining authoritative.
- Platform-admin routes require their own guard and must display a persistent privileged-context label.
- Generate or validate API types against the OpenAPI contract. Centralize query keys, loading/empty/error states, mutation invalidation, and retry policy.

### 9.4 Quality

- Replace all static indicators with verified data, or remove them. Dashboard metrics must have definitions and empty/error behavior.
- Establish formatting and lint policy for maintained code; track the bundle-size budget.
- Accessible keyboard navigation, labels, focus management, contrast, reduced-motion support, and responsive layouts for all three surfaces.

---

## 10. Reliability, Observability, and Operations

### 10.1 Health and Service Operation

- `/health/live` — process is alive.
- `/health/ready` — required dependencies and migrations are usable. A dependency outage must surface as not-ready, not healthy.
- Graceful shutdown, database pool limits, worker concurrency limits, queue drain behavior.
- Validate production settings at startup; fail fast on missing/weak secrets or missing Qdrant URL.

### 10.2 Logging, Metrics, and Alerting

- Structured logs: request ID, actor ID (safe), organization ID, route, status, latency, run/task IDs. Never include auth tokens or full ticket bodies.
- Metrics: request latency/error by route, DB pool wait, queue depth/age/failures, AI provider latency/error/cost, graph node failure rate, RAG latency, ingestion state, webhook delivery rate, WebSocket health.
- Trace: request → DB transaction → outbox → worker → model provider → persisted result, using correlation/trace IDs.
- Alerts: elevated 5xx, queue backlog, repeated provider failures, migration/readiness issues, backup failure, storage capacity, webhook/email failures.
- Define SLOs and runbooks for degraded AI, database, Redis, Qdrant, email, and billing behavior.

### 10.3 AI-Specific Observability

For every AI run, record: node latency, LLM latency, token usage, cost, retrieval latency, validation retry count, proposal acceptance/rejection, failure type, and escalation outcome.

Maintain a redacted evaluation dataset covering: normal questions, missing information, angry customers, unsupported claims, malicious prompt injection, cross-tenant retrieval attempts, and escalation cases.

Evaluate: classification quality, retrieval relevance, groundedness, citation correctness, safety, cost, and latency. Quality gates must pass before changing prompts or models.

### 10.4 Backups and Data Lifecycle

- Automated encrypted PostgreSQL backups with retention schedule, point-in-time recovery, and periodic restore drills.
- Qdrant is reconstructible from canonical knowledge documents and chunks; PostgreSQL is authoritative for document and citation metadata.
- Define: customer export/deletion, legal retention, log retention, AI provider data handling, and integration token deletion.

---

## 11. Testing and Quality Gates

### 11.1 Test Layers

1. **Unit:** domain rules, tenant policy, ticket transition rules, quota calculations, AI policy evaluator, citation validation, webhook signing, idempotency logic.
2. **Repository/integration:** Postgres migrations and scoped query behavior; Redis queue lifecycle; Qdrant organization filters; object storage upload/delete.
3. **API contract:** authentication, roles, organization isolation, pagination, errors, API key scopes, widget credentials, webhook signatures, rate limits.
4. **Graph tests:** deterministic fake provider; every routing outcome; partial failures; malformed model outputs; validation retry/exhaustion; stale ticket; cancellation; checkpoint resume; cost/deadline behavior.
5. **End-to-end:** signup → invite → ticket intake/reply → knowledge upload/ingest/search → AI proposal → approval/rejection → execution → audit/realtime update.
6. **Security regression:** cross-tenant denial for every resource class and role boundary.

### 11.2 CI Release Gates

- Formatting and lint pass for maintained code.
- TypeScript and Python static/type checks pass.
- Backend tests pass against PostgreSQL (not SQLite only), with external provider calls mocked.
- Alembic upgrade from blank and previous supported versions succeeds.
- Tenant isolation/security regression suite passes.
- Frontend production build succeeds within bundle budget.
- Dependency/security scan has no unresolved critical/high issues.
- Container images build reproducibly and pass startup/readiness smoke checks.

---

## 12. Phased Delivery

### Phase 1 — Public Website and Secure Developer Onboarding

**Audience:** Public visitors, companies considering RelayAI.

**Outcome:** A developer understands RelayAI, reads truthful documentation, and creates a company account.

**Work:**
- Public site: landing, pricing, docs, quickstart, API reference, navigation, footer.
- Connect signup/login to real backend endpoints; password recovery is real, not faked.
- Document only actual API operations, schemas, scopes, pricing, and quotas. Mark planned features clearly.
- Remove the dev token path from production; establish a trusted human session on signup.
- Company membership and invitation acceptance ready for Phase 2.

**Exit criteria:**
- Visitor can register a company owner and sign in without a dev token.
- Public routes work without the authenticated shell; company routes require an active membership.
- Auth failures, validation errors, loading, password reset, and account creation states are truthful and accessible.
- Public API docs match live API behavior and distinguish available from planned.
- Design is responsive, keyboard-accessible, and consistent.

### Phase 2 — Developer Portal, Knowledge Bases, and API Product

**Audience:** Company owners/developers and their machine API clients.

**Outcome:** A company integrates RelayAI into its backend, manages knowledge, and inspects reliable usage and activity.

**Work:**
- Developer portal: API-key management (scoped, hashed, one-time reveal, rotatable/revocable), knowledge UI, usage views, team/settings, integration controls.
- Stabilize the public API contract: OpenAPI schema, scopes, error format, pagination, idempotency, request IDs, rate limits, plan limits.
- Durable, per-request telemetry attributed to verified company and API key.
- Enforce company filters in all SQL, object storage, vector, and queue paths. Test company A/B denial.
- Knowledge workflow: safe upload validation, durable private object storage, ingestion status/retry, versioning, search/citations, replacement/deletion, Qdrant Server (no local fallback in production).
- Refactored LangGraph: parallel analysis/history/knowledge, proposal-only graph (no mutations in graph nodes), deterministic policy, typed proposals, citation/safety validation with one repair, durable run/checkpoint lifecycle.
- Separate authorized command service for execution.
- Outbox-based notifications; commands are idempotent.
- High-impact automation disabled by default.

**Exit criteria:**
- Company developer creates a scoped key, makes a documented backend request, inspects safe activity, sees attributed usage.
- Company A cannot access company B's keys, resources, logs, usage, documents, vectors, or jobs.
- Knowledge upload/ingest/search/retry/delete is durable and company-isolated; no stale vectors remain after deletion.
- AI creates only validated, evidence-linked, organization-scoped proposals. The graph cannot mutate tickets or publish external events.
- Commands recheck identity, policy, ticket version, and idempotency before execution. Audit and outbox events commit with state changes.

### Phase 3 — Platform Admin Control Plane

**Audience:** RelayAI platform owner and explicitly provisioned operators.

**Outcome:** The operator manages API customer companies and operates the service without reusing a customer account.

**Work:**
- Separate platform-admin identity/bootstrap, protected route group and API router, MFA, session policy.
- Company lifecycle: active/suspended/restored states, audited transitions with required reason.
- Company directory: status, signup date, plan, usage, request health, key metadata, knowledge counts, integration health.
- Authoritative plan/entitlement catalog; audited company assignment/override workflow.
- Emergency API-key revocation without exposing key values.
- Platform-wide usage, API health, queue/integration status, dependency readiness.
- Append-only platform audit trail: actor, permission, target, reason, before/after summary, result, timestamp, correlation ID.
- Support investigation defaults to metadata-only. Tenant-content access (if ever approved) is explicit, read-only, time-limited, revocable, and fully audited. No silent impersonation.

**Exit criteria:**
- Only a separately provisioned platform operator with MFA can use platform-admin routes.
- Customer users and API keys cannot enumerate companies or invoke platform controls.
- Suspension, restoration, plan changes, key revocation, and any support access are authorized, effective, idempotent, and audited.
- Entitlements are enforced by the same service policy used by customer API calls.
- Platform metrics have definitions, source data, time windows, and empty/error behavior.

### Cross-Phase Requirements (apply to all phases)

| Requirement | Detail |
|-------------|--------|
| Security | Default-deny auth, persisted human membership, API-key scopes, distinct platform identity, tenant-isolation tests, secure sessions, MFA for platform admins, secret redaction, safe uploads |
| Data | PostgreSQL is the production source of truth. Reviewed forward-only Alembic migrations. Explicit development seeds only. No shared production default tenant. |
| Runtime | Reproducible images, documented env templates, production settings that fail fast, migration deployment step, readiness/liveness checks, graceful shutdown |
| Knowledge | Qdrant Server and private object storage in deployed environments. Local adapters are development-only. Customer deletion removes DB chunks, vectors, and stored files. |
| AI | LangGraph state is serializable and versioned, contains no ORM session or secrets. Context, retries, deadlines, tokens, and cost are bounded. Graph/prompt/model versions tracked. |
| Events | Transactional outbox for committed webhook/realtime notifications. Consumers are idempotent. Delivery failures are visible. |
| Observability | Structured logs and metrics use safe company context; logs exclude tokens, key material, and unrestricted customer content. Alerts, SLOs, and operator runbooks defined. |
| Quality | API contracts, DB migrations on PostgreSQL, role and tenant boundaries, knowledge isolation, UI accessibility, production builds, and release rollback verified before shipping. |

---

## 13. Definition of Production Ready

Do not call the application production ready until all of the following are true:

- A fresh checkout builds and starts with documented, secure defaults.
- Production settings are validated at startup; no dev secret, demo token route, sample data, or shared default tenant is available.
- Authenticated access is mandatory for company and platform-admin data, proven by automated role and cross-tenant tests.
- Database migrations, backups, restores, object storage, vector indexing, and data deletion are tested.
- Customer API, knowledge ingestion, and integration operations are durable, idempotent, auditable, and recoverable after retries or restarts.
- The refactored LangGraph flow creates only validated, company-scoped proposals; the graph contains no state-changing operations; execution is separate, authorized, and policy/approval gated.
- Model/RAG quality and safety are measured against maintained evaluation sets; cost and latency are bounded.
- Public-site, developer-portal, and platform-admin flows are accessible, typed against the API, free of fake state, and show understandable failure states.
- CI gates, logs, metrics, tracing, alerts, runbooks, security response, and rollback procedures are active.
- Product terms, privacy/retention policy, API docs, and support ownership match the features actually shipped.

---

## 14. Immediate Next Actions

1. **Refactor the AI graph** — move `persist_ai_run` and `notify_frontend` out of graph nodes; implement parallel analysis/history/knowledge fanout; add typed proposal schemas; implement the deterministic policy evaluator; build the separate command service. This is the highest-risk open item.

2. **Close auth and tenant isolation gaps** — route-by-route authorization review; write automated cross-tenant denial tests for every resource class before onboarding external data.

3. **Fix Qdrant production config** — make `QDRANT_URL` required at startup in non-development environments; remove the local `QDRANT_PATH` fallback from production paths.

4. **Consolidate frontend component structure** — pick `src/dashboards/*/components/` as canonical; remove the parallel `src/components/` tree; fix the duplicate exports before Phase 2 ships more screens.

5. **Publish the API contract** — finalize OpenAPI schema, key scopes, usage units, privacy/retention behavior, and documented endpoints for Phase 2.

6. **Verify deployment from a fresh checkout** — confirm Dockerfiles, Compose env requirements, migration lifecycle, readiness checks, and production config all work before launch.
