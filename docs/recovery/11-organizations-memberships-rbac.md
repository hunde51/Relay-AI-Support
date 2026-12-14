# Organizations, Memberships & RBAC

**Date:** 2026-12-14
**Branch:** `recovery/relayai-stabilization` (builds on doc 10; that work is partly uncommitted and is preserved)
**Scope:** organization lifecycle, membership lifecycle, invitations, company RBAC (admin / developer / viewer), platform-admin separation, tenant-isolation audit.

---

## 1. Stage 1 audit — what exists today

### Data model (kept: no membership table)

| Table | Relevant columns / constraints | Notes |
|---|---|---|
| `organizations` | `slug` unique (`ix_organizations_slug`), `status` (`active`/`suspended`), `suspended_*` | No closure fields. |
| `users` | `organization_id`, `role` (default `'agent'`), `is_active`, `token_version`, global unique email (doc 10) | No "removed" state. |
| `invitations` | `token_hash` (SHA-256, unique), `status`, `expires_at` (7 d), `invited_by_user_id`; **`UNIQUE (organization_id, email)`** | **Bug:** the full unique constraint means a revoked/expired invitation can never be reissued — the INSERT fails with an IntegrityError (raw 409/500). |
| `api_keys` | `organization_id`, `created_by_user_id` | **Keys are organization-owned**; the creator is recorded only for audit. |
| `audit_logs` | org, actor, action, resource, metadata | Used by API keys and AI approvals only. Platform actions use separate `platform_audit_logs`. |
| `refresh_sessions` | doc 10 | `revoke_all_sessions()` exists. |

### RBAC

- `app/core/rbac.py` is already the central registry, but defines **five** roles (`admin, manager, developer, agent, viewer`) and capability sets built from them.
- Hardcoded role comparisons outside `rbac.py`: `ai_service.py` ×3 (`("admin","manager")` for action approval), `settings.py::_require_admin_or_manager` (dead helper), `invitations.py::_require_admin` / `_require_admin_or_manager` (dead helpers), `api_keys.py` DELETE uses literal `("admin","developer")`, `settings.py` PATCH `/plan` uses literal `"admin"`.
- Default role for new users/invitations is `agent` (model + migration server default).
- Current notable grants vs. the spec: managers can invite and change settings; webhooks are admin-only (spec lets developers configure them); viewers may hit some write endpoints guarded only by `require_portal_user`? → verified: every write route uses `require_portal_roles`, read routes use `require_portal_user` (except `POST /knowledge/search` which is a read). Notifications `POST /{id}/read` is a per-user action.

### Invitations

| Requirement | Status |
|---|---|
| Hash-only token storage, 7-day expiry | ✅ |
| Only admins invite | ❌ admin **and manager** |
| Resend | ❌ no endpoint |
| Reissue after expiry / revocation | ❌ blocked by `uq_invitations_org_email` |
| One pending per (org, email), DB-enforced | ❌ (constraint covers all statuses) |
| Acceptance checks org is active | ❌ missing |
| Concurrent acceptance | ⚠️ second acceptor hits the global email index → 409, but the invitation transition itself is not a compare-and-set |
| Audit events | ❌ none |

### Membership lifecycle

- `GET /invitations/members` lists **active** members only (admin/manager).
- No endpoints for role change, deactivation, reactivation or removal; no last-admin protection anywhere.
- `require_portal_user` already rejects inactive users on every request; `revoke_all_sessions()` exists (doc 10).

### Organizations

- Slug = `slugify(name)` + 6 chars of base64(name) → deterministic; same name ⇒ `409 organization_exists` (doc 10). Spec requires automatic `company`, `company-2`, … with concurrency-safe retry.
- No "update organization" beyond `PATCH /settings/workspace` (check which fields), no closure request.
- Suspension: login/refresh blocked (doc 10), portal requests blocked in `require_portal_user`, `/v1` API keys blocked in `external.py`. Invitation acceptance **not** blocked.

### Platform admin

- Separate `platform_admins` table, separate JWT secret + audience, `require_platform_admin`; bootstrap only in development/test. Company roles never grant platform access. Suspend/restore companies, list companies/keys/audit exist. → Preserve; add tests only where missing.

---

## 2. Implementation plan

| Stage | Work |
|---|---|
| 2 — DB & org rules | New migration: drop `uq_invitations_org_email`, add partial unique index `uq_invitations_org_email_pending … WHERE status = 'pending'` (Postgres + SQLite both support partial indexes); normalize existing invitation emails; role data migration (see decision 1); `users.removed_at`; `organizations.closure_requested_at/by`. Slug generation `base`, `base-2`, … with IntegrityError retry. |
| 3 — RBAC | `CompanyRole` enum + `Permission` enum + one role→permission matrix in `rbac.py`; `require_permission(...)` dependency; replace every capability set and hardcoded comparison; 403 envelope for forbidden, 401 for unauthenticated (unchanged). |
| 4 — Invitations | Admin-only create/list/resend/revoke; resend rotates the token + resets expiry; expire stale pendings before inserting; acceptance = compare-and-set on `status='pending'` + org-active check, all in one transaction; audit events. |
| 5 — Membership | `GET /members`, `GET /members/{id}`, `PATCH /members/{id}/role`, `POST /members/{id}/deactivate`, `POST /members/{id}/reactivate`, `DELETE /members/{id}` (soft removal). Last-active-admin protection under a row lock on the organization (serialises concurrent demotions). Deactivation/removal revoke sessions + bump token version. |
| 6 — Organization | `GET/PATCH /organizations/current` (name only; slug unchanged), `POST /organizations/current/closure-request` with explicit confirmation; platform admin sees closure requests. |
| 7 — Isolation | Re-audit every org-owned query; fix the known `/ai/tools/{tool}/invoke` gap and anything else found; verify Qdrant filters, caches, Celery tasks. |
| 8 — Verification | Full suite, PG migration upgrade/downgrade, lint/type checks, docs. |

## 3. Stage progress

| Stage | Status |
|---|---|
| 1 — Audit | done (section 1) |
| 2 — DB & organization rules | done — migration `b8c9d0e1f2a3`, slug service |
| 3 — RBAC | done — `app/core/rbac.py`, `require_permission` on every router |
| 4 — Invitations | done |
| 5 — Membership lifecycle | done — `/members` |
| 6 — Organization lifecycle | done — `/organizations/current`, closure request, platform recover-admin |
| 7 — Security & isolation | done — 6 isolation defects fixed (section 7) |
| 8 — Tests & verification | done — section 9 |

## 4. Roles and permissions

Exactly three company roles (`CompanyRole`); one matrix (`ROLE_PERMISSIONS`); every route uses
`require_permission(Permission.X)`; no route compares role strings any more. The role is always read
from the `users` row on each request (`require_portal_user`), never from the token or the request body,
so a role change takes effect on the next request.

| Permission | admin | developer | viewer |
|---|---|---|---|
| read portal data (tickets, knowledge, usage, keys list, …) | ✓ | ✓ | ✓ |
| `TICKETS_WRITE`, `AI_RUN`, `KNOWLEDGE_WRITE` | ✓ | ✓ | |
| `API_KEYS_WRITE`, `INTEGRATIONS_MANAGE`, `WEBHOOKS_MANAGE`, `WIDGET_KEYS_MANAGE` | ✓ | ✓ | |
| `MEMBERS_MANAGE`, `INVITATIONS_MANAGE`, `ORG_SETTINGS_MANAGE`, `ORG_CLOSURE` | ✓ | | |
| `BILLING_MANAGE`, `AI_ACTIONS_APPROVE`, `WIDGET_KEYS_REVOKE` | ✓ | | |

* 401 = no / invalid / revoked token (`require_portal_user`); 403 `{"code": "forbidden"}` = authenticated but not permitted.
* Unknown roles fail closed (`has_permission` → False); DB CHECK constraints keep the set closed.
* Platform admin is a separate identity (`platform_admins` table, own JWT audience). A company token gets 401 on
  `/platform-admin/api/*`; a platform token gets 401 on company routes. `platform_admin` is not an assignable company role (422).

## 5. Endpoints

| Method & path | Permission | Notes |
|---|---|---|
| `GET /organizations/current` | any member | id, name, slug, status, plan, region, closure_requested_at |
| `PATCH /settings/workspace` | `ORG_SETTINGS_MANAGE` | name normalized (NFKC, whitespace collapsed, ≤100); **slug never changes** |
| `POST /organizations/current/closure-request` | `ORG_CLOSURE` | body `{confirmation: <slug>, reason?}`; 422 `confirmation_mismatch`; 409 if already requested |
| `DELETE /organizations/current/closure-request` | `ORG_CLOSURE` | 404 if none pending |
| `GET /members?status=all\|active\|deactivated&limit&offset` | `MEMBERS_MANAGE` | `X-Total-Count` header |
| `GET /members/{id}` | `MEMBERS_MANAGE` | 404 for removed members and other organizations' ids |
| `PATCH /members/{id}/role` | `MEMBERS_MANAGE` | 409 `last_admin` / `last_admin_self_demotion`; 422 `invalid_role` |
| `POST /members/{id}/deactivate` | `MEMBERS_MANAGE` | revokes all sessions; 409 `cannot_deactivate_self` / `last_admin` / `member_already_deactivated` |
| `POST /members/{id}/reactivate` | `MEMBERS_MANAGE` | 403 while the organization is suspended |
| `DELETE /members/{id}` | `MEMBERS_MANAGE` | soft removal (see section 6) |
| `GET /invitations?status=…&limit&offset` | `INVITATIONS_MANAGE` | default statuses pending/expired/revoked; `X-Total-Count` |
| `POST /invitations` | `INVITATIONS_MANAGE` | `{email, role}`; organization is always the inviter's |
| `POST /invitations/{id}/resend` | `INVITATIONS_MANAGE` | pending or expired only; new token + new 7-day expiry; old link stops working |
| `DELETE /invitations/{id}` | `INVITATIONS_MANAGE` | revoke |
| `GET /invitations/validate/{token}` | public | `valid=false` when expired/revoked/accepted or organization not active |
| `POST /invitations/accept` | public | `{token, name, password}` only; org + role come from the invitation |
| `GET /platform-admin/api/users` | platform admin | read-only, paginated, never returns credentials |
| `POST /platform-admin/api/companies/{cid}/users/{uid}/recover-admin` | platform admin | reason required; platform-audited; 404 if the user is not in that company |

Existing `GET /invitations/members` is kept for the current frontend (same data as `GET /members?status=active`).

## 6. Rules implemented

**Organizations.** Slugs: `company`, `company-2`, `company-3` … picked from existing slugs; a unique-index
collision (concurrent signup) rolls back and retries in a fresh transaction (5 sequential attempts, then
random suffix, 8 attempts max, then 409 `organization_slug_unavailable`). Same organization name is
therefore allowed (this replaces doc 10's `409 organization_exists`). Suspension (platform admin) blocks:
login, every portal request, `/v1` API keys, widget HTTP + widget socket, portal sockets, invitation
validation/acceptance, member reactivation, and email polling (no new tickets). Closure is a request
only — the organization stays active until a platform admin acts.

**Invitations.** 32-byte random token, only its SHA-256 is stored; 7-day expiry; email lower/trimmed;
DB partial unique index `uq_invitations_org_email_pending` = one *pending* invitation per (org, email);
stale pendings are expired before inserting so reissue after expiry or revocation works. Refused:
existing member of the org (`member_exists`), email registered anywhere (`email_already_registered`,
one org per user), invalid role. Acceptance in one transaction: organization must be active, then
compare-and-set `UPDATE … SET status='accepted' WHERE id=… AND status='pending' AND expires_at > now`
(exactly one concurrent acceptor wins), then user insert; any `IntegrityError` → rollback + 409.

**Members.** Last active admin is protected for demotion, deactivation and removal; the check runs
under `SELECT … FOR UPDATE` on the organization row, so two admins demoting each other concurrently
leave exactly one admin (verified on PostgreSQL). Admins cannot deactivate/remove themselves.
Deactivation: `is_active=false` + `revoke_all_sessions` (refresh sessions revoked, `token_version`
bumped → existing access tokens 401 immediately). Removal (soft): same as deactivation plus
`removed_at`, password hash cleared, email replaced by `removed+<id>@removed.invalid` (releases the
address for a new invitation; the audit row keeps a 16-char SHA-256 fingerprint, not the address),
unused password-reset tokens burned. Tickets, messages, audit rows keep their FK targets.
API keys are organization-owned: they are **not** revoked when their creator leaves; the response
and audit row list `api_keys_created_by_member` so an admin can rotate them.

**Audit.** `app/services/audit_service.py::record_audit` writes to the org audit log in the same
transaction as the change. Events: `invitation.created/resent/revoked/accepted`,
`member.role_changed/deactivated/reactivated/removed`, `organization.closure_requested/cancelled`;
platform: `company.recover_admin`. Metadata keys containing password/token/secret/hash/
authorization/credential are dropped; tests assert no raw token or password appears.

## 7. Security & isolation findings (Stage 7)

| # | Defect | Fix |
|---|---|---|
| 1 | `/ai/tools/{tool}/invoke` and the LangGraph tool node accepted `ticket_id` / `customer_id` / `assignee_id` inside `arguments` without an org check → read/write another tenant's ticket (also reachable via prompt injection) | `tool_service._assert_tool_targets_in_org` checks every target id; a supplied `organization_id` that differs from the AI run's is rejected; org context is mandatory |
| 2 | `_assert_action_org` (approve/execute AI actions) passed when the action had no ticket | fail closed: the action's organization must equal the caller's |
| 3 | `_assert_run_access` passed when the run had neither organization nor ticket | fail closed |
| 4 | WebSockets checked only the JWT signature: refresh tokens accepted; deactivated/removed members, revoked sessions and suspended orgs kept streaming | `_authenticate_portal_ws` applies `require_portal_user`'s checks (`typ=access`, active member, `ver`, org active) |
| 5 | Widget HTTP + widget socket ignored suspension | `_require_active_org` on both widget dependencies and the widget socket |
| 6 | Dev email logger printed the mail body (contains the raw invitation / reset token) | body length only |

Also from the audit: the old full `UNIQUE (organization_id, email)` on invitations made reissue
impossible; acceptance did not check organization status; managers could invite and change settings.
Verified as already safe: Qdrant search requires and always applies the `organization_id` filter
(deletion filters by org + document); rate-limit cache is keyed by org; Celery tasks take
server-generated ids and derive the organization from the loaded row; all WS broadcasts are keyed by
the server-side organization id.

## 8. Migration `b8c9d0e1f2a3` (revises `a6b7c8d9e0f1`)

Upgrade: role mapping `manager→admin`, `agent→developer`, other→`viewer` (users + invitations),
`server_default 'viewer'`, CHECK constraints; drop `uq_invitations_org_email`, normalize invitation
emails, expire stale pendings, revoke older duplicate pendings, create the partial unique index;
add `users.removed_at`, `organizations.closure_requested_at/_by_user_id/closure_reason`.
Downgrade: aborts with a message (changing nothing) if invitation history has repeated
(org, email) pairs — the old constraint cannot hold them; otherwise restores the previous schema.
The role mapping is not reversed (data stays valid). Verified on a throwaway PostgreSQL database
(seeded legacy roles, case-variant duplicate pendings, stale pending): upgrade, constraint behaviour,
downgrade abort, downgrade, re-upgrade. `alembic check` shows one **pre-existing** drift unrelated to
this work (`ix_api_request_logs_request_id` exists in migration `d4e5f6a7b8c9` but not in the model).
**Not yet applied to the dev database.**

## 9. Verification

* `tests/test_org_rbac.py` — 39 tests: naming/slugs/rename/closure; 401 vs 403; admin/developer/viewer
  matrix; role read from DB; platform-admin separation, users listing, recover-admin; invitation hashing,
  7-day expiry, org/role tamper-proof acceptance, single use, expiry/revocation reissue, resend rotation,
  validation codes, pagination, cross-org isolation, audit without secrets; member listing, role change,
  last-admin rules, deactivate/reactivate (tokens + refresh revoked), soft removal (history kept,
  email released, API key keeps working), cross-org member ids → 404; suspension on every entry point;
  sockets; two-org isolation (tickets, API keys, knowledge, `/v1`); tool IDOR.
* `tests/test_auth_postgres_concurrency.py` (opt-in, real PostgreSQL): concurrent same-name signups,
  8 concurrent acceptances of one invitation → one member, concurrent mutual admin demotion → one admin.
* Existing tests updated only where they used the retired roles (`agent`/`manager`) — mapped to the
  role with the same intent, assertions unchanged.
* Backend suite: **393 passed, 18 skipped**; with `RELAYAI_TEST_PG_URL` + `RELAYAI_TEST_REDIS_URL`:
  **402 passed, 9 skipped** (remaining skips need live `DATABASE_URL`/`REDIS_URL`/`QDRANT_URL` infra).
* Frontend: role pickers/labels/role guide now admin/developer/viewer (`team.tsx`, `settings.tsx`), docs
  page key-rotation wording; `tsc` unchanged at the 4 pre-existing errors; ESLint counts identical to HEAD.

## 10. Decisions taken (review welcome)

1. Role mapping `manager→admin`, `agent→developer`, unknown→`viewer`.
2. Developers may write tickets, run AI, manage API keys, integrations, webhooks, widget keys and knowledge; approving AI actions, billing, members, invitations, settings, closure are admin-only.
3. Removal releases the email (rewrites it) so the person can be re-invited; history kept.
4. API keys are org-owned and survive their creator's removal (listed for review, not revoked).
5. Same organization name → suffixed slug instead of 409.
6. Closure is a request; final closure/deletion stays a platform-admin action (not built here).
7. `GET /invitations/members` kept for backward compatibility.
8. Platform `users` listing and `recover-admin` added for orgs that lose their last admin outside the normal rules.
