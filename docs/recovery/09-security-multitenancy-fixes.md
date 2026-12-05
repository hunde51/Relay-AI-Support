# Security & Multi-Tenancy — Fix Status

**Date:** 2026-12-05
**Scope:** Step 3 of the recovery plan — security and multi-tenancy hardening.
**Reference audits:** `docs/recovery/02-backend-audit.md`, `03-frontend-audit.md`, `04-database-audit.md`, `06-rag-audit.md`

---

## Status by task

### 1. Organization identity from verified auth only — ✅ DONE
- `resolve_org_id` no longer falls back to a default org (`app/core/tenant.py`).
- `require_portal_user` verifies the JWT against a live `UserORM` + active `OrganizationORM`.
- External API derives `organization_id` exclusively from the verified `X-API-Key` (never request body).
- Dev token endpoint (`POST /auth/token`) now requires a **real persisted user with matching org and role** — identities cannot be minted out of thin air.
- Startup gate `_assert_environment_explicit()` added: a containerised deployment without an explicit `ENVIRONMENT` fails to boot (prevents the silent `development` default from keeping the dev endpoint reachable in production).

### 2. Default organization fallbacks removed — ✅ DONE
- `DEFAULT_ORG_ID` seeding removed from `app/db/seed.py` (kept as inert constant only).
- `settings.py::_get_org` no longer auto-creates a ghost org — returns 404.

### 3. Development auth shortcuts gated — ✅ DONE
- `/auth/token` requires: non-production ENVIRONMENT **and** a real DB user/org/role.
- `/knowledge/ingest-docs` (sample-doc seed) returns 404 in production/staging.
- Production startup already rejects placeholder secrets (JWT, platform-admin, Qdrant URL).

### 4. Consistent RBAC — ✅ DONE
- New single source of truth: `app/core/rbac.py` with a full role taxonomy
  (`admin, manager, developer, agent, viewer`) and capability sets
  (`ROLE_TICKET_WRITE`, `ROLE_KB_WRITE`, `ROLE_KEY_WRITE`, `ROLE_AI_APPROVAL`, etc.).
- All 12 routers rewired to import from the central taxonomy — per-file role-list
  constants (`_TICKET_WRITE_ROLES`, `_KB_WRITE_ROLES`, …) eliminated.
- `invitation_service.ALLOWED_ROLES` now uses `INVITABLE_ROLES` from the taxonomy.

### 5. Org filtering enforced in repositories and services — ✅ DONE
- `ticket_repository.get_by_id_scoped(db, ticket_id, org_id)` added; used by
  portal ticket routes, external API, agent API, and `_get_org_ticket_or_404`
  (tenant predicate is now baked into the query, not a post-fetch check).
- `tool_service` ticket reads are org-scoped when the org is known.
- `ai_runs` created via `invoke_tool` are always org-attributed (NOT NULL enforced).

### 6. Secure file uploads — ✅ DONE
- **Magic-byte validation**: `.pdf` uploads must start with `%PDF-`; text uploads
  must decode as UTF-8 (`storage_service.validate_content_signature`).
- **Content-type allowlist** now actually enforced.
- **Upload-time dedup**: identical checksum within the same org → 409
  `duplicate_document` (DB-unique constraint backs this).
- **Orphan-file cleanup**: if the DB commit fails after the file is written,
  the disk file is removed.
- Cross-org duplicates remain allowed (dedup is per-org).

### 7. API-key permission and scope validation — ✅ DONE (pre-existing, verified)
- Scopes validated against `ALLOWED_API_SCOPES`; org suspension checked;
  rate limit per org; request logging with request_id on every outcome;
  test coverage added (`test_api_key_scope_enforcement`).

### 8. Rate limiting — ✅ DONE (pre-existing, verified)
- Org-aware limiter with Redis backend + in-memory fallback; per-org limits
  from billing settings; 429 with `Retry-After` headers on the external API.

### 9. Audit logging — ✅ DONE (pre-existing, extended)
- API-key create/revoke/rotate, AI action approve/reject/execute, org
  suspension/restore, and admin actions all write `AuditLogORM` /
  `PlatformAuditLogORM` records with org attribution.

### 10. Secret handling and CORS — ✅ DONE
- Production startup rejects dev placeholder secrets (JWT, platform-admin).
- CORS tightened: explicit methods and headers, origins limited to the
  configured `FRONTEND_URL` + localhost dev ports, credentials off.

---

## Schema hardening (migration `e5f6a7b8c9d0`)

| Change | Why |
|---|---|
| `tickets.organization_id` → NOT NULL | Orphan tickets could not be tenant-attributed |
| `ai_runs.organization_id` → NOT NULL | Same |
| `UNIQUE (organization_id, name)` on `knowledge_sources` | Kills the concurrent duplicate "Uploads" source race |
| `UNIQUE (organization_id, checksum)` on `knowledge_documents` | DB-level upload dedup |
| `UNIQUE (request_id)` on `api_request_logs` | Correlation IDs must be unique |

Orphan rows (NULL org) are deleted in the migration before constraints apply.

---

## RAG tenant guard

`rag_service.search_knowledge` now **requires** `organization_id` — a missing
org raises `ValueError` instead of silently searching every org's vectors.
The Qdrant filter is always applied. Callers in `tool_service` and the
LangGraph `retrieve_knowledge` node were updated to fail closed.

---

## WebSocket isolation — ✅ DONE (pre-existing, verified)

`ws_manager` broadcasts are keyed by org; every WS endpoint authenticates
(portal JWT or signed widget session) before connecting and registers under
the verified org. No unscoped broadcast method exists.

---

## Critical security tests — ✅ ADDED

`tests/test_tenant_isolation.py` (12 tests) — the two-company scenario:

- Beta cannot read/list/update Alpha's ticket (portal JWT)
- Beta cannot see Alpha's documents or search results
- Beta cannot revoke/rotate Alpha's API keys or see Alpha members
- API key A cannot read key B's tickets (external API)
- Read-only scope cannot write
- Invalid/missing API key rejected with 401
- Unscoped RAG search raises (never searches all orgs)
- Forged PDF (HTML with .pdf extension) rejected 415
- Binary content in .txt rejected 415
- Duplicate content within an org rejected 409
- Same content across different orgs allowed
- Customer admin cannot change own plan

**Suite result: 273 passed, 9 skipped.**

---

## Known remaining gaps (tracked, not security-critical)

1. `ai_suggested_actions`, `ai_responses`, `webhook_deliveries`, `email_messages` have no denormalized `organization_id` column (isolation via join) — schema change queued for the next migration batch.
2. Frontend still uses localStorage tokens (XSS exposure) — HttpOnly-cookie migration is a frontend task.
3. No token refresh / session revalidation in the frontend.
4. Webhook deliveries lack SSRF protection and payload signing.
5. `first_response_at` never populated (dashboard metric decorative).
