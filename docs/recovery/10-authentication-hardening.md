# Authentication & User-Management Hardening

**Date:** 2026-12-14
**Branch:** `recovery/relayai-stabilization`
**Scope:** Step 4 — authentication and user-management security (no other Step 3 work).

This document records the pre-implementation inspection, the design decisions,
and per-stage progress. Status lines are updated only after the stage's tests pass.

---

## 1. Pre-implementation findings

### Current flows

| Flow | Location | Behaviour before this work |
|---|---|---|
| Signup | `POST /organizations` → `app/api/auth.py::signup` | Global email pre-check (exact, un-normalized match), creates org + admin user + `organization_settings` + `notification_settings` in one transaction. **Any** exception → `500 "Organization creation failed"` (slug collision and concurrent duplicate email both become 500). No password policy. |
| Login | `POST /auth/login` | `select(UserORM).where(email == raw, is_active)` → `scalar_one_or_none()` (raises → 500 if the same email exists in two orgs). bcrypt verify. **Organization status not checked** — suspended orgs receive JWTs. No rate limiting. Unknown-email path skips bcrypt (timing oracle). |
| JWT | `_make_jwt` in `auth.py` | HS256, claims `sub/org/role/iat/exp`, **8 h** lifetime, no revocation. |
| Protected requests | `AuthMiddleware` (decode only) → `require_portal_user` | `require_portal_user` already loads `UserORM` (active, same org) and `OrganizationORM` (not suspended) **on every request**. All 15 portal routers depend on it or on `require_portal_roles`. `get_current_user`/`optional_current_user` are defined but unused by routes. |
| Invitations | `app/api/invitations.py`, `app/services/invitation_service.py` | Email normalized at creation; duplicate check only **within** the org. Accept checks only within the org, so an email registered in another org creates a second user. Accept password minimum: 6. |
| Password reset | `/auth/forgot-password`, `/auth/reset-password` | Hashed single-use tokens, 30 min TTL. Min 8 chars. Does not invalidate existing JWTs. |
| Dev token | `POST /auth/token` | Gated to development/test and to a real persisted user. Left unchanged except for the new claims. |
| Platform admin | `app/api/platform_admin.py` | Separate secret + audience. Out of scope; must stay isolated. |
| API keys | `/v1/*`, `X-API-Key` | Out of scope; must stay unaffected. |
| WebSockets | `app/api/websockets.py` | Decode the portal JWT directly (no DB check). |

### Schema / migrations

- Migration chain head (committed): `e5f6a7b8c9d0`. Uncommitted, **never applied** WIP: `a6b7c8d9e0f1` (global email unique index, `users.token_version`, `refresh_sessions`).
- Local dev database is at `341393ab628f` (neither `e5f6…` nor `a6b7…` applied), 0 duplicate / 0 non-normalized emails.
- WIP defects found: (1) email normalization `UPDATE` runs **before** the duplicate check, so case-variant duplicates inside one org would fail with a raw `IntegrityError` instead of the diagnostic; (2) `refresh_sessions` lacks `updated_at` while `RefreshSessionORM` uses `TimestampMixin` (inserts would fail on PostgreSQL; SQLite tests use `create_all` and would not notice).
- Because `a6b7…` has never been applied or committed, it is corrected in place rather than stacked with a fix-up migration. `e5f6…` (committed) is not touched.

### Infrastructure facts that shape the design

- bcrypt 4.3 (via passlib 1.7.4) **silently truncates** inputs > 72 bytes → validation must reject them before hashing.
- `aioredis` is **not installed**; `RateLimitMiddleware`'s Redis branch is therefore dead and always uses its in-memory fallback (pre-existing, out of scope). `redis.asyncio` (redis-py 8) is installed and already used by `/health/ready` → used for login throttling.
- No standard error envelope exists. Some code raises `HTTPException(detail={"code", "message"})`; the frontend `getApiErrorMessage` already reads `detail.message`.
- Tests: pytest + in-memory SQLite (`create_all`); local PostgreSQL and Redis are available for migration and Redis verification.
- Frontend stores the access token in `localStorage` and has no refresh logic; shortening the access-token lifetime without a refresh path would log portal users out every 15 minutes.

## 2. Design decisions

1. **Error envelope.** Auth endpoints raise `HTTPException(detail={code, message, field_errors, request_id})` through one helper (`app/core/errors.py::api_error`). No global exception handler is installed, because that would change the response shape of unrelated endpoints. The frontend already understands this shape.
2. **Validation.** Pure validators in `app/core/identity.py` (`normalize_email`, `validate_email`, `validate_password`) raise `IdentityValidationError`; routers translate it to a 422 envelope with `field_errors`. Login does **not** enforce the 12-character minimum (existing accounts with older, shorter passwords must still sign in) but rejects > 72-byte input generically.
3. **Token version.** Access tokens carry `ver` (= `users.token_version`), `sid` (refresh-session id) and `typ="access"`. `require_portal_user` compares `ver` to the user row **it already loads** → no additional query per request. Tokens without `ver` are rejected.
4. **Access-token lifetime** 15 min (`ACCESS_TOKEN_TTL_MINUTES`, validated 1–30).
5. **Refresh tokens.** Opaque `secrets.token_urlsafe(48)`, only the SHA-256 hash stored in `refresh_sessions`. Rotation is an atomic conditional `UPDATE … WHERE status='active'`. Presenting an already-rotated token is treated as reuse: all the user's sessions are revoked and `token_version` is incremented. Sliding lifetime `REFRESH_TOKEN_TTL_DAYS` (7). Refresh re-checks user active + org exists + org not suspended.
6. **Logout.** `POST /auth/logout` revokes the current session (from the access token's `sid`, or a `refresh_token` in the body), optionally all sessions, and increments `token_version`, so every outstanding access token for that user stops working immediately. Other devices recover through their own refresh tokens.
7. **Password reset** increments `token_version` and revokes all refresh sessions.
8. **Login throttling.** `app/core/login_rate_limit.py`: key = SHA-256(normalized email) + client IP; Redis Lua script (atomic INCR/EXPIRE/lock); 5 failures in 15 min → 15 min lock → 429 with `Retry-After`. On Redis errors or when `REDIS_URL` is unset it falls back to an in-process limiter with the same policy (logged), so the throttle neither fails open nor blocks all logins. Keying on (account, IP) means an attacker cannot lock a victim out from the victim's own IP. Successful authentication clears the counter.
9. **Signup conflicts.** The pre-check stays as a fast path; the database constraints remain authoritative. `IntegrityError` is caught at the router's transaction boundary, rolled back, and mapped to `409 email_already_registered` / `409 organization_exists`. Anything else stays a generic 500 without SQL details.
10. **Invitations.** Creating an invitation for an email registered in any organization → `409 email_already_registered`. Accepting → same 409, with `IntegrityError` mapped to 409. No multi-org membership is introduced.
11. **Frontend (minimal, auth-contract only).** Store the refresh token, refresh once on 401 (single-flight and cross-tab via the Web Locks API), call `/auth/logout` on sign-out, and raise the client-side password minimum to 12. No other UI changes.

## 3. Stage progress

| Stage | Status |
|---|---|
| A — Identity & validation | ✅ done — `core/identity.py` validators + `core/errors.py` envelope; signup/login/forgot/reset/invitations normalized; invitations to an email registered in any org → 409; migration `a6b7…` corrected (duplicate check before normalization, `refresh_sessions.updated_at`). 20 existing tests updated **only** to use ≥12-char fixture passwords. Suite: 307 passed, 9 skipped. |
| B — Authentication business rules | ✅ done — login: generic `401 invalid_credentials` (unknown email runs a dummy bcrypt verify; > 72-byte input rejected, never truncated); org loaded **after** credentials verify → missing org 401, suspended `403 organization_suspended`, no tokens. Signup: email + slug pre-checks, `IntegrityError` → rollback → `409 email_already_registered` / `409 organization_exists` (classified by constraint name, first message line only; never echoed). Other failures → generic `500 signup_failed`, logged. Tests: `test_auth_business_rules.py` (12, race window injected via `before_flush`) + opt-in `test_auth_postgres_concurrency.py` (8 truly concurrent signups on a throwaway PG database: exactly one 201, all 14 losers went through the IntegrityError path). Suite: 319 passed, 11 skipped (the 2 PG tests skip unless `RELAYAI_TEST_PG_URL` is set). |
| C — Session security | ✅ done — `services/auth_session_service.py` is the single issuer: access JWT (`typ=access`, `ver`, `sid`, TTL `ACCESS_TOKEN_TTL_MINUTES`) + opaque refresh token (SHA-256 stored). `AuthMiddleware` only accepts `typ=access`; `require_portal_user` rejects missing/stale `ver` (`401 session_revoked`) using the row it already loads — no new per-request query. `_make_jwt` (8 h, unversioned) removed; login / signup (same transaction) / invite-accept return additive `refresh_token` + `expires_in`; `/auth/token` (dev) carries `ver`, no refresh. New `POST /auth/refresh`, `POST /auth/logout` (204). Password reset revokes all sessions + bumps version. **Bug caught by the PG concurrency test and fixed:** the lost-race branch read an attribute after `rollback()` (instances expire) → 500; now captured before rollback. Tests: `test_auth_sessions.py` (21) + PG concurrent-refresh test (exactly one rotation; duplicates revoke everything). Suite: 340 passed, 12 skipped. **Deploy note:** pre-existing 8 h tokens stop working → users sign in once. |
| D — Login protection | ✅ done — `core/login_rate_limit.py`: key SHA-256(email ␀ IP) (no raw email in Redis); one Lua script per failure (INCR → EXPIRE on first → at limit SET lock EX + DEL counter); lock checked **before** any password work → `429 too_many_login_attempts` + `Retry-After`; unknown emails and > 72-byte passwords count; counter cleared once credentials verify. Redis errors → same policy in-process + 30 s back-off (no fail-open, no fail-closed, no per-call timeout); memory locks stay honoured after Redis recovers; all keys carry TTLs. IP = `request.client.host` (uvicorn only trusts `X-Forwarded-For` from 127.0.0.1 by default → not spoofable; test proves it). Tests: `test_auth_rate_limit.py` — 14 always-on + 4 opt-in live-Redis (`RELAYAI_TEST_REDIS_URL`: cross-worker sharing, exactly-once lock under 5 concurrent failures, TTL expiry, endpoint via real Redis). Suite: 354 passed, 16 skipped. |
| E — Full regression & migration verification | ✅ done — full suite with live PostgreSQL + Redis opt-ins: **361 passed, 9 skipped** (skips = pre-existing Docker-infra tests). Migration verified on a throwaway PostgreSQL DB (see §5). Frontend: refresh-on-401 (single-flight + Web Locks), refresh token stored, server-side logout, 12-char password hints; `tsc` = the 4 pre-existing errors only; eslint: no new non-formatting findings (one prettier indentation hit on an added line in `accept-invite.tsx`, matching that block's existing unformatted indentation). Migration diagnostic corrected (its option 1 "deactivate" would not have unblocked it — inactive rows are covered by the index). |

## 4. API changes (all additive except where noted)

| Endpoint | Change |
|---|---|
| `POST /auth/login` | Adds `refresh_token`, `expires_in`. Errors: `401 invalid_credentials`, `403 organization_suspended`, `429 too_many_login_attempts` (+ `Retry-After`). |
| `POST /organizations` | Adds `refresh_token`, `expires_in`. Errors: `409 email_already_registered`, `409 organization_exists`, `422 invalid_email` / `invalid_password`; other failures `500 signup_failed` (was a plain string). |
| `POST /invitations` | `409 email_already_registered` if the email exists in **any** organization; `422 invalid_email`. |
| `POST /invitations/accept` | Adds `refresh_token`, `expires_in`; password policy 12 chars / 72 bytes (was 6); `409 email_already_registered`. |
| `POST /auth/reset-password` | Policy 12 chars / 72 bytes (was 8); revokes all sessions and outstanding access tokens. |
| `POST /auth/refresh` | **New.** `{refresh_token}` → new pair. `401 invalid_refresh_token` / `refresh_token_expired` / `refresh_token_reused`, `403 organization_suspended`. |
| `POST /auth/logout` | **New.** Bearer and/or `{refresh_token, all_sessions}` → `204`; `401` only when no credential at all. |
| `POST /auth/token` (dev only) | Token now carries `ver`/`typ`; `expires_in` added; no refresh token. |
| All portal routes | **Behaviour change:** access tokens live 15 min (was 8 h); tokens without `typ=access` + current `ver` → 401 `session_revoked`. Pre-existing tokens stop working at deploy. |

Error bodies: `{"detail": {"code", "message", "field_errors", "request_id"}}`.

## 5. Migration `a6b7c8d9e0f1` verification (throwaway PostgreSQL database, dropped afterwards)

1. `upgrade e5f6a7b8c9d0`; seeded one messy email (`'  Mixed@Case.COM '`) and one cross-org case-variant duplicate (one row inactive).
2. `upgrade head` **aborted** with the diagnostic; `alembic_version`, schema and every email unchanged.
3. Applied the documented resolution `UPDATE`; `upgrade head` succeeded; emails normalized; `token_version = 0`; all indexes present; a cross-org duplicate insert is rejected by `ix_users_email_unique`.
4. `alembic check`: no drift for `users` / `refresh_sessions` (one pre-existing, unrelated drift: `ix_api_request_logs_request_id`).
5. `downgrade -1` removed `token_version` + `refresh_sessions`, kept all users; `upgrade head` again succeeded.

The dev database (`341393ab628f`) was only read, never migrated.

## 6. Configuration

| Variable | Default | Notes |
|---|---|---|
| `ACCESS_TOKEN_TTL_MINUTES` | 15 | Validated 1–30. |
| `REFRESH_TOKEN_TTL_DAYS` | 7 | Sliding: each rotation issues a fresh 7-day session. |
| `LOGIN_MAX_FAILED_ATTEMPTS` | 5 | ≥ 1. |
| `LOGIN_FAILURE_WINDOW_SECONDS` | 900 | ≥ 1. |
| `LOGIN_LOCKOUT_SECONDS` | 900 | ≥ 1. |
| `REDIS_URL` | unset | Existing variable. Unset/unreachable → per-process throttle (limit is per worker). |

Opt-in test variables: `RELAYAI_TEST_PG_URL` (a server URL whose role may `CREATE DATABASE`; a temporary database is created and dropped) and `RELAYAI_TEST_REDIS_URL` (use a spare DB index, e.g. `/15`; keys use a random prefix and are deleted).

## 7. Deployment

1. Back up the database.
2. Check for duplicates first (read-only): `SELECT lower(trim(email)), count(*) FROM users GROUP BY 1 HAVING count(*) > 1;` — resolve any rows per the migration's diagnostic.
3. `alembic upgrade head` (the backend image already does this at start-up).
4. Set `REDIS_URL` for every backend worker so the throttle is shared.
5. Deploy backend and frontend together (the frontend needs `/auth/refresh`). Every signed-in portal user must sign in once (old 8-hour tokens are rejected).
6. If a reverse proxy is ever placed in front of the backend, configure uvicorn `--forwarded-allow-ips` for it only, otherwise every client shares the proxy's IP in the throttle key.

## 8. Known limitations (not addressed in this step)

- WebSockets check the JWT signature at connect time but not `ver`/`typ`; a revoked access token can open a socket until it expires (≤ 15 min). The frontend WebSocket hooks currently send no token at all (pre-existing).
- Tokens are stored in `localStorage` (XSS-readable); moving to httpOnly cookies is a larger change.
- No MFA; platform-admin login is not throttled by this limiter.
- Expired/revoked `refresh_sessions` rows are not purged (needs a periodic cleanup job).
- Without Redis the throttle is per worker process (2 workers → up to 2× attempts).
- Logout of one device bumps `token_version`, so other devices transparently refresh once.
- Concurrent refresh from two tabs is serialised with the Web Locks API; browsers without it may occasionally trigger reuse detection and sign the user out.
- `RateLimitMiddleware`'s Redis path remains dead (`aioredis` not installed) — pre-existing.
