# RelayAI Support: Full Application Refactoring and Production Plan

**Document status:** Proposed implementation plan  
**Baseline reviewed:** 2026-11-04  
**Product assumption:** This plan takes the application that exists in the repository as its product direction: a multi-tenant customer support operations platform with an AI support copilot. It does not redefine the product as a standalone knowledge API. If that product change is intended, approve it as a separate product decision before implementation.

## 1. Executive summary

The repository already contains a broad support application: ticket and customer workflows, a knowledge base, an AI ticket graph, email and widget intake, team invitations, API keys, webhooks, billing limits, usage tracking, and a React dashboard. It is a feature-rich prototype, not yet a dependable production service. The largest blockers are unsafe authentication and tenant boundaries, unclear runtime and migration setup, mixed AI reasoning and side effects, inconsistent database and vector-store deployment, and insufficiently verified behavior.

Refactor it as a **modular monolith** first. Keep FastAPI, SQLAlchemy, TanStack Start, PostgreSQL, Redis/Celery, and Qdrant unless a measured requirement justifies replacing them. Establish secure organization-scoped access and reliable database changes before adding new features. Redesign the AI workflow as a proposal-producing, checkpointed graph. Keep all customer-visible or state-changing actions behind a separate policy-enforced command service.

The plan is complete when a new organization can securely onboard, receive and manage tickets, use supported AI suggestions grounded in its own knowledge, approve and execute safe actions, and operate the service with tested migrations, backups, monitoring, and a reproducible deployment.

## 2. Product scope and outcomes

### 2.1 Product statement

RelayAI Support helps a support team receive customer issues, manage tickets and customer history, use its knowledge base to draft grounded replies, and monitor its support operation. AI proposes actions; organization policy and authorized people control whether those actions are executed.

### 2.2 Product capabilities to retain

- Organization and team account management with role-based access.
- Ticket intake, list/search/filter, assignment, replies, status transitions, tags, timeline, and audit history.
- Customer profiles and ticket history.
- Knowledge document upload, ingestion, source management, search, and citations.
- AI classification, sentiment/urgency signals, grounded response drafts, internal notes, and escalation suggestions.
- Human review, approval, rejection, and execution of allowed AI proposals.
- Optional customer widget, email integrations, API keys, outgoing webhooks, and live updates.
- Usage metering, plan limits, and billing integration.

### 2.3 Out of scope until a separate product decision

- A general-purpose knowledge API or developer platform as the primary product.
- Direct access to customer databases, unrestricted connectors, or arbitrary model tool execution.
- Autonomous refunds, account changes, or other financial/security-sensitive actions.
- Breaking the backend into microservices before modular boundaries and service load require it.

### 2.4 Product success measures

Track real service outcomes rather than decorative dashboard counters:

- Time from ticket intake to first human or approved AI response.
- Ticket backlog and resolution time by status and priority.
- AI proposal acceptance, rejection, validation failure, and escalation rates.
- Citation coverage and groundedness evaluation results for AI drafts.
- Ingestion success, search quality, and document freshness.
- API error rate, queue delay, webhook delivery rate, and availability.
- Usage and plan-limit calculations that reconcile with the underlying event ledger.

Every displayed measure must have a documented definition, organization scope, source query, and empty-data behavior.

## 3. Current baseline and known risks

This section records observed code conditions to guide implementation; it is not a substitute for the security review in Phase 1.

### 3.1 Existing foundation

- FastAPI routers and service/repository modules cover most current product areas.
- SQLAlchemy models and a linear Alembic revision chain exist for organizations, tickets, knowledge, AI, usage, and integrations.
- The UI has working route files and typed API helpers for most dashboard workflows.
- Celery tasks exist for AI runs, ingestion, webhook delivery, email polling, and usage cleanup.
- The AI graph records steps, proposals, and notifications.

### 3.2 Verified local checks on 2026-11-04

- Frontend production build completed successfully; Vite warned that a client chunk exceeds 500 kB.
- `tsc --noEmit` completed successfully.
- ESLint reported 512 errors and 8 warnings, overwhelmingly formatting-rule violations.
- The app imports and an asynchronous `/widget.js` request returned HTTP 200.
- Backend tests and the synchronous `/health` request did not complete in the restricted runner. A minimal synchronous FastAPI handler stalled in the same runner, so this is inconclusive about normal deployment behavior. Re-run backend verification in a standard local or CI runner before release.
- Docker verification could not complete in the runner. The current Compose file also references a root `.env` and backend/frontend Dockerfiles that were absent from the reviewed workspace.

### 3.3 Risks to resolve before external users or customer data

1. **Authentication/authorization:** `/auth/token` signs caller-provided identity and role data. Numerous operational endpoints accept optional authentication. `resolve_org_id` falls back to a shared default organization. The AI tool invocation endpoint does not require an authenticated principal. These are release-blocking.
2. **Tenant isolation:** authorization is checked inconsistently at the endpoint level; some repository/service functions fetch resources by ID before applying organization checks. Scope should be part of database queries and enforced centrally.
3. **Graph safety:** the graph mixes model decisions with database writes and notifications; validation does not prevent a proposal from being created; `add_internal_note` routes through a customer-reply drafting prompt.
4. **Vector store mismatch:** runtime code opens local Qdrant storage while Compose also declares a Qdrant service. Local disk is not a shared multi-worker production vector service.
5. **Runtime/deployment:** Dockerfiles are missing from the reviewed tree; Compose depends on an absent root `.env`; schema migration/seed lifecycle is not defined for deployment.
6. **Database portability:** analytics uses SQLite `strftime`, but Compose specifies PostgreSQL.
7. **Operational behavior:** uploads are stored on local disk, rate limiting and WebSocket connection state are process-local in fallback mode, and queue delivery/failure states need stronger guarantees.
8. **Frontend quality:** auth state is stored in localStorage; there is no visible login/signup flow in the current route tree; static “4 agents active” text is not backed by system state; lint is noisy and the main bundle is large.

## 4. Target architecture

### 4.1 Architecture choice

Keep a modular monolith with clear boundaries. One API deployment and one worker deployment can use the same versioned application package. Modules communicate through application services and explicit events, not direct cross-module ORM access wherever practical.

```mermaid
flowchart LR
    Browser[Support dashboard] --> API[FastAPI application]
    Widget[Customer widget] --> API
    Client[Customer API client] --> API
    API --> Auth[Authentication and authorization]
    API --> AppSvc[Application services]
    AppSvc --> PG[(PostgreSQL)]
    AppSvc --> Redis[(Redis queue and cache)]
    AppSvc --> Obj[(Object storage)]
    AppSvc --> Qdrant[(Qdrant service)]
    Redis --> Worker[Background workers]
    Worker --> PG
    Worker --> Obj
    Worker --> Qdrant
    Worker --> Model[LLM and embedding provider]
    PG --> Outbox[Transactional outbox]
    Outbox --> Worker
    API --> WS[Authenticated WebSocket gateway]
```

### 4.2 Backend module boundaries

- `identity`: users, credentials, sessions/tokens, invitations, roles, organization membership.
- `organizations`: organization profile, plan, preferences, notification settings, integrations configuration.
- `tickets`: ticket, message, assignment, status policy, tags, customer link, timeline, SLA.
- `knowledge`: source, document, ingestion job, chunks, embeddings, retrieval and citation metadata.
- `ai`: run lifecycle, graph orchestration, prompts, evaluations, proposals, approvals, execution requests.
- `integrations`: email, widget, external ticket API, webhook endpoints/deliveries, Stripe webhook handling.
- `billing_usage`: usage events, rollups, quotas, plan policy, billing provider synchronization.
- `notifications_realtime`: notification inbox, outbox, WebSocket event delivery.
- `platform`: configuration, database, logging, metrics, health/readiness, rate limiting.

API routers validate transport input and call application services. Services enforce identity, organization scope, business policy, and transaction boundaries. Repositories own database query patterns. Do not put model prompts, direct SQL, or mutation rules in route handlers.

### 4.3 Data and infrastructure choices

- **PostgreSQL:** source of truth for application state, audit records, AI run metadata, approvals, usage events, and queue/outbox state.
- **Alembic:** single migration location and reviewed, forward-only production migration procedure. Run migrations as a deployment step, not implicitly on every API worker startup.
- **Redis:** broker/cache and, if needed, shared rate-limit counters. Do not make Redis the source of truth for durable business state.
- **Celery:** bounded asynchronous tasks with explicit retry rules, idempotency keys, dead-letter/failed-task review, and task timeouts.
- **Qdrant server:** configured through a required URL/API key setting. Do not silently fall back to per-process embedded storage in production.
- **Object storage:** S3-compatible private bucket for uploads, with generated object keys, signed access where needed, size/type controls, encryption, and retention policy. Local storage may remain a development adapter.
- **LLM provider:** behind an application interface with model, timeout, retry, token, cost, and data-retention policy recorded per run.
- **Events:** transactional outbox ensures DB state and emitted events cannot silently disagree. WebSockets and webhooks consume committed events.

### 4.4 API and error conventions

- Version public APIs (`/api/v1/...` or a documented equivalent) and provide a generated OpenAPI contract.
- Require authentication by default. Declare public routes explicitly (health, login/signup, invitation validation/acceptance, Stripe webhook, widget endpoints with widget credentials).
- Use one error envelope with stable `code`, human-safe `message`, optional field errors, and a request/correlation ID. Never return stack traces, provider payloads, or secrets.
- Return correct status codes and pagination/filter schemas. Use idempotency keys for create/execute operations that clients may retry.
- Maintain compatibility through a deprecation window when changing public API payloads.

## 5. LangGraph redesign

### 5.1 Goals and boundaries

The graph should **analyze a support request and produce a structured proposal**. It should not own a request-scoped SQLAlchemy session, send customer messages, resolve a ticket, trigger an external connector, or publish notifications directly. Those are application-service commands executed after policy and authorization checks.

The graph should be:

- Deterministic around policy decisions; an LLM can classify and draft but cannot define authorization.
- Resumable and observable with durable run state, bounded retries, deadlines, prompt/model versions, and node-level status.
- Tenant-scoped: all loaded ticket, customer, history, and retrieval context is authorized for the same organization.
- Evidence-aware: every proposed factual reply has citations to retrieved chunks or is rejected/escalated.
- Non-autonomous by default: “resolve” is a recommendation/action proposal; execution requires policy permission and, by default, a human approval.

### 5.2 New graph state contract

Use a serializable, versioned state. It may include identifiers and bounded data snapshots, but no ORM models, open database sessions, secrets, or unrestricted tool objects.

```text
run_id, organization_id, ticket_id, requested_by_user_id
input_snapshot: ticket fields and bounded recent conversation
classification: category, intent, confidence
signals: sentiment, urgency, repeat issue, SLA risk
evidence: retrieved chunk IDs, source IDs, scores, bounded excerpts
policy: deterministic risk, allowed proposal types, approval requirement and reasons
proposal: type, customer draft or internal note, citations, escalation summary
validation: groundedness, safety, schema result, issues
run metadata: prompt/model versions, token/cost totals, timestamps, node outcomes
```

Use Pydantic/TypedDict schemas at graph boundaries and validate all model output before it enters state. Persist large document text in the database/object store and refer to it by IDs; do not serialize unlimited context into checkpoints.

### 5.3 Proposed graph flow

```mermaid
flowchart TD
    START([Start: authorized run request]) --> INPUT[Validate request and create run]
    INPUT --> LOAD[Load ticket snapshot within organization]
    LOAD --> CHECK{Ticket eligible and AI enabled?}
    CHECK -->|No| STOP[Record rejected or skipped run]
    STOP --> FINISH[Commit run and publish outbox event]
    CHECK -->|Yes| PREP[Redact/minimize context and normalize conversation]
    PREP --> FANOUT[Parallel evidence gathering]
    FANOUT --> CLASSIFY[Classify intent/category]
    FANOUT --> SIGNALS[Analyze sentiment, urgency and SLA signals]
    FANOUT --> HISTORY[Read bounded customer history]
    FANOUT --> RETRIEVE[Retrieve organization-scoped knowledge]
    CLASSIFY --> MERGE[Merge validated results]
    SIGNALS --> MERGE
    HISTORY --> MERGE
    RETRIEVE --> MERGE
    MERGE --> POLICY[Apply deterministic organization policy]
    POLICY --> ROUTE{Choose proposal path}
    ROUTE -->|Answer candidate| ANSWER[Draft grounded customer reply]
    ROUTE -->|Missing information| QUESTION[Draft clarifying question]
    ROUTE -->|Internal handoff| NOTE[Draft internal note]
    ROUTE -->|Escalation| ESC[Prepare escalation summary]
    ROUTE -->|No action| NOOP[Record no-action rationale]
    ANSWER --> VALIDATE[Validate schema, evidence, safety and citations]
    QUESTION --> VALIDATE
    NOTE --> VALIDATE
    ESC --> VALIDATE
    VALIDATE --> VALID{Valid and supported?}
    VALID -->|No, first attempt| REVISE[Revise once with validation feedback]
    REVISE --> VALIDATE
    VALID -->|No, retry exhausted| REVIEW[Return safe failure or escalation proposal]
    VALID -->|Yes| PROPOSAL[Build typed proposal]
    PROPOSAL --> APPROVAL[Evaluate deterministic approval policy]
    NOOP --> SAVE
    REVIEW --> SAVE
    APPROVAL --> SAVE[Persist proposal, evidence and final run state]
    SAVE --> FINISH
    FINISH --> END([End])
```

The diagram describes orchestration, not the execution path. Proposal execution is intentionally separate:

```mermaid
flowchart LR
    Proposal[Persisted proposal] --> Decision{Policy and approval state}
    Decision -->|Needs approval| Human[Authorized reviewer]
    Human -->|Approve| Command[Idempotent action command]
    Human -->|Reject| Audit[Record decision and audit]
    Decision -->|Policy allows auto action| Command
    Decision -->|Denied or expired| Audit
    Command --> Recheck[Recheck organization, ticket version and policy]
    Recheck --> Execute[Apply ticket/message command]
    Execute --> Commit[Commit state, audit and outbox event]
    Commit --> Notify[Deliver realtime/webhook notification]
```

### 5.4 Node responsibilities

1. **Validate request and create run:** accept a run ID/idempotency key; confirm caller permission and ticket organization; create a queued run with model/prompt policy snapshot.
2. **Load ticket snapshot:** query via organization-scoped repository methods; use a bounded recent-message window and stable ticket version.
3. **Eligibility check:** check ticket state, organization AI setting, plan quota, consent/data policy, and whether another active run already exists.
4. **Prepare context:** redact configured sensitive fields, remove untrusted instruction-like content from being treated as policy, normalize message ordering, and enforce token budgets.
5. **Parallel evidence gathering:** classification, sentiment/urgency, customer history, and RAG retrieval can run concurrently after input preparation. Each node returns a validated result, not a database session.
6. **Merge:** combine outputs and mark missing/failed evidence. Partial failure must be explicit; it must not silently become “no evidence.”
7. **Deterministic policy:** calculate risk, allowed action types, approval reason, confidence threshold, forbidden actions, and whether auto-resolution is enabled. This is regular code, not an LLM decision.
8. **Typed proposal branch:** separate customer reply, clarification, internal note, escalation, and no-action schemas/prompts. An internal note can never use a customer-facing prompt.
9. **Validate:** check output schema, supported claims, citation existence/tenant ownership, prohibited data, tone, and policy. Retry drafting at most once. If still invalid, save an escalation or safe failure without an executable proposal.
10. **Build proposal and approval decision:** persist proposed action with immutable evidence and policy reasons. No state-changing operation occurs in the graph.
11. **Persist final state and outbox event:** atomically save status, node results, proposal and an event for notification. An outbox worker publishes only after commit.

### 5.5 Graph lifecycle, retries and checkpoints

- Run status: `queued → running → proposed | no_action | needs_review | failed | canceled`.
- Node status: `pending | running | succeeded | retrying | skipped | failed`.
- Retry transient provider/network errors with capped exponential backoff and jitter. Do not retry schema/policy denials without changed inputs.
- Store LangGraph checkpoints keyed by run ID and graph version in a durable supported checkpointer. Include checkpoint migrations/retention in the ops plan.
- Put a hard deadline and token/cost ceiling on every run. Cancellation must stop remaining model calls where supported.
- Use optimistic ticket/run versions. If the ticket materially changes while the graph runs, mark the proposal stale and require rerun/review.
- Record prompts by immutable version or hash and record model/provider identifiers. Never log API keys or full sensitive content by default.

### 5.6 AI execution and evaluation

- Build an evaluation set from consented, redacted examples covering policy questions, missing context, angry customers, repetitive issues, no evidence, malicious prompt injection, and cross-tenant retrieval attempts.
- Measure classification quality, retrieval recall/precision, citation correctness, unsupported claims, safety failures, latency, token use, and reviewer acceptance.
- Require quality gates before changing prompts/models. Run shadow evaluations on new graph versions before enabling them for users.
- Keep auto actions disabled by default until risk-specific quality thresholds, audit visibility, rollback, and explicit organization opt-in exist.

## 6. Security, identity, and tenant isolation

This is the first implementation priority because all other capabilities depend on it.

### 6.1 Authentication

- Remove `/auth/token` from production routing. If development token creation is retained, make it available only in an explicitly enabled local/test mode and reject it in production startup.
- Implement signup/login and invitation acceptance with validated email, suitable password length/strength, rate limits, generic failure messages, and account recovery policy.
- Use short-lived signed access tokens and rotating refresh sessions, or a secure server-side session design. Add revocation/logout and key rotation behavior.
- Keep production signing secrets mandatory. Startup must fail on missing/weak secrets rather than creating dummy production configuration.
- Avoid browser localStorage for long-lived bearer tokens. Prefer secure, HttpOnly, SameSite cookies for the first-party dashboard, with CSRF protection where required. Keep API keys exclusively in server-side integrations or user-controlled client code as appropriate.

### 6.2 Authorization and tenant isolation

- Define roles and permissions centrally (e.g. owner/admin, manager, agent, read-only) and check them in application services.
- Require auth on all staff routes by default. Use a small explicit allowlist for public routes and credential-specific widget/API/webhook/Stripe routes.
- Resolve organization membership from a verified user membership record. Never accept `organization_id` or role as trusted input from an unverified caller.
- Remove the default organization fallback from production request paths. Missing identity/scope is a 401/403, never an implicit shared tenant.
- Every resource query includes `organization_id` in its predicate. Enforce this in repositories and consider PostgreSQL row-level security as defense in depth.
- Ensure nested resources (messages, chunks, AI runs/actions, webhook deliveries, integrations) are scoped through their parent record.
- Establish explicit service credentials/scopes for API keys; hash keys at rest, show secrets once, support rotation/revocation/expiry, and enforce scopes consistently.
- Review WebSocket authentication and authorization before accepting a connection or subscribing to ticket/run channels.

### 6.3 Threat controls

- Rate limit by authenticated user/org and IP on authentication endpoints; make limits shared across API workers.
- Add request body/upload size limits, file type/content verification, malware scanning policy, and private object access.
- Validate webhook destinations and block private/link-local IPs and redirect-based SSRF; sign payloads, rotate secrets, and set timeouts.
- Protect OAuth flows with cryptographically random, expiring, single-use state and validate redirect URIs.
- Set CSP, secure headers, strict CORS origins, CSRF controls, and dependency vulnerability scanning.
- Redact credentials, OAuth tokens, customer PII, and provider responses from logs and error payloads.
- Define secret management, rotation, data retention, deletion, backup encryption, and incident-response procedures.

### 6.4 Security acceptance criteria

- Anonymous users cannot read or mutate staff tickets, customers, knowledge, settings, AI runs, approvals, usage, invitations, or integrations.
- A valid user in organization A cannot access organization B data by changing IDs, filters, WebSocket channel names, or nested identifiers.
- No public endpoint can mint another user's identity/role or execute internal tools.
- API keys only access routes and scopes explicitly assigned to the key; revoked/expired keys stop working immediately.
- Automated negative tests cover every resource class and role boundary.

## 7. Data model and migration plan

### 7.1 Domain invariants

- Organization owns users/memberships, customers, tickets, knowledge, integrations, usage, API keys, webhooks, and billing state.
- Ticket transitions are validated by one domain policy and produce an audit event in the same transaction.
- Ticket messages distinguish public replies from internal notes at the schema and permission levels.
- AI proposals reference a single run, ticket, organization, evidence set, and policy snapshot.
- An action can be executed at most once; approval and execution events are immutable and auditable.
- Usage is recorded as append-only events, with rollups as rebuildable projections.

### 7.2 Schema work

- Audit all current ORM and migration columns, indexes, foreign keys, nullable legacy values, and `ondelete` behavior against actual use.
- Add or normalize organization membership, sessions/refresh tokens, file metadata, ticket version, idempotency records, AI proposal schema/version, outbox events, and webhook attempt metadata.
- Add compound indexes beginning with `organization_id` for high-volume tenant-scoped query paths.
- Store timestamps in UTC consistently; document timezone conversion at API/UI boundaries.
- Normalize enum values and use check constraints where safe; preserve forward/backward migration compatibility.
- Do not store secret values in generic JSON integration config without encryption and typed validation.

### 7.3 Migration discipline

- Keep one migration tree. Confirm the existing `backend/app/db/migrations` chain is the only active source and remove/archive unused empty trees only after verifying release tooling.
- Test migrations from an empty PostgreSQL database and from a representative previous schema snapshot.
- Review generated migration SQL, locks, default values, backfill cost, and rollback/forward-fix plan.
- Use expand/contract migrations for columns used by live code. Never rely on `create_all` as production schema migration.
- Add migration checks to CI and deploy migrations as a release job before new application workers start.
- Seed only explicit development/test fixtures. Production organization/account creation uses onboarding flows, not a shared default tenant.

## 8. Application domains and implementation scope

### 8.1 Identity and onboarding

- Public product entry, login, signup, email verification/recovery policy, invitation accept, and organization setup.
- First organization owner can configure team, preferences, knowledge source, and API credentials.
- Onboarding has explicit states and can resume; no secret/default user IDs embedded in the frontend.
- Session expiry, logout, access denial, and organization switching have clear UI behavior.

### 8.2 Tickets and customers

- Preserve current ticket endpoints while consolidating logic into ticket application services.
- Define allowed transitions and required side effects for open, in-progress, waiting-on-customer, resolved, and closed states.
- Record actor and source for each transition; use explicit actor identity for service/API/widget/email inputs.
- Validate assignee belongs to the same organization; enforce customer and tag scope.
- Add pagination, stable sorting, query limits, and search strategy appropriate to Postgres.
- Make message visibility rules explicit; internal messages must never appear in customer APIs, widgets, email replies, or AI context intended for customers unless explicitly permitted.
- Define SLA calendars, business hours, and breach calculations before marketing SLA analytics.

### 8.3 Knowledge and retrieval

- Enforce upload limits and allowed formats; extract text safely; reject empty/unsupported/corrupt content with useful job errors.
- Persist object metadata and checksums; use staged ingestion with queued/running/indexing/completed/failed/canceled states.
- Version document content and embeddings. Re-ingestion atomically removes or supersedes old vectors/chunks to prevent stale citations.
- Add explicit per-organization Qdrant filters and tests proving no cross-tenant retrieval.
- Store chunk IDs and source metadata needed to render citations back to a document/page/section.
- Add deletion and retention behavior that removes DB chunks, vectors, and stored source files consistently.
- Add retrieval evaluations before changing chunk sizes, embedding model, filters, or score thresholds.

### 8.4 Integrations

- **Widget:** key rotation, allowed-origin policy, visitor session expiry, spam protection, customer consent, attachment policy, and public/private message rules.
- **Email:** OAuth state, token encryption/key rotation, refresh failure handling, idempotent message ingestion, thread mapping, reply headers, bounce/error tracking, disconnect cleanup, and configurable polling limits.
- **Webhooks:** event catalog/schema versions, SSRF controls, signatures, delivery retries/backoff, attempt history, replay, disable-on-policy, and operator visibility.
- **External API:** document API key scopes, idempotency, pagination, rate limits, tenant checks, versioning, and customer-facing API docs. Keep its first release focused on supported support workflows.
- **Stripe:** validate signature against raw body, make event handling idempotent, reconcile subscriptions, and handle duplicate/out-of-order events. Never let unverified request bodies modify plan state.

### 8.5 Billing and usage

- Define plans and quota units with explicit owner and reset rules; enforce limits atomically under concurrent requests.
- Keep append-only usage events as billing evidence and produce monthly rollups from events.
- Define what counts as an AI run, token, ticket, API request, stored document, and overage.
- Handle quota exhaustion with predictable API/UI behavior and no partial writes.
- Do not treat editable workspace plan fields as proof of payment. Subscription state comes from verified billing-provider events/reconciliation.

## 9. Frontend refactoring plan

- Keep TanStack Start, file-based routing, React Query, and existing component system. Preserve working ticket/knowledge/settings views while replacing insecure behavior.
- Build route groups for public pages, authenticated staff app, invitation acceptance, and customer widget integration/admin settings.
- Add login/signup/onboarding and enforce route-level auth/loading/forbidden states. Backend authorization remains authoritative.
- Replace token/user/org localStorage coupling with the chosen session approach; remove `VITE_CURRENT_USER_TOKEN` as a production auth mechanism.
- Generate or validate API types against OpenAPI to prevent backend/frontend contract drift.
- Centralize query keys, loading/empty/error states, mutation invalidation, request correlation IDs, and retry policy.
- Handle WebSocket reconnect/backoff with authentication, organization/ticket authorization, event schema validation, and a polling fallback for missed events.
- Replace static agent counts/status with real backend presence/health data or remove the claim.
- Establish Prettier as a single formatting source; fix lint errors in maintained application code. Keep generated UI code under an explicit lint policy instead of suppressing whole-project errors.
- Split charts and large route bundles with dynamic imports. Set an agreed bundle-size budget and review it in CI.
- Ensure accessible keyboard navigation, labels, focus management, color contrast, screen-reader status, and responsive ticket workflows.

## 10. Reliability, observability, and operations

### 10.1 Health and service operation

- Separate `/health/live` (process is alive) from `/health/ready` (required dependencies and migrations are usable). A dependency outage should not be hidden as healthy readiness.
- Add graceful shutdown, database pool limits, worker concurrency limits, queue drain behavior, and deployment rollbacks.
- Store environment-specific configuration in documented settings. Validate production settings at startup; do not silently substitute dummy settings.
- Provide a reproducible Dockerfile for each deployed image, pinned base images, lockfile-driven dependency installs, and non-root runtime users.
- Define local development Compose, CI Compose, and production deployment separately. Do not use default passwords or dev secrets in a deployable profile.

### 10.2 Logging, metrics, and alerting

- Structured logs include request ID, actor ID (when safe), organization ID, route, status, latency, and run/task identifiers; never include auth tokens or full ticket bodies.
- Metrics: request latency/error by route, DB pool wait, queue depth/age/failures, AI provider latency/error/cost, graph node failure, RAG latency, ingestion state, webhook delivery, and WebSocket connection health.
- Trace request → DB transaction → outbox → worker → model provider → persisted result using correlation/trace IDs.
- Alerts cover elevated 5xx, queue backlog, repeated provider failures, migrations/readiness, backup failure, storage capacity, and webhook/email failures.
- Establish service-level objectives and runbooks for degraded AI, database, Redis, Qdrant, email, and billing behavior.

### 10.3 Backups and data lifecycle

- Automated encrypted PostgreSQL backups, retention schedule, point-in-time recovery, and periodic restore drills.
- Document recovery objectives (RPO/RTO) and who can initiate restoration.
- Back up or reconstruct Qdrant from canonical knowledge documents/chunks; PostgreSQL remains authoritative for document and citation metadata.
- Define customer export/deletion, legal retention, log retention, AI provider data handling, and integration token deletion.

## 11. Testing and quality gates

### 11.1 Test layers

1. **Unit:** domain rules, serializers, tenant policy, transition rules, quota calculations, AI policy, citation checks, webhook signing, and idempotency logic.
2. **Repository/integration:** Postgres migrations and scoped query behavior; Redis queue lifecycle; Qdrant organization filters; object storage upload/delete.
3. **API contract:** authentication, roles, organization isolation, pagination, errors, API key scopes, widget credentials, webhook signatures, and rate limits.
4. **Graph tests:** deterministic fake model/provider; every routing outcome; partial failures; malformed model outputs; validation retry/exhaustion; stale ticket; cancellation; checkpoint resume; cost/deadline behavior.
5. **End-to-end:** signup → invite/team → ticket intake/reply → knowledge upload/ingest/search → AI proposal → approval/rejection → execution → audit/realtime update.
6. **Load/recovery:** concurrent ticket writes/quotas, queue backlog, provider timeouts, DB restart, duplicate webhook/Stripe events, worker restart, and backup restore.
7. **Frontend:** route auth, critical forms, API errors, ticket transitions, internal-note visibility, approval flow, keyboard accessibility, and responsive layout.

### 11.2 CI release gates

- Formatting and lint pass for maintained code.
- TypeScript and Python static/type checks pass at agreed strictness.
- Backend tests pass against PostgreSQL (not only SQLite), with external provider calls mocked.
- Alembic upgrade from blank and previous supported versions succeeds.
- Tenant isolation/security regression suite passes.
- Frontend production build succeeds within bundle budget.
- Dependency/license/security scan has no unresolved critical/high issue without a recorded exception.
- Container image builds reproducibly and passes startup/readiness smoke checks.
- Release notes and migration/rollback plan reviewed for each release.

## 12. Phased delivery plan

Phases are ordered by dependency and release risk. Each phase should be a reviewable set of PRs with database migration notes, updated docs, and acceptance evidence. Do not combine unrelated large rewrites in one change.

### Phase 0 — Confirm product and baseline

**Work**

- Confirm support operations as the product direction and declare the V1 knowledge API plan obsolete or move it to an explicitly future proposal.
- Record supported deployment target, initial regions, data/privacy requirements, expected tenants/traffic, plan model, AI auto-action policy, and integrations in an ADR.
- Re-run frontend build/typecheck/lint and backend tests in an unrestricted developer/CI environment; record actual failures separately from sandbox limitations.
- Inventory all API routes, frontend screens, DB tables/migrations, secrets/config variables, external providers, and current test coverage.

**Exit criteria**

- Approved product scope and role/permission matrix.
- Reproducible baseline issue list with severity and owner.
- No development work depends on conflicting product plans.

### Phase 1 — Security and tenant boundary

**Work**

- Disable public dev-token issuance in production and add explicit environment guard/test.
- Establish verified identity, organization membership, role checks, and permission dependencies/application policies.
- Remove default-tenant fallbacks from non-test paths.
- Require authentication on staff routes; explicitly classify widget, auth, invitation, Stripe, and external API routes.
- Scope all resource queries and nested lookups by organization. Secure AI run, tool, approval, execution, and WebSocket paths.
- Add route-level negative tests and an organization A/B cross-tenant test matrix.

**Exit criteria**

- Anonymous staff-resource access is denied.
- Forged user/org/role tokens cannot be minted through an exposed route.
- Cross-tenant access tests pass for every resource family.
- No graph tool or execution endpoint is externally callable without the required identity and policy.

### Phase 2 — Configuration, local development, and deployable baseline

**Work**

- Add production-ready backend/frontend Dockerfiles, `.dockerignore`, documented env templates, and consistent Compose profiles.
- Use PostgreSQL, Redis, and Qdrant services exactly as configured by application settings; add readiness checks.
- Make required production settings fail fast; remove broad dummy-settings fallback from production behavior.
- Define migration and development seed commands; add health/readiness endpoints and graceful shutdown.
- Add startup smoke command and one documented local path from fresh checkout to usable app.

**Exit criteria**

- Fresh environment can build and start the stack from documented commands.
- Migrations apply to an empty Postgres DB and seed only development fixtures.
- API/frontend/worker health and readiness behave as documented.

### Phase 3 — Domain, schema, and service boundaries

**Work**

- Map existing ORM and route behavior to domain invariants; remove duplicate/dead route/service implementations where confirmed.
- Introduce consistent service/repository ownership for tickets, identity, knowledge, AI proposals, integrations, and usage.
- Add missing version/idempotency/outbox/session/proposal fields with expand/contract migrations.
- Normalize errors, pagination, UTC handling, audit actor metadata, and public API schemas.
- Fix PostgreSQL-incompatible queries and add query/index review for organization-scoped workloads.

**Exit criteria**

- Documented domain schema and state-transition matrix.
- No endpoint performs an unscoped resource lookup followed by optional authorization.
- Integration tests pass on Postgres and migration backfill is tested.

### Phase 4 — Reliable tickets, customers, and intake

**Work**

- Finish ticket status transition policy, message visibility, assignment validation, tags, search, SLA definitions, and audit history.
- Make ticket/message creation idempotent for widget, email, and public API where retries can duplicate input.
- Move file uploads to object storage adapter and add upload validation/retention.
- Ensure WebSocket notifications derive from committed outbox events, with a missed-event/polling fallback.

**Exit criteria**

- Core workflow works for authenticated staff and supported intake channels.
- Internal notes never leak through public/customer views or email replies.
- Duplicate requests and worker retries do not create duplicate tickets/messages.

### Phase 5 — LangGraph redesign and safe AI proposal lifecycle

**Work**

- Version and implement the serializable graph state contract.
- Separate graph nodes into pure model/evidence operations and application persistence boundaries.
- Add parallel classification/signal/history/retrieval after scoped input preparation.
- Separate customer reply, clarifying question, internal note, escalation, and no-action outputs.
- Add deterministic policy evaluator, typed proposals, citation/grounding/safety validator, one bounded repair attempt, and safe failure route.
- Add durable checkpointing, cancellation, timeouts, cost limits, per-node trace/metrics, and ticket-version staleness handling.
- Move all mutations to an authenticated idempotent command service; require approval according to organization policy and action risk.
- Add evaluation corpus and block automatic execution until policy-specific gates are met.

**Exit criteria**

- Graph never commits ticket changes, sends customer messages, or publishes external effects.
- Invalid/unsupported output cannot become executable.
- Every proposal includes immutable run/evidence/policy provenance.
- Graph branch, retry, resume, failure, stale-input, approval, and execution tests pass.

### Phase 6 — Production knowledge pipeline and retrieval quality

**Work**

- Connect to Qdrant service via validated configuration; remove implicit local production path.
- Add document versioning, safe extraction, deduplication, chunk cleanup, retry/replay, and object-store lifecycle.
- Enforce organization filters in both Qdrant and DB and test isolation.
- Add source-level citations, retrieval evaluation, thresholds, and deletion semantics.

**Exit criteria**

- Ingestion is durable and recoverable across worker restart.
- Search returns only authorized organization content and citations resolve to current source documents.
- Failed/deleted/re-ingested documents do not leave stale or visible vectors.

### Phase 7 — Integrations hardening

**Work**

- Harden widget origins/sessions, email OAuth/token lifecycle, webhook destination/signature/retry/replay, API keys/scopes, and Stripe event idempotency.
- Add external integration contract tests with provider HTTP calls mocked, plus a controlled sandbox credential smoke process.
- Build operator views for failed email polls/webhook deliveries/integration health.

**Exit criteria**

- Integration retries do not duplicate customer messages or billing effects.
- Tokens and webhook secrets are encrypted/rotatable and never returned after creation.
- SSRF, replay, invalid-signature, revoked-credential, and cross-tenant tests pass.

### Phase 8 — Frontend product completion and accessibility

**Work**

- Add public entry, auth, onboarding, session handling, and guarded staff routes.
- Complete ticket/customer/knowledge/AI approval workflows against documented APIs.
- Remove fake/static product indicators and define each dashboard metric.
- Generate/validate frontend API types from OpenAPI; fix lint and format baseline.
- Add code splitting, accessible interaction states, responsive layouts, and meaningful offline/API failure states.

**Exit criteria**

- A user can onboard and complete the core workflow without manually issuing a dev token.
- Every dashboard control maps to a real, authorized backend operation or is removed.
- No internal-only message/action is displayed to the customer widget.
- Critical UI tests and accessibility review pass.

### Phase 9 — Billing, usage, limits, and audit correctness

**Work**

- Define canonical usage events and event-to-rollup reconciliation.
- Enforce concurrency-safe quotas and handle limit exhaustion consistently.
- Reconcile Stripe subscription status and process signed/idempotent events.
- Ensure all sensitive admin, billing, AI approval/execution, integration, and API-key changes have attributable audit events.

**Exit criteria**

- Usage totals can be rebuilt from events and reconcile with plan entitlements.
- Duplicate/out-of-order Stripe events cannot corrupt plan state.
- No client-editable plan setting grants paid entitlements.

### Phase 10 — Production observability, resilience, and release process

**Work**

- Add structured logs, metrics, traces, alerting, operational dashboards, and runbooks.
- Configure worker retry/dead-letter workflows, queue limits, provider circuit-breakers, and backpressure.
- Add backup/restore drills, load tests, failover exercises, incident and privacy procedures.
- Pin dependencies/images, scan artifacts, add staged deployment/rollback, and validate production configuration.

**Exit criteria**

- Defined availability/latency/recovery objectives are measured.
- Restore drill meets agreed RPO/RTO.
- Failed provider, database, queue, and vector-service scenarios degrade safely and are observable.
- A staged release and rollback have been exercised.

### Phase 11 — Controlled launch and continuous improvement

**Work**

- Launch with internal users and selected pilot organizations; keep AI execution suggestion-only by default.
- Review support outcomes, AI evaluation, incident reports, cost, queue latency, tenant isolation alerts, and user feedback.
- Enable higher-risk automation only by explicit opt-in and only after measured gates and rollback controls are demonstrated.
- Publish stable API docs, privacy/data processing terms, support contacts, status/incident communication, and release notes.

**Exit criteria**

- Pilot acceptance criteria are met for at least one full operational cycle.
- No open critical/high security issue; medium risks have owners and mitigation dates.
- Support, on-call, backup, privacy, billing, and incident processes have named owners.

## 13. Definition of production ready

Do not call the application production ready until all of the following are true:

- A fresh checkout builds and starts using documented, secure defaults.
- Production settings are validated; no dev secret, demo token route, sample data, or shared default tenant is available.
- Authenticated access is mandatory for staff data and authorization is proven by automated cross-tenant tests.
- Database migrations, backups, restores, object storage, vector indexing, and data deletion are tested.
- Ticket and integration operations are durable, idempotent, auditable, and recoverable after retries or restarts.
- The redesigned AI graph creates only validated, scoped proposals; action execution is separate, authorized, and policy/approval gated.
- Model/RAG quality and safety are measured against maintained evaluation sets; cost and latency are bounded.
- Critical frontend flows are accessible, typed against the API, free of fake state, and show understandable failure states.
- CI gates, logs, metrics, tracing, alerts, runbooks, security response, and rollback procedures are active.
- Product terms, privacy/retention policy, API docs, and support ownership match the features actually shipped.

## 14. Delivery governance and risk management

- Create one tracked epic per phase and smaller vertical-slice issues per user-visible outcome.
- Each change includes: scope, data migration, security impact, failure behavior, tests, telemetry, and rollback notes.
- Require code review for auth, tenant filtering, migrations, AI policy, action execution, billing, and secret handling.
- Maintain architecture decision records for product scope, session design, object storage, vector storage, AI provider/data handling, and auto-action policy.
- Never enable a riskier AI action via prompt text alone; policy code, organization consent, audit evidence, and rollback must ship together.
- Keep the primary branch deployable. Land one phase's foundational migrations and compatibility layer before switching all callers.
- Reassess scale-driven technology choices from measured bottlenecks; retain the modular monolith until there is a clear operational reason to split it.

## 15. Immediate next actions

1. Approve product scope: support operations with AI copilot, as this plan assumes.
2. Treat unsafe auth/tenant behavior as a release blocker and implement Phase 1 before exposing the app to customer data.
3. Run the current backend suite and PostgreSQL migration checks in an unrestricted CI environment; distinguish code failures from local runner limitations.
4. Make a fresh-checkout local deployment reproducible before changing the AI workflow.
5. Agree on the AI proposal and approval policy, then implement the graph redesign in Phase 5 with deterministic tests and evaluation gates.

