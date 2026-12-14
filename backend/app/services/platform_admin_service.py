"""Platform admin identity, authentication, audit, and company lifecycle services."""
from __future__ import annotations

import math
from datetime import datetime, timedelta, timezone

import jwt
from passlib.context import CryptContext
from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.config import settings
from app.models.base import utc_now
from app.models.platform_admin import PlatformAdminORM, PlatformAuditLogORM
from app.models.org import OrganizationORM

_pwd_ctx = CryptContext(schemes=["bcrypt"], deprecated="auto")
_PA_TOKEN_TTL_HOURS = 8
_PA_AUDIENCE = "platform-admin"


# ── Password helpers ──────────────────────────────────────────────────────────

def hash_password(password: str) -> str:
    return _pwd_ctx.hash(password)


def verify_password(plain: str, hashed: str) -> bool:
    return _pwd_ctx.verify(plain, hashed)


# ── JWT helpers ───────────────────────────────────────────────────────────────

def make_admin_jwt(admin_id: str, email: str) -> str:
    payload = {
        "sub": admin_id,
        "email": email,
        "aud": _PA_AUDIENCE,
        "iat": datetime.now(timezone.utc),
        "exp": datetime.now(timezone.utc) + timedelta(hours=_PA_TOKEN_TTL_HOURS),
    }
    secret = getattr(settings, "PLATFORM_ADMIN_SECRET", settings.JWT_SECRET)
    return jwt.encode(payload, secret, algorithm="HS256")


def decode_admin_jwt(token: str) -> dict | None:
    try:
        secret = getattr(settings, "PLATFORM_ADMIN_SECRET", settings.JWT_SECRET)
        return jwt.decode(token, secret, algorithms=["HS256"], audience=_PA_AUDIENCE)
    except Exception:
        return None


# ── Admin CRUD ────────────────────────────────────────────────────────────────

async def get_admin_by_id(db: AsyncSession, admin_id: str) -> PlatformAdminORM | None:
    res = await db.execute(
        select(PlatformAdminORM).where(
            PlatformAdminORM.id == admin_id,
            PlatformAdminORM.is_active == True,  # noqa: E712
        )
    )
    return res.scalar_one_or_none()


async def get_admin_by_email(db: AsyncSession, email: str) -> PlatformAdminORM | None:
    res = await db.execute(
        select(PlatformAdminORM).where(PlatformAdminORM.email == email)
    )
    return res.scalar_one_or_none()


async def authenticate_admin(db: AsyncSession, email: str, password: str) -> PlatformAdminORM | None:
    admin = await get_admin_by_email(db, email)
    if not admin or not admin.is_active:
        return None
    if not verify_password(password, admin.password_hash):
        return None
    admin.last_login_at = utc_now()
    await db.commit()
    return admin


async def create_admin(
    db: AsyncSession,
    email: str,
    name: str,
    password: str,
    permissions: list[str] | None = None,
) -> PlatformAdminORM:
    existing = await get_admin_by_email(db, email)
    if existing:
        raise ValueError(f"Platform admin already exists: {email}")
    admin = PlatformAdminORM(
        email=email,
        name=name,
        password_hash=hash_password(password),
        permissions=permissions or ["read", "write", "suspend", "plan", "audit"],
    )
    db.add(admin)
    await db.commit()
    await db.refresh(admin)
    return admin


# ── Audit ────────────────────────────────────────────────────────────────────

async def record_platform_audit(
    db: AsyncSession,
    *,
    actor_admin_id: str,
    action: str,
    target_type: str,
    target_id: str,
    company_id: str | None = None,
    reason: str | None = None,
    before_state: dict | None = None,
    after_state: dict | None = None,
    request_id: str | None = None,
    outcome: str = "success",
) -> PlatformAuditLogORM:
    entry = PlatformAuditLogORM(
        actor_admin_id=actor_admin_id,
        action=action,
        target_type=target_type,
        target_id=target_id,
        company_id=company_id,
        reason=reason,
        before_state=before_state,
        after_state=after_state,
        request_id=request_id,
        outcome=outcome,
    )
    db.add(entry)
    await db.commit()
    await db.refresh(entry)
    return entry


async def list_platform_audit(
    db: AsyncSession,
    *,
    page: int = 1,
    page_size: int = 25,
    company_id: str | None = None,
    action: str | None = None,
    admin_id: str | None = None,
) -> tuple[list[PlatformAuditLogORM], int, int]:
    filters = []
    if company_id:
        filters.append(PlatformAuditLogORM.company_id == company_id)
    if action:
        filters.append(PlatformAuditLogORM.action == action)
    if admin_id:
        filters.append(PlatformAuditLogORM.actor_admin_id == admin_id)

    total = int(
        (
            await db.execute(
                select(func.count())
                .select_from(PlatformAuditLogORM)
                .where(*filters) if filters else
                select(func.count()).select_from(PlatformAuditLogORM)
            )
        ).scalar_one()
        or 0
    )
    pages = max(1, math.ceil(total / page_size))
    rows = (
        await db.execute(
            (
                select(PlatformAuditLogORM)
                .where(*filters)
                .order_by(PlatformAuditLogORM.created_at.desc())
                .offset((page - 1) * page_size)
                .limit(page_size)
            ) if filters else
            (
                select(PlatformAuditLogORM)
                .order_by(PlatformAuditLogORM.created_at.desc())
                .offset((page - 1) * page_size)
                .limit(page_size)
            )
        )
    ).scalars().all()
    return list(rows), total, pages


# ── Company lifecycle ────────────────────────────────────────────────────────

async def suspend_company(
    db: AsyncSession,
    *,
    company_id: str,
    reason: str,
    actor_admin_id: str,
) -> OrganizationORM:
    res = await db.execute(select(OrganizationORM).where(OrganizationORM.id == company_id))
    org = res.scalar_one_or_none()
    if not org:
        raise ValueError("Company not found")
    if org.status == "suspended":
        raise ValueError("Company is already suspended")

    before = {"status": org.status}
    org.status = "suspended"
    org.suspended_reason = reason
    org.suspended_at = utc_now()
    org.suspended_by_admin_id = actor_admin_id
    await db.flush()
    # Suspended organizations process no documents (doc 13): stop their jobs.
    from app.services.knowledge_service import cancel_organization_jobs

    await cancel_organization_jobs(db, company_id)

    await record_platform_audit(
        db,
        actor_admin_id=actor_admin_id,
        action="company.suspend",
        target_type="organization",
        target_id=company_id,
        company_id=company_id,
        reason=reason,
        before_state=before,
        after_state={"status": "suspended"},
    )
    await db.commit()
    await db.refresh(org)
    return org


async def restore_company(
    db: AsyncSession,
    *,
    company_id: str,
    reason: str,
    actor_admin_id: str,
) -> OrganizationORM:
    res = await db.execute(select(OrganizationORM).where(OrganizationORM.id == company_id))
    org = res.scalar_one_or_none()
    if not org:
        raise ValueError("Company not found")
    if org.status == "active":
        raise ValueError("Company is already active")

    before = {"status": org.status}
    org.status = "active"
    org.suspended_reason = None
    org.suspended_at = None
    org.suspended_by_admin_id = None
    await db.flush()

    await record_platform_audit(
        db,
        actor_admin_id=actor_admin_id,
        action="company.restore",
        target_type="organization",
        target_id=company_id,
        company_id=company_id,
        reason=reason,
        before_state=before,
        after_state={"status": "active"},
    )
    await db.commit()
    await db.refresh(org)
    return org


# ── Company directory ────────────────────────────────────────────────────────

async def list_companies(
    db: AsyncSession,
    *,
    page: int = 1,
    page_size: int = 25,
    search: str | None = None,
    status: str | None = None,
    plan: str | None = None,
) -> tuple[list[OrganizationORM], int, int]:
    from sqlalchemy import or_

    filters = []
    if search:
        like = f"%{search}%"
        filters.append(or_(
            OrganizationORM.name.ilike(like),
            OrganizationORM.slug.ilike(like),
            OrganizationORM.id.ilike(like),
        ))
    if status:
        filters.append(OrganizationORM.status == status)
    if plan:
        filters.append(OrganizationORM.plan == plan)

    q = select(OrganizationORM)
    cq = select(func.count()).select_from(OrganizationORM)
    if filters:
        q = q.where(*filters)
        cq = cq.where(*filters)

    total = int((await db.execute(cq)).scalar_one() or 0)
    pages = max(1, math.ceil(total / page_size))
    rows = (
        await db.execute(
            q.order_by(OrganizationORM.created_at.desc())
            .offset((page - 1) * page_size)
            .limit(page_size)
        )
    ).scalars().all()
    return list(rows), total, pages
