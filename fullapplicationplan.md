# RelayAI — Full Application Architecture and Delivery Plan

**Document status:** Product direction confirmed; implementation plan  
**Plan reconciled:** 2026-12-02  
**Product direction:** API-first AI support infrastructure for customer companies integrating RelayAI into their own applications. The public website, customer developer portal, and RelayAI platform-admin portal are distinct product surfaces.  
**Architecture input:** This plan incorporates the supplied “RelayAI Support — Refactored Architecture and LangGraph Design” document. Detailed UI and phase acceptance criteria remain in `phase1implemataion.md`, `phase2implementationplan.md`, and `phase3implementationplan.md`.

## 1. Executive summary

RelayAI is an API product. Customer companies create accounts in the developer portal, manage API credentials and company-specific knowledge, and call RelayAI from their own backends. The platform owner uses a separate admin portal to manage those customer accounts and operate the service. Customer companies are not primarily support teams using RelayAI as their hosted ticket desk.

The repository contains foundations for this product: a public developer website, an authenticated portal, API keys, ticket APIs, knowledge ingestion and retrieval, usage/request activity, integrations, billing-related code, and an AI ticket graph. These pieces need continued refactoring and security hardening; the existence of a route or screen does not by itself mean the capability is production-ready.

Keep a **modular monolith** with asynchronous workers. Retain FastAPI, SQLAlchemy, TanStack Start, PostgreSQL, Redis/Celery, and Qdrant unless measured needs justify a change. Use the supplied LangGraph design: gather scoped evidence, evaluate policy deterministically, produce and validate typed proposals, persist them with provenance, and keep execution in a separate authorized command service.

The plan is complete when API customers can securely onboard, manage keys and company knowledge, integrate documented APIs, inspect reliable usage and request activity, and receive grounded AI proposals where supported; the platform owner can operate company accounts through a separately protected admin portal; and the service has reproducible deployment, migrations, audit, monitoring, backup, and recovery practices.

## 2. Product scope and outcomes

### 2.1 Product statement

RelayAI provides API-first support infrastructure that customer companies integrate into their own products. Their backends can submit support data to supported RelayAI endpoints and use company-specific knowledge and AI capabilities through documented APIs. A company's developers manage its RelayAI account from the developer portal. RelayAI's platform owner manages customer companies from a separate platform-admin portal.

AI workflows may analyze support data and create proposals. Deterministic policy and authorized commands govern any state change or customer-visible action.

### 2.2 Product capabilities

- Public landing page, product information, pricing, quickstart, and accurate API documentation.
- Secure company signup, login, password recovery, and developer membership.
- Customer developer portal for API keys/scopes, integration setup, company knowledge, request activity, usage, team, and settings.
- Versioned APIs authenticated with company-scoped API keys.
- Company-isolated knowledge upload, ingestion, search, citations, and supported grounded-answer workflows.
- Ticket intake and support data APIs where supported by the product contract; a full hosted ticket-operations workspace is not the primary product.
- Optional widget, email, webhooks, and other integrations where the feature is intentionally supported and hardened.
- Usage events, quotas, plan entitlements, and verified billing-provider synchronization.
- Platform-admin portal for customer account management, plans, audit, support controls, and service operations.
- Safe LangGraph proposals and separate authorization/approval-gated command execution.

### 2.3 Out of scope unless separately approved

- Treating RelayAI primarily as a hosted helpdesk that replaces the customer's own product.
- Unrestricted access to customer databases, arbitrary connectors, or model-selected tool execution.
- Autonomous refunds, account changes, or other high-impact financial/security actions.
- Silent platform-admin impersonation or unlogged access to tenant content.
- Breaking the backend into microservices before modular boundaries and measured load require it.

### 2.4 Product success measures

Track real product and service outcomes rather than decorative dashboard counters:

- Time from a new company signup to its first successful authenticated API request.
- API request volume, error rate, latency, and rate-limit outcomes by route and plan.
- Knowledge ingestion success, search quality, document freshness, and citation coverage.
- AI groundedness, proposal acceptance/rejection, validation failure, escalation, cost, and latency.
- Queue delay, webhook delivery, integration health, and service availability.
- Company activation, retention, and usage/plan-limit calculations reconciled with source events.

Every displayed measure must have a documented definition, organization scope, source query, and empty-data behavior.

## 3. Current baseline and known risks

This section records repository observations used to reconcile this master plan on 2026-12-02. It is not a full production audit, and no tests or deployment checks were run as part of editing this document. The older verification results below are historical and must be re-run before release.

### 3.1 Existing foundation

- FastAPI routers and service/repository modules cover most current product areas.
- SQLAlchemy models and a linear Alembic revision chain exist for organizations, tickets, knowledge, AI, usage, and integrations.
- The frontend now has public-site and documentation route groups plus an authenticated developer-portal route group, shared UI components, and typed API helpers for many workflows.
- The developer portal includes API-key management, knowledge, integrations, team, usage/request activity, and settings screens; its backend permissions and data contracts still require production-grade review.
- Celery tasks exist for AI runs, ingestion, webhook delivery, email polling, and usage cleanup.
- The existing AI graph records steps, proposals, and notifications, while the supplied target design requires proposal-only graph behavior and a separate command service.

### 3.2 Historical local checks from 2026-11-04

- Frontend production build completed successfully; Vite warned that a client chunk exceeds 500 kB.
- `tsc --noEmit` completed successfully.
- ESLint reported 512 errors and 8 warnings, overwhelmingly formatting-rule violations.
- The app imports and an asynchronous `/widget.js` request returned HTTP 200.
- Backend tests and the synchronous `/health` request did not complete in the restricted runner. A minimal synchronous FastAPI handler stalled in the same runner, so this is inconclusive about normal deployment behavior. Re-run backend verification in a standard local or CI runner before release.
- Docker verification could not complete in the runner. At that time Compose referenced a root `.env` and backend/frontend Dockerfiles that were absent from the reviewed workspace. Recheck the current workspace before treating this as a current finding.

### 3.3 Risks to resolve before external users or customer data

1. **Authentication/authorization:** earlier reviewed code allowed development token issuance and optional authentication/default-tenant access. The current code has a persisted portal-user dependency and an environment guard on token issuance, but every company and platform-admin route still needs a route-by-route authorization review.
2. **Tenant isolation:** all customer resources and API-key requests must derive company scope from verified membership/key identity and enforce it in database, object storage, vector retrieval, usage, logs, and background jobs.
3. **Graph safety:** the current graph was observed to mix model decisions with database writes and notifications, to create an action after invalid validation, and to use a customer-facing prompt for an internal note. The supplied design replaces these paths with typed proposals, deterministic policy, bounded validation/repair, and a separate command service.
4. **Vector/file storage:** runtime Qdrant and uploaded-file storage must use shared, durable deployment configuration; local storage is development-only.
5. **API telemetry and plan enforcement:** aggregate usage is not sufficient for an API developer portal or platform operations; machine-key requests need correctly attributed request events, limits, and safe logs.
6. **Runtime/deployment:** verify Dockerfiles, Compose env requirements, migration/seed lifecycle, readiness checks, and production config from a fresh checkout.
7. **Frontend quality:** preserve the current public and developer UI, replace any remaining static indicators, align the developer portal around API integration, and track the current lint/build baseline rather than relying on old measurements.

## 4. Target architecture

### 4.1 Architecture choice

Keep a modular monolith with clear boundaries. One API deployment and one worker deployment can use the same versioned application package. Modules communicate through application services and explicit events, not direct cross-module ORM access wherever practical.

```mermaid
flowchart LR
    Visitor[Public visitor] --> Site[Public site and API docs]
    Developer[Company owner/developer] --> Portal[Developer portal]
    Operator[RelayAI platform admin] --> Admin[Platform admin portal]
    CompanyApp[Customer company's backend] --> API[Versioned RelayAI API]
    Site --> Web[React and TanStack Start]
    Portal --> Web
    Admin --> Web
    Web --> API
    CompanyApp --> KeyAuth[API-key authentication and scopes]
    KeyAuth --> API
    API --> Auth[Human identity, company membership and platform authorization]
    Auth --> Services[Application services]
    API --> Services
    Services --> PG[(PostgreSQL)]
    Services --> Redis[(Redis broker/cache)]
    Services --> Storage[(Private object storage)]
    Services --> Qdrant[(Qdrant server)]
    Redis --> Worker[Celery workers]
    Worker --> Graph[LangGraph proposal workflow]
    Worker --> Ingestion[Knowledge ingestion]
    Graph --> PG
    Graph --> Qdrant
    Graph --> Model[LLM and embedding providers]
    Ingestion --> Storage
    Ingestion --> Qdrant
    Ingestion --> PG
    Services --> Commands[Authorized command service]
    Commands --> PG
    PG --> Outbox[Transactional outbox]
    Outbox --> Worker
    Worker --> Events[Webhooks and authenticated realtime events]
```

The existing ticket-focused pages are retained only where they support the agreed API product and customer integration/debugging needs. The primary customer experience is the developer portal. The platform-admin portal is a separate privileged route group and authorization domain.

### 4.2 Backend module boundaries

- `identity`: users, credentials, sessions/tokens, invitations, roles, organization membership.
- `organizations`: organization profile, plan, preferences, notification settings, integrations configuration.
- `tickets`: ticket, message, assignment, status policy, tags, customer link, timeline, SLA.
- `knowledge`: source, document, ingestion job, chunks, embeddings, retrieval and citation metadata.
- `ai`: run lifecycle, graph orchestration, prompts, evaluations, proposals, approvals, execution requests.
- `integrations`: email, widget, external ticket API, webhook endpoints/deliveries, Stripe webhook handling.
- `billing_usage`: usage events, rollups, quotas, plan policy, billing provider synchronization.
- `notifications_realtime`: notification inbox, outbox, WebSocket event delivery.
- `platform`: configuration, database, logging, metrics, health/readiness, rate limiting, platform-admin identity and operations.
- `developer_portal`: human-facing API key, knowledge, request activity, usage, team, and integration workflows (implemented as frontend routes and application services, not a separate service).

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
- **Company boundary:** every customer-owned resource is scoped to the company from the verified membership or API key. Never trust a company ID supplied by an API caller.
- **Platform administration:** platform operators use a separate global principal and audited services; company `admin` is never equivalent to `platform_admin`.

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
ticket_snapshot, ticket_version
analysis: category, intent, sentiment, urgency, confidence, missing_information
customer_history: bounded result and explicit success/unavailable state
knowledge_evidence: chunk/source IDs, scores, bounded excerpts, retrieval state
policy_decision: risk, allowed proposal types, approval requirements and reasons
proposal_type, typed_proposal, validation_result
graph_version, prompt_version, model_version
token_usage, cost, node_statuses, timestamps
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
    PREP --> FANOUT[Parallel analysis and evidence gathering]
    FANOUT --> ANALYZE[One structured ticket-analysis call]
    FANOUT --> HISTORY[Read bounded customer history]
    FANOUT --> RETRIEVE[Retrieve organization-scoped knowledge]
    ANALYZE --> MERGE[Merge validated results]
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
5. **Parallel analysis and evidence:** run one structured analysis call (category, intent, sentiment, urgency, confidence, missing information) alongside bounded history and company-filtered knowledge retrieval. Derive SLA risk and business priority with deterministic code. Split analysis calls only if evaluation proves a quality benefit.
6. **Merge:** combine outputs and mark missing/failed evidence. Partial failure must be explicit; it must not silently become “no evidence.”
7. **Deterministic policy:** calculate risk, allowed action types, approval reason, confidence threshold, forbidden actions, and whether automatic execution is permitted. The LLM cannot grant itself permission.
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
- Provision platform-admin identities separately from customer-company accounts. Public signup, company invitations, and customer plan changes must never grant platform-admin access.
- Require strong authentication (including MFA) for platform-admin accounts and step-up verification for high-impact operator actions.

### 6.2 Authorization and tenant isolation

- Define roles and permissions centrally (e.g. owner/admin, manager, agent, read-only) and check them in application services.
- Keep customer-company roles separate from global platform-admin identity and permissions. Do not interpret company `admin` as platform admin.
- Require verified human identity on customer-portal and platform-admin routes by default. Use a small explicit allowlist for public routes and credential-specific API/widget/webhook/Stripe routes.
- Resolve organization membership from a verified user membership record. Never accept `organization_id` or role as trusted input from an unverified caller.
- For API clients, derive company scope exclusively from the verified API key; enforce that key's scopes, status, expiry, environment, and company status on every request.
- For platform operations, require a separate server-verified platform principal and permission on every route; record privileged operations in a platform audit trail.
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

- Anonymous users cannot read or mutate company tickets, customers, knowledge, settings, AI runs, approvals, usage, invitations, or integrations.
- A valid user in organization A cannot access organization B data by changing IDs, filters, WebSocket channel names, or nested identifiers.
- Customer-company users and API keys cannot access platform-admin routes; company `admin` cannot grant itself platform privileges.
- No public endpoint can mint another user's identity/role or execute internal tools.
- API keys only access routes and scopes explicitly assigned to the key; revoked/expired keys stop working immediately.
- Automated negative tests cover every resource class and role boundary.

## 7. Data model and migration plan

### 7.1 Domain invariants

- Organization owns users/memberships, customers, tickets, knowledge, integrations, usage, API keys, webhooks, and billing state.
- Platform-admin identities and platform audit events are global control-plane records, not customer-company membership records.
- API-key principals derive their company scope from the verified key. A request cannot select or override its company ID.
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

- Public product entry, public API documentation, signup/login, email verification/recovery policy, invitation acceptance, and company account creation.
- First company account member is its owner. Platform-admin provisioning is separate and operator-controlled.
- Developer onboarding guides the owner toward supported API use, key creation, and company knowledge setup; credentials never come from a default/demo identity.
- Onboarding has explicit states and can resume. Session expiry, logout, access denial, and company membership behavior are clear.
- Customer-company users authenticate to the portal; customer backends authenticate to APIs using scoped keys; platform operators use a distinct privileged identity.

### 8.2 Tickets and customers

- Preserve and harden supported ticket endpoints as product API capabilities while consolidating logic into ticket application services. A hosted support-agent workflow is not the primary product unless separately approved.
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
- **Developer portal:** manage company API credentials, knowledge, integration setup, request activity, usage, team, and account preferences using company-scoped human authorization.
- **Platform operations:** use a separate platform-admin control plane for global company lifecycle, plan catalog/entitlements, safe key revocation, platform audit, and health/usage views.
- **Stripe:** validate signature against raw body, make event handling idempotent, reconcile subscriptions, and handle duplicate/out-of-order events. Never let unverified request bodies modify plan state.

### 8.5 Billing and usage

- Define plans and quota units with explicit owner and reset rules; enforce limits atomically under concurrent requests.
- Keep append-only usage events as billing evidence and produce monthly rollups from events.
- Define what counts as an AI run, token, ticket, API request, stored document, and overage.
- Handle quota exhaustion with predictable API/UI behavior and no partial writes.
- Do not treat editable workspace plan fields as proof of payment. Subscription state comes from verified billing-provider events/reconciliation.

## 9. Frontend refactoring plan

- Keep TanStack Start, file-based routing, React Query, TypeScript, and the existing component system.
- Maintain three distinct frontend surfaces: public site/docs, authenticated customer developer portal, and protected platform-admin portal. Keep route groups/layouts and access rules separate.
- Preserve the current developer-portal UI as the visual baseline for new authenticated pages: existing sidebar/topbar, compact card/table patterns, badges, charts, form controls, responsive behavior, and restrained motion. Use public-site code/documentation components for API examples where they fit; do not make the product surfaces visually disconnected.
- Refactor support-ticket views so they serve agreed API customer/debugging workflows; do not leave ticket operations as the portal's primary identity by default.
- Add route-level auth/loading/forbidden states, while keeping backend authorization authoritative. Platform-admin routes require their own guard.
- Use the chosen secure human-session approach; do not trust browser-stored role/company claims or expose a development token mechanism in production.
- Generate or validate API types against OpenAPI. Centralize query keys, loading/empty/error states, mutation invalidation, request IDs, and retry policy.
- Handle WebSocket reconnect/backoff with authentication, company/ticket authorization, event schema validation, and polling fallback where realtime remains a product requirement.
- Replace static indicators with verified data or remove them. Dashboard metrics must have definitions and empty/error behavior.
- Establish formatting/lint policy for maintained application code, split large route bundles where useful, and set a reviewed bundle-size budget.
- Ensure accessible keyboard navigation, labels, focus management, contrast, reduced-motion support, and responsive layouts for public, developer, and admin surfaces.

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

The product delivery has three phases because the product has three distinct user surfaces: public website, customer developer portal/API, and RelayAI platform-admin portal. The older numbered delivery sequence is retired; its security, deployment, domain, AI, integration, billing, and operations work is retained below as phase dependencies and exit criteria.

Each phase should ship in reviewable slices with migrations, API/UI contract updates, security review, telemetry, and rollback notes. Existing implementation is a starting point, not automatic evidence that a phase is complete. Re-audit current code against the acceptance criteria before scheduling or declaring completion.

### Phase 1 — Public website and secure developer onboarding

**Audience:** Public visitors and companies considering RelayAI.

**Product outcome:** A developer understands RelayAI, can read truthful technical documentation, and can create or access a company account.

**Work**

- Deliver the public landing/product pages, pricing, docs, quickstart, API reference, error/security guides, public navigation/footer, signup, login, and password recovery.
- Use `hunde.md` as the UI/UX specification and keep the existing public-site implementation as the visual reference. Keep public pages separate from authenticated portal shell.
- Connect signup/login to real backend endpoints; implement a real password recovery flow or clearly defer it rather than faking success.
- Document only actual API operations, request/response schemas, scopes, pricing, and quotas. Clearly identify planned features.
- Remove the public development token path from production and establish a trusted human session and company owner on signup.
- Add company membership and access boundaries needed by Phase 2; the platform-admin identity remains separate.
- Keep privacy/terms, pricing, and product claims accurate and link only to real pages/configuration.

**Exit criteria**

- A visitor can register a company owner and sign in without a development token.
- Public routes work without the authenticated app shell; company routes require an active authenticated membership.
- Auth failures, validation errors, loading, password reset, and account creation states are truthful and accessible.
- Public API docs match OpenAPI/live API behavior and clearly distinguish available from planned capabilities.
- The design is responsive, keyboard-accessible, reduced-motion aware, and consistent with the accepted public-site identity.

The detailed page/content/interaction plan is in `phase1implemataion.md`. Public pages already exist in the repository; compare them to that plan and fix gaps rather than rebuilding compliant pages from scratch.

### Phase 2 — Customer developer portal, knowledge bases, and API product

**Audience:** Customer-company owners/developers and their server-side machine clients.

**Product outcome:** A company can integrate RelayAI into its own backend, manage its own knowledge, and inspect reliable usage and request activity.

**Work**

- Refactor the current authenticated ticket-oriented dashboard into the developer portal described in `phase2implementationplan.md`.
- Preserve the implemented authenticated UI/UX: sidebar/topbar, responsive layout, card/table/KPI/chart patterns, shadcn/Radix components, tokens, and restrained interactions. New screens should use the same visual language.
- Reuse and complete current API-key management, knowledge UI, usage views, team/settings, and integration controls. Add key scope/environment/expiry behavior only with matching backend enforcement.
- Keep only support-ticket workflows that serve the API product and company integration/debugging use cases; do not make a hosted helpdesk the default product surface.
- Stabilize the public API contract, OpenAPI schema, scopes, error format, pagination, idempotency, request IDs, rate limits, and plan-limit behavior.
- Add durable, privacy-conscious per-request telemetry attributed to verified company and API key. Reconcile request-event counts with monthly usage rollups.
- Require verified portal membership and API-key identity. Remove shared default-tenant behavior, enforce company filters in all SQL/object/vector/queue paths, and test company A/B denial.
- Make API-key secrets one-time reveal, hashed at rest, redacted in logs, revocable/rotatable, and server-side only in integration examples.
- Complete the company knowledge workflow: safe upload validation, durable private object storage, ingestion status/retry, versioning, search/citations, replacement/deletion, and Qdrant service configuration. Offer programmatic knowledge endpoints only when their contract is implemented and documented.
- Implement the supplied LangGraph proposal architecture: scoped authorized snapshot; eligibility and quota checks; bounded/redacted context; one structured analysis call plus parallel history and knowledge retrieval; explicit partial failures; deterministic policy; typed proposals; citation/safety validation with one repair; immutable provenance; durable run/checkpoint lifecycle; separate idempotent command execution; outbox-based notifications.
- Keep high-impact automation disabled by default. Require approval/policy, stale-ticket checks, audit, and explicit company consent before any allowed automatic execution.
- Define plan units and usage reconciliation; keep company-facing billing controls honest and prevent company-editable settings from granting entitlements.
- Harden only integrations included in the product plan: API keys, knowledge, webhooks, widget/email as chosen, and Stripe if actual billing is enabled.

**Exit criteria**

- A company developer can create a scoped key, make a documented backend request, inspect its safe request activity, and see correctly attributed usage.
- Company A cannot access company B's keys, resources, logs, usage, documents, vectors, or jobs.
- Knowledge upload/ingestion/search/retry/delete is durable and company-isolated; no stale deleted vectors remain visible.
- The developer portal shows accurate integration, knowledge, usage, limit, loading, empty, and error states.
- AI creates only validated, evidence-linked, organization-scoped proposals. The graph itself cannot send messages, mutate tickets, or publish external events.
- Commands re-check identity, policy, ticket version, and idempotency immediately before execution; audit and outbox events commit with state changes.
- API docs accurately reflect shipped endpoints. Secret keys are never placed in browser code or returned after creation.

Detailed current-vs-target inventory, portal design, API/knowledge work, and verification criteria are in `phase2implementationplan.md`.

### Phase 3 — RelayAI platform-admin control plane

**Audience:** RelayAI platform owner and explicitly provisioned operators.

**Product outcome:** The operator can manage API customer companies and operate the service without reusing a customer account or weakening tenant boundaries.

**Work**

- Add a separate platform-admin identity/bootstrap process, protected route group and API router, MFA, session policy, and granular permissions. Company `admin` is never platform admin.
- Add company lifecycle state and audited suspend/restore transitions. Enforce status centrally in portal authentication, API-key authentication, and background work.
- Add a searchable company directory and safe company detail view showing status, owner/contact, plan, usage, request health, key metadata, knowledge counts, and integration health.
- Add an authoritative plan/entitlement catalog and audited company assignment/override workflow. Integrate verified, idempotent billing events if Stripe is the chosen source of subscription state.
- Add emergency API-key revocation without exposing key values.
- Add platform-wide usage, API health, queue/integration status, dependency readiness, and runbook links based only on real telemetry.
- Add an append-only platform audit trail separate from tenant audit records. Capture actor, permission, target, reason, before/after summary, result, timestamp, and correlation ID.
- Default support investigation to metadata-only. If tenant-content access is approved, make it explicit, read-only by default, time-limited, revocable, and fully audited; do not implement silent impersonation.
- Use the existing authenticated portal visual system, with a persistent privileged-context label and deliberate confirmations/reasons for high-impact actions.

**Exit criteria**

- Only a separately provisioned platform operator with required MFA can use platform-admin routes/APIs.
- Customer users and API keys cannot enumerate companies or invoke platform controls.
- Suspension, restoration, plan changes, key revocation, and any support access are authorized, effective, idempotent, and audited.
- Entitlements are enforced by the same service policy used by customer API calls; company settings cannot grant paid limits.
- Platform metrics have definitions, source data, time windows, and empty/error behavior; no fake health or usage metrics appear.
- Operator actions and account access are reviewable, and incident/runbook procedures exist.

The detailed admin identity, lifecycle, plan, support-access, data model, and operator UI plan is in `phase3implementationplan.md`.

### Cross-phase engineering and release requirements

These requirements apply across all three phases and must be included in each phase's scope where relevant:

- **Security:** Default-deny authentication, persisted human membership, API-key scopes, distinct platform identity, tenant-isolation tests, secure sessions, MFA for platform admins, secret redaction, and safe uploads.
- **Data and migrations:** PostgreSQL is the production source of truth. Use reviewed forward-only Alembic migrations, expand/contract changes, explicit development seeds, and no shared production default tenant.
- **Runtime:** Reproducible backend/frontend/worker images, documented environment templates, production settings that fail fast, migration deployment step, readiness/liveness checks, graceful shutdown, and production-safe Compose/deployment config.
- **Knowledge:** Qdrant Server and private object storage in deployed environments; local adapters are development-only. Define retention, customer deletion, backup, and vector cleanup.
- **AI:** LangGraph state is serializable/versioned and contains no ORM session or secrets. Bound context, retries, deadlines, tokens, and cost. Track graph/prompt/model versions and evaluations.
- **Events:** Use a transactional outbox for committed webhook/realtime notifications; consumers are idempotent and delivery failures are visible.
- **Observability:** Structured logs and metrics use request/run/task IDs and safe company context; logs exclude tokens, key material, and unrestricted customer content. Define alerts, SLOs, and operator runbooks.
- **Quality:** Verify API contracts, database migrations on PostgreSQL, role and tenant boundaries, knowledge isolation, UI accessibility/responsive behavior, production builds, and release rollback. Record tests/checks as evidence; do not infer success from a plan or UI presence.

## 13. Definition of production ready

Do not call the application production ready until all of the following are true:

- A fresh checkout builds and starts using documented, secure defaults.
- Production settings are validated; no dev secret, demo token route, sample data, or shared default tenant is available.
- Authenticated access is mandatory for customer-company and platform-admin data, with authorization proven by automated role and cross-tenant tests.
- Database migrations, backups, restores, object storage, vector indexing, and data deletion are tested.
- Customer API, knowledge ingestion, and integration operations are durable, idempotent, auditable, and recoverable after retries or restarts.
- The redesigned LangGraph flow creates only validated, company-scoped proposals; action execution is separate, authorized, and policy/approval gated.
- Model/RAG quality and safety are measured against maintained evaluation sets; cost and latency are bounded.
- Public-site, developer-portal, and platform-admin flows are accessible, typed against the API, free of fake state, and show understandable failure states.
- CI gates, logs, metrics, tracing, alerts, runbooks, security response, and rollback procedures are active.
- Product terms, privacy/retention policy, API docs, and support ownership match the features actually shipped.

## 14. Delivery governance and risk management

- Track the three delivery phases in their dedicated plans: `phase1implemataion.md`, `phase2implementationplan.md`, and `phase3implementationplan.md`. Break each into reviewable vertical slices with an explicit owner and exit evidence.
- Each change includes: scope, data migration, security impact, failure behavior, tests, telemetry, and rollback notes.
- Require code review for auth, tenant filtering, migrations, AI policy, action execution, billing, and secret handling.
- Maintain architecture decision records for API contracts, customer and platform identity, session design, object/vector storage, AI provider/data handling, billing entitlements, and auto-action policy.
- Never enable a riskier AI action via prompt text alone; policy code, organization consent, audit evidence, and rollback must ship together.
- Keep the primary branch deployable. Land one phase's foundational migrations and compatibility layer before switching all callers.
- Reassess scale-driven technology choices from measured bottlenecks; retain the modular monolith until there is a clear operational reason to split it.

## 15. Immediate next actions

1. Re-audit the existing public website and developer portal against the three approved phase plans; record what is complete, partial, or missing before estimating implementation.
2. Close authentication, company-membership, API-key, and tenant-isolation gaps before onboarding external customer data.
3. Agree and publish the actual API and knowledge-base contracts, including key scopes, usage units, privacy/retention behavior, and documented endpoints.
4. Implement and evaluate the proposal-only LangGraph workflow and separate authorized command service as part of Phase 2; keep automation disabled until policy, consent, audit, and execution safeguards are in place.
5. Build the platform-admin control plane in Phase 3 after reliable company identity, usage, request telemetry, and lifecycle data exist.
6. Make a fresh-checkout deployment reproducible with PostgreSQL, migrations, worker, Qdrant, private object storage, and production-safe configuration before launch.

