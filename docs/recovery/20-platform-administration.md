# 20 — Platform administration

Follows docs 10–19 (doc 18: platform owner vs company owner; doc 19: billing). Branch
`recovery/relayai-stabilization`.

Status: **Stages 1–8, the frontend and the tests are done. Migration `d8e9f0a1b2c3` is verified on a throwaway PostgreSQL database and applied to the dev database (2026-12-16).**

## 1. Audit (before changes, 2026-12-16)

### Platform routes (`app/api/platform_admin.py`, prefix `/platform-admin/api`)

Every route except login and bootstrap uses `require_platform_admin`. That dependency checks only the platform JWT (audience `platform-admin`) and `is_active`; `permissions` is never read.

| Method and path | Reads / changes | Audited | Reason |
|---|---|---|---|
| POST /auth/login | issues an 8 h JWT; sets last_login_at | no | — |
| GET /auth/me | own identity | no | — |
| POST /bootstrap | creates an admin; returns a token | no | — |
| GET /overview | platform counts | no | — |
| GET /companies | company list | no | — |
| GET /companies/{id} | detail: settings, limits, seats, usage, billing, **admins with emails**, request summary | no | — |
| POST /companies/{id}/suspend | status suspended; cancels knowledge jobs | yes | ≥ 5 |
| POST /companies/{id}/restore | status active | yes | ≥ 5 |
| POST /companies/{id}/plan | change_plan (doc 19) | yes (staged) | ≥ 5 |
| POST /companies/{id}/limits | platform overrides | yes | ≥ 5 |
| POST /companies/{id}/owner | owner reassignment; emails the new owner only | yes | ≥ 5 |
| GET /plans | catalog | no | — |
| POST /companies/{id}/billing/source, /grace, /sync | billing (doc 19) | yes | ≥ 5 |
| GET /billing/stripe-events | Stripe event metadata | no | — |
| GET /alerts/ai-cost | AI cost alerts | no | — |
| POST /companies/{id}/api-keys/{key}/revoke | revokes a key | yes | ≥ 5 |
| GET /companies/{id}/api-keys | key metadata (prefix, scopes; no secret) | no | — |
| GET /companies/{id}/requests | request-log summary (method, route path, counts) | no | — |
| GET /audit | platform audit list (filters: company, action) | no | — |
| GET /users | users of every company **with emails**, searchable | no | — |
| POST /companies/{id}/users/{uid}/recover-admin | makes a member an active admin | yes | ≥ 5 |
| GET /model-prices | price list | no | — |
| POST /model-prices | adds a price | yes | none |
| POST /companies/{id}/usage/reconcile | reconciliation adjustment | yes | none |

`record_platform_audit` commits by itself. Several routes (limits, owner, recover-admin, revoke) rely on that commit to persist the change itself. `outcome` exists but is always `success`; refused or failed attempts are never written.

### Where organization status is checked

| Path | Check | For a suspended organization |
|---|---|---|
| Portal login (`api/auth.py`) | `== "suspended"` after the password is proven | 403 `organization_suspended` (generic message) |
| Portal access token (`require_portal_user`) | `== "suspended"` | 403, detail string only (no code) |
| Refresh (`auth_session_service`) | `== "suspended"` | 403 `organization_suspended` |
| `/v1` (`api/external.py`) | `!= "active"` | 403 "Account suspended. Contact support." (no code) |
| Widget (`api/widget.py::_require_active_org`) | `!= "active"` | 403 "Account suspended. Contact support." (shown to end customers) |
| Inbound email (beat pollers in `background/tasks.py`) | integrations of non-active organizations are not polled | mail stays unread in the provider mailbox; nothing stored |
| Quota-blocked email release (doc 19) | active only | held |
| Knowledge jobs | canceled at suspend; the runner fails non-active with `organization_inactive` | stopped |
| RAG search (`rag_service`) | active only | no results |
| Webhooks (`webhook_service`) | `!= "active"` | not sent; canceled after 72 h (doc 17) |
| Invitations, checkout | `accepts_new_members` | refused |
| **AI runs** (`ai_service`) | none | queued or automatic runs still execute |
| **Outbound email replies** (`email_service.send_reply`) | none | still sent if reached |

The suspension reason is one free-text field (`suspended_reason`), shown only on platform routes. Companies get a generic message, and nobody is notified.

### Purges tied to closure

All are driven by `knowledge_service.closed_organization_ids`. "Closed" is implicit: status ≠ active, `closure_requested_at` older than 30 days, and `suspended_at` null or older than 30 days. They run in the 5-minute maintenance beat (`_knowledge_maintenance_async`):
- knowledge purge (doc 13);
- customer erasure (doc 15, `customer_service.erase_closed_organizations`);
- webhook purge (doc 17);
- invitation purge (doc 18).

There is no explicit closing or closed state, and no platform action to schedule, cancel or finalize a closure. Tickets, users, keys and usage are never handled at closure.

### Frontend (`frontend/src/routes/platform-admin*`)

- Pages: `login`, `index`, `companies`, `companies.$id` (with the limits and billing panels), `audit`, `plans` and `usage`, inside `AdminAppShell`.
- There is no MFA step, logout, admin management or approvals page.

### Dev data (read-only)

- 1 platform admin: default permissions, MFA off.
- 2 active organizations, no closure requests.
- 0 platform audit rows; 3 company audit rows.
- 0 request-log paths containing a query string.

### Gaps

- **P1 confirmed.** Permissions are never checked; every active admin can call every route.
- **P2 confirmed.**
  - Login compares the email exactly (not normalised).
  - No rate limit or lockout.
  - 8 h JWT with no version, logout or revocation.
  - `mfa_enabled` is a placeholder.
  - Admins can be provisioned only by the env seed (or the bootstrap route in dev/test).
- **P3 confirmed.**
  - The route answers 404 outside development/test.
  - An empty `PLATFORM_ADMIN_BOOTSTRAP` skips the secret check.
  - Test allows unlimited bootstraps.
  - The response contains a token.
  - Five test files rely on it: `test_phase3_platform_admin`, `test_org_rbac`, `test_usage_rules`, `test_team_rules` and `test_billing_rules`.
- **P4 confirmed.** In addition:
  - refused and failed outcomes are never written;
  - `record_platform_audit` commits on its own;
  - there are no outcome or date filters;
  - audit reads aren't audited.
- **P5 confirmed, with corrections.**
  - AI runs and outbound replies are not blocked.
  - Inbound email isn't stored at all (left in the mailbox), rather than stored without a ticket.
  - The widget shows "Account suspended" to end customers.
- **P6 confirmed.** As described under "Purges tied to closure".
- **P7 partly confirmed.**
  - Request logs store the route path (no query string, no bodies).
  - User emails (`GET /users`, company detail `admins`) are exposed and their reads aren't logged.
- **P8 confirmed.** recover-admin notifies nobody; owner reassignment emails only the new owner.
- **New — P9:** `pyotp` is not installed; it must be added as a pinned dependency (allowed by the spec).
- **New — P10:** `POST /model-prices` and `/usage/reconcile` take no reason.

## 2. Roles, permissions and approvals (Stage 2)

Code: `app/core/platform_rbac.py` (roles, permissions, limits, messages, `PlatformRuleError`),
`require_platform_permission(P, elevated=False)` in `app/api/platform_admin.py`.

| Role | Permissions |
|---|---|
| readonly | overview.read, companies.read, plans.read |
| support | readonly + users.read, api_keys.read, requests.read, billing.read, model_prices.read |
| operator | support + companies.suspend, plan.manage, billing.manage, api_keys.revoke, usage.reconcile, model_prices.manage |
| superadmin | operator + admins.manage, approvals, recovery, closure.manage, legal_hold, audit.read, audit.export |

- Every route declares one permission. A test walks the router and fails if a route has none (except the public auth routes: login, MFA verify/enroll/confirm, bootstrap, invitation accept).
- A refusal is `403 platform_permission_denied`, and it is audited as `permission.denied` with outcome `refused`.
- **Decision:** company admin emails are masked (`o***@example.com`) for roles without `users.read`. When they are shown, the read is audited as `read.company_users`.
- Reads of `GET /users`, company API keys, company request logs and Stripe events are audited as `read.<resource>` (they hold personal or security data). Plain company or overview reads are not audited, so the log stays usable.
- **Approvals** (`platform_approvals` table, `EXECUTORS` registry). Three actions need them: `company.finalize_closure` (close now), `company.force_owner_reassign` (forced reassignment) and `admin.grant_superadmin` (invite or promotion to superadmin).
  - With ≥ 2 active superadmins the request is `pending`. A *different* superadmin must approve it within 24 h, otherwise it expires.
  - **Decision:** with exactly one superadmin the request is `scheduled` (mode `delay`). It runs automatically 24 h later in the maintenance task, and the requester can cancel it until then.
  - `approve` claims the row with a conditional `UPDATE … WHERE status='pending'`, so a double approval executes once (PG concurrency test).
  - The requester can't approve their own request (`409 approval_self`). Reject and cancel need a reason.

## 3. Login, sessions, MFA and admin management (Stage 3)

- **Login** (`POST /auth/login`):
  - the email is normalised (trim + lowercase);
  - a wrong email, wrong password or inactive admin all give the same `401 invalid_credentials`, and a dummy bcrypt hash keeps the timing the same;
  - failures are audited with an email fingerprint (`sha256` prefix), never the address.
- **Lockout:** reuses `app/core/login_rate_limit.py` (prefix `relayai:platform-login`). 10 failures in 15 min per email+IP lock it for 15 min (`429 login_locked` + `Retry-After`). It uses Redis when configured and in-process otherwise.
- **Tokens:** JWT audience `platform-admin` (kept), with `typ`:
  - `session` 8 h;
  - `mfa` 5 min (purpose `verify` or `enroll`);
  - `reauth` 10 min.
  Every token carries `tv` = `platform_admins.token_version`. Logout, role change, deactivation, password change and MFA reset bump it, which invalidates every session at once.
- **MFA (TOTP, pyotp 2.9.0, pinned):**
  - **Enrollment:** the secret is encrypted with Fernet (HKDF label `relayai-platform-mfa-secret`). Confirming the first code enables MFA and returns 10 recovery codes once (stored as sha256).
  - **Verification:** a code is valid ±1 step. Replay is blocked by `mfa_last_step` (a conditional UPDATE). A recovery code works once (row lock).
  - **Decision:** MFA is required by default when `ENVIRONMENT=production` (`PLATFORM_ADMIN_MFA_REQUIRED` overrides it; tests run with it off unless a test turns it on). When it is required and the admin isn't enrolled, login returns `mfa_enrollment_required` + an enroll token, and no session is issued until enrollment is confirmed.
- **Step-up:** sensitive routes (declared with `elevated=True`) need `X-Platform-Reauth`, a 10-minute token from `POST /auth/reauth` (password + code when MFA is on). If it is missing, the route answers `401 reauth_required`, audited as `reauth.missing`.
  - Covered routes: suspend/restore, closure, recovery, admin management, approval decisions, audit export, recovery-code regeneration.
  - **Decision:** legal hold, plan, limits, billing, key revoke and model prices are *not* step-up. They are reversible, operator-level actions that already need a reason.
- **Password change:** needs the current password (+ code when MFA is on) and the identity password policy (12+ characters). It bumps `tv` and returns a fresh session.
- **Admin management** (superadmin, step-up, reason):
  - invite (72 h hashed token, link `/platform-admin/accept?token=…`), role change, deactivate, reactivate, MFA reset;
  - an admin can't change, deactivate or reset themselves (`409 cannot_change_self`);
  - the last active superadmin can't be demoted or deactivated: every active superadmin row is locked first (PG test: parallel deactivation of the last two leaves one);
  - granting superadmin goes through an approval.

## 4. Bootstrap, CLI and seed (Stage 4)

- `POST /bootstrap`:
  - exists only when `PLATFORM_ADMIN_BOOTSTRAP` is set (≥ 32 characters) and the environment isn't production. Otherwise it answers `404`;
  - a wrong secret → `403`, audited `bootstrap.refused`;
  - once any admin exists → `409 already_bootstrapped`. On PG the table is locked (`LOCK TABLE`) so two parallel calls can't both succeed;
  - it creates a **superadmin**, audits `admin.bootstrapped`, and **returns no token** (sign in normally).
- **Production:** `_assert_production_secrets` refuses to start when `ENVIRONMENT=production` and `PLATFORM_ADMIN_BOOTSTRAP` is set.
- **CLI** (`python -m app.cli platform-admin create --email --name [--role superadmin]`): the password comes from getpass (asked twice) or from the first stdin line, never from argv. It audits `admin.created_cli` with no actor. This is the production provisioning path.
- **Seed** (`app/db/seed.py`): it now creates the env-configured admin as a superadmin through `create_admin` (policy, normalised email) and audits `admin.seeded`.

## 5. Audit (Stage 5)

- **One workflow:** `async with svc.audited(db, ctx, action=…, target_type=…, target_id=…, company_id=…, reason=…) as d:`.
  - On success the row is staged in the *same transaction* as the change (`outcome=success`, `before`/`after`) and committed once.
  - On an exception the transaction rolls back, and a separate transaction records `refused` (4xx rule errors) or `failed` (anything else).
  - Every row carries the actor, IP, user agent and request id. `record_platform_audit` is kept as a thin wrapper.
- **Append-only:**
  - ORM guards (`before_flush`, `do_orm_execute`) raise `audit_immutable` on UPDATE or DELETE of `platform_audit_logs`;
  - on PG the trigger `trg_platform_audit_logs_append_only` blocks UPDATE and DELETE. It is bypassed only inside the retention purge with `SET LOCAL relayai.audit_retention = 'on'`.
- **Retention:** the maintenance task deletes platform audit rows and company `audit_logs` older than 24 months (730 days). **Decision:** company rows of organizations under legal hold are kept.
- **Reasons:** 10–500 characters on every write (20+ for recovery). Schema rejections (`422 validation_error`) are not audited, because the request never reached a rule.
- **Filters** on `GET /audit`: action, outcome, admin_id, company_id, target_type, target_id, from, to.
- **Export:** `GET /audit/export` (superadmin, step-up) streams JSON Lines for ≤ 366 days and ≤ 100 000 rows (`422 export_too_large`). It is audited as `audit.exported` with the filters.

## 6. Suspension, closure and company export (Stage 6)

States: `active → suspended → active`; `active|suspended → closing → closed` (final) or `closing → suspended` (cancel). A CHECK constraint enforces the status values. A wrong transition → `409 invalid_status_transition`.

| While suspended or closing | Effect |
|---|---|
| Portal login and refresh | owner only, **restricted** to `/organizations/current`, its export routes, `/auth/me` and logout; everyone else gets `403 organization_suspended` with the customer message (never the internal reason) |
| Existing sessions | non-owner requests → 403 on the next call |
| `/v1` API keys | `403 organization_suspended`; keys are kept, not revoked |
| Widget | `503 support_unavailable` (end customers don't see "suspended") |
| Inbound email | stored with `inbound_status='org_suspended'`, no ticket; released into tickets on restore (≤ 30 days old) |
| Outbound replies, AI runs, webhooks, knowledge jobs | not sent / failed with `organization_inactive` (AI reservation released) / skipped / canceled at suspension |
| Billing | unchanged (doc 19 rules) |

- **Suspend** needs a reason and a customer message (10–1000 characters, default text provided). The owner and active admins get a notification and an email with the customer message.
- **Schedule closure** (superadmin): status `closing`, `closure_scheduled_for` = now + 30 days. The owner is emailed with the date and the export link.
- **Cancel closure** → `suspended` (a deliberate restore is still needed).
- **Legal hold** (superadmin, reason) blocks final closure (`409 legal_hold`), the closure purges and audit retention for that company.
- **Final closure** (`finalize_closure`: maintenance at the scheduled date, or "close now" through an approval).
  - Deleted:
    - API and widget keys are revoked and sessions revoked;
    - users are soft-removed (`removed+<id>@removed.invalid`);
    - email messages, AI runs, tickets with their messages/events/tags/assignments, idempotency keys, tags, email integrations, notifications and export files are deleted;
    - the doc 13/15/17/18 purges run for this organization only (knowledge, customers, webhooks, invitations — they now accept `organization_ids`).
  - Kept: usage, billing records and both audit trails.
  - The organization becomes a tombstone (`status=closed`, `closed_at`).
  - The step is idempotent: a second run returns `already_closed` (PG test: parallel finalize applies once).
- **Company export** (owner only, active, suspended or closing):
  - `POST /organizations/current/export` → `202`. With Redis it is a Celery task; **decision:** without Redis it is built inline.
  - The zip holds JSON Lines (tickets with messages, customers, knowledge documents, members, audit log) and the knowledge files. It never includes password hashes, key hashes or secrets.
  - It is downloadable for 7 days through an HMAC-signed link that also requires the owner's session.
  - Only one export can run at a time (`409 export_in_progress`). Expired files are purged by maintenance.

## 7. Support boundary and recovery (Stage 7)

- Platform routes never return customer content (ticket bodies, messages, knowledge text, request bodies). A test checks the company detail response for seeded content.
- **Recover admin** (superadmin, step-up, reason ≥ 20, `evidence_ref` ≤ 200):
  - allowed only when the company has no active admin, or to restore the current owner (`409 active_admin_exists` otherwise);
  - works while suspended.
- **Owner reassignment:**
  - allowed only when the current owner is not an active admin (`409 owner_active`);
  - with `force: true` it becomes an approval, and the current owner is emailed at request time.
- **Notifications:**
  - the affected user, the owner and the active admins are notified (in-app + email) with the evidence reference;
  - **never the internal reason**.

## 8. Migration `d8e9f0a1b2c3_platform_administration` (Stage 8)

Down revision `c7d8e9f0a1b2` (doc 19).

- **platform_admins:**
  - adds role (CHECK), token_version, mfa_secret_encrypted, mfa_last_step, recovery_code_hashes, deactivated_at and password_changed_at;
  - existing admins become `superadmin` (they had full access before);
  - emails are lowercased when no collision results;
  - `mfa_enabled` is reset to false (it was a placeholder; no secret existed).
- **New tables:** `platform_admin_invitations`, `platform_approvals`, `organization_exports`.
- **platform_audit_logs:**
  - `actor_admin_id` becomes nullable (bootstrap/CLI/anonymous refusals);
  - adds `ip`, `user_agent`, an outcome CHECK (the upgrade raises if an unknown outcome exists), and indexes;
  - on PG, adds the append-only trigger.
- **organizations:**
  - adds closure_scheduled_for, closed_at, suspended_customer_message and legal_hold;
  - **implicit closures** (non-active with `closure_requested_at`) become `closing` with `closure_scheduled_for = closure_requested_at + 30 days`, and the count is logged. **Risk recorded:** a date already in the past finalizes at the next maintenance run (the dev DB has none);
  - other unknown statuses become `suspended`;
  - adds the status CHECK.
- **email_messages:** adds `inbound_status`.
- **Downgrade:**
  - refuses while any organization is `closing` or `closed` (the old schema can't represent them);
  - keeps `actor_admin_id` nullable when anonymous rows exist.
- **Verified** on a throwaway PostgreSQL database seeded with legacy rows (`verify20.sh`): upgrade → checks → downgrade refused while closing orgs exist → downgrade after un-closing → upgrade. 43 checks passed. The 2 second-round "failures" were the expected leftovers of round 1's anonymous audit row. `alembic check` shows only the pre-existing `ix_api_request_logs_request_id` drift. The database was dropped afterwards.
- **Applied to the dev database on 2026-12-16** after the user approved it.
  - Backup first: `~/relayai_before_d8e9.dump`.
  - Log: 1 existing platform admin set to superadmin; no organization was implicitly closed.
  - Checked afterwards:
    - the 3 new tables and the append-only trigger exist;
    - both organizations are active, without legal hold;
    - no email message lacks `inbound_status`.
  - `alembic check` shows only the pre-existing `ix_api_request_logs_request_id` drift.
  - The dev `.env` has `ENVIRONMENT=development` and no bootstrap secret, so MFA is optional there. The existing admin signs in with their password and can enroll MFA on the Security page.

## 9. Frontend

- **Admin client** (`lib/api/adminClient.ts`):
  - reads the envelope `detail.message` and `getAdminErrorCode`;
  - session helpers;
  - the step-up token lives in sessionStorage and is sent as `X-Platform-Reauth`. On `401 reauth_required` the shared `ReauthProvider` dialog asks for the password and code, then the request is retried once;
  - an invalid session redirects to login;
  - all the new endpoints and types; `PERM` constants and `can(me, perm)`.
- **Login:** password → MFA code (or recovery code) → session. When enrollment is required it shows the setup key + otpauth link, then the recovery codes once.
  - **Decision:** no QR library is bundled, and the secret is never sent to a third-party QR service. The admin enters the key or opens the `otpauth://` link.
  - The placeholder email (which held a real address) was replaced with `you@example.com`.
- **Pages:**
  - `/platform-admin/accept`: invitation, set a password;
  - `/platform-admin/security`: MFA setup, recovery codes, password change;
  - `/platform-admin/admins`: list, invite, role, deactivate/reactivate, MFA reset;
  - `/platform-admin/approvals`: approve, reject, cancel, status filter.
  - Navigation entries are hidden without the permission. Logout calls `/auth/logout`.
- **Company page:** a `CompanyLifecyclePanel` with:
  - suspend (customer message) and restore;
  - schedule closure, cancel, and "close now" (approval);
  - legal hold;
  - reassign owner (evidence, optional force) and recover admin (evidence);
  - the internal reason vs the customer message, the closure date, and the legal-hold banner.

  Each control is shown only with its permission; plan change and key revoke are role-gated too. Owner reassignment moved there from the limits panel. Reason minimums are now 10.
- **Audit page:** filters (action, outcome, company, target, from/to), actor/IP/request id per row, and "Export JSONL" (superadmin).
- **Company portal:**
  - a status banner across the app while suspended or closing (customer message, closure date, link to export);
  - Settings → Organization gets "Export data" (owner; polls while it builds; signed download).
- `routeTree.gen.ts` was regenerated with `@tanstack/router-generator`; only the four new routes changed.
- **Checks:** `tsc` has the same 4 errors as HEAD. ESLint shows no new problems in any changed file (Prettier applied to the rewritten pages; `audit.tsx` 38 → 0, `companies.$id.tsx` 46 → 0, `AdminAppShell` 3 → 0).

## 10. Tests

- **New:** `tests/test_platform_admin_rules.py`, 30 tests:
  - route permission table and role matrix with audited refusals, masked emails, no customer content;
  - login generic errors + fingerprint, lockout, token-version bumps, password change;
  - MFA enroll/confirm/verify/replay/recovery codes; step-up;
  - invitations, self-protection, last superadmin, approvals (two-person, delay, expiry, cancel);
  - bootstrap rules, production refusal, CLI;
  - append-only audit, refused outcome with ip/ua/request id, reason lengths, filters + export, retention + legal hold;
  - suspension effects + restore (held email released); closure schedule/cancel/legal hold; final closure effects + idempotence; finalize-now delay; owner export rules;
  - recovery evidence and notifications without the reason; recover-admin while suspended.
- **PG opt-in** (`test_auth_postgres_concurrency.py`):
  - double approval executes once;
  - parallel deactivation of the last two superadmins leaves one;
  - parallel final closure applies once.
- `tests/platform_support.py`: shared helpers (bootstrap with secret, login, session/re-auth headers, admins by role).
- **Updated existing tests, with reasons:**
  - `test_billing_rules`, `test_org_rbac`, `test_team_rules`, `test_usage_rules`, `test_phase3_platform_admin`:
    - use `platform_support`, because bootstrap now needs the secret and returns no token, and sensitive routes need step-up;
    - reasons padded to ≥ 10 characters.
  - `test_billing_rules`:
    - grace audit count filtered to `success`, because refusals are now audited too;
    - the production-Redis test clears `PLATFORM_ADMIN_BOOTSTRAP`, because production refuses it.
  - `test_phase3_platform_admin`:
    - bootstrap returns no token;
    - a double suspend is `409 invalid_status_transition` (was 400).
  - `test_org_rbac`:
    - recover-admin needs evidence and a reason ≥ 20, and gives `409 active_admin_exists` while an admin is active;
    - suspended owner login is restricted;
    - widget 503.
  - `test_team_rules`:
    - owner reassignment needs evidence + a reason ≥ 20 and gives `409 owner_active` until the owner is deactivated;
    - audit rows filtered to success;
    - the invitation purge test uses status `closed`.
  - `test_usage_rules`: model-price and reconcile reasons are now required.
  - `test_knowledge_pipeline`, `test_customer_rules`, `test_webhook_rules`: closure purges now act on status `closed` (explicit final closure), not on a suspension with an old closure request.
  - `test_auth_business_rules` (2 tests), `test_auth_sessions` (1 test): the owner of a *suspended* company now signs in with a restricted view, so the rejection is checked on a `closed` company, and the restricted flag is asserted.
- **Full suite** (PG + Redis opt-ins, 2026-12-16): **843 passed, 9 skipped, 0 failed** (497 s). The 9 skips are the `test_infrastructure.py` live-service checks (DATABASE_URL/QDRANT_URL in the test environment), the same as before doc 20. The first full run had 3 failures (the suspended-owner tests listed above); they were updated and the suite was rerun.

## 11. Decisions taken under the spec defaults

1. Roles readonly/support/operator/superadmin with the matrix in §2; existing admins become superadmin.
2. A single superadmin gets a 24 h cancelable delay instead of a second approver.
3. MFA is required by default in production only; configurable.
4. Step-up is limited to the routes listed in §3; legal hold and billing/plan writes are not step-up.
5. Masked admin emails without `users.read`; sensitive reads audited as `read.*`.
6. Schema (422) rejections are not audited; rule refusals and failures are.
7. The suspended owner keeps a restricted view (status + export), so they can still export during suspension and closing.
8. Widget answers `503 support_unavailable` while blocked.
9. Inbound mail is held and released on restore if ≤ 30 days old.
10. Implicit closures map to `closing` with request + 30 days (past dates finalize at the next maintenance run).
11. Export is built inline without Redis; there is no QR code in the frontend (no new dependency, no third-party QR service).
12. Company `audit_logs` under legal hold are excluded from retention.

## 12. Remaining limitations

- No WebAuthn/hardware keys; TOTP + recovery codes only.
- The lockout is per email+IP; a distributed attack across IPs is only slowed down by bcrypt cost.
- Final closure doesn't rewrite message bodies stored in billing or usage metadata (none hold content today), and external webhook receivers keep what they already got.
- The export runs in a single task; very large companies may need chunking later.
- The audit trigger exists only on PostgreSQL; SQLite relies on the ORM guards.
- Frontend flows are type-checked and linted but have no component tests (the repo has none).
