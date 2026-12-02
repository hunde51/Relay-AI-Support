# Phase 2 Implementation Plan — Customer Developer Portal and API

## 1. Objective

Refactor the authenticated product experience into a developer portal for companies integrating RelayAI into their own applications. Reuse and improve working Phase 2 foundations already in the repository—API keys, knowledge management, usage, account settings, and team management—then add the missing pieces needed for a reliable API integration workflow.

The current authenticated dashboard is the UI/UX source of truth for this phase. Preserve its layout language, component patterns, responsive behavior, and interaction style. New screens should look like they belong in the existing app rather than introducing a separate visual theme.

This plan follows the product model and roles in [`role archecture.md`](role%20archecture.md). Phase 1 public pages are already present and remain separate. The RelayAI platform-admin portal belongs to Phase 3 and is out of scope here.

## 2. Product model and users

- A customer company is an API tenant. Its backend calls RelayAI with an API key.
- A company owner or developer signs into the RelayAI developer portal to manage API access, company knowledge, integration setup, and usage.
- The customer company's end users remain in the customer's product; they do not normally access this portal.
- A customer-company `admin` is not a RelayAI platform admin. Platform-wide controls belong in Phase 3.
- API keys are secrets for server-to-server use. They must not be embedded in public browser or mobile application code.

### Portal roles

- **Company owner/admin:** Manage team, company settings, all company API keys, knowledge sources, and plan details.
- **Developer:** Work with API keys, integration docs, knowledge resources, and usage as permitted by company policy.
- **Read-only analyst (optional):** View usage, logs, and knowledge state without creating/revoking credentials or changing company settings. Add only if the membership and permission model supports this cleanly.
- **Machine client:** Customer backend authenticated by API key and explicit scopes; it does not use a human browser session.

Enforce all permissions in backend dependencies/services. Hiding a button or route is not an authorization boundary.

## 3. Existing implementation inventory

### Already implemented in the frontend

| Existing area | Current implementation | Phase 2 treatment |
| --- | --- | --- |
| Authenticated application shell | `_app` route layout, sidebar, topbar, responsive mobile navigation, command palette, shared shadcn-style components | Keep the shell and visual language; update product labels/navigation to developer workflows. |
| Overview dashboard | Ticket KPI cards, ticket volume chart, live ticket feed, AI activity, recent activity, usage KPIs | Refactor the landing dashboard around API integration health, request/usage totals, knowledge status, key health, and useful onboarding. Reuse KPI cards, chart styling, cards, loading states, and layout. |
| API key management | Key creation/list/revoke/rotate in the API Keys section of Settings | Promote to a first-class API Keys page; improve scopes, environment labels, one-time secret reveal, expiry, rotation/revocation, confirmations, errors, and guidance. |
| Knowledge base | Upload `.txt`, `.md`, `.pdf`; list documents/sources; search; inspect chunks; trigger ingestion | Refactor into a reliable company knowledge workspace with source/document management, status, retry, delete/replace, upload feedback, and tenant-safe search. |
| Usage and limits | Usage summaries/history/costs/limits in dashboard and Settings | Reuse data and components, define API-specific usage measures and honest empty states, and add real API request logs/analytics where backend data supports them. |
| Workspace/settings | Company profile, AI and notification settings, integration settings, widget keys, webhook endpoints, API keys, usage, invites/members, plan limits | Reorganize into developer settings. Retain supported integrations; separate developer access, knowledge, usage, and company profile instead of burying core API setup in one long settings page. |
| Invitations and members | Team invitation/member UI and backend endpoints | Preserve and review role choices; use company-scoped authorization and link roles to API key and knowledge permissions. |
| Public docs and quickstart | Public routes explain the current ticket API and clearly mark knowledge/answers endpoints as planned | Keep public docs consistent with the Phase 2 contract. Update supported status only when APIs actually ship. |

### Existing backend foundations

- API key endpoints currently create, list, rotate, and revoke keys. Raw key material is returned at creation/rotation, while the database stores a hash.
- The external API currently supports API-key-authenticated `POST /v1/tickets` and `GET /v1/tickets/{ticket_id}` with `tickets:write` and `tickets:read` scopes.
- Workspace knowledge routes support sources, upload, list, ingestion, search, job status, chunks, and delete, but they use optional human auth in multiple handlers and fall back to a default tenant.
- Knowledge ingestion stores uploaded files on local disk and connects to a local `.qdrant` directory even though Compose declares a Qdrant service.
- Usage services provide monthly aggregate API request counts, AI runs/costs, token counts, knowledge chunk counts, active users, history, and plan-limit data.
- Team invitations, webhooks, widget keys, and integration settings already have partial APIs and UI.

## 4. Main gaps and release blockers

### Security and tenant boundaries — do first

- Remove/disable the development token-minting endpoint in non-development environments before using the developer portal with customer data.
- Remove anonymous/default-tenant access from company dashboard and knowledge routes. Require verified company membership for portal requests.
- API-key requests must derive `organization_id` from the verified key, never from request body/query parameters.
- Scope every key, document, source, search, job, chunk, usage event, and log query by the authenticated company.
- Replace endpoint-by-endpoint optional auth with shared, required auth and permission dependencies.
- Verify company membership/role against persisted records, not only untrusted client state or role claims.
- Add cross-company negative tests for API keys, resources, knowledge search, jobs, and usage.

### API request visibility and limits

- Current API request counters are aggregate records. They do not provide useful per-request history.
- Existing middleware observes bearer-JWT context; API-key identity is resolved in the external API dependency, after middleware processing. Confirm and fix API-key request metering and rate limiting so machine calls are attributed to the correct company/key.
- Add a durable, privacy-conscious API request log or event ledger with request ID, company/key IDs, route, method, response code, latency, timestamp, and safe error category. Do not store API secrets or unrestricted request/response bodies.
- Ensure limits are applied to API-key requests and that quota/rate-limit responses are documented and consistent.

### Keys and permissions

- Existing create-key UI sends only a name and uses broad backend defaults. Define supported scopes and least-privilege defaults before surfacing scope controls.
- Existing key records do not model test/production environment. Add only after defining key semantics and migration behavior.
- Ensure secrets are shown only once, never returned by list endpoints, and never written to logs or analytics.
- Revoke/rotate operations need explicit confirmation, clear completion/error states, and documented effects on running integrations.
- Avoid promising key expiration if the UI cannot set it; wire expiration into request validation if enabled.

### Knowledge reliability

- Current upload uses direct `fetch` without an authorization header and swallows request failures. Route it through the shared typed API client or an authenticated upload client and surface failures.
- Current file storage is local. Move uploads to a private durable object-storage adapter, retaining local storage only as an explicit development option.
- Configure Qdrant via a required service URL/key in deployed environments; remove implicit local embedded storage in multi-worker deployments.
- Validate allowed file types, maximum size, and safe extraction behavior. Show clear unsupported/corrupt-file errors.
- Keep database rows and vectors consistent across re-ingest, replacement, failed jobs, and deletion. Make ingestion retryable and idempotent.
- Ensure search and all knowledge inspection endpoints filter by company on both SQL and Qdrant sides.

### Product fit and truthful dashboard metrics

- The current dashboard is a support operations view. The API customer needs integration state, usage, keys, and knowledge status first.
- Retain ticket functionality where it represents support records created through the API, but move ticket-queue operations out of the developer overview. Keep a ticket data area only if customer developers need it for debugging/inspection.
- Replace static indicators (for example, “4 agents active”) and ticket-first copy with data-backed developer and API information.
- Do not label API requests as successful integrations unless success criteria and server-side metrics support that label.
- Avoid shipping charts for request logs or errors until those metrics are captured reliably.

## 5. Target portal information architecture

Keep the current authenticated TanStack route group and shell. Suggested portal navigation:

| Route | Page | Purpose |
| --- | --- | --- |
| `/dashboard` | Developer overview | Onboarding status, API usage summary, current limits, recent API activity, knowledge indexing status, and quick links. |
| `/api-keys` | API keys | Create/manage scoped keys, environment, expiry if supported, rotate/revoke, reveal newly-created secret once. |
| `/knowledge-base` | Knowledge | Sources, documents, upload, status/retry, search preview, replace/delete, ingestion details. |
| `/usage` | Usage and API activity | Period trends, limits, request history/errors/latency once captured, AI usage/costs where applicable. |
| `/integrations` | Integrations | Webhooks and optional widget/email integration configuration, with connection status and clear supported behavior. |
| `/team` | Developers and roles | Members, invitations, access role management. |
| `/settings` | Company settings | Company profile, plan/entitlement summary, notification preferences, security and account settings. |
| `/docs/*` | Public docs | Remain publicly accessible; add portal links to docs without duplicating the documentation product. |

Route names can be adjusted to fit existing patterns. The goal is clear navigation and a developer-first hierarchy, not a particular URL spelling.

### Developer overview content

Prioritize:

1. A compact first-integration checklist: create a key, make a first API call, add company knowledge, try retrieval/AI when supported.
2. API request count for the selected period and current quota/rate limit.
3. Recent request outcomes and error counts when request telemetry is available.
4. Knowledge document count and ingestion states, with a direct link to repair failed items.
5. API key status summary (active/revoked/expiring), never the key secret.
6. Plan/usage context without fake trends or decorative “active” states.

Use existing dashboard card/chart/table patterns. Empty states should explain the next action, such as “Create your first API key” or “Upload a knowledge document.”

## 6. UI/UX direction: preserve the implemented experience

Use the authenticated app UI as the primary visual reference:

- Keep the existing compact left sidebar, topbar, responsive mobile sidebar, content max-widths, and page padding.
- Keep shadcn/Radix controls, existing CSS design tokens, Lucide icons, card/table/badge patterns, rounded corners, subtle borders, and existing muted/primary colors.
- Preserve the existing typography scale, compact operational density, hover states, skeleton loading patterns, and restrained Framer Motion transitions.
- Continue the existing pattern of clear page title/description, right-aligned primary action, and sectioned content.
- New forms and dialogs should use the same Button, Input, Label, Dialog, AlertDialog, Select, Tabs, Badge, Table, Progress, Skeleton, and Sonner patterns already in the project.
- Use the warm public-site palette/code-block style only where it naturally connects to developer code samples or docs. Do not restyle the authenticated portal to match the marketing site.
- Retain responsive single-column behavior on mobile and prevent horizontal page overflow; make tables/code areas locally scrollable when needed.
- Use motion for useful state changes only. Respect reduced-motion settings.
- Do not build new decorative dashboard illustrations or fake live data.

## 7. API and backend work plan

### 7.1 Define product API contract

Before adding new screens or docs, agree on the Phase 2 API operations and schemas:

- Keep `POST /v1/tickets` and `GET /v1/tickets/{ticket_id}` only if those are intended product capabilities.
- Decide the supported answer/AI workflow and its lifecycle before designing an answer endpoint. Public marketing currently marks `/v1/answers` as planned; do not flip that label until implementation and safety policy exist.
- Define company knowledge operations: upload or signed upload, list/status, retry/re-index, delete, search/retrieval, and any grounded-answer call.
- Define whether knowledge administration uses company user bearer auth, machine API key scopes, or both. Never make the current optional/default-tenant endpoints the production contract.
- Define request IDs, error formats, pagination, rate-limit headers, idempotency behavior, and API versions.
- Generate or validate OpenAPI and use it as the reference for portal documentation and typed frontend clients.

### 7.2 API key model and authentication

- Keep hash-at-rest and one-time secret reveal.
- Add least-privilege scopes for every supported resource/action; map each endpoint to a required scope.
- Add environment labels (test/production) only with clear server-side behavior, unique key prefixes, and safe migration defaults.
- Consider per-key optional expiry, last-used visibility, and key notes/description.
- Implement a shared API-key principal containing company ID, key ID, scopes, and environment.
- Add key lifecycle audit events without recording secret values.
- Attribute rate limits and usage to verified company and key identity.

### 7.3 Request logging, usage, and quotas

- Introduce a request-event table/stream appropriate to expected volume; retain monthly aggregate tables for fast summaries if useful.
- Record request metadata after authentication and outcome is known, including server-generated request ID and latency.
- Redact credentials and avoid storing sensitive user ticket/knowledge content by default.
- Add portal endpoints for paginated company-scoped request history and aggregate status/latency counts.
- Reconcile aggregate counts with underlying events and define how retries, internal health checks, and failed requests count.
- Enforce company plan limits and rate limits at the API boundary, including API-key calls.
- Show a useful, honest response when limits are reached and link to plan/support information only when those flows exist.

### 7.4 Knowledge API and pipeline

- Add customer-authenticated knowledge-management endpoints if the current `/knowledge/*` routes are not hardened for this usage.
- Add narrowly scoped machine API endpoints for programmatic use based on the agreed product contract. Potential resource operations include knowledge-source/document registration, status retrieval, retry, delete, search, and grounded query; their schemas must be finalized before documentation.
- Enforce company identity from authenticated principal for every operation.
- Add file size/type validation, durable private storage, secure extraction, ingestion job status, retry and idempotency, and complete delete semantics for both object and vectors.
- Use Qdrant service configuration and organization filters.
- Return source/citation identifiers for grounded results if the API supports answers.

### 7.5 Human portal APIs

- Retain and harden the existing dashboard endpoints for keys, knowledge, usage, settings, and team.
- All routes require a signed-in human membership and role permission.
- Scope every read and write query by the company in that persisted membership.
- Use typed response schemas and consistent errors; stop returning broad ORM objects or resource data before scope checks.

## 8. Frontend refactor sequence

### Step 1 — Establish route and permission boundaries

- Inventory all `_app` pages, sidebar links, queries, and API dependencies.
- Preserve the separate `_public` site/docs layout.
- Put company membership/session checks in the authenticated route boundary and enforce authorization again in the backend.
- Confirm onboarding redirects from Phase 1 signup/login into the portal's developer overview.
- Add route-level handling for unauthenticated, forbidden, loading, and expired-session states.

### Step 2 — Reorganize navigation and account shell

- Rename “SupportOps” shell labeling to RelayAI developer portal terminology.
- Replace static “4 agents active” status with a real capability/status signal or remove it.
- Move API Keys out of long Settings into its own first-class route.
- Add first-class Knowledge, Usage/API Activity, Integrations, Team, and Company Settings destinations.
- Retain ticket/customer/AI operations only where agreed product contract needs them; move debugging-oriented resources under a clear API data area instead of making ticket queue the portal's primary identity.
- Reuse existing Sidebar, MobileSidebar, Topbar, AppShell, cards, KPI, and table styles.

### Step 3 — Refactor developer overview

- Replace ticket-centered KPIs and feed with API integration signals and knowledge readiness.
- Reuse `KpiCard`, chart containers, skeletons, recent-activity style, and responsive layout.
- Define every metric's source, time window, empty state, and failure behavior.
- Add an onboarding checklist that disappears or becomes a compact status summary when complete.
- Do not use fabricated live-state numbers or status animations.

### Step 4 — Finish API keys

- Build key list table with name, masked prefix, scopes, environment, status, last use, expiry (if supported), and created date.
- Add create-key dialog with name, environment, and minimum scopes allowed by the current role.
- Show the newly created secret exactly once in a dedicated copyable dialog with an explicit “save now” warning; never put it in query cache or show it again on list.
- Add confirmed revoke/rotate flows, pending/error/success states, and query-cache invalidation.
- Provide copyable server-side setup examples that use environment variables, following the existing docs/code panel conventions.

### Step 5 — Finish knowledge workspace

- Preserve the existing upload, source, search, and chunk inspection concepts.
- Improve upload with authenticated request, allowed type/size display, progress, success/error feedback, duplicate handling, and selected source.
- Show ingestion states (queued, ingesting, ingested, failed) with retry and useful error details.
- Add source/document create, replace/re-index, and delete interactions with confirmation.
- Add knowledge search preview with source and citation metadata; clarify whether preview uses the same retrieval path as API requests.
- Provide a clear route to API docs for programmatic knowledge management when such endpoints ship.

### Step 6 — Usage and API activity

- Keep existing aggregate usage and plan-limit presentation where accurate.
- Add period filters and real API request list with status, route, timestamp, duration, and request ID after backend request logging is ready.
- Add error summaries and latency views only after metric definitions and event collection are verified.
- Include a request detail drawer only for safe metadata; do not expose secrets or customer payloads by default.
- Separate API request usage from AI token/model costs and document units.

### Step 7 — Team, integrations, and company settings

- Reuse existing team invitation/member flow after membership authorization is hardened.
- Add clear role descriptions and prevent unauthorized key, plan, and integration changes.
- Move webhook, widget, and email configuration into Integrations if those features remain part of the API product; preserve them only where their customer value and supported state are clear.
- Keep plan/usage read-only if no actual self-service billing flow exists. Do not show dead upgrade buttons.
- Keep company details and notification preferences in Settings.

### Step 8 — Align public docs and onboarding

- Update public quickstart and API reference when each endpoint is implemented and stable.
- Keep future endpoints explicitly marked planned until then.
- Add links from portal empty states to the corresponding docs page.
- Keep sample language, colors, code block, and copy controls consistent with the existing public docs while using the authenticated portal shell.

## 9. Suggested route and module organization

Follow the existing file-based TanStack routing and conventions; routeTree output is generated and must not be edited by hand.

```text
frontend/src/routes/_app/
  dashboard.tsx              # developer overview (refactor existing)
  api-keys.tsx               # first-class API credential management
  knowledge-base.tsx         # refactor existing KB workspace
  usage.tsx                  # aggregate usage and API request activity
  integrations.tsx           # supported API integrations/webhooks
  team.tsx                   # members and invitations
  settings.tsx               # company profile and account preferences
  tickets.tsx                # retain only if part of the agreed developer product
  customers.tsx              # retain only if part of the agreed developer product

frontend/src/components/developer/
  OnboardingChecklist.tsx
  ApiKeyTable.tsx
  CreateApiKeyDialog.tsx
  RevealApiKeyDialog.tsx
  RequestActivityTable.tsx
  UsageSummary.tsx
  KnowledgeDocumentTable.tsx
  IngestionStatusBadge.tsx
  EmptyState.tsx
```

The exact file split can follow component size and existing conventions. Keep reusable data fetching in `frontend/src/lib/queries.ts` and typed API operations in `frontend/src/lib/api/client.ts`; do not place raw untyped `fetch` calls in page components.

## 10. Data model and migrations

Use reviewed, forward-only migrations with safe rollout defaults.

- Extend API key records with environment, optional expiry metadata, and audit fields if approved.
- Add or normalize company membership and permission representation if current single-company user role cannot support developer roles safely.
- Add API request event/log storage with retention policy, indexing by company/time/request ID, and safe metadata fields.
- Add durable file object key/provider metadata to knowledge documents; migrate existing local paths or retain a development adapter.
- Ensure knowledge job states and vector references can support retry, replacement, and deletion.
- Define plan entitlements independently from client-editable workspace settings.
- Do not migrate data destructively; use expand/backfill/contract where compatibility requires it.

## 11. Security, privacy, and reliability requirements

- API keys are hashed at rest and only returned at creation/rotation. Redact them from logs, analytics, errors, and client telemetry.
- Server API credentials stay server-side; examples must not place secret keys in browser bundles.
- Human portal access requires verified, active company membership. Company owner role cannot be accepted from a client-supplied organization or role field.
- API machine requests derive tenant identity from a verified key. Scopes are checked for each route/action.
- Company scoping applies to SQL, object storage keys, Qdrant filters, background jobs, logs, and exports.
- Uploads have size/type limits and safe parsing. Object storage is private. Deletion removes source data, chunks, and vectors according to policy.
- Request logs minimize data and have a stated retention period.
- API quotas and rate limits apply to machine keys consistently across workers.
- Key rotation/revocation takes effect predictably and is auditable.
- Secrets/config fail fast in production; no development fallback identity or shared default tenant is exposed.

## 12. Verification and completion criteria

### Security and tenant isolation

- Anonymous portal requests fail; invalid/expired human sessions fail.
- Company A cannot list, rotate, revoke, inspect, search, retry, or delete Company B resources.
- API key scope and environment restrictions are enforced at every API endpoint.
- Revoked/expired keys fail, and keys never appear in logs/list responses.
- Tenant-isolation tests cover key management, knowledge, API reads/writes, request logs, usage, and worker jobs.

### API and usage

- OpenAPI accurately describes live endpoints and schemas.
- API-key requests are counted under the correct company/key.
- Rate/plan limits produce documented, stable errors.
- Request activity data reconciles with aggregate metrics according to documented counting rules.
- Request logs contain no secret or unrestricted customer content.

### Knowledge

- Upload validates size and file type, authenticates the user, and returns understandable failures.
- Ingestion status, retry, replacement, and deletion behavior persist correctly across worker restart.
- Search never returns another company's vectors or documents.
- Deleted/replaced sources do not leave visible stale vectors.

### UX and functionality

- Main navigation reflects developer tasks and works on desktop/mobile.
- Overview and all new screens use the current authenticated UI system.
- API keys, knowledge management, usage/activity, team, and settings have loading, empty, error, success, and confirmation states as relevant.
- No false online indicators, fake charts, dead controls, or unsupported product claims remain.
- Existing public pages and public documentation remain functional and consistent with shipped API features.

### Project quality

- Database migrations apply on the target PostgreSQL configuration.
- Relevant backend and frontend checks pass in CI before release.
- Review the diff for backward compatibility, secret handling, tenant scoping, and unintended changes to Phase 1 or Phase 3 surfaces.

## 13. Delivery order and release gates

1. **Gate A — Security baseline:** Close the development-token, optional-auth/default-tenant, membership, and tenant-query gaps before exposing company data.
2. **Gate B — API contract and telemetry:** Agree on supported endpoint/scope behavior; implement authenticated request metering, limits, request IDs, and safe request logs.
3. **Gate C — Knowledge durability:** Secure uploads; configure durable object storage and Qdrant service; make ingestion and deletion reliable.
4. **Gate D — Portal refactor:** Reorganize navigation, overview, API keys, knowledge, usage, integrations, team, and settings using the current UI patterns.
5. **Gate E — Public integration docs:** Update quickstart/reference only for stable shipped features; keep planned APIs clearly labeled.
6. **Gate F — Tenant and UX verification:** Complete security matrix, migration checks, responsive/accessibility review, and CI checks before customer launch.

Do not launch the developer portal with customer credentials or company documents until Gate A passes. API logs and usage charts must not be presented as reliable until Gate B is complete.

## 14. Product decisions required during implementation

1. Which API capabilities are core in Phase 2: ticket intake/read, direct knowledge management/search, grounded answers, or all of these?
2. Should knowledge upload/administration use the human portal session, API keys, or both? Define separate least-privilege permissions if both.
3. Do API keys need test/production environments immediately, and should test keys use isolated data?
4. Which company roles can create/revoke keys, manage knowledge, view usage, invite developers, and manage billing?
5. What request-log retention and payload privacy policy should apply?
6. Are webhooks, widgets, email intake, and ticket queue screens core integrations for API customers or legacy support-operations features?
7. Is billing self-service part of Phase 2, or should the portal show plan/limits and direct customers to contact support?

Resolve these decisions before adding controls that imply a capability or permission that the backend does not support.

## 15. Explicit out-of-scope items

- Public landing/docs/auth work already defined for Phase 1, except updating documentation to reflect Phase 2 APIs that actually ship.
- RelayAI platform-admin company management, account suspension, and platform-wide controls (Phase 3).
- A broad backend rewrite or microservice split.
- Turning RelayAI into a hosted support-agent workspace as the primary customer product. Existing ticket operations should remain only where they support the agreed API product.
- Official SDK packages unless explicitly scheduled as a separate deliverable; initial examples can use standard HTTP clients and cURL.
