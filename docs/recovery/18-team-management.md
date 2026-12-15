# 18 — Team management business rules

Branch `recovery/relayai-stabilization`. Follows docs 10–17 (doc 11: roles, memberships,
invitations; doc 16: usage and limits).

## 1. Audit (before changes)

### 1.1 Routes and services

| Route | Service | Permission |
|---|---|---|
| `GET /invitations` (plain list + `X-Total-Count`) | `invitation_service.list_invitations` | `INVITATIONS_MANAGE` (admin) |
| `POST /invitations` | `create_invitation` (commits) → `_send_invitation` (result ignored) | admin |
| `POST /invitations/{id}/resend` | `resend_invitation` (replaces `token_hash` **before** sending) | admin |
| `DELETE /invitations/{id}` | `revoke_invitation` (read, then write without a status condition) → 404 "not found or already processed" | admin |
| `GET /invitations/validate/{token}` | `validate_invitation_token` | public, **token in the URL path** |
| `POST /invitations/accept` | `accept_invitation` (compare-and-set on pending + not expired) | public |
| `GET /invitations/members` | `invitation_service.list_members` (active only, unpaginated) | `MEMBERS_MANAGE` (admin; docstring says admin/developer/manager) |
| `GET /members` (plain list + `X-Total-Count`, status filter) | `membership_service.list_members` | admin |
| `GET /members/{id}`, `PATCH /members/{id}/role`, `POST …/deactivate`, `POST …/reactivate`, `DELETE /members/{id}` | `membership_service.*` (lock_organization, last-admin invariant, sessions revoked, tickets unassigned) | admin |
| `GET /organizations/current` | — | any member |
| `POST/DELETE /organizations/current/closure-request` | `organization_service.request_closure/cancel_closure` | `ORG_CLOSURE` (any admin) |
| `GET /settings/plan` | `billing_service.get_org_limits/get_usage_vs_limits` | any member |
| `PATCH /settings/plan` | writes `organization_settings` limit columns | `BILLING_MANAGE` (any admin) |
| `POST /organizations` (signup) | `api/auth.signup` (org + admin user + settings) | public |
| `POST /platform-admin/api/companies/{id}/plan` | copies `PLAN_DEFAULTS` numbers into the overrides | platform admin |
| `GET /platform-admin/api/plans` | `PLAN_DEFAULTS` (starter/growth/business/enterprise) | platform admin |
| `GET /platform-admin/api/companies/{id}` | shows override columns only | platform admin |
| `POST /platform-admin/api/companies/{id}/users/{uid}/recover-admin` | audited, reason required | platform admin |
| suspend / restore | `platform_admin_service` | platform admin |

### 1.2 Frontend callers

- `client.ts`: `invitations.list/create/revoke/validate (GET …/validate/{token})/accept/members
  (GET /invitations/members)`; `settings.getPlan/patchPlan`.
- `queries.ts`: `useInvitations`, `useTeamMembers` (→ legacy `/invitations/members`),
  `useCreateInvitation`, `useRevokeInvitation`, `usePlanSettings`, `usePatchPlan`.
- `routes/_app/team.tsx`: invite + revoke only, member list from the legacy route.
- `routes/_app/settings.tsx`: plan section with editable limit overrides (`patchPlan`).
- `routes/accept-invite.tsx`: `useValidateInvite(token)` → GET with the token in the path.
- Platform admin (`lib/api/adminClient.ts`, `routes/platform-admin/plans.tsx`,
  `companies.$id.tsx`): plan picker from `PLAN_DEFAULTS`, plan assignment.
- Ticket-assignment picker: `useTicketAssignees` → `GET /tickets/assignees` (doc 14), not a
  member list, so no `/members/directory` is needed.

### 1.3 Dev data (read-only)

- Organizations per plan: starter 2 (growth 0, business 0, pro 0, enterprise 0).
- Overrides above plan defaults: 0 (no override set at all).
- Active admins: `ORG-DEFAULT000000` 0 (no members at all — the seed organization),
  `ORG-37B3EDDA7009` 1. No organization has several admins.
- Invitations: 1 pending. Platform admins: 1.

### 1.4 Gaps T1–T14

| Gap | Result |
|---|---|
| T1 no owner | **Confirmed.** `ORG_CLOSURE`, `BILLING_MANAGE` granted to every admin; no transfer. |
| T2 any admin grants/removes admin | **Confirmed.** `INVITABLE_ROLES` = all three roles; `change_role`/`deactivate`/`remove` only check the last-admin invariant. |
| T3 invitation email failure invisible; resend kills the old link | **Confirmed.** `send_invitation_email` result discarded; `resend_invitation` commits the new `token_hash` before sending. |
| T4 revoke vs accept race | **Confirmed.** `revoke_invitation` reads then sets `status` unconditionally. |
| T5 no seat limit | **Confirmed.** |
| T6 silent reactivation | **Confirmed.** |
| T7 one organization per user, revealing message | **Confirmed.** Message "This email address is already registered with RelayAI." |
| T8 two member lists | **Confirmed.** The team page uses the legacy one. |
| T9 team page invite + revoke only | **Confirmed.** |
| T10 invitations while suspended / closing | **Confirmed** for create and resend. Note: a *suspended* organization's admins can't reach these routes anyway (`require_portal_user` → 403 for suspended organizations); the real gap is an organization with a **closure request** (still active). |
| T11 token in the URL path | **Confirmed**, and worse: `RequestLoggingMiddleware` logs `request.url.path`, so the raw token reaches application logs. |
| T12 plain email kept forever | **Confirmed** (`invitation.created/resent/revoked` audit metadata and invitation rows). |
| T13 company raises its own limits | **Confirmed.** `PATCH /settings/plan` writes the override columns `get_org_limits` prefers; values are unbounded (except the doc 16 API quota). |
| T14 two plan catalogs | **Confirmed.** `assign_plan` rejects `pro`; `growth`/`business` resolve to `starter` defaults in `PLAN_LIMITS.get(plan, starter)` and only work because assignment copies numbers into the overrides. |

New findings:

- **T15** — the platform plan assignment silently resets every override to the new plan's
  numbers (`None` included), and never touches `monthly_api_request_limit`.
- **T16** — the platform company detail shows only three override columns, not the effective
  limits.

## 2. Platform owner vs company owner

- **Separate identities.** Platform admins live in `platform_admins`, log in under
  `/platform-admin`, and use their own secret and JWT audience. Company users live in `users`.
  - No platform admin is a member of any company.
  - No company role, including company owner, grants platform rights; company tokens are refused
    by `require_platform_admin`, platform tokens by `require_portal_user`.
- **Platform-owned decisions**: plan assignment; limit entitlements and overrides (including
  seats); suspension/restore; final closure/deletion; admin recovery; company-owner reassignment
  (rescue only).
- **Company-owned decisions**: members, invitations, company settings; the closure *request*;
  optional self-imposed caps *below* the entitlement (company owner only).
- The only platform → company actions are audited platform-admin endpoints that require a reason
  (`platform_audit_logs`).
- **Company owner** = `organizations.owner_user_id`: always an active admin of the same
  organization; not a separate role (the role stays `admin`).

## 3. What changed, by stage

### Stage 2 — Owner model (T1, T2)

- `organizations.owner_user_id` (FK `users.id`, ON DELETE RESTRICT).
  - Set at signup.
  - Backfilled by the migration with the earliest-created active, non-removed admin.
- `app/core/rbac.py` adds `OWNER_ONLY_PERMISSIONS`:
  - `ORG_CLOSURE` and `BILLING_MANAGE` (company caps);
  - new `ORG_OWNERSHIP_TRANSFER` and `ADMINS_MANAGE`.
  - `has_permission(role, permission, is_owner=…)` checks them.
  - `require_permission` answers 403 `forbidden` when the role lacks the permission, and 403 `owner_required` for a non-owner admin.
  - `require_portal_user` exposes `is_owner`.
- `membership_service._guard_admin_change`, run under `lock_organization`:
  - any change to the owner (demote, deactivate, remove) → 409 `owner_protected`;
  - promotion to admin, reactivating an admin, and demoting, deactivating or removing *another* admin → owner only;
  - a non-owner admin may still step down.
  - The last-active-admin invariant is kept.
- Invitations with role `admin` are owner only for create, resend and link. Revoking one is open to any admin, since it removes access.
- `POST /organizations/current/transfer-ownership {new_owner_user_id, password}`:
  - 401 `invalid_password`; 422 `invalid_new_owner` (self, another organization, not an active admin);
  - runs under `lock_organization`;
  - audit `organization.ownership_transferred`;
  - emails both people; the old owner stays admin.
- `POST /platform-admin/api/companies/{id}/owner {user_id, reason}`:
  - rescue only; the target must be an active admin (otherwise use recover-admin first);
  - recorded in `platform_audit_logs` as `company.owner_reassigned`;
  - emails the new owner.
- `owner_user_id` and `is_owner` appear in `/organizations/current`, member items, and the platform company detail (plus a list of the company's admins).

### Stage 3 — Invitation delivery (T3, T7, T10, T11)

- New columns: `email_status`, `email_last_sent_at`, `email_send_count`, `email_last_error_code`, `pending_token_hash`, `revoked_at`, `revoked_by_user_id`, `accepted_user_id`, `invited_as_owner`.
- Sending happens after the commit, then `record_email_result` stores the outcome:
  - `sent`;
  - `not_configured` (no SMTP host; the development sender only logs);
  - `failed` (the sender returned False, or raised → `send_exception`; never a 500).
- Resend:
  - **pending** invitation → the new token is parked in `pending_token_hash` and swapped in, with a fresh 7 days, only if the email was sent. The old link keeps working otherwise.
  - **expired** invitation → reissued at once with a seat check (there is no working link to protect).
  - Throttles: 60 s (429 `invitation_resend_too_soon` with `Retry-After`) and 5 per 24 h (429 `invitation_resend_limit`). Both count `invitation.resent` audit entries, so failed attempts count too.
- `POST /invitations/{id}/link`: copy-link fallback.
  - Rotates the token (the old email link dies), returns `{invitation, url, expires_at}` once.
  - Audit `invitation.link_created`; an expired invitation is reissued with a seat check.
- 403 `organization_unavailable` for create, resend, link and accept when the organization is suspended **or has a pending closure request** (`organization_service.accepts_new_members`). Validate returns `valid: false`.
- `POST /invitations/validate {token}` is the new form.
  - `GET /invitations/validate/{token}` still works, with `Deprecation: true` and a `Link` header to its successor.
  - The request logger redacts that path (`/invitations/validate/[redacted]`).
- Neutral `email_already_registered` message: "This person can't be invited with this email. Ask them for a different one."
- 50 new invitations per organization per hour → 429 `invitation_rate_limited`.

### Stage 4 — Revoke (T4)

- One conditional `UPDATE … WHERE status = 'pending'` under `lock_organization`. Accept takes the same lock first; without it, the audit row's FK on organizations deadlocked against accept on PostgreSQL.
- Outcomes:
  - 404 `invitation_not_found` (unknown, or another organization's invitation);
  - 409 `invitation_already_accepted` with `accepted_user_id`;
  - 409 `invitation_not_pending` with `status`.
- Records `revoked_at` and `revoked_by_user_id`.
- Accept sets `accepted_user_id` (after the user row exists — FK).

### Stage 5 — Plans, entitlements, company caps, seats (T5, T13, T14)

- `billing_service.PLAN_LIMITS` is the only catalog:

  | Plan | Assignable | Seats | Tickets / month | Rate / min | Docs |
  |---|---|---|---|---|---|
  | starter | yes | 5 | 500 | 100 | 50 |
  | pro | yes | 25 | 5,000 | 500 | 500 |
  | enterprise | yes | unlimited | 50,000 | 2,000 | 5,000 |
  | growth | legacy | 10 | 5,000 | 200 | 50 |
  | business | legacy | 50 | 25,000 | 500 | 200 |

  - Legacy numbers are the former platform catalog's.
  - `VALID_PLANS` (used by Stripe) stays the three assignable plans.
  - `platform_admin.VALID_PLANS` and `PLAN_DEFAULTS` are gone; `GET /platform-admin/api/plans` lists the catalog with `assignable` and `legacy` flags.
- **Entitlement** = plan default, replaced by a platform override (the five limit columns of `organization_settings`, plus the new `max_members`).
  - Only platform endpoints write overrides:
    - `POST /platform-admin/api/companies/{id}/limits {limits, reason}`, audited as `company.limits_changed`;
    - plan assignment, which now resets overrides to the new plan's defaults unless given in the body, instead of copying numbers (T15).
  - Legacy plans → 422 `plan_not_assignable`; unknown → 422 `invalid_plan`.
- **Company caps** are in `organization_settings.self_limits` (JSON), written by `PATCH /settings/plan` (owner only).
  - Null removes a cap.
  - A cap above the entitlement → 422 `limit_above_entitlement` (with `field` and `entitlement`); an invalid value → 422 `invalid_limit`.
  - Audit `organization.limits_capped`.
- **Effective** = min(entitlement, cap). `get_org_limits` returns it, so tickets, knowledge docs, the API quota, the Redis rate limit and seats all use it.
- `GET /settings/plan` returns `plan`, `plan_assignable`, `limits` (effective), `entitlements`, `self_limits`, `seats`, `usage_vs_limits`.
- **Seats** (`billing_service.seat_usage` / `ensure_seat_available`):
  - used = active members + pending, unexpired invitations;
  - checked under `lock_organization` on create, reissue of an expired invitation (resend or link), accept and reactivate → 409 `seat_limit_reached {limit, used}`.
  - Accept counts members only: the invitation's own reserved seat turns into a member, and other reservations don't block it. If the limit was lowered below the reservations, accepts are first come, first served.
  - Platform rescue actions (recover-admin, owner reassignment) don't check seats.

### Stage 6 — Reactivation (T6)

- `POST /members/{id}/reactivate {require_password_reset?}`. The body is optional, so old callers still work.
- Needs a free seat; reactivating an admin is owner only.
- Always emails the member; the response says whether the email went out (`notification_email_sent`).
- With `require_password_reset`:
  - the password hash is cleared;
  - unused reset links are spent and every session is revoked (`token_version` bumped);
  - a fresh reset link (24 h, admin-initiated) is emailed.
- Audit `member.reactivated` with `sign_in_reset_required`. The audit sanitiser drops any metadata key containing "password", hence the name.

### Stage 7 — One organization per user (T7)

- Kept: a person has one account and one organization.
- Removal already frees the email (placeholder address plus fingerprint), so a removed member can be invited elsewhere (tested).
- An address registered in another organization gets the neutral 409.
- Multi-organization membership remains future work.

### Stage 8 — Lists and privacy (T8, T9, T12)

- `GET /members` returns `{items, total, page, page_size, pages}`:
  - `page_size` 1–100, default 25;
  - filters: `status` (all/active/deactivated), `role`, `search` (name/email, max 200 characters, LIKE wildcards escaped);
  - sort: `created_at_asc` or `name_asc`;
  - items carry `is_owner` and `last_login_at` (newest refresh-session family root; no new column);
  - `X-Total-Count` is kept;
  - validation errors use the envelope (`/members`, `/invitations`, `/organizations/current` and `/settings/plan` added to `_ENVELOPE_PREFIXES`).
- `GET /invitations` uses the same envelope with `page` and `page_size` (it used `limit` and `offset`).
- `GET /invitations/members` (legacy) keeps working, with `Deprecation: true`.
- `/members/directory` was not added: the ticket-assignment picker uses `GET /tickets/assignees` (doc 14).
- Invitation audit metadata stores `email_fingerprint` (create, resend, link, revoke), never the address.
- Daily maintenance (`_knowledge_maintenance_async`):
  - anonymises the email of non-pending invitations untouched for 90 days (`invitation+<id>@anonymised.invalid`);
  - deletes the invitations of organizations closed for 30 days, with an audited commit per organization.

### Stage 9 — Migration `b6c7d8e9f0a1` (revises `a5b6c7d8e9f0`)

- Owner backfill.
- Invitation columns, with backfill: `email_status` 'sent', `email_send_count` 1, `email_last_sent_at` = `created_at`, `invited_as_owner` false, `revoked_at` = `updated_at` for revoked rows, `accepted_user_id` matched by organization and email.
  - The defaults for new rows then become `pending_send` and 0.
- CHECK `ck_invitations_email_status`; index `ix_invitations_organization_status`.
- `organization_settings.max_members` and `self_limits`.
- `organizations.plan` values unchanged.
- **Verified on a throwaway PostgreSQL database** (dropped afterwards):
  - Seeded legacy rows:
    - org A: deactivated earliest admin, two active admins, a developer;
    - org B: on growth, viewer only, overrides set;
    - org C: suspended, admin removed;
    - invitations: one each pending, revoked, accepted and expired.
  - After upgrade:
    - owner of A = first *active* admin; B and C have no owner (logged: 2 organizations without an active admin);
    - email status and counters as expected; `revoked_at` and `accepted_user_id` backfilled;
    - plans and overrides untouched;
    - FK is RESTRICT; CHECK rejects a bogus status; defaults switched.
  - `alembic check`: only the known `ix_api_request_logs_request_id` drift.
  - Downgrade: no new column left; row counts and overrides unchanged.
  - Re-upgrade: same results.
- **Applied to the dev database on 2026-12-15.**
  - Backup first: `~/relayai_before_b6c7.dump` (pg_dump custom format).
  - Dev is now at `b6c7d8e9f0a1 (head)`.
  - Row counts unchanged: 2 organizations, 1 user, 1 invitation, 4 tickets, 3 audit logs.
  - `ORG-37B3EDDA7009` owner = its active admin; `ORG-DEFAULT000000` has no owner (no members).
  - The pending invitation is `sent` / 1.
  - All 4 constraints, the index and both settings columns are present.
- Dev data before the migration (read-only audit):
  - `ORG-37B3EDDA7009` would get its single admin as owner;
  - `ORG-DEFAULT000000` has no member and stays without an owner;
  - the one pending invitation becomes `sent` / 1.

## 4. Frontend

- `team.tsx` rewritten:
  - paginated members with search, status, role and sort filters;
  - owner badge, last sign-in;
  - per-member actions that follow the owner rules: role change, deactivate, reactivate (with the "require a new password" option), remove — with confirmations and toasts from the error envelope;
  - seats used / limit (the invite button is disabled when full);
  - invitations by status with delivery badges, resend, copy link (shown once) and revoke;
  - role descriptions; admin option marked "owner only".
- Settings:
  - new **Organization, plan & limits** section (`components/settings/OrganizationSection.tsx`): plan limit vs company cap vs in effect, caps editable by the owner, transfer-ownership dialog (admin picker plus password), owner-only closure request and cancel;
  - the duplicated team list and invite modal are replaced by a summary linking to the Team page (T8).
- Accept-invite page: validates via `POST /invitations/validate` (changed in `client.ts`).
- Platform admin:
  - the plan picker shows only assignable plans from the catalog;
  - the plans page shows seats and the monthly API quota, with legacy marked;
  - company detail has `CompanyLimitsPanel`: default / override / entitlement / cap / effective, seats, owner, a limits editor (including `max_members`) and owner reassignment — both with a reason.

## 5. Decisions taken under the spec's defaults

1. Organizations without an active admin keep `owner_user_id = NULL`: owner-only actions answer `owner_required` until the platform assigns an owner. There's no fallback to "any admin".
2. Owner-only also covers reactivating an admin and resending or linking an admin invitation, since these grant admin access. Revoking an admin invitation stays open to any admin.
3. Self-demotion of a non-owner admin is allowed. The owner must transfer ownership first.
4. A pending resend swaps the token only on a confirmed send. An expired one is reissued immediately (no working link to protect). Copy link always rotates the token.
5. Resend throttles count attempts (audit entries), not successes.
6. In development without SMTP, `email_status = not_configured`, and a resend never replaces the working link. Use copy link.
7. Accept checks member seats only; invite, reissue and reactivate count reservations too.
8. Plan assignment resets platform overrides to the new plan's defaults (as before, but stored as "no override" instead of copied numbers). Company caps are kept: effective = min.
9. Company caps can cover every limit, including seats. They live only in `self_limits`, never in the override columns.
10. Overrides written by companies through the old `PATCH /settings/plan` can't be told apart from platform ones. They are kept as platform overrides (dev: none).
11. Old audit entries that contain plain invitation emails are **not** rewritten (no data change without asking). Only new entries use fingerprints.
12. `invited_as_owner` is honoured on accept (the new user becomes owner), but no endpoint creates such invitations yet.
13. The admin-initiated reset link lives 24 h (self-service links stay 30 min).
14. The transfer password check has no dedicated rate limit; it needs a valid owner session.

## 6. Tests

- New `tests/test_team_rules.py` (36):
  - owner exposure; owner-only actions; another admin's changes; owner protection;
  - transfer (wrong password, invalid targets, success, emails, audit, rights moved); platform reassignment (reason, validation, audit, token separation); ownerless organization;
  - email status (`sent`, `not_configured`, `failed`, exception); failed vs successful resend; throttles; hourly limit; copy link; owner-only admin invitations; closing organization; POST validate plus deprecated GET with log redaction; neutral message; audit fingerprints;
  - revoke rules (`accepted_user_id`, 404 across organizations);
  - plan catalog; legacy plan limits; platform limits plus seat limit; company caps (above entitlement, owner only, removal); effective limit enforced for tickets; plan assignment reset and legacy refusal;
  - seats on create, revoke, expiry, link, resend, accept and reactivate;
  - reactivation email and audit; with password reset; admin reactivation owner only;
  - removed member joins another organization;
  - member list envelope, filters, search escaping, sort and validation; invitation envelope; legacy member list;
  - anonymisation and closure purge.
- PostgreSQL opt-in (`test_auth_postgres_concurrency.py`, +4):
  - revoke vs accept (8 rounds, one consistent outcome each);
  - 8 parallel invites at 4 free seats → exactly 4;
  - 4 parallel accepts after the cap is lowered to 2 → exactly 1;
  - transfer vs demotion (4 rounds; the owner is always an active admin).
  - The module passed 26/26 three times in a row.
- Updated existing tests (intended contract changes):

  | Test file | Changes |
  |---|---|
  | `test_org_rbac.py` | list envelopes; owner can't step down (`owner_protected`); demotion rules; mail configured plus no throttle for the rotation test; pagination test respects 5 seats |
  | `test_phase10_invitations.py` | seeded admin is the owner; revoke raises 404/409 instead of returning False; list envelope; POST validate plus deprecated GET; the second organization now exists |
  | `test_phase12_billing.py` | seeded owner; caps below the entitlement plus a 422 above it |
  | `test_phase3_platform_admin.py` | assign `pro`/`enterprise`; `growth` → `plan_not_assignable` |

  - `test_usage_rules.py`, `test_phase2_portal_security.py`, `test_tenant_isolation.py`, `test_api_keys.py`, `test_cross_tenant_matrix.py` and `test_auth_sessions.py` pass unchanged: signup owners set caps below the entitlement.

- **Full backend suite** with the PostgreSQL and Redis opt-ins: **745 passed, 9 skipped, 0 failed** (before: 705 passed).
- Frontend: `tsc` shows only the 4 baseline errors. ESLint, HEAD → now:

  | File | HEAD | Now |
  |---|---|---|
  | `client.ts` | 19 | 16 |
  | `queries.ts` | 30 | 30 |
  | `team.tsx` | 18 | 0 |
  | `settings.tsx` | 159 | 121 |
  | `adminClient.ts` | 4 | 3 |
  | `companies.$id.tsx` | 49 | 46 |
  | `plans.tsx` | 4 | 3 |
  | new components | — | 0 |

## 7. Remaining limitations

- One organization per user (multi-membership not supported).
- No endpoint creates `invited_as_owner` invitations.
- A resend whose email succeeds after the invitation was revoked or relinked delivers a link that doesn't work.
- Old audit metadata still contains plain invitation emails.
- Overrides previously written by companies are treated as platform overrides.
- Seat limits are not re-checked when the platform lowers them (existing members stay; new seats are blocked).
- No rate limit on transfer password attempts beyond needing the owner's session.
