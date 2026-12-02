# Phase 3 Implementation Plan — RelayAI Platform Admin

## 1. Objective

Build a restricted operations portal for RelayAI's platform owner and authorized operators. It must allow them to manage API customer companies, plans and entitlements, API access, and platform health without reusing a customer-company account or exposing administrative controls to company owners and developers.

Phase 3 is the internal control plane for the API business. It is separate from:

- The public RelayAI website from Phase 1.
- The customer developer portal from Phase 2.
- The APIs called by customer company backends.

Use the product model in [`role archecture.md`](role%20archecture.md) and treat [`phase2implementationplan.md`](phase2implementationplan.md) as the dependency contract for customer, usage, API-key, and knowledge data.

## 2. Current baseline

### Existing foundations to reuse

- The backend has company/organization records, customer-company users, plan settings, API keys, usage aggregates, request logs, integrations, and tenant-level audit records.
- The developer portal now has a distinct authenticated route group and layout, API key, knowledge, integrations, team, usage, and settings screens.
- Human portal authentication has a persisted-company-user check (`require_portal_user`) and company role dependency helper (`require_portal_roles`).
- API-key authentication and usage/request-log services provide potential sources for platform-level operational summaries.
- The frontend already has shared sidebar, topbar, responsive layout, card, table, status badge, chart, dialog, and confirmation patterns.

### Missing platform-admin capability

- There is no `platform_admin` principal, protected admin route group, or platform-admin API router in the inspected code.
- Customer-company users are stored with company roles such as `admin`, `manager`, and `agent`; no global role should be inferred from those values.
- Organization records do not currently expose a company lifecycle state such as active or suspended.
- Existing audit records are primarily scoped to tenant activity and are not a complete platform-admin audit trail.
- No platform dashboard currently lists all API customer companies or manages global plans, entitlements, or access.

Phase 3 must add these capabilities without weakening the Phase 2 company boundary.

## 3. Actors and access rules

### Platform owner/operator

Can access the platform-admin portal and manage customer companies and service operations. This permission is granted by an explicit platform-admin provisioning process, not by a public signup field, company invitation, company plan, or customer-company `admin` role.

### Additional platform staff (optional)

If more operators are added, define narrow permissions such as support, billing, or operations. Do not give every staff member unrestricted access merely because the first version has one owner.

### Customer-company owner/developer

Can access only their company's developer portal and resources. They cannot enumerate, inspect, suspend, or change another company, and they cannot access platform-admin routes or APIs.

### Machine client

Customer backend API keys remain scoped to their company and supported API permissions. API keys never authorize platform-admin operations.

## 4. Platform-admin portal information architecture

Use a separate route group and layout, for example:

| Route | Page | Purpose |
| --- | --- | --- |
| `/platform-admin/login` | Operator sign-in | Authenticate a provisioned platform operator with required stronger account protection. |
| `/platform-admin` | Platform overview | Show reliable platform-wide company, request, error, usage, and service-health summaries. |
| `/platform-admin/companies` | Company directory | Search, filter, and paginate all API customer companies. |
| `/platform-admin/companies/$id` | Company detail | Inspect one company's account, plan, usage, keys metadata, integrations, and audit history. |
| `/platform-admin/plans` | Plans and entitlements | Manage the authoritative product plan catalog and entitlement values. |
| `/platform-admin/usage` | Platform usage | Compare usage across companies and inspect API health trends. |
| `/platform-admin/audit` | Platform audit trail | Search and review privileged operator actions. |
| `/platform-admin/operations` | Service operations | Review API, worker, storage, vector, and integration health signals that are actually collected. |

Keep route names adaptable to the installed TanStack Router conventions. Do not edit the generated route tree by hand.

## 5. Admin workflows

### 5.1 Find and inspect a customer company

- Search by company name, slug, company ID, or owner email.
- Filter by lifecycle status, plan, signup date, recent activity, and usage state.
- Paginate results and show safe summary information only.
- Open a company detail page with company identity, creation date, current status, plan, configured limits, recent usage, API request health, active key metadata, knowledge usage, integrations, and relevant audit events.
- Never show raw API key secrets; show only safe key identifiers/prefixes and lifecycle status.

### 5.2 Suspend or restore a company

- Support explicit states such as `active`, `suspended`, and `closed` with documented transition rules.
- Require a reason, confirmation, and actor attribution for suspension and restoration.
- Record the before/after state and effective timestamp in a durable audit record.
- Enforce suspension centrally: block new API-key requests and new portal access, prevent new ingestion/AI work, and ensure queued jobs have deterministic handling.
- Preserve company data during suspension. Define separate retention/deletion policy for closed accounts.
- Show suspension state and reason to the operator; show a clear, non-sensitive account-disabled message to the company user or API client.
- Do not mass-delete or rewrite API keys during suspension. Company state should disable access centrally; key revocation remains a separately audited action.

### 5.3 Manage plans and entitlements

- Maintain an authoritative plan catalog with stable plan IDs and explicit entitlements.
- Support limits relevant to the shipped product, such as API request volume/rate, AI usage, knowledge documents/storage, and allowed capabilities.
- Assign a plan to a company with a reason and audit record.
- Keep Stripe or other provider subscription state synchronized through verified, idempotent provider events if billing automation is enabled.
- Clearly distinguish a manual support override from provider-backed subscription state.
- Do not trust company-editable settings as a grant of higher entitlements.
- Show effective plan/limits and why they apply; preserve history for plan and entitlement changes.

### 5.4 Respond to API or integration problems

- Inspect a company's recent request counts, status codes, latency, rate-limit activity, and request IDs using Phase 2 telemetry.
- Filter by date, environment, route, API key identifier, and status group where collected.
- Show only safe request metadata; do not expose API key material or unrestricted customer request bodies by default.
- Inspect integration and background-job status from existing operational records.
- Link to a runbook or relevant event details when available; do not display fake service-health indicators.

### 5.5 Revoke a compromised API key

- Permit a platform operator to revoke a key in an explicit emergency or support flow.
- Require reason, confirmation, actor ID, target company/key ID, and timestamp.
- Record the event in the platform audit trail and make revocation effective at the API authentication boundary.
- Never reveal the original key value.

### 5.6 Support access to customer data

- Default support workflow is metadata-only.
- If inspecting tenant content becomes necessary, require an explicit, reasoned, time-limited support-access grant, with a visible active-access indicator and audit trail.
- Prefer read-only access. Require a separate, strongly confirmed action for data mutation.
- Do not implement silent impersonation or reuse the customer's bearer token.
- Provide a way to expire/revoke support access and review who accessed what.
- Consider a second-operator approval for especially sensitive access once the operator team grows.

## 6. Admin UI/UX direction

Use the current authenticated RelayAI developer portal as the visual reference. The platform-admin screens should feel like part of the same product while clearly identifying that the operator is in a privileged control plane.

- Reuse the existing compact sidebar/topbar structure, typography, spacing, CSS variables, card/table layouts, status badges, filters, skeletons, form controls, dialogs, alerts, and responsive mobile navigation.
- Use familiar dashboard metrics and chart styling where metrics have a documented data source.
- Use a distinct, persistent “Platform Admin” label and a visible operator/account menu so privileged context is never ambiguous.
- Provide a clear route back to the developer portal only if the operator also has a separate customer-company account; do not silently switch identity or tenant.
- Make company directories dense but readable with search, filter chips/selects, sortable columns, pagination, and responsive overflow handling.
- Use explicit state labels and strong confirmation dialogs for suspend/restore, plan changes, key revocation, and support access.
- Require an action reason in the dialog for high-impact changes and summarize the exact target and effect before confirmation.
- Include empty, loading, error, permission-denied, and stale-data states.
- Do not add decorative live dots, fake online counts, or unverified health claims.
- Use the existing theme and icon set. Avoid introducing a separate visual system or unnecessary dependencies.
- Preserve keyboard access, visible focus, readable contrast, and reduced-motion behavior.

## 7. Identity and authorization architecture

### Separate platform identity

Use a separate platform-admin identity boundary. The preferred model is a dedicated `platform_admins` table or a clearly separated global-principal model rather than putting `platform_admin` into the customer-company role field.

The principal should have:

- Stable operator ID, email, active status, and authentication credential/session metadata.
- Explicit platform role/permissions.
- MFA enrollment/state and recovery metadata.
- Created/updated timestamps and last-authenticated time.
- No implicit company membership.

Create the first platform admin only through a one-time, controlled bootstrap procedure or an operator-only provisioning command. Do not create it through `/organizations`, public signup, invitations, a seeded generic admin password, or a request body value.

### Authentication protections

- Require MFA for platform admins before production access; use step-up verification for suspension, entitlement overrides, key revocation, and support access.
- Use secure session lifetime, revocation, CSRF protection for cookie sessions, and rate limits on operator sign-in.
- Require recent authentication for high-impact changes and expire unused admin sessions.
- Disable development token-minting paths in production.
- Validate operator status and permissions server-side on every admin API request.
- Avoid relying on frontend route guards or role values cached in the browser.

### Authorization policy

- Add a dedicated `require_platform_admin` dependency that loads an active platform principal from trusted server-side identity.
- Add granular permission dependencies if support/billing/operations roles are introduced.
- Place admin endpoints under a clearly separated prefix such as `/platform-admin/api/...` or `/internal/admin/...`.
- Ensure customer-company routers cannot infer platform access from a company role.
- Use tenant-scoped services for company detail data. Global access should be explicitly passed through platform-admin application services and audited.

## 8. Backend modules and API contracts

### Platform-admin API groups

- `GET /platform-admin/api/overview`: aggregate platform metrics with explicit time windows and definitions.
- `GET /platform-admin/api/companies`: filtered, paginated company directory.
- `GET /platform-admin/api/companies/{company_id}`: safe company details and operational summaries.
- `POST /platform-admin/api/companies/{company_id}/suspend` and `/restore`: reasoned lifecycle transitions.
- `GET/POST/PATCH /platform-admin/api/plans`: plan catalog and entitlements, guarded by appropriate permissions.
- `POST /platform-admin/api/companies/{company_id}/plan`: assign/override a company's effective plan with reason.
- `GET /platform-admin/api/companies/{company_id}/requests`: scoped operational request metadata.
- `POST /platform-admin/api/companies/{company_id}/api-keys/{key_id}/revoke`: emergency key revocation.
- `GET /platform-admin/api/audit`: filtered platform audit history.
- Support-access grant/revoke endpoints only if the controlled support workflow is approved for this phase.

These route examples define an interface direction; finalize naming and schemas from the current API conventions before implementation.

### Service boundaries

- Route handlers validate input and call platform application services.
- Application services enforce operator permission, business rules, transaction boundaries, and audit recording.
- Repositories own query patterns; company detail queries should explicitly join/filter by company ID.
- Plan entitlement checks are shared with the Phase 2 API boundary so a changed entitlement is enforced consistently.
- Suspension checks are centralized for human portal auth, API-key auth, ingestion submission, and background jobs.
- Platform metrics read from the Phase 2 usage/request ledgers and operational health systems; do not duplicate data into hand-maintained counters.

## 9. Data model and migrations

Plan forward-only migrations with safe defaults and reviewed rollback strategy.

### Platform identity and permissions

- `platform_admins` or equivalent distinct global principals.
- `platform_admin_sessions`/MFA credential metadata if not handled by a trusted identity provider.
- Optional permission/role mapping if more than one operator role is needed.

### Company lifecycle

- Add `status` to organizations/companies (`active`, `suspended`, optionally `closed`) with an explicit default for existing rows.
- Add status reason and transition metadata through a separate lifecycle/event table or audited transition record; avoid unbounded free-form secrets/PII.
- Define what is retained and what is deleted on suspension and closure.

### Plans and entitlements

- Normalize plan catalog and entitlement values if current settings store per-company limits only.
- Track effective plan source (provider, manual grant, trial, or migration default), effective dates, and override reason.
- Preserve plan transition history.
- Store verified provider event IDs/processing state for idempotent subscription synchronization where applicable.

### Platform audit trail

Add a distinct append-only platform audit record with fields such as:

- Audit event ID and timestamp.
- Actor platform-admin ID and permission used.
- Action and target resource type/ID, including company ID where applicable.
- Reason and request/correlation ID.
- Safe before/after summaries for lifecycle and entitlement changes.
- Outcome and failure metadata.

Do not place API keys, password/reset tokens, full customer payloads, or unnecessary PII in audit metadata. The existing tenant `AuditLogORM` has a customer-user foreign key and tenant purpose; do not force platform actors into it without a deliberate schema design.

### Support-access audit

If included, record grantor, target company, reason, allowed read/write scopes, expiry, approval state, each access event, and revocation. Access grant itself must not implicitly grant API key or platform-wide control.

## 10. Platform dashboard data and metrics

### Overview candidates

- Total companies by lifecycle state.
- New signups for a selected period.
- API requests, success/error counts, and latency percentiles for a selected window.
- Companies approaching or exceeding plan limits.
- Queue backlog and recent failed-job counts.
- Integration delivery failures and health only when those signals are collected.
- Service dependency readiness from real health checks.

For every metric, define its calculation, query/event source, time window, tenant inclusion rules, refresh interval, and empty/error behavior. Treat metrics as operational summaries, not a billing ledger, unless reconciliation rules establish that they are canonical.

### Company detail

- Company ID/name/slug, signup date, status, and owner contact.
- Effective plan, entitlement values, source, and current period usage.
- API request and error summary; key list metadata only.
- Knowledge document/chunk counts and ingestion failures.
- Integration state and recent delivery errors.
- Company-level account and integration events relevant to support.
- Actions allowed by the current operator permission.

Avoid exposing customer document contents, ticket messages, credentials, or full API request bodies as ordinary admin detail.

## 11. Operational and security workflows

- Every privileged mutation writes its audit event in the same transaction as the state change where possible. If an external action is involved, record intent/result and use an outbox or idempotent operation.
- Add idempotency to suspend/restore, plan assignments, and provider-event processing.
- Use optimistic concurrency/version checks where two operators could overwrite lifecycle or plan changes.
- Notify affected company owners of suspensions, restores, and plan changes where policy requires it; notification delivery failures must be visible.
- Provide safe previews before applying bulk actions; do not add bulk suspend/plan changes until individual workflows are safe and audited.
- Add alerting for repeated failed admin logins, privileged actions, unusual key revocation volume, and failed provider synchronization.
- Define operator runbooks for compromised keys, account suspension, plan correction, data access request, and service incident.
- Protect admin APIs with rate limiting, logs, and a separate alerting policy.

## 12. Implementation sequence

### Step 1 — Confirm policy and readiness inputs

- Confirm who receives platform-admin access and how the first operator is provisioned.
- Confirm MFA/session requirements and platform-admin permission groups.
- Confirm company lifecycle states and what suspended accounts can still access.
- Confirm authoritative billing/plan source and support-access policy.
- Verify Phase 2 request logs, usage, plan limits, and company scoping are reliable enough to operate on.

### Step 2 — Add platform identity and authorization

- Add separate platform principal and bootstrap path.
- Add secure admin sign-in/session lifecycle, MFA, rate limiting, and audit of authentication events.
- Add `require_platform_admin` and permission dependencies.
- Add negative authorization coverage proving company roles/API keys cannot call platform endpoints.

### Step 3 — Add company lifecycle and platform audit foundation

- Add organization status and forward-only migration.
- Implement lifecycle transition service, transactional audit writes, reason capture, and user-facing/API behavior when suspended.
- Enforce status at portal auth, API-key auth, and job submission/processing.
- Add platform audit list/detail read APIs.

### Step 4 — Build company directory and detail pages

- Add filtered/paginated global company queries and company detail summaries.
- Build platform-admin route group and shell using current RelayAI UI primitives.
- Implement directory search/filter/sorting, status badges, company detail tabs/sections, and safe actions.
- Hide sensitive controls based on permission while preserving backend enforcement.

### Step 5 — Add plans, entitlements, and key operations

- Establish the plan catalog and effective entitlement calculation shared with Phase 2.
- Add audited plan assignment/override and subscription reconciliation if billing is configured.
- Add emergency key revocation with reason and immediate API enforcement.
- Ensure customer company settings cannot grant their own higher plan.

### Step 6 — Add operations overview and support workflow

- Build platform metrics from verified Phase 2 request/usage and worker/integration records.
- Add company-level operational views and links to safe request IDs.
- Add support-access grant only if approved; make it read-only and time-limited by default.
- Document runbooks and alert rules for operator actions.

### Step 7 — Harden, verify, and release

- Run tenant isolation, role-negative, lifecycle, audit, plan-enforcement, and API-key revocation tests.
- Review UI responsiveness, keyboard use, status/actions, and error states.
- Verify migrations and rollback/forward recovery in PostgreSQL.
- Validate production environment configuration, MFA enforcement, secrets, logs, and alert delivery.
- Release to the platform owner first; add other operators only after role permissions and audit review.

## 13. UI route organization proposal

Adapt to TanStack Start file routing and keep the generated route tree generated.

```text
frontend/src/routes/_platform-admin.tsx
frontend/src/routes/_platform-admin/
  index.tsx
  companies.tsx
  companies.$id.tsx
  plans.tsx
  usage.tsx
  audit.tsx
  operations.tsx

frontend/src/components/platform-admin/
  PlatformAdminShell.tsx
  CompanyTable.tsx
  CompanyStatusBadge.tsx
  CompanyFilters.tsx
  SuspendCompanyDialog.tsx
  PlanAssignmentDialog.tsx
  AdminAuditTable.tsx
  MetricDefinitionHint.tsx
```

The platform admin route guard and shell must be separate from `_public` and `_app`. The shell may reuse existing visual components, but it must display a persistent privileged-context label.

## 14. Verification and acceptance criteria

### Access control

- Anonymous users cannot access platform-admin UI data or APIs.
- Customer company owners, developers, and API keys receive `403` for platform-admin APIs.
- A platform admin cannot accidentally gain a customer company session just by opening company detail.
- Platform permissions are checked from trusted server-side identity for every operation.
- MFA is required before production access and step-up checks protect high-impact actions.

### Company lifecycle

- Only authorized platform operators can suspend/restore a company.
- Reason, actor, target, timestamp, and before/after state are recorded.
- Suspended companies cannot create new API or portal work; behavior for already queued jobs is deterministic and documented.
- Restore re-enables access without losing customer data or silently changing keys/plans.

### Plans and credentials

- Entitlement changes are enforced by the same policy used by the customer API.
- Company owners cannot grant themselves paid entitlements through editable settings.
- Platform key revocation takes effect immediately and records a reason; no secret is revealed.
- Provider events are signature-verified, idempotent, and reconciled if billing is active.

### Audit and privacy

- Every privileged mutation and support-access event is attributable and searchable.
- Audit records contain no credentials or unnecessary customer payload.
- Ordinary company detail screens show metadata only; sensitive access requires a separate grant.

### UI and operations

- Directory filters, pagination, detail pages, action confirmations, and empty/loading/error states work.
- Metrics have definitions, real data sources, time windows, and accurate empty states.
- Responsive layout and keyboard-accessible controls work at desktop and mobile sizes.
- No false health indicator or dead operator action is displayed.

## 15. Release gates and dependencies

1. **Gate A — Phase 2 data quality:** Company-scoped request logs, usage aggregates, key state, and plan limits are trustworthy and have definitions.
2. **Gate B — Privileged identity:** Separate platform principal, bootstrap process, MFA, and backend permission checks work.
3. **Gate C — Audited state changes:** Status, plan, and key operations are transactional/idempotent and logged in the platform audit trail.
4. **Gate D — Enforcement:** Suspension and entitlements are enforced in API-key auth, portal auth, and background work.
5. **Gate E — Operator UI:** Directory, detail, plan, usage, audit, and operations views use verified sources and safe defaults.
6. **Gate F — Production operations:** Alerts, runbooks, backup/restore, and operator access review are complete.

Do not expose the admin portal to customer roles or make high-impact controls available before Gates B–D pass. Do not present platform-wide usage or health as reliable until Gate A is satisfied.

## 16. Decisions to settle

1. Will you be the only platform admin at launch, or are support/billing/operations roles required immediately?
2. Will platform-admin authentication use the existing account system with a distinct global principal, or a dedicated identity provider?
3. Which MFA method and recovery process will be required?
4. What are the precise suspension effects on API calls, portal login, in-flight jobs, data retention, and billing?
5. Which system is authoritative for plans: RelayAI's plan catalog, Stripe subscription state, or a defined combination?
6. What support access to tenant data is permitted, who approves it, and how long can it last?
7. What retention window applies to platform audit events and request metadata?

Resolve these policy choices before implementing the related controls. Keep permission checks and audit requirements in the backend regardless of the chosen UI.

## 17. Explicitly out of scope

- Redesigning the public marketing site or customer developer portal.
- Customer-company ticket operations as a hosted helpdesk product.
- Unrestricted platform-admin impersonation of a customer.
- Direct access to or display of customer API secrets.
- Broad microservice decomposition before measured scale requires it.
- Automatic plan upgrades or billing actions that are not backed by verified provider events and an agreed policy.
