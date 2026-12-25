from fastapi import APIRouter, BackgroundTasks, Body, HTTPException, Request, Depends, Query, Response
from fastapi.concurrency import run_in_threadpool
from fastapi.responses import JSONResponse
from pydantic import BaseModel, EmailStr
from datetime import timedelta
import hashlib
import hmac
import logging
import secrets
from sqlalchemy import delete, select
from sqlalchemy.exc import IntegrityError
from sqlalchemy.ext.asyncio import AsyncSession
from app.services import organization_lifecycle_service as lifecycle
from app.core.config import settings
from app.core.errors import api_error
from app.core.login_rate_limit import (
    LOGIN_IP_SUBJECT,
    LOGOUT_SUBJECT,
    REFRESH_SUBJECT,
    SIGNUP_SUBJECT,
    get_login_account_limiter,
    get_login_ip_limiter,
    get_login_rate_limiter,
    get_session_call_limiters,
    get_password_reset_limiters,
    get_signup_rate_limiter,
    get_verify_resend_rate_limiter,
)
from app.core.rbac import CompanyRole, Permission, has_permission
from app.core.identity import (
    IdentityValidationError,
    normalize_email,
    password_exceeds_bcrypt_limit,
    validate_email,
    validate_password,
    validate_person_name,
)
from app.db.database import get_db
from app.models.base import make_id, utc_now
from app.models.org import OrganizationORM, UserORM, OrganizationSettingsORM, NotificationSettingsORM
from app.models.password_reset import PasswordResetTokenORM
from app.models.email_verification import EmailVerificationTokenORM
from app.models.pending_signup import PendingSignupORM
from app.services import auth_session_service as sessions
from app.services import organization_service as org_service
from app.services.audit_service import record_audit
from app.services.email_sender import (
    is_email_configured,
    send_password_changed_email,
    send_password_reset_email,
    send_verification_email,
)
from passlib.context import CryptContext

logger = logging.getLogger("app.auth")

_pwd_ctx = CryptContext(schemes=["bcrypt"], deprecated="auto")
_dummy_hash: str | None = None

INVALID_CREDENTIALS_MESSAGE = "Invalid email or password"
SUSPENDED_MESSAGE = "This account has been suspended. Contact support for assistance."
TOO_MANY_ATTEMPTS_MESSAGE = "Too many failed sign-in attempts. Please try again later."
TOO_MANY_SESSION_CALLS_MESSAGE = "Too many requests. Please wait a moment and try again."
TOO_MANY_SIGNUPS_MESSAGE = "Too many sign-up attempts from your network. Please try again later."


def _hash_password(password: str) -> str:
    return _pwd_ctx.hash(password)


def _verify_password(plain: str, hashed: str) -> bool:
    return _pwd_ctx.verify(plain, hashed)


def _burn_password_check(plain: str) -> None:
    """Run one bcrypt verification against a throwaway hash.

    Used when the account does not exist so that the response time of a failed
    login does not reveal whether the email is registered.
    """
    global _dummy_hash
    if _dummy_hash is None:
        _dummy_hash = _pwd_ctx.hash(secrets.token_urlsafe(24))
    _pwd_ctx.verify(plain, _dummy_hash)


def validation_error(request: Request | None, exc: IdentityValidationError, field: str):
    """Translate a shared identity-validation failure into the 422 envelope."""
    return api_error(request, 422, exc.code, exc.message, {field: exc.message})


SESSION_ENDED_MESSAGE = "Your session has ended. Please sign in again."


def get_current_user(request: Request):
    user = getattr(request.state, "current_user", None)
    if not user:
        raise HTTPException(status_code=401, detail="Unauthorized")
    return user


async def require_portal_user(
    request: Request,
    db: AsyncSession = Depends(get_db),
) -> dict:
    """Require a verified Bearer JWT backed by an active UserORM + OrganizationORM."""
    token_user = getattr(request.state, "current_user", None)
    if not token_user or not token_user.get("user_id") or not token_user.get("organization_id"):
        raise HTTPException(status_code=401, detail="Authentication required")

    user_id = token_user["user_id"]
    org_id = token_user["organization_id"]

    user_res = await db.execute(
        select(UserORM).where(
            UserORM.id == user_id,
            UserORM.organization_id == org_id,
            UserORM.is_active == True,  # noqa: E712
        )
    )
    user = user_res.scalar_one_or_none()
    if not user:
        raise HTTPException(status_code=401, detail="Invalid or inactive organization membership")

    # Security version: logout, password reset and refresh-token reuse bump
    # users.token_version, which invalidates every access token issued before.
    token_version = token_user.get("token_version")
    if not isinstance(token_version, int) or token_version != int(user.token_version or 0):
        raise api_error(request, 401, "session_revoked", SESSION_ENDED_MESSAGE)

    org_res = await db.execute(select(OrganizationORM).where(OrganizationORM.id == org_id))
    org = org_res.scalar_one_or_none()
    if not org:
        raise HTTPException(status_code=401, detail="Organization not found")

    # Doc 20: suspended, closing or closed → 403 organization_suspended with the customer
    # message; only the owner of a suspended/closing company keeps a restricted view (status
    # and data export).
    restricted = False
    if lifecycle.is_blocked(org):
        if not lifecycle.owner_restricted_access(org, user.id, request.url.path):
            raise blocked_error(request, org)
        restricted = True

    # Email verification gate: until the code is entered, an unverified user can
    # only reach the verification endpoints (when the server requires it).
    if (user.email_verified_at is None and request.url.path not in UNVERIFIED_ALLOWED_PATHS
            and email_verification_required()):
        raise api_error(request, 403, "email_not_verified", EMAIL_NOT_VERIFIED_MESSAGE)

    return {
        "auth_method": "jwt",
        "user_id": user.id,
        "organization_id": user.organization_id,
        "role": user.role,
        "is_owner": bool(org.owner_user_id) and org.owner_user_id == user.id,
        "email": user.email,
        "name": user.name,
        "email_verified": user.email_verified_at is not None,
        "session_id": token_user.get("session_id"),
        "organization_status": org.status,
        "organization_name": org.name,
        "restricted": restricted,
    }


def blocked_error(request: Request | None, org: OrganizationORM) -> HTTPException:
    """403 organization_suspended with the company-facing message and closure date."""
    return HTTPException(status_code=403, detail={
        **lifecycle.blocked_detail(org),
        "request_id": getattr(request.state, "request_id", None) if request is not None else None,
    })


FORBIDDEN_MESSAGE = "You do not have permission to perform this action."
OWNER_REQUIRED_MESSAGE = "Only the organization owner can do this."


def require_permission(permission: Permission):
    """FastAPI dependency: an active member whose *persisted* role grants ``permission``.

    The role comes from the user row loaded by ``require_portal_user`` — never
    from the token claims or the request — so a role change takes effect on
    the very next request. 401 when unauthenticated, 403 when not permitted.
    """
    async def _dep(request: Request, current_user: dict = Depends(require_portal_user)) -> dict:
        role = current_user.get("role")
        if not has_permission(role, permission, is_owner=True):  # the role itself can't do it
            raise api_error(request, 403, "forbidden", FORBIDDEN_MESSAGE)
        if not has_permission(role, permission, is_owner=bool(current_user.get("is_owner"))):
            raise api_error(request, 403, "owner_required", OWNER_REQUIRED_MESSAGE)
        return current_user
    _dep.permission = permission  # introspection for tests / docs
    return _dep


EMAIL_NOT_VERIFIED_MESSAGE = "Verify your email address first. Enter the code we emailed you."


def email_verification_required() -> bool:
    """Whether unverified users are held back (see EMAIL_VERIFICATION_REQUIRED)."""
    forced = getattr(settings, "EMAIL_VERIFICATION_REQUIRED", None)
    if forced is not None:
        return bool(forced)
    env = (getattr(settings, "ENVIRONMENT", "") or "").lower()
    return env in ("production", "prod") or is_email_configured()


def ensure_email_verified(request: Request | None, current_user: dict) -> None:
    """403 email_not_verified for a signed-in user whose address is unproven.

    Guards actions that reach outside the account: production API keys and
    team invitations. Callers without the flag (API keys, dev tokens) pass.
    """
    if current_user.get("email_verified", True) is False and email_verification_required():
        raise api_error(request, 403, "email_not_verified", EMAIL_NOT_VERIFIED_MESSAGE)


def optional_current_user(request: Request):
    return getattr(request.state, "current_user", None)


router = APIRouter(tags=["auth"])


# ── Dev token endpoint (no DB needed) ─────────────────────────────────────────

class TokenResponse(BaseModel):
    access_token: str
    token_type: str = "bearer"
    user_id: str
    organization_id: str
    role: str
    # Additive fields (Step 4). Dev tokens carry no refresh session.
    expires_in: int | None = None
    refresh_token: str | None = None


class DevTokenRequest(BaseModel):
    user_id: str
    organization_id: str
    role: str


@router.post("/auth/token", response_model=TokenResponse)
async def issue_token(req: DevTokenRequest, db: AsyncSession = Depends(get_db)):
    """Dev-only token mint. NEVER available in production or staging.

    Two gates:
    1. ENVIRONMENT must be development/test (request-time check).
    2. The user and org must actually exist in the DB — a dev token can
       never mint an identity that doesn't exist.
    """
    if getattr(settings, "ENVIRONMENT", "development").lower() not in ("development", "dev", "test"):
        raise HTTPException(status_code=404, detail="Not found")

    # Identity must be real — prevents forging arbitrary org membership
    u_res = await db.execute(
        select(UserORM).where(
            UserORM.id == req.user_id,
            UserORM.organization_id == req.organization_id,
            UserORM.is_active == True,  # noqa: E712
        )
    )
    user = u_res.scalar_one_or_none()
    if not user or user.role != req.role:
        raise HTTPException(status_code=404, detail="Not found")

    token, ttl = sessions.issue_access_token(user, None)
    return {"access_token": token, "token_type": "bearer", "expires_in": ttl,
            "user_id": req.user_id, "organization_id": req.organization_id, "role": req.role}


# ── Real login ────────────────────────────────────────────────────────────────

class LoginRequest(BaseModel):
    email: str
    password: str


@router.post("/auth/login", response_model=TokenResponse)
async def login(req: LoginRequest, request: Request, db: AsyncSession = Depends(get_db)):
    def _invalid():
        return api_error(request, 401, "invalid_credentials", INVALID_CREDENTIALS_MESSAGE)

    email = normalize_email(req.email)
    if not email:
        raise _invalid()

    # Three counters of failed attempts: this account from this network (the
    # usual lockout), this network against any account (password spraying) and
    # this account from any network (guessing spread over many addresses).
    limiter = get_login_rate_limiter()
    per_ip = get_login_ip_limiter()
    per_account = get_login_account_limiter()
    client_ip = request.client.host if request.client else None
    retry_after = max(
        await limiter.locked_for(email, client_ip),
        await per_ip.locked_for(LOGIN_IP_SUBJECT, client_ip),
        await per_account.locked_for(email, None),
    )
    if retry_after:
        # Checked before any password work: a locked caller learns nothing more.
        raise api_error(request, 429, "too_many_login_attempts", TOO_MANY_ATTEMPTS_MESSAGE,
                        headers={"Retry-After": str(retry_after)})

    async def _failed():
        await limiter.register_failure(email, client_ip)
        await per_ip.register_failure(LOGIN_IP_SUBJECT, client_ip)
        await per_account.register_failure(email, None)
        return _invalid()

    # bcrypt would silently truncate anything past 72 bytes; such a password can
    # never have been set under the current policy, so reject it generically.
    if not req.password or password_exceeds_bcrypt_limit(req.password):
        raise await _failed()

    result = await db.execute(select(UserORM).where(UserORM.email == email, UserORM.is_active == True))  # noqa: E712
    user = result.scalar_one_or_none()
    if not user or not user.password_hash:
        _burn_password_check(req.password)
        raise await _failed()
    if not _verify_password(req.password, user.password_hash):
        raise await _failed()

    # Credentials proven: clear this account's counters. The network counter
    # stays, or one valid account would let a sprayer start over.
    await limiter.reset(email, client_ip)
    await per_account.reset(email, None)

    # Organization status is checked only after the credentials are proven, so
    # suspension state is never disclosed to someone who doesn't know the password.
    org = (
        await db.execute(select(OrganizationORM).where(OrganizationORM.id == user.organization_id))
    ).scalar_one_or_none()
    if not org:
        raise _invalid()
    if lifecycle.is_blocked(org) and not (org.status in ("suspended", "closing") and org.owner_user_id == user.id):
        raise blocked_error(request, org)

    issued = await sessions.start_session(db, user)
    await db.commit()
    return {**issued.as_response(),
            "user_id": user.id, "organization_id": user.organization_id, "role": user.role}


# ── Session refresh / logout ──────────────────────────────────────────────────

class RefreshRequest(BaseModel):
    refresh_token: str


class LogoutRequest(BaseModel):
    refresh_token: str | None = None
    all_sessions: bool = False


async def _throttle_session_call(request: Request, limiter, subject: str) -> None:
    """Count one refresh/sign-out call from this client IP; 429 past the limit."""
    client_ip = request.client.host if request.client else None
    retry_after = await limiter.locked_for(subject, client_ip)
    if retry_after:
        raise api_error(request, 429, "too_many_requests", TOO_MANY_SESSION_CALLS_MESSAGE,
                        headers={"Retry-After": str(retry_after)})
    await limiter.register_failure(subject, client_ip)


@router.post("/auth/refresh", response_model=TokenResponse)
async def refresh_session(req: RefreshRequest, request: Request, db: AsyncSession = Depends(get_db)):
    """Exchange a refresh token for a new access + refresh token pair (rotation)."""
    await _throttle_session_call(request, get_session_call_limiters()[0], REFRESH_SUBJECT)
    try:
        user, issued = await sessions.rotate_refresh_token(db, req.refresh_token)
    except sessions.SessionError as exc:
        raise api_error(request, exc.status_code, exc.code, exc.message)
    return {**issued.as_response(),
            "user_id": user.id, "organization_id": user.organization_id, "role": user.role}


@router.post("/auth/logout", status_code=204, response_class=Response)
async def logout(
    request: Request,
    req: LogoutRequest | None = Body(default=None),
    db: AsyncSession = Depends(get_db),
):
    """Revoke the current session (or all sessions with ``all_sessions``).

    Accepts a valid access token, a refresh token in the body, or both, so a
    client whose access token already expired can still sign out. Always 204
    once some credential was presented, so it cannot probe token validity.
    """
    await _throttle_session_call(request, get_session_call_limiters()[1], LOGOUT_SUBJECT)
    token_user = getattr(request.state, "current_user", None) or {}
    user_id = token_user.get("user_id") if token_user.get("auth_method") == "jwt" else None
    raw_refresh = req.refresh_token if req else None
    if not user_id and not raw_refresh:
        raise api_error(request, 401, "authentication_required", "Authentication required")
    await sessions.logout(
        db,
        user_id=user_id,
        session_id=token_user.get("session_id"),
        raw_refresh_token=raw_refresh,
        all_sessions=bool(req and req.all_sessions),
    )
    return Response(status_code=204)


# ── Organization signup ───────────────────────────────────────────────────────

class SignupRequest(BaseModel):
    org_name: str
    admin_email: str
    admin_name: str
    password: str


class SignupResponse(BaseModel):
    organization_id: str
    user_id: str
    access_token: str
    token_type: str = "bearer"
    role: str = "admin"
    expires_in: int | None = None
    refresh_token: str | None = None
    email_verified: bool = False
    # False when no email provider is configured or delivery failed; the user
    # can ask for a new link from the dashboard.
    verification_email_sent: bool = False
    # True when the user must enter the emailed code before using the portal.
    email_verification_required: bool = False


EMAIL_TAKEN_MESSAGE = "An account with this email address already exists."

_EMAIL_CONSTRAINTS = ("ix_users_email_unique", "uq_users_organization_email", "users.email")
_SLUG_CONSTRAINTS = ("ix_organizations_slug", "organizations_slug_key", "organizations.slug")


def _integrity_target(exc: IntegrityError) -> str | None:
    """Identify which unique constraint a signup insert violated.

    Prefers the driver's structured constraint name (asyncpg); otherwise falls
    back to the first line of the driver message (SQLite: "UNIQUE constraint
    failed: users.email"). Only the first line is inspected so the offending
    *value* (in Postgres' DETAIL line) can never influence the classification.
    """
    orig = getattr(exc, "orig", None)
    name = None
    for candidate in (orig, getattr(orig, "__cause__", None)):
        name = getattr(candidate, "constraint_name", None)
        if name:
            break
    if not name:
        lines = str(orig if orig is not None else exc).splitlines()
        name = lines[0] if lines else ""
    text = name.lower()
    if any(c in text for c in _EMAIL_CONSTRAINTS):
        return "email"
    if any(c in text for c in _SLUG_CONSTRAINTS):
        return "slug"
    return None


class SignupPendingResponse(BaseModel):
    """Signup accepted, account not created yet: the emailed code must be entered."""
    status: str = "verification_required"
    # Opaque, single-purpose: it only lets this browser finish (or resend for)
    # this signup. Kept by the client until the code is entered.
    signup_token: str
    email: str
    code_expires_in_minutes: int
    verification_email_sent: bool


class CompleteSignupRequest(BaseModel):
    signup_token: str
    code: str


class SignupTokenRequest(BaseModel):
    signup_token: str


class ResendSignupCodeResponse(BaseModel):
    message: str
    sent: bool
    code_expires_in_minutes: int


SIGNUP_PENDING_TTL_HOURS = 24
SIGNUP_EXPIRED_MESSAGE = "This sign-up has expired. Please sign up again."


async def _create_account(
    db: AsyncSession,
    request: Request,
    *,
    org_name: str,
    admin_name: str,
    admin_email: str,
    password_hash: str,
    verified_at,
    pending_id: str | None = None,
):
    """Create organization + admin owner + settings + first session in one transaction.

    ``pending_id``: the pending signup is deleted in the same transaction, so a
    completed signup can never be completed twice.
    """
    def _email_taken():
        return api_error(request, 409, "email_already_registered", EMAIL_TAKEN_MESSAGE,
                         {"admin_email": EMAIL_TAKEN_MESSAGE})

    base = org_service.slug_base(org_name)
    # Organization names need not be unique; slugs must be. A slug collision
    # (including one lost to a concurrent signup) retries with the next
    # suffix — company, company-2, company-3 … — inside a fresh transaction.
    for attempt in range(org_service.SLUG_MAX_ATTEMPTS):
        try:
            if pending_id:
                await db.execute(delete(PendingSignupORM).where(PendingSignupORM.id == pending_id))
            slug = await org_service.next_available_slug(db, base, attempt)
            org = OrganizationORM(name=org_name, slug=slug)
            db.add(org)
            await db.flush()

            user = UserORM(
                organization_id=org.id,
                name=admin_name,
                email=admin_email,
                role=CompanyRole.ADMIN.value,
                password_hash=password_hash,
                email_verified_at=verified_at,
            )
            db.add(user)
            await db.flush()
            org.owner_user_id = user.id  # the signing-up admin owns the organization (doc 18)
            db.add(OrganizationSettingsORM(organization_id=org.id))
            db.add(NotificationSettingsORM(organization_id=org.id))
            # Who created the company, when and from where: part of the same transaction.
            record_audit(db, organization_id=org.id, actor_user_id=user.id,
                         action="organization.created", resource_type="organization", resource_id=org.id,
                         metadata={"name": org_name, "slug": slug, "plan": org.plan or "starter",
                                   "email_verified": verified_at is not None,
                                   "ip": request.client.host if request.client else None,
                                   "user_agent": (request.headers.get("user-agent") or "")[:200]})
            await db.flush()
            # The first refresh session is part of the same atomic signup.
            issued = await sessions.start_session(db, user)
            await db.commit()
            return org, user, issued
        except IntegrityError as exc:
            # Org, admin user and settings are one transaction: roll all of it back.
            await db.rollback()
            target = _integrity_target(exc)
            if target == "slug":
                continue
            if target == "email":
                raise _email_taken()
            logger.warning("signup integrity conflict on unrecognised constraint")
            raise api_error(request, 409, "signup_conflict",
                            "The organization could not be created because of a conflicting record.")
        except Exception:
            await db.rollback()
            logger.exception("organization signup failed")
            raise api_error(request, 500, "signup_failed", "Organization creation failed")
    logger.warning("signup gave up after %s slug collisions", org_service.SLUG_MAX_ATTEMPTS)
    raise api_error(request, 409, "organization_slug_unavailable",
                    "Could not reserve an address for this organization. Please try again.")


def _account_response(org, user, issued, *, verified: bool) -> dict:
    return {
        **issued.as_response(),
        "organization_id": org.id,
        "user_id": user.id,
        "role": "admin",
        "email_verified": verified,
        "verification_email_sent": False,
        "email_verification_required": email_verification_required(),
    }


def _new_code() -> str:
    return f"{secrets.randbelow(10 ** VERIFY_CODE_LENGTH):0{VERIFY_CODE_LENGTH}d}"


def _normalize_code(request: Request, raw: str | None) -> str:
    code = "".join((raw or "").split())
    if not (len(code) == VERIFY_CODE_LENGTH and code.isdigit()):
        msg = f"Enter the {VERIFY_CODE_LENGTH}-digit code from the email."
        raise api_error(request, 422, "invalid_code_format", msg, {"code": msg})
    return code


async def _find_pending(db: AsyncSession, request: Request, raw_token: str | None, *, lock: bool = False):
    token = (raw_token or "").strip()
    stmt = select(PendingSignupORM).where(PendingSignupORM.signup_token_hash == _hash_reset_token(token))
    if lock:
        stmt = stmt.with_for_update()
    pending = (await db.execute(stmt)).scalar_one_or_none() if token else None
    if not pending or pending.expires_at <= utc_now():
        raise api_error(request, 400, "signup_expired", SIGNUP_EXPIRED_MESSAGE)
    return pending


@router.post("/organizations", status_code=201)
async def signup(req: SignupRequest, request: Request, db: AsyncSession = Depends(get_db)):
    """Start a self-signup.

    When email verification is required (an email provider is configured, or
    production) nothing is written to users/organizations: the request waits in
    ``pending_signups`` and a 6-digit code is emailed (202). The account is
    created by POST /auth/signup/verify. Otherwise the account is created now (201).
    """
    limiter = get_signup_rate_limiter()
    client_ip = request.client.host if request.client else None
    retry_after = await limiter.locked_for(SIGNUP_SUBJECT, client_ip)
    if retry_after:
        raise api_error(request, 429, "too_many_signups", TOO_MANY_SIGNUPS_MESSAGE,
                        headers={"Retry-After": str(retry_after)})
    try:
        admin_name = validate_person_name(req.admin_name)
    except IdentityValidationError as exc:
        raise validation_error(request, exc, "admin_name")
    try:
        admin_email = validate_email(req.admin_email)
    except IdentityValidationError as exc:
        raise validation_error(request, exc, "admin_email")
    try:
        validate_password(req.password)
    except IdentityValidationError as exc:
        raise validation_error(request, exc, "password")
    try:
        org_name = org_service.normalize_org_name(req.org_name)
    except IdentityValidationError as exc:
        raise validation_error(request, exc, "org_name")
    # Every well-formed attempt counts (taken emails included), so the limit
    # caps account creation and email probing per IP. Typos do not count.
    await limiter.register_failure(SIGNUP_SUBJECT, client_ip)

    # Fast-path check for a friendly error. It is NOT the guarantee: two
    # concurrent signups can both pass it, so the unique indexes plus the
    # IntegrityError handling in _create_account are what enforce uniqueness.
    if (await db.execute(select(UserORM.id).where(UserORM.email == admin_email))).first():
        raise api_error(request, 409, "email_already_registered", EMAIL_TAKEN_MESSAGE,
                        {"admin_email": EMAIL_TAKEN_MESSAGE})

    password_hash = _hash_password(req.password)

    if not email_verification_required():
        org, user, issued = await _create_account(
            db, request, org_name=org_name, admin_name=admin_name, admin_email=admin_email,
            password_hash=password_hash, verified_at=None,
        )
        return _account_response(org, user, issued, verified=False)

    now = utc_now()
    # Housekeeping: abandoned signups disappear once expired.
    await db.execute(delete(PendingSignupORM).where(PendingSignupORM.expires_at <= now))
    # Starting again for the same address replaces the earlier pending signup.
    await db.execute(delete(PendingSignupORM).where(PendingSignupORM.email == admin_email))
    pending_id = make_id("PSU")
    raw_token = secrets.token_urlsafe(32)
    code = _new_code()
    db.add(PendingSignupORM(
        id=pending_id,
        email=admin_email,
        name=admin_name,
        org_name=org_name,
        password_hash=password_hash,
        signup_token_hash=_hash_reset_token(raw_token),
        code_hash=_hash_verify_code(pending_id, code),
        code_expires_at=now + timedelta(minutes=VERIFY_CODE_TTL_MINUTES),
        expires_at=now + timedelta(hours=SIGNUP_PENDING_TTL_HOURS),
    ))
    try:
        await db.commit()
    except IntegrityError:
        await db.rollback()  # a concurrent signup for the same address won
        raise api_error(request, 409, "signup_conflict", "A sign-up for this email is already in progress. Please try again.")

    sent = await _deliver_verification(admin_email, admin_name, code)
    return JSONResponse(status_code=202, content=SignupPendingResponse(
        signup_token=raw_token,
        email=admin_email,
        code_expires_in_minutes=VERIFY_CODE_TTL_MINUTES,
        verification_email_sent=sent,
    ).model_dump())


@router.post("/auth/signup/verify", status_code=201, response_model=SignupResponse)
async def complete_signup(req: CompleteSignupRequest, request: Request, db: AsyncSession = Depends(get_db)):
    """Enter the emailed code: creates the organization and admin, signs them in."""
    code = _normalize_code(request, req.code)
    pending = await _find_pending(db, request, req.signup_token, lock=True)
    now = utc_now()
    if pending.code_expires_at <= now:
        msg = "This code has expired. Send a new code and try again."
        raise api_error(request, 400, "verification_code_expired", msg, {"code": msg})

    if not hmac.compare_digest(pending.code_hash, _hash_verify_code(pending.id, code)):
        pending.attempts = int(pending.attempts or 0) + 1
        left = VERIFY_CODE_MAX_ATTEMPTS - pending.attempts
        if left <= 0:
            pending.code_expires_at = now  # burned: a new code must be requested
            await db.commit()
            msg = "Too many incorrect attempts. Send a new code and try again."
            raise api_error(request, 400, "verification_code_locked", msg, {"code": msg})
        await db.commit()
        msg = f"That code is not correct. {left} attempt{'s' if left != 1 else ''} left."
        raise api_error(request, 400, "invalid_verification_code", msg, {"code": msg})

    fields = dict(org_name=pending.org_name, admin_name=pending.name, admin_email=pending.email,
                  password_hash=pending.password_hash)
    if (await db.execute(select(UserORM.id).where(UserORM.email == pending.email))).first():
        await db.delete(pending)
        await db.commit()
        raise api_error(request, 409, "email_already_registered", EMAIL_TAKEN_MESSAGE,
                        {"admin_email": EMAIL_TAKEN_MESSAGE})
    org, user, issued = await _create_account(db, request, verified_at=now, pending_id=pending.id, **fields)
    return _account_response(org, user, issued, verified=True)


@router.post("/auth/signup/resend", response_model=ResendSignupCodeResponse)
async def resend_signup_code(req: SignupTokenRequest, request: Request, db: AsyncSession = Depends(get_db)):
    """Email a fresh code for a pending signup (the previous code stops working)."""
    pending = await _find_pending(db, request, req.signup_token, lock=True)
    limiter = get_verify_resend_rate_limiter()
    retry_after = await limiter.locked_for(pending.id, None)
    if retry_after:
        raise api_error(request, 429, "too_many_verification_emails",
                        "Too many codes requested. Please try again later.",
                        headers={"Retry-After": str(retry_after)})
    await limiter.register_failure(pending.id, None)

    code = _new_code()
    pending.code_hash = _hash_verify_code(pending.id, code)
    pending.code_expires_at = utc_now() + timedelta(minutes=VERIFY_CODE_TTL_MINUTES)
    pending.attempts = 0
    email, name = pending.email, pending.name
    await db.commit()

    if not await _deliver_verification(email, name, code):
        raise api_error(request, 503, "email_unavailable",
                        "We could not send the verification email right now. Please try again later.")
    return ResendSignupCodeResponse(message=f"We sent a new code to {email}.", sent=True,
                                    code_expires_in_minutes=VERIFY_CODE_TTL_MINUTES)


# ── Email verification (6-digit code) ────────────────────────────────────────

VERIFY_CODE_LENGTH = 6
VERIFY_CODE_TTL_MINUTES = 15
VERIFY_CODE_MAX_ATTEMPTS = 5
VERIFIED_MESSAGE = "Your email address is verified."

# While verification is required, an unverified user may only reach these
# paths: everything else answers 403 email_not_verified (see require_portal_user).
UNVERIFIED_ALLOWED_PATHS = ("/auth/me", "/auth/verify-email", "/auth/verify-email/resend")


class VerifyEmailRequest(BaseModel):
    code: str


class VerifyEmailResponse(BaseModel):
    message: str
    email_verified: bool = True


class ResendVerificationResponse(BaseModel):
    message: str
    email_verified: bool
    sent: bool


class MeResponse(BaseModel):
    user_id: str
    organization_id: str
    organization_name: str
    name: str
    email: str
    role: str
    is_owner: bool
    email_verified: bool
    # False when this server does not hold unverified users back (no email
    # provider in development): the UI then skips the verification step.
    email_verification_required: bool


def _hash_verify_code(user_id: str, code: str) -> str:
    """Keyed hash: a 6-digit code is guessable offline, so a leaked table must not reveal it."""
    key = (getattr(settings, "JWT_SECRET", "") or "").encode()
    return hmac.new(key, f"{user_id}:{code}".encode(), hashlib.sha256).hexdigest()


def _add_verification_code(db: AsyncSession, user: UserORM) -> str:
    """Stage a new code for ``user`` and return it (it is only ever emailed)."""
    code = f"{secrets.randbelow(10 ** VERIFY_CODE_LENGTH):0{VERIFY_CODE_LENGTH}d}"
    db.add(EmailVerificationTokenORM(
        user_id=user.id,
        email=user.email,
        token_hash=_hash_verify_code(user.id, code),
        expires_at=utc_now() + timedelta(minutes=VERIFY_CODE_TTL_MINUTES),
    ))
    return code


async def _deliver_verification(email: str, name: str, code: str) -> bool:
    """Email the code after the commit. Never raises; never logs the code."""
    try:
        ok = await run_in_threadpool(send_verification_email, email, name, code, VERIFY_CODE_TTL_MINUTES)
    except Exception:  # noqa: BLE001 — a mail failure must not fail the request
        logger.warning("verification email failed", exc_info=False)
        return False
    return bool(ok) and is_email_configured()


@router.get("/auth/me", response_model=MeResponse)
async def me(current_user: dict = Depends(require_portal_user)):
    return MeResponse(
        user_id=current_user["user_id"],
        organization_id=current_user["organization_id"],
        organization_name=current_user.get("organization_name") or "",
        name=current_user["name"],
        email=current_user["email"],
        role=current_user["role"],
        is_owner=current_user["is_owner"],
        email_verified=current_user["email_verified"],
        email_verification_required=email_verification_required(),
    )


@router.post("/auth/verify-email", response_model=VerifyEmailResponse)
async def verify_email(
    req: VerifyEmailRequest,
    request: Request,
    db: AsyncSession = Depends(get_db),
    current_user: dict = Depends(require_portal_user),
):
    """Signed-in user: confirm the address with the emailed 6-digit code.

    Only the newest code works, for 15 minutes; 5 wrong entries burn it and a
    new one must be requested (5 per hour), so guessing is not practical.
    """
    if current_user["email_verified"]:
        return VerifyEmailResponse(message=VERIFIED_MESSAGE)
    code = "".join((req.code or "").split())
    if not (len(code) == VERIFY_CODE_LENGTH and code.isdigit()):
        msg = f"Enter the {VERIFY_CODE_LENGTH}-digit code from the email."
        raise api_error(request, 422, "invalid_code_format", msg, {"code": msg})

    user = (await db.execute(select(UserORM).where(UserORM.id == current_user["user_id"]))).scalar_one()
    now = utc_now()
    record = (await db.execute(
        select(EmailVerificationTokenORM)
        .where(
            EmailVerificationTokenORM.user_id == user.id,
            EmailVerificationTokenORM.used_at.is_(None),
        )
        .order_by(EmailVerificationTokenORM.created_at.desc())
        .limit(1)
        .with_for_update()
    )).scalar_one_or_none()
    if not record or record.expires_at <= now or record.email != user.email:
        msg = "This code has expired. Send a new code and try again."
        raise api_error(request, 400, "verification_code_expired", msg, {"code": msg})

    if not hmac.compare_digest(record.token_hash, _hash_verify_code(user.id, code)):
        record.attempts = int(record.attempts or 0) + 1
        left = VERIFY_CODE_MAX_ATTEMPTS - record.attempts
        if left <= 0:
            record.used_at = now
            await db.commit()
            msg = "Too many incorrect attempts. Send a new code and try again."
            raise api_error(request, 400, "verification_code_locked", msg, {"code": msg})
        await db.commit()
        msg = f"That code is not correct. {left} attempt{'s' if left != 1 else ''} left."
        raise api_error(request, 400, "invalid_verification_code", msg, {"code": msg})

    record.used_at = now
    user.email_verified_at = now
    await db.commit()
    return VerifyEmailResponse(message=VERIFIED_MESSAGE)


@router.post("/auth/verify-email/resend", response_model=ResendVerificationResponse)
async def resend_verification(
    request: Request,
    db: AsyncSession = Depends(get_db),
    current_user: dict = Depends(require_portal_user),
):
    """Signed-in user: email a fresh code (earlier codes stop working)."""
    if current_user["email_verified"]:
        return ResendVerificationResponse(message="Your email address is already verified.",
                                          email_verified=True, sent=False)
    limiter = get_verify_resend_rate_limiter()
    retry_after = await limiter.locked_for(current_user["user_id"], None)
    if retry_after:
        raise api_error(request, 429, "too_many_verification_emails",
                        "Too many codes requested. Please try again later.",
                        headers={"Retry-After": str(retry_after)})
    await limiter.register_failure(current_user["user_id"], None)

    user = (await db.execute(select(UserORM).where(UserORM.id == current_user["user_id"]))).scalar_one()
    now = utc_now()
    prior = (await db.execute(
        select(EmailVerificationTokenORM).where(
            EmailVerificationTokenORM.user_id == user.id,
            EmailVerificationTokenORM.used_at.is_(None),
        )
    )).scalars().all()
    for token in prior:
        token.used_at = now
    code = _add_verification_code(db, user)
    await db.commit()

    sent = await _deliver_verification(user.email, user.name, code)
    if not sent:
        raise api_error(request, 503, "email_unavailable",
                        "We could not send the verification email right now. Please try again later.")
    return ResendVerificationResponse(message=f"We sent a new code to {user.email}.",
                                      email_verified=False, sent=True)


# ── Password recovery ─────────────────────────────────────────────────────────

RESET_TOKEN_TTL_MINUTES = 30
_GENERIC_FORGOT_MSG = "If an account exists for that email, a password reset link has been sent."


class ForgotPasswordRequest(BaseModel):
    email: EmailStr


class ForgotPasswordResponse(BaseModel):
    message: str


class ResetValidateResponse(BaseModel):
    valid: bool
    message: str


class ResetPasswordRequest(BaseModel):
    token: str
    new_password: str


class ResetPasswordResponse(BaseModel):
    message: str


def _hash_reset_token(raw_token: str) -> str:
    return hashlib.sha256(raw_token.encode()).hexdigest()


async def _find_valid_reset_token(db: AsyncSession, raw_token: str) -> PasswordResetTokenORM | None:
    if not raw_token:
        return None
    token_hash = _hash_reset_token(raw_token)
    result = await db.execute(
        select(PasswordResetTokenORM).where(PasswordResetTokenORM.token_hash == token_hash)
    )
    record = result.scalar_one_or_none()
    if not record or record.used_at is not None:
        return None
    if record.expires_at <= utc_now():
        return None
    return record


INVALID_RESET_LINK_MESSAGE = "This password reset link is invalid or has expired. Request a new one."
TOO_MANY_RESETS_MESSAGE = "Too many password reset requests. Please try again later."


def _frontend_url() -> str:
    return getattr(settings, "FRONTEND_URL", "http://localhost:5173").rstrip("/")


@router.post("/auth/forgot-password", response_model=ForgotPasswordResponse)
async def forgot_password(
    req: ForgotPasswordRequest,
    request: Request,
    background: BackgroundTasks,
    db: AsyncSession = Depends(get_db),
):
    """Email a reset link if the address belongs to an active account.

    The answer is identical whether or not the account exists, and the email is
    sent after the response (background task), so neither the body nor the
    timing reveals which addresses are registered. Throttled per IP (429) and
    per address (further requests are accepted but nothing more is sent).
    """
    if not is_email_configured():
        raise api_error(request, 503, "email_unavailable",
                        "Password reset email delivery is not configured on this server.")

    email = normalize_email(str(req.email))
    client_ip = request.client.host if request.client else None
    per_email, per_ip = get_password_reset_limiters()
    retry_after = await per_ip.locked_for("forgot", client_ip)
    if retry_after:
        raise api_error(request, 429, "too_many_reset_requests", TOO_MANY_RESETS_MESSAGE,
                        headers={"Retry-After": str(retry_after)})
    await per_ip.register_failure("forgot", client_ip)
    if await per_email.locked_for(email, None):
        return ForgotPasswordResponse(message=_GENERIC_FORGOT_MSG)
    await per_email.register_failure(email, None)

    user = (await db.execute(
        select(UserORM).where(UserORM.email == email, UserORM.is_active == True)  # noqa: E712
    )).scalar_one_or_none()

    if user:
        now = utc_now()
        # Only the newest link works.
        prior_res = await db.execute(
            select(PasswordResetTokenORM).where(
                PasswordResetTokenORM.user_id == user.id,
                PasswordResetTokenORM.used_at.is_(None),
            )
        )
        for prior in prior_res.scalars().all():
            prior.used_at = now

        raw_token = secrets.token_urlsafe(32)
        db.add(PasswordResetTokenORM(
            user_id=user.id,
            token_hash=_hash_reset_token(raw_token),
            expires_at=now + timedelta(minutes=RESET_TOKEN_TTL_MINUTES),
        ))
        await db.commit()
        background.add_task(send_password_reset_email, email,
                            f"{_frontend_url()}/reset-password?token={raw_token}")

    return ForgotPasswordResponse(message=_GENERIC_FORGOT_MSG)


@router.get("/auth/reset-password/validate", response_model=ResetValidateResponse)
async def validate_reset_token(
    token: str = Query(..., min_length=1),
    db: AsyncSession = Depends(get_db),
):
    record = await _find_valid_reset_token(db, token)
    if not record:
        return ResetValidateResponse(valid=False, message=INVALID_RESET_LINK_MESSAGE)
    return ResetValidateResponse(valid=True, message="Reset token is valid.")


@router.post("/auth/reset-password", response_model=ResetPasswordResponse)
async def reset_password(
    req: ResetPasswordRequest,
    request: Request,
    background: BackgroundTasks,
    db: AsyncSession = Depends(get_db),
):
    try:
        validate_password(req.new_password)
    except IdentityValidationError as exc:
        raise validation_error(request, exc, "new_password")

    record = await _find_valid_reset_token(db, req.token)
    if not record:
        raise api_error(request, 400, "invalid_reset_token", INVALID_RESET_LINK_MESSAGE)

    user_result = await db.execute(
        select(UserORM).where(UserORM.id == record.user_id, UserORM.is_active == True)  # noqa: E712
    )
    user = user_result.scalar_one_or_none()
    if not user:
        raise api_error(request, 400, "invalid_reset_token", INVALID_RESET_LINK_MESSAGE)

    user.password_hash = _hash_password(req.new_password)
    record.used_at = utc_now()
    if user.email_verified_at is None:
        user.email_verified_at = record.used_at  # the emailed link proves the address
    # Every existing session and access token for this account stops working.
    await sessions.revoke_all_sessions(db, user.id)
    await db.commit()

    # A failed-login lockout from before the reset no longer protects anything.
    # The owner proved control of the mailbox: lift their sign-in lockouts.
    await get_login_rate_limiter().unlock(user.email, request.client.host if request.client else None)
    await get_login_account_limiter().unlock(user.email, None)
    background.add_task(send_password_changed_email, user.email, user.name,
                        f"{_frontend_url()}/forgot-password")
    return ResetPasswordResponse(message="Your password has been updated. You can now sign in.")
