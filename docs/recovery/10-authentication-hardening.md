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
| C — Session security | pending |
| D — Login protection | pending |
| E — Full regression & migration verification | pending |
