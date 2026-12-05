from fastapi import APIRouter, HTTPException, Request, Depends, Query
from pydantic import BaseModel, EmailStr
from datetime import datetime, timedelta, timezone
import base64
import hashlib
import re
import secrets
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession
from app.core.config import settings
from app.db.database import get_db
from app.models.base import utc_now
from app.models.org import OrganizationORM, UserORM, OrganizationSettingsORM, NotificationSettingsORM
from app.models.password_reset import PasswordResetTokenORM
from app.services.email_sender import is_email_configured, send_password_reset_email
import jwt
from passlib.context import CryptContext

_pwd_ctx = CryptContext(schemes=["bcrypt"], deprecated="auto")


def _hash_password(password: str) -> str:
    return _pwd_ctx.hash(password)


def _verify_password(plain: str, hashed: str) -> bool:
    return _pwd_ctx.verify(plain, hashed)


def _make_jwt(user_id: str, org_id: str, role: str) -> str:
    payload = {
        "sub": user_id, "org": org_id, "role": role,
        "iat": datetime.now(timezone.utc),
        "exp": datetime.now(timezone.utc) + timedelta(hours=8),
    }
    return jwt.encode(payload, settings.JWT_SECRET, algorithm="HS256")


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

    org_res = await db.execute(select(OrganizationORM).where(OrganizationORM.id == org_id))
    org = org_res.scalar_one_or_none()
    if not org:
        raise HTTPException(status_code=401, detail="Organization not found")

    if getattr(org, "status", "active") == "suspended":
        raise HTTPException(
            status_code=403,
            detail="This account has been suspended. Contact support for assistance.",
        )

    return {
        "auth_method": "jwt",
        "user_id": user.id,
        "organization_id": user.organization_id,
        "role": user.role,
        "email": user.email,
        "name": user.name,
    }


def require_portal_roles(*allowed_roles: str):
    """Return a FastAPI dependency enforcing persisted company role permissions."""
    async def _dep(current_user: dict = Depends(require_portal_user)) -> dict:
        if current_user.get("role") not in allowed_roles:
            raise HTTPException(
                status_code=403,
                detail=f"Requires one of roles: {', '.join(allowed_roles)}",
            )
        return current_user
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

    token = _make_jwt(req.user_id, req.organization_id, req.role)
    return {"access_token": token, "token_type": "bearer",
            "user_id": req.user_id, "organization_id": req.organization_id, "role": req.role}


# ── Real login ────────────────────────────────────────────────────────────────

class LoginRequest(BaseModel):
    email: str
    password: str


@router.post("/auth/login", response_model=TokenResponse)
async def login(req: LoginRequest, db: AsyncSession = Depends(get_db)):
    result = await db.execute(select(UserORM).where(UserORM.email == req.email, UserORM.is_active == True))  # noqa: E712
    user = result.scalar_one_or_none()
    if not user or not user.password_hash or not _verify_password(req.password, user.password_hash):
        raise HTTPException(status_code=401, detail="Invalid email or password")
    token = _make_jwt(user.id, user.organization_id, user.role)
    return {"access_token": token, "token_type": "bearer",
            "user_id": user.id, "organization_id": user.organization_id, "role": user.role}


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


def _slugify(name: str) -> str:
    slug = re.sub(r"[^a-z0-9]+", "-", name.lower()).strip("-")
    return slug[:48] + "-" + base64.urlsafe_b64encode(name.encode())[:6].decode().lower()


@router.post("/organizations", status_code=201, response_model=SignupResponse)
async def signup(req: SignupRequest, db: AsyncSession = Depends(get_db)):
    from app.models.base import make_id

    # check email not already taken (within same transaction)
    existing = await db.execute(select(UserORM).where(UserORM.email == req.admin_email))
    if existing.scalar_one_or_none():
        raise HTTPException(status_code=409, detail="Email already registered")

    try:
        org = OrganizationORM(name=req.org_name, slug=_slugify(req.org_name))
        db.add(org)
        await db.flush()

        user = UserORM(
            organization_id=org.id,
            name=req.admin_name,
            email=req.admin_email,
            role="admin",
            password_hash=_hash_password(req.password),
        )
        db.add(user)
        db.add(OrganizationSettingsORM(organization_id=org.id))
        db.add(NotificationSettingsORM(organization_id=org.id))
        await db.commit()
    except Exception:
        await db.rollback()
        raise HTTPException(status_code=500, detail="Organization creation failed")

    token = _make_jwt(user.id, org.id, "admin")
    return {
        "organization_id": org.id,
        "user_id": user.id,
        "access_token": token,
        "token_type": "bearer",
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

    result = await db.execute(
        select(UserORM).where(UserORM.email == str(req.email), UserORM.is_active == True)  # noqa: E712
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
        send_password_reset_email(str(req.email), reset_link)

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
async def reset_password(req: ResetPasswordRequest, db: AsyncSession = Depends(get_db)):
    if len(req.new_password) < 8:
        raise HTTPException(status_code=422, detail="Password must be at least 8 characters.")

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
    await db.commit()

    return ResetPasswordResponse(message="Your password has been updated. You can now sign in.")
