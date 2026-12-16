from fastapi import APIRouter, Body, HTTPException, Request, Depends, Query, Response
from pydantic import BaseModel, EmailStr
from datetime import timedelta
import hashlib
import logging
import secrets
from sqlalchemy import select
from sqlalchemy.exc import IntegrityError
from sqlalchemy.ext.asyncio import AsyncSession
from app.services import organization_lifecycle_service as lifecycle
from app.core.config import settings
from app.core.errors import api_error
from app.core.login_rate_limit import get_login_rate_limiter
from app.core.rbac import CompanyRole, Permission, has_permission
from app.core.identity import (
    IdentityValidationError,
    normalize_email,
    password_exceeds_bcrypt_limit,
    validate_email,
    validate_password,
)
from app.db.database import get_db
from app.models.base import utc_now
from app.models.org import OrganizationORM, UserORM, OrganizationSettingsORM, NotificationSettingsORM
from app.models.password_reset import PasswordResetTokenORM
from app.services import auth_session_service as sessions
from app.services import organization_service as org_service
from app.services.email_sender import is_email_configured, send_password_reset_email
from passlib.context import CryptContext

logger = logging.getLogger("app.auth")

_pwd_ctx = CryptContext(schemes=["bcrypt"], deprecated="auto")
_dummy_hash: str | None = None

INVALID_CREDENTIALS_MESSAGE = "Invalid email or password"
SUSPENDED_MESSAGE = "This account has been suspended. Contact support for assistance."
TOO_MANY_ATTEMPTS_MESSAGE = "Too many failed sign-in attempts. Please try again later."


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

    return {
        "auth_method": "jwt",
        "user_id": user.id,
        "organization_id": user.organization_id,
        "role": user.role,
        "is_owner": bool(org.owner_user_id) and org.owner_user_id == user.id,
        "email": user.email,
        "name": user.name,
        "session_id": token_user.get("session_id"),
        "organization_status": org.status,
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

    limiter = get_login_rate_limiter()
    client_ip = request.client.host if request.client else None
    retry_after = await limiter.locked_for(email, client_ip)
    if retry_after:
        # Checked before any password work: a locked pair learns nothing more.
        raise api_error(request, 429, "too_many_login_attempts", TOO_MANY_ATTEMPTS_MESSAGE,
                        headers={"Retry-After": str(retry_after)})

    async def _failed():
        await limiter.register_failure(email, client_ip)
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

    # Credentials proven: clear the failure counter for this (account, IP).
    await limiter.reset(email, client_ip)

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


@router.post("/auth/refresh", response_model=TokenResponse)
async def refresh_session(req: RefreshRequest, request: Request, db: AsyncSession = Depends(get_db)):
    """Exchange a refresh token for a new access + refresh token pair (rotation)."""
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


@router.post("/organizations", status_code=201, response_model=SignupResponse)
async def signup(req: SignupRequest, request: Request, db: AsyncSession = Depends(get_db)):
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
    admin_name = " ".join((req.admin_name or "").split())
    if not admin_name:
        raise api_error(request, 422, "invalid_name", "Your name is required.",
                        {"admin_name": "Your name is required."})

    def _email_taken():
        return api_error(request, 409, "email_already_registered", EMAIL_TAKEN_MESSAGE,
                         {"admin_email": EMAIL_TAKEN_MESSAGE})

    # Fast-path check for a friendly error. It is NOT the guarantee: two
    # concurrent signups can both pass it, so the unique indexes plus the
    # IntegrityError handling below are what actually enforce uniqueness.
    if (await db.execute(select(UserORM.id).where(UserORM.email == admin_email))).first():
        raise _email_taken()

    password_hash = _hash_password(req.password)
    base = org_service.slug_base(org_name)
    # Organization names need not be unique; slugs must be. A slug collision
    # (including one lost to a concurrent signup) retries with the next
    # suffix — company, company-2, company-3 … — inside a fresh transaction.
    for attempt in range(org_service.SLUG_MAX_ATTEMPTS):
        try:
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
            )
            db.add(user)
            await db.flush()
            org.owner_user_id = user.id  # the signing-up admin owns the organization (doc 18)
            db.add(OrganizationSettingsORM(organization_id=org.id))
            db.add(NotificationSettingsORM(organization_id=org.id))
            await db.flush()
            # The first refresh session is part of the same atomic signup.
            issued = await sessions.start_session(db, user)
            await db.commit()
            break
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
    else:
        logger.warning("signup gave up after %s slug collisions", org_service.SLUG_MAX_ATTEMPTS)
        raise api_error(request, 409, "organization_slug_unavailable",
                        "Could not reserve an address for this organization. Please try again.")

    return {
        **issued.as_response(),
        "organization_id": org.id,
        "user_id": user.id,
        "role": "admin",
    }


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


@router.post("/auth/forgot-password", response_model=ForgotPasswordResponse)
async def forgot_password(req: ForgotPasswordRequest, db: AsyncSession = Depends(get_db)):
    if not is_email_configured():
        raise HTTPException(
            status_code=503,
            detail="Password reset email delivery is not configured on this server.",
        )

    email = normalize_email(str(req.email))
    result = await db.execute(
        select(UserORM).where(UserORM.email == email, UserORM.is_active == True)  # noqa: E712
    )
    user = result.scalar_one_or_none()

    if user:
        now = utc_now()
        # Invalidate prior unused tokens for this user
        prior_res = await db.execute(
            select(PasswordResetTokenORM).where(
                PasswordResetTokenORM.user_id == user.id,
                PasswordResetTokenORM.used_at.is_(None),
            )
        )
        for prior in prior_res.scalars().all():
            prior.used_at = now

        raw_token = secrets.token_urlsafe(32)
        reset_record = PasswordResetTokenORM(
            user_id=user.id,
            token_hash=_hash_reset_token(raw_token),
            expires_at=now + timedelta(minutes=RESET_TOKEN_TTL_MINUTES),
        )
        db.add(reset_record)
        await db.commit()

        base_url = getattr(settings, "FRONTEND_URL", "http://localhost:5173").rstrip("/")
        reset_link = f"{base_url}/reset-password?token={raw_token}"
        send_password_reset_email(email, reset_link)

    return ForgotPasswordResponse(message=_GENERIC_FORGOT_MSG)


@router.get("/auth/reset-password/validate", response_model=ResetValidateResponse)
async def validate_reset_token(
    token: str = Query(..., min_length=1),
    db: AsyncSession = Depends(get_db),
):
    record = await _find_valid_reset_token(db, token)
    if not record:
        return ResetValidateResponse(valid=False, message="This password reset link is invalid or has expired.")
    return ResetValidateResponse(valid=True, message="Reset token is valid.")


@router.post("/auth/reset-password", response_model=ResetPasswordResponse)
async def reset_password(req: ResetPasswordRequest, request: Request, db: AsyncSession = Depends(get_db)):
    try:
        validate_password(req.new_password)
    except IdentityValidationError as exc:
        raise validation_error(request, exc, "new_password")

    record = await _find_valid_reset_token(db, req.token)
    if not record:
        raise HTTPException(status_code=400, detail="Invalid or expired password reset token.")

    user_result = await db.execute(
        select(UserORM).where(UserORM.id == record.user_id, UserORM.is_active == True)  # noqa: E712
    )
    user = user_result.scalar_one_or_none()
    if not user:
        raise HTTPException(status_code=400, detail="Account is unavailable.")

    user.password_hash = _hash_password(req.new_password)
    record.used_at = utc_now()
    # Every existing session and access token for this account stops working.
    await sessions.revoke_all_sessions(db, user.id)
    await db.commit()

    return ResetPasswordResponse(message="Your password has been updated. You can now sign in.")
