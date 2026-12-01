# RelayAI Product Roles and Architecture Plan

## Product model

RelayAI is an API product. Customer companies sign up, configure their accounts, and use RelayAI API credentials from their own applications and backends. They are not primarily using RelayAI as a hosted support-team dashboard.

The customer company's backend calls RelayAI with an API key. RelayAI provides the documented API, AI and knowledge capabilities, usage tracking, and account controls. A customer company's end users usually interact with that company's own application, not with the RelayAI developer portal.

## Audiences and roles

| Audience or role | Access and purpose |
| --- | --- |
| Public visitor | Views the landing page, public API documentation, and plan information. Can start signup. |
| Customer company owner | Owns an API customer account. Manages company settings, team access, API keys, knowledge bases, and billing. |
| Customer company developer | Integrates RelayAI into the company's application. Manages permitted API keys and knowledge resources, reads documentation, tests requests, and reviews usage. Permissions can be restricted by the company owner. |
| Customer company's application/backend | Calls RelayAI's versioned API using a company API key and its scopes. It is a machine client, not a human dashboard user. |
| Customer company's end user | Uses the customer's own product. Does not get RelayAI developer portal access by default. |
| RelayAI platform admin | The product operator. Manages all customer company accounts, plans, access, and platform health through a separate, restricted portal. |

The current code's `admin` role is a customer-company admin. It must not be treated as the RelayAI platform-admin role. Platform administration needs a distinct identity and authorization boundary.

## Product surfaces

| Surface | Suggested route | Purpose |
| --- | --- | --- |
| Public site | `/` | Product landing page, pricing, signup, sign-in, and public API documentation. |
| Developer portal | `/dashboard` or `/app` | Customer company account, API keys, knowledge bases, integrations, request logs, usage, team, and billing. |
| Platform admin portal | `/platform-admin` | RelayAI operator view for customer companies, plans, account status, usage, and service operations. |
| RelayAI API | `/v1/...` | Versioned, documented API called by customer company backends. |

These surfaces can initially live in one frontend and one backend repository. They must use separate route layouts and authorization rules. Hiding a page in the frontend is not security; the backend must authorize every protected request.

## High-level architecture

```mermaid
flowchart TD
    Visitor[Public visitor] --> Site[Landing page and public API docs]
    Developer[Customer company owner or developer] --> Portal[Developer portal]
    Operator[RelayAI platform admin] --> Admin[Platform admin portal]
    CustomerApp[Customer company's app or backend] --> API[RelayAI versioned API]

    Site --> Identity[Identity and account service]
    Portal --> Identity
    Admin --> Identity
    API --> KeyAuth[API key authentication, scopes, and limits]

    Identity --> Backend[FastAPI modular monolith]
    KeyAuth --> Backend
    Backend --> DB[(PostgreSQL)]
    Backend --> Queue[Redis and background workers]
    Backend --> Knowledge[Knowledge ingestion and retrieval]
    Knowledge --> Vectors[(Qdrant)]
    Knowledge --> Files[(Private object storage)]
```

### Main backend modules

- **Identity and access:** Human accounts, company membership, login sessions, password recovery, and role checks.
- **Companies and plans:** API customer accounts, account status, plan entitlements, and per-company settings.
- **API credentials:** Key creation, hashing, scopes, expiration, rotation, revocation, and last-use tracking.
- **Public API:** Versioned endpoints, request validation, stable error formats, and generated OpenAPI documentation.
- **Knowledge:** Company-owned sources and documents, ingestion jobs, chunking, indexing, retrieval, citations, and deletion.
- **Usage and billing:** Request and model usage events, quotas, plan enforcement, invoices or payment-provider synchronization.
- **Platform operations:** Admin-only company management, platform audit trail, service health, and operational metrics.

Use PostgreSQL as the source of truth. Use Redis and background workers for queued processing. Use a configured Qdrant service for vector search and private object storage for uploaded files. Keep this as a modular monolith until measured scale requires another deployment shape.

## Data ownership and isolation

The customer company is the tenant boundary. Every company-owned API key, knowledge source, document, request record, usage event, and other customer resource belongs to exactly one company.

Core records should include:

- `companies` or the existing `organizations` table for API customer tenants.
- Human users and company memberships with explicit roles.
- API keys with a company ID, hashed secret, scopes, environment, status, expiry, and audit metadata.
- Knowledge sources and documents with a company ID and ingestion status.
- Usage events and request logs with a company ID, endpoint, response status, timing, and safe metadata.
- Plans and entitlements, plus auditable billing-provider events.
- A separate platform-admin identity/role and audit records for platform-level actions.

Every API-key request must derive its company identity from the verified key. Never accept a company ID from the request body as the authority for data access. Apply company scoping in database queries, knowledge retrieval filters, and background jobs. Platform-admin access must be explicit and audited.

## Phase 1 — Public landing page and secure developer onboarding

### Goal

Explain the API product publicly and let a customer company create a secure account.

### Build

- Landing page that explains the API, supported use cases, plans, and signup path.
- Public API reference and integration overview.
- Developer signup, login, logout, password reset, and email verification.
- Company creation during signup, with the initial user becoming the company owner.
- Company membership and invitations for additional developers.
- Separate public and authenticated layouts and routes.
- Secure browser session handling and backend authorization dependencies.

### Fix before launch

- Remove the public endpoint that signs a token using caller-supplied user, company, or role values.
- Require authentication for company portal and company data endpoints.
- Remove anonymous fallback to a shared default company.
- Enforce company-level authorization on all company resources.
- Define the distinct platform-admin identity; do not reuse customer-company `admin` for it.

### Completion criteria

- A visitor can register a company and sign in as its owner.
- Anonymous users cannot access company data or create credentials.
- A user from one company cannot read another company's resources.
- The public site and API documentation work without a customer account.

## Phase 2 — Developer portal, company knowledge bases, and usable API

### Goal

Let customer companies connect RelayAI to their products and manage the data and credentials needed for those integrations.

### Developer portal

- API key management: create, label, show the secret once, rotate, expire, and revoke keys.
- Separate test and production environments, with clear environment labels and guidance.
- Scope management so each key receives only the permissions required by its integration.
- API docs, code examples, authentication instructions, and safe request testing.
- Request logs showing endpoint, time, status, latency, and request ID without exposing secrets or sensitive payloads.
- Usage dashboard with quotas, limits, and plan information.
- Company profile, developer team, role assignments, and billing settings.

### Company knowledge bases

- Let each company create and manage its own knowledge sources in the developer portal.
- Upload supported documents and display ingestion status, errors, and document metadata.
- Search, replace, re-ingest, and delete company documents.
- Provide API endpoints for programmatic knowledge upload and management where useful.
- Provide API endpoints that retrieve company-scoped knowledge and, where offered by the product, generate grounded answers with source citations.
- Enforce company isolation in database queries, vector-store filters, ingestion jobs, retrieval results, and deletion operations.
- Store files in private durable object storage; use Qdrant as a configured service rather than per-process local vector storage.

### Public API and operations

- Publish versioned endpoints such as `/v1/...` with a generated OpenAPI contract.
- Authenticate machine requests with API keys and enforce scopes, rate limits, and company plan limits.
- Track API request, AI, and knowledge usage as auditable events.
- Define stable error responses, idempotency for retryable writes, pagination, and request IDs.
- Keep API secrets in the customer company's backend or secret manager. Do not recommend embedding secret API keys in browser code or public mobile binaries.

The current code has a starting point: company API keys and a small external API for ticket creation and retrieval. It also has knowledge upload and retrieval code, but it needs to be integrated into a secure developer flow and reliably scoped to each API customer. The supported API capabilities should be documented before the dashboard presents them as available features.

### Completion criteria

- A developer can create a scoped key, make a documented request from their backend, and see usage and errors in the portal.
- A company can upload knowledge and use it through only that company's API credentials.
- Cross-company API and knowledge access is denied and covered by automated tests.
- Revoked, expired, or under-scoped keys are rejected consistently.

## Phase 3 — RelayAI platform admin dashboard

### Goal

Give the product operator a separate portal to manage API customer companies and operate the service.

### Build

- Company directory with status, signup date, plan, usage, and API activity.
- Company detail view with subscription, limits, knowledge usage, and integration health.
- Activate, suspend, or restore company accounts with a required reason and audit event.
- Manage plans and entitlements without relying on client-editable company settings.
- Revoke compromised keys or disable company API access.
- Platform-wide request health, error rates, rate-limit events, background queue status, and dependency health.
- Searchable audit trail for platform-admin activity.
- A controlled support workflow for investigating a customer problem. Any temporary customer-data access must be explicitly granted, limited, and audited.

### Access rules

- Only the separate `platform_admin` role can access platform-admin routes and APIs.
- Company owners and developers cannot list or manage other companies.
- Platform-admin actions are checked in the backend and recorded with actor, target, reason, and timestamp.
- Customer API data remains tenant-scoped even when viewed through support tooling; privileged access is deliberate and auditable.

### Completion criteria

- The operator can manage companies, plans, and API access from the platform portal.
- Customer-company roles cannot access platform-wide information or controls.
- Administrative actions and any exceptional support access are auditable.

## Role clarification for the current application

The current ticket-focused dashboard looks like a support operations product for a company using RelayAI internally. Under this plan, the primary customer-facing dashboard should instead become the developer portal for companies integrating the RelayAI API. Existing ticket, customer, AI, and knowledge functionality should be exposed as documented API capabilities and corresponding developer controls where they fit the product. A separate ticket-operations UI should only remain a product surface if you intend to sell a hosted support workspace as well.

The existing `admin` role is currently assigned to the first user of a company. Treat it as a company owner/admin role after clarifying its name and permissions. Introduce a distinct platform-admin role for RelayAI operators; do not let ordinary company signups assign that role.
