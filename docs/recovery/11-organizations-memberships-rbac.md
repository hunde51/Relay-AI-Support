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
| 1 — Audit & design | ✅ done (this document) |
| 2 — DB & organization rules | pending |
| 3 — RBAC | pending |
| 4 — Invitations | pending |
| 5 — Membership lifecycle | pending |
| 6 — Organization lifecycle | pending |
| 7 — Security & isolation | pending |
| 8 — Tests & verification | pending |
