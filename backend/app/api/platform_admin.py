"""Platform admin API — strictly separate from customer-company and v1 APIs.

All routes require a valid platform-admin JWT (audience: platform-admin).
Customer-company JWTs and API keys are explicitly rejected.
"""
from __future__ import annotations

import math

from fastapi import APIRouter, Depends, HTTPException, Query, Request
from pydantic import BaseModel, Field
from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import AsyncSession

from app.db.database import get_db
from app.models.api_key import ApiKeyORM
from app.services import api_key_service
from app.models.base import utc_now
from app.models.knowledge import KnowledgeDocumentORM
from app.models.org import OrganizationORM, OrganizationSettingsORM, UserORM
from app.models.usage import UsageRecordORM
from app.services import platform_admin_service as svc
from app.services.request_log_service import get_api_request_summary

router = APIRouter(prefix="/platform-admin/api", tags=["platform-admin"])


# ── Authorization dependency ──────────────────────────────────────────────────

async def require_platform_admin(
    request: Request,
    db: AsyncSession = Depends(get_db),
) -> dict:
    """Validate a platform-admin JWT. Explicitly rejects customer tokens."""
    auth = request.headers.get("authorization") or request.headers.get("Authorization")
    if not auth or not auth.lower().startswith("bearer "):
        raise HTTPException(status_code=401, detail="Platform admin authentication required")

    token = auth.split(" ", 1)[1]
    payload = svc.decode_admin_jwt(token)
    if not payload:
        raise HTTPException(status_code=401, detail="Invalid or expired platform admin token")

    admin_id = payload.get("sub")
    if not admin_id:
        raise HTTPException(status_code=401, detail="Invalid token claims")

    admin = await svc.get_admin_by_id(db, admin_id)
    if not admin:
        raise HTTPException(status_code=401, detail="Platform admin account not found or inactive")

    return {
        "admin_id": admin.id,
        "email": admin.email,
        "name": admin.name,
        "permissions": admin.permissions,
    }


# ── Auth ──────────────────────────────────────────────────────────────────────

class AdminLoginRequest(BaseModel):
    email: str
    password: str


class AdminLoginResponse(BaseModel):
    access_token: str
    token_type: str = "bearer"
    admin_id: str
    email: str
    name: str


@router.post("/auth/login", response_model=AdminLoginResponse)
async def admin_login(
    req: AdminLoginRequest,
    db: AsyncSession = Depends(get_db),
):
    admin = await svc.authenticate_admin(db, req.email, req.password)
    if not admin:
        raise HTTPException(status_code=401, detail="Invalid email or password")
    token = svc.make_admin_jwt(admin.id, admin.email)
    return AdminLoginResponse(
        access_token=token,
        admin_id=admin.id,
        email=admin.email,
        name=admin.name,
    )


@router.get("/auth/me")
async def admin_me(admin: dict = Depends(require_platform_admin)):
    return admin


# ── Bootstrap (dev/init only) ─────────────────────────────────────────────────

class BootstrapRequest(BaseModel):
    email: str
    name: str
    password: str
    bootstrap_secret: str


@router.post("/bootstrap", status_code=201)
async def bootstrap_admin(
    req: BootstrapRequest,
    db: AsyncSession = Depends(get_db),
):
    from app.core.config import settings
    env = getattr(settings, "ENVIRONMENT", "development").lower()
    if env not in ("development", "dev", "test"):
        raise HTTPException(status_code=404, detail="Not found")

    expected = getattr(settings, "PLATFORM_ADMIN_BOOTSTRAP", "")
    if expected and req.bootstrap_secret != expected:
        raise HTTPException(status_code=403, detail="Invalid bootstrap secret")

    # Check none exist yet in test/dev
    count = (await db.execute(select(func.count()).select_from(
        __import__("app.models.platform_admin", fromlist=["PlatformAdminORM"]).PlatformAdminORM
    ))).scalar_one()
    if count > 0 and env not in ("test",):
        raise HTTPException(status_code=409, detail="Platform admin already bootstrapped")

    try:
        admin = await svc.create_admin(db, req.email, req.name, req.password)
    except ValueError as e:
        raise HTTPException(status_code=409, detail=str(e))

    token = svc.make_admin_jwt(admin.id, admin.email)
    return {"admin_id": admin.id, "email": admin.email, "access_token": token}


# ── Platform overview ─────────────────────────────────────────────────────────

@router.get("/overview")
async def platform_overview(
    db: AsyncSession = Depends(get_db),
    _admin: dict = Depends(require_platform_admin),
):
    total_companies = int(
        (await db.execute(select(func.count()).select_from(OrganizationORM))).scalar_one() or 0
    )
    active_companies = int(
        (
            await db.execute(
                select(func.count())
                .select_from(OrganizationORM)
                .where(OrganizationORM.status == "active")
            )
        ).scalar_one()
        or 0
    )
    suspended_companies = int(
        (
            await db.execute(
                select(func.count())
                .select_from(OrganizationORM)
                .where(OrganizationORM.status == "suspended")
            )
        ).scalar_one()
        or 0
    )
    total_api_keys = int(
        (await db.execute(select(func.count()).select_from(ApiKeyORM))).scalar_one() or 0
    )
    active_keys = int(
        (
            await db.execute(
                select(func.count())
                .select_from(ApiKeyORM)
                .where(api_key_service.usable_key_filter(utc_now()))
            )
        ).scalar_one()
        or 0
    )

    # Sum this month's API requests across all orgs
    from app.services.usage_service import get_current_period
    period = get_current_period()
    total_requests_month = int(
        (
            await db.execute(
                select(func.sum(UsageRecordORM.api_requests))
                .where(UsageRecordORM.period == period)
            )
        ).scalar_one()
        or 0
    )

    return {
        "total_companies": total_companies,
        "active_companies": active_companies,
        "suspended_companies": suspended_companies,
        "total_api_keys": total_api_keys,
        "active_api_keys": active_keys,
        "total_requests_this_month": total_requests_month,
    }


# ── Company directory ─────────────────────────────────────────────────────────

@router.get("/companies")
async def list_companies(
    page: int = Query(1, ge=1),
    page_size: int = Query(25, ge=1, le=100),
    search: str | None = Query(None),
    status: str | None = Query(None),
    plan: str | None = Query(None),
    db: AsyncSession = Depends(get_db),
    _admin: dict = Depends(require_platform_admin),
):
    companies, total, pages = await svc.list_companies(
        db, page=page, page_size=page_size, search=search, status=status, plan=plan
    )
    return {
        "items": [_fmt_company(c) for c in companies],
        "total": total,
        "page": page,
        "page_size": page_size,
        "pages": pages,
    }


@router.get("/companies/{company_id}")
async def get_company(
    company_id: str,
    db: AsyncSession = Depends(get_db),
    _admin: dict = Depends(require_platform_admin),
):
    res = await db.execute(select(OrganizationORM).where(OrganizationORM.id == company_id))
    org = res.scalar_one_or_none()
    if not org:
        raise HTTPException(status_code=404, detail="Company not found")

    # Settings
    settings_res = await db.execute(
        select(OrganizationSettingsORM).where(OrganizationSettingsORM.organization_id == company_id)
    )
    org_settings = settings_res.scalar_one_or_none()

    # Key counts
    key_count = int(
        (
            await db.execute(
                select(func.count())
                .select_from(ApiKeyORM)
                .where(ApiKeyORM.organization_id == company_id)
            )
        ).scalar_one()
        or 0
    )
    active_key_count = int(
        (
            await db.execute(
                select(func.count())
                .select_from(ApiKeyORM)
                .where(ApiKeyORM.organization_id == company_id, api_key_service.usable_key_filter(utc_now()))
            )
        ).scalar_one()
        or 0
    )

    # Knowledge
    doc_count = int(
        (
            await db.execute(
                select(func.count())
                .select_from(KnowledgeDocumentORM)
                .where(KnowledgeDocumentORM.organization_id == company_id,
                       KnowledgeDocumentORM.status != "deleted")
            )
        ).scalar_one()
        or 0
    )

    # Usage this month
    from app.services.usage_service import get_current_period
    period = get_current_period()
    usage_res = await db.execute(
        select(UsageRecordORM).where(
            UsageRecordORM.organization_id == company_id,
            UsageRecordORM.period == period,
        )
    )
    usage = usage_res.scalar_one_or_none()

    # Request summary (30d)
    req_summary = await get_api_request_summary(db, company_id, days=30)

    return {
        **_fmt_company(org),
        "settings": {
            "monthly_ticket_limit": org_settings.monthly_ticket_limit if org_settings else None,
            "api_rate_limit": org_settings.api_rate_limit if org_settings else None,
            "max_knowledge_docs": org_settings.max_knowledge_docs if org_settings else None,
        } if org_settings else None,
        # Doc 18: plan defaults, platform overrides, entitlements, company caps, effective limits.
        "limits": await billing_service.get_limit_breakdown(db, company_id),
        "seats": await billing_service.seat_usage(db, company_id),
        "admins": [
            _fmt_user(u) for u in (await db.execute(
                select(UserORM).where(UserORM.organization_id == company_id, UserORM.role == "admin",
                                      UserORM.removed_at.is_(None)).order_by(UserORM.created_at)
            )).scalars().all()
        ],
        "api_keys": {"total": key_count, "active": active_key_count},
        "knowledge_documents": doc_count,
        "usage_this_month": {
            "api_requests": usage.api_requests if usage else 0,
            "ai_runs": usage.ai_runs_executed if usage else 0,
            "llm_cost_usd": float(usage.llm_cost_usd) if usage and usage.llm_cost_usd else 0.0,
        },
        "request_summary_30d": req_summary,
    }


# ── Company lifecycle ─────────────────────────────────────────────────────────

class LifecycleRequest(BaseModel):
    reason: str = Field(..., min_length=5, max_length=500)


@router.post("/companies/{company_id}/suspend", status_code=200)
async def suspend_company(
    company_id: str,
    body: LifecycleRequest,
    db: AsyncSession = Depends(get_db),
    admin: dict = Depends(require_platform_admin),
):
    try:
        org = await svc.suspend_company(db, company_id=company_id, reason=body.reason, actor_admin_id=admin["admin_id"])
    except ValueError as e:
        raise HTTPException(status_code=400, detail=str(e))
    return _fmt_company(org)


@router.post("/companies/{company_id}/restore", status_code=200)
async def restore_company(
    company_id: str,
    body: LifecycleRequest,
    db: AsyncSession = Depends(get_db),
    admin: dict = Depends(require_platform_admin),
):
    try:
        org = await svc.restore_company(db, company_id=company_id, reason=body.reason, actor_admin_id=admin["admin_id"])
    except ValueError as e:
        raise HTTPException(status_code=400, detail=str(e))
    return _fmt_company(org)


# ── Plan management (doc 18: one catalog, billing_service.PLAN_LIMITS) ────────

from app.services import billing_service  # noqa: E402
from app.services import organization_service as org_service  # noqa: E402


def _rule_error(code: str, message: str, status_code: int = 422, **extra) -> HTTPException:
    return HTTPException(status_code=status_code, detail={"code": code, "message": message, **extra})


class PlanAssignRequest(BaseModel):
    plan: str
    reason: str = Field(..., min_length=5, max_length=500)
    # Optional platform overrides applied with the new plan; every limit not given goes back
    # to the new plan's default.
    monthly_ticket_limit: int | None = None
    api_rate_limit: int | None = None
    max_knowledge_docs: int | None = None
    monthly_api_request_limit: int | None = None
    max_members: int | None = None


class LimitsRequest(BaseModel):
    # {limit_key: int | null}; null = back to the plan default. Keys: billing_service.LIMIT_KEYS.
    limits: dict[str, int | None]
    reason: str = Field(..., min_length=5, max_length=500)


class OwnerRequest(BaseModel):
    user_id: str
    reason: str = Field(..., min_length=5, max_length=500)


async def _get_org_or_404(db: AsyncSession, company_id: str) -> OrganizationORM:
    org = (await db.execute(select(OrganizationORM).where(OrganizationORM.id == company_id))).scalar_one_or_none()
    if not org:
        raise HTTPException(status_code=404, detail="Company not found")
    return org


def _platform_limit_error(exc) -> HTTPException:
    return _rule_error(exc.code, exc.message, exc.status_code, **exc.extra)


@router.post("/companies/{company_id}/plan")
async def assign_plan(
    company_id: str,
    body: PlanAssignRequest,
    db: AsyncSession = Depends(get_db),
    admin: dict = Depends(require_platform_admin),
):
    """Move a company to an assignable plan. Overrides are reset to the new plan's defaults
    unless given in the body. Legacy plans (growth, business) can't be assigned."""
    if body.plan in billing_service.LEGACY_PLANS:
        raise _rule_error("plan_not_assignable", "This plan is a legacy plan and can't be assigned any more.")
    if body.plan not in billing_service.ASSIGNABLE_PLANS:
        raise _rule_error("invalid_plan", f"Unknown plan. Assignable plans: {list(billing_service.ASSIGNABLE_PLANS)}")
    org = await _get_org_or_404(db, company_id)
    overrides = {k: getattr(body, k) for k in billing_service.LIMIT_KEYS}
    from app.core.team_policy import TeamRuleError
    try:
        before_limits, after_limits = await billing_service.set_platform_overrides(db, company_id, overrides)
    except TeamRuleError as exc:
        raise _platform_limit_error(exc)
    old_plan = org.plan
    org.plan = body.plan
    await db.flush()
    await svc.record_platform_audit(
        db,
        actor_admin_id=admin["admin_id"],
        action="company.plan_change",
        target_type="organization",
        target_id=company_id,
        company_id=company_id,
        reason=body.reason,
        before_state={"plan": old_plan, "overrides": before_limits},
        after_state={"plan": body.plan, "overrides": after_limits},
    )
    await db.commit()
    return {"company_id": company_id, "plan": body.plan, "previous_plan": old_plan,
            "limits": await billing_service.get_limit_breakdown(db, company_id)}


@router.post("/companies/{company_id}/limits")
async def set_company_limits(
    company_id: str,
    body: LimitsRequest,
    db: AsyncSession = Depends(get_db),
    admin: dict = Depends(require_platform_admin),
):
    """Platform overrides of the plan defaults (the company's entitlement), audited with a
    reason. Only the keys sent change; null goes back to the plan default. Lowering a limit
    below current usage blocks new usage but removes nothing."""
    await _get_org_or_404(db, company_id)
    from app.core.team_policy import TeamRuleError
    try:
        before, after = await billing_service.set_platform_overrides(db, company_id, body.limits)
    except TeamRuleError as exc:
        raise _platform_limit_error(exc)
    await svc.record_platform_audit(
        db, actor_admin_id=admin["admin_id"], action="company.limits_changed",
        target_type="organization", target_id=company_id, company_id=company_id,
        reason=body.reason, before_state={"overrides": before}, after_state={"overrides": after},
    )
    return {"company_id": company_id, "limits": await billing_service.get_limit_breakdown(db, company_id),
            "seats": await billing_service.seat_usage(db, company_id)}


@router.post("/companies/{company_id}/owner")
async def reassign_company_owner(
    company_id: str,
    body: OwnerRequest,
    db: AsyncSession = Depends(get_db),
    admin: dict = Depends(require_platform_admin),
):
    """Rescue only: make an active admin of the company its owner (audited with a reason).
    For a company without an active admin, use recover-admin first."""
    from app.core.team_policy import TeamRuleError
    try:
        org, previous, new_owner = await org_service.reassign_owner_by_platform(
            db, organization_id=company_id, new_owner_user_id=body.user_id,
        )
    except TeamRuleError as exc:
        raise _platform_limit_error(exc)
    await svc.record_platform_audit(
        db, actor_admin_id=admin["admin_id"], action="company.owner_reassigned",
        target_type="organization", target_id=company_id, company_id=company_id, reason=body.reason,
        before_state={"owner_user_id": previous}, after_state={"owner_user_id": new_owner.id},
    )
    from app.services.email_sender import send_ownership_changed_email
    try:
        send_ownership_changed_email(new_owner.email, org.name, new_owner.name, is_new_owner=True)
    except Exception:
        pass
    return _fmt_company(org)


@router.get("/plans")
async def list_plans(_admin: dict = Depends(require_platform_admin)):
    """The single plan catalog: assignable plans first, then legacy ones (not assignable)."""
    return billing_service.plan_catalog()


# ── API key revocation ────────────────────────────────────────────────────────

class AdminKeyRevokeRequest(BaseModel):
    reason: str = Field(..., min_length=5, max_length=500)


@router.post("/companies/{company_id}/api-keys/{key_id}/revoke", status_code=200)
async def admin_revoke_key(
    company_id: str,
    key_id: str,
    body: AdminKeyRevokeRequest,
    db: AsyncSession = Depends(get_db),
    admin: dict = Depends(require_platform_admin),
):
    res = await db.execute(
        select(ApiKeyORM).where(
            ApiKeyORM.id == key_id,
            ApiKeyORM.organization_id == company_id,
        )
    )
    key = res.scalar_one_or_none()
    if not key:
        raise HTTPException(status_code=404, detail="API key not found")

    before = {"is_active": key.is_active, "revoked_at": str(key.revoked_at)}
    key.is_active = False
    key.revoked_at = utc_now()
    await db.flush()

    await svc.record_platform_audit(
        db,
        actor_admin_id=admin["admin_id"],
        action="api_key.admin_revoke",
        target_type="api_key",
        target_id=key_id,
        company_id=company_id,
        reason=body.reason,
        before_state=before,
        after_state={"is_active": False},
    )
    await db.commit()
    return {"key_id": key_id, "company_id": company_id, "revoked": True}


# ── Company API keys list (metadata only) ────────────────────────────────────

@router.get("/companies/{company_id}/api-keys")
async def list_company_keys(
    company_id: str,
    db: AsyncSession = Depends(get_db),
    _admin: dict = Depends(require_platform_admin),
):
    res = await db.execute(
        select(ApiKeyORM)
        .where(ApiKeyORM.organization_id == company_id)
        .order_by(ApiKeyORM.created_at.desc())
    )
    keys = res.scalars().all()
    return [
        {
            "id": k.id,
            "name": k.name,
            "key_prefix": k.key_prefix,
            "scopes": k.scopes,
            "environment": k.environment,
            "is_active": k.is_active,
            "last_used_at": k.last_used_at.isoformat() if k.last_used_at else None,
            "expires_at": k.expires_at.isoformat() if k.expires_at else None,
            "revoked_at": k.revoked_at.isoformat() if k.revoked_at else None,
            "created_at": k.created_at.isoformat(),
        }
        for k in keys
    ]


# ── Company request history ───────────────────────────────────────────────────

@router.get("/companies/{company_id}/requests")
async def company_requests(
    company_id: str,
    days: int = Query(30, ge=1, le=90),
    db: AsyncSession = Depends(get_db),
    _admin: dict = Depends(require_platform_admin),
):
    return await get_api_request_summary(db, company_id, days=days)


# ── Platform audit trail ──────────────────────────────────────────────────────

@router.get("/audit")
async def platform_audit(
    page: int = Query(1, ge=1),
    page_size: int = Query(25, ge=1, le=100),
    company_id: str | None = Query(None),
    action: str | None = Query(None),
    db: AsyncSession = Depends(get_db),
    _admin: dict = Depends(require_platform_admin),
):
    items, total, pages = await svc.list_platform_audit(
        db, page=page, page_size=page_size, company_id=company_id, action=action
    )
    return {
        "items": [
            {
                "id": e.id,
                "actor_admin_id": e.actor_admin_id,
                "action": e.action,
                "target_type": e.target_type,
                "target_id": e.target_id,
                "company_id": e.company_id,
                "reason": e.reason,
                "before_state": e.before_state,
                "after_state": e.after_state,
                "outcome": e.outcome,
                "created_at": e.created_at.isoformat(),
            }
            for e in items
        ],
        "total": total,
        "page": page,
        "page_size": page_size,
        "pages": pages,
    }


# ── Helpers ────────────────────────────────────────────────────────────────────

def _fmt_company(org: OrganizationORM) -> dict:
    return {
        "id": org.id,
        "name": org.name,
        "slug": org.slug,
        "plan": org.plan,
        "region": org.region,
        "status": org.status,
        "owner_user_id": org.owner_user_id,
        "suspended_reason": org.suspended_reason,
        "suspended_at": org.suspended_at.isoformat() if org.suspended_at else None,
        "closure_requested_at": org.closure_requested_at.isoformat() if org.closure_requested_at else None,
        "closure_requested_by_user_id": org.closure_requested_by_user_id,
        "closure_reason": org.closure_reason,
        "created_at": org.created_at.isoformat(),
        "updated_at": org.updated_at.isoformat(),
    }


# ── Platform-wide users & exceptional recovery ────────────────────────────────

def _fmt_user(u: UserORM) -> dict:
    return {
        "id": u.id,
        "organization_id": u.organization_id,
        "name": u.name,
        "email": u.email,
        "role": u.role,
        "status": "removed" if u.removed_at else ("active" if u.is_active else "deactivated"),
        "created_at": u.created_at.isoformat(),
    }


@router.get("/users")
async def list_platform_users(
    company_id: str | None = Query(default=None),
    q: str | None = Query(default=None, description="Case-insensitive email/name search"),
    page: int = Query(default=1, ge=1),
    page_size: int = Query(default=50, ge=1, le=200),
    db: AsyncSession = Depends(get_db),
    _admin: dict = Depends(require_platform_admin),
):
    """Read-only, platform-wide user listing (never exposes credentials)."""
    where = []
    if company_id:
        where.append(UserORM.organization_id == company_id)
    if q:
        like = f"%{q.strip().lower()}%"
        where.append(func.lower(UserORM.email).like(like) | func.lower(UserORM.name).like(like))
    total = int((await db.execute(select(func.count()).select_from(UserORM).where(*where))).scalar_one())
    rows = await db.execute(
        select(UserORM).where(*where).order_by(UserORM.created_at.desc())
        .limit(page_size).offset((page - 1) * page_size)
    )
    return {
        "items": [_fmt_user(u) for u in rows.scalars().all()],
        "total": total, "page": page, "page_size": page_size,
        "pages": max(1, math.ceil(total / page_size)),
    }


@router.post("/companies/{company_id}/users/{user_id}/recover-admin", status_code=200)
async def recover_company_admin(
    company_id: str,
    user_id: str,
    body: LifecycleRequest,
    db: AsyncSession = Depends(get_db),
    admin: dict = Depends(require_platform_admin),
):
    """Exceptional recovery: make an existing (non-removed) member an active
    admin of their company — e.g. when every admin left or was deactivated
    before the last-admin protection existed. Always audited with a reason.
    """
    user = (await db.execute(
        select(UserORM).where(
            UserORM.id == user_id,
            UserORM.organization_id == company_id,
            UserORM.removed_at.is_(None),
        )
    )).scalar_one_or_none()
    if not user:
        raise HTTPException(status_code=404, detail="User not found in this company")
    before = {"role": user.role, "is_active": user.is_active}
    user.role = "admin"
    user.is_active = True
    await svc.record_platform_audit(
        db, actor_admin_id=admin["admin_id"], action="company.recover_admin",
        target_type="user", target_id=user.id, company_id=company_id, reason=body.reason,
        before_state=before, after_state={"role": "admin", "is_active": True},
    )
    return _fmt_user(user)


# ── Usage: prices and reconciliation (doc 16) ────────────────────────────────

from datetime import datetime as _datetime  # noqa: E402

from app.core.usage_policy import UsageRuleError  # noqa: E402
from app.services import usage_service  # noqa: E402


class ModelPriceCreate(BaseModel):
    model: str = Field(..., min_length=1, max_length=100)
    input_per_1m: str = Field(..., max_length=20, description="USD per 1M input tokens, up to 6 decimals")
    output_per_1m: str = Field(..., max_length=20, description="USD per 1M output tokens, up to 6 decimals")
    effective_from: _datetime | None = None
    source: str | None = Field(None, max_length=500)


@router.get("/model-prices")
async def list_model_prices(
    model: str | None = Query(None, max_length=100),
    db: AsyncSession = Depends(get_db),
    _admin: dict = Depends(require_platform_admin),
):
    return {"items": [usage_service.price_dict(p) for p in await usage_service.list_prices(db, model)]}


@router.post("/model-prices", status_code=201)
async def add_model_price(
    body: ModelPriceCreate,
    request: Request,
    db: AsyncSession = Depends(get_db),
    admin: dict = Depends(require_platform_admin),
):
    """Add a price row. Existing rows are never edited; the newest effective_from applies."""
    try:
        price = await usage_service.add_price(
            db, model=body.model, input_per_1m=body.input_per_1m, output_per_1m=body.output_per_1m,
            effective_from=body.effective_from, source=body.source, created_by=admin["admin_id"],
        )
    except UsageRuleError:
        await db.rollback()
        raise
    out = usage_service.price_dict(price)
    await svc.record_platform_audit(
        db, actor_admin_id=admin["admin_id"], action="model_price.added", target_type="model_price",
        target_id=price.id, after_state=out, request_id=getattr(request.state, "request_id", None),
    )
    return out


@router.post("/companies/{company_id}/usage/reconcile")
async def reconcile_company_usage(
    company_id: str,
    request: Request,
    period: str | None = Query(None, max_length=7),
    db: AsyncSession = Depends(get_db),
    admin: dict = Depends(require_platform_admin),
):
    """Recompute one period's totals from the ledgers; differences become adjustment events."""
    org = await db.get(OrganizationORM, company_id)
    if not org:
        raise HTTPException(status_code=404, detail="Company not found")
    result = await usage_service.reconcile_usage(
        db, company_id, period or usage_service.get_current_period(),
        reason="platform admin reconciliation", actor=admin["admin_id"],
    )
    await svc.record_platform_audit(
        db, actor_admin_id=admin["admin_id"], action="usage.reconciled", target_type="usage_record",
        target_id=f"{company_id}:{result['period']}", company_id=company_id,
        after_state={"differences": result["differences"], "adjustment_id": result["adjustment_id"],
                     "priced_events": result["priced_events"]},
        request_id=getattr(request.state, "request_id", None),
    )
    return result
