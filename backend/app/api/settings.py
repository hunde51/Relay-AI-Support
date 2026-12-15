from fastapi import APIRouter, Depends, HTTPException, Request
from pydantic import BaseModel, Field
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession
from typing import Optional

from app.db.database import get_db
from app.db.models import OrganizationORM, OrganizationSettingsORM, NotificationSettingsORM, IntegrationORM, WidgetKeyORM
from app.api.auth import require_permission, require_portal_user
from app.core.errors import api_error
from app.core.identity import IdentityValidationError
from app.core.rbac import Permission
from app.services.organization_service import normalize_org_name
from app.services import widget_key_service
from app.services.billing_service import get_org_plan, get_org_limits, validate_plan, get_usage_vs_limits

router = APIRouter(prefix="/settings", tags=["settings"])



class WorkspacePatch(BaseModel):
    name: Optional[str] = None
    region: Optional[str] = None


class AIPatch(BaseModel):
    ai_enabled: Optional[bool] = None
    auto_resolve_enabled: Optional[bool] = None
    human_approval_threshold: Optional[str] = None


class PlanLimitPatch(BaseModel):
    # Plan name is intentionally NOT here — only the platform admin can change
    # a company's plan (via POST /platform-admin/api/companies/{id}/plan).
    # Customers can only read their plan via GET /settings/plan.
    monthly_ticket_limit: Optional[int] = None
    api_rate_limit: Optional[int] = None
    max_knowledge_docs: Optional[int] = None
    # Doc 16: billable /v1 requests per calendar month; null resets to the plan default (unlimited).
    monthly_api_request_limit: Optional[int] = Field(None, ge=1, le=1_000_000_000)


class NotificationPatch(BaseModel):
    email_digest_enabled: Optional[bool] = None
    slack_alerts_enabled: Optional[bool] = None
    sms_incidents_enabled: Optional[bool] = None


@router.get("/workspace")
async def get_workspace(
    db: AsyncSession = Depends(get_db),
    current_user: dict = Depends(require_portal_user),
):
    org = await _get_org(db, current_user["organization_id"])
    return {"id": org.id, "name": org.name, "plan": org.plan, "region": org.region}


@router.patch("/workspace")
async def patch_workspace(
    data: WorkspacePatch,
    request: Request,
    db: AsyncSession = Depends(get_db),
    current_user: dict = Depends(require_permission(Permission.ORG_SETTINGS_MANAGE)),
):
    org = await _get_org(db, current_user["organization_id"])
    changes = data.model_dump(exclude_none=True)
    if "name" in changes:
        # Same normalization as signup. The slug is deliberately NOT changed.
        try:
            changes["name"] = normalize_org_name(changes["name"])
        except IdentityValidationError as exc:
            raise api_error(request, 422, exc.code, exc.message, {"name": exc.message})
    for field, value in changes.items():
        setattr(org, field, value)
    await db.commit()
    await db.refresh(org)
    return {"id": org.id, "name": org.name, "plan": org.plan, "region": org.region}


@router.get("/plan")
async def get_plan_settings(
    db: AsyncSession = Depends(get_db),
    current_user: dict = Depends(require_portal_user),
):
    """Return the org's current plan, limits, and usage vs limits."""
    org_id = current_user["organization_id"]
    limits = await get_org_limits(db, org_id)
    usage_limits = await get_usage_vs_limits(db, org_id)
    return {
        "plan": await get_org_plan(db, org_id),
        "limits": limits,
        "usage_vs_limits": usage_limits,
    }


@router.patch("/plan")
async def patch_plan_settings(
    data: PlanLimitPatch,
    db: AsyncSession = Depends(get_db),
    current_user: dict = Depends(require_permission(Permission.BILLING_MANAGE)),
):
    """Update org-level quota overrides. Admin only.

    NOTE: The plan name itself can only be changed by a platform admin via
    POST /platform-admin/api/companies/{id}/plan.
    Attempts to change the plan via this endpoint are silently ignored
    because PlanLimitPatch no longer carries a 'plan' field.
    """
    org_id = current_user["organization_id"]

    settings_obj = await _get_ai_settings(db, org_id)
    for field in ("monthly_ticket_limit", "api_rate_limit", "max_knowledge_docs"):
        val = getattr(data, field, None)
        if val is not None:
            setattr(settings_obj, field, val)
    if "monthly_api_request_limit" in data.model_fields_set:
        settings_obj.monthly_api_request_limit = data.monthly_api_request_limit

    await db.commit()

    limits = await get_org_limits(db, org_id)
    return {
        "plan": await get_org_plan(db, org_id),
        "limits": limits,
    }


@router.get("/ai")
async def get_ai_settings(
    db: AsyncSession = Depends(get_db),
    current_user: dict = Depends(require_portal_user),
):
    s = await _get_ai_settings(db, current_user["organization_id"])
    return {
        "ai_enabled": s.ai_enabled,
        "auto_resolve_enabled": s.auto_resolve_enabled,
        "human_approval_threshold": s.human_approval_threshold,
    }


@router.patch("/ai")
async def patch_ai_settings(
    data: AIPatch,
    db: AsyncSession = Depends(get_db),
    current_user: dict = Depends(require_permission(Permission.ORG_SETTINGS_MANAGE)),
):
    s = await _get_ai_settings(db, current_user["organization_id"])
    for field, value in data.model_dump(exclude_none=True).items():
        setattr(s, field, value)
    await db.commit()
    await db.refresh(s)
    return {
        "ai_enabled": s.ai_enabled,
        "auto_resolve_enabled": s.auto_resolve_enabled,
        "human_approval_threshold": s.human_approval_threshold,
    }


@router.get("/notifications")
async def get_notification_settings(
    db: AsyncSession = Depends(get_db),
    current_user: dict = Depends(require_portal_user),
):
    s = await _get_notification_settings(db, current_user["organization_id"])
    return {
        "email_digest_enabled": s.email_digest_enabled,
        "slack_alerts_enabled": s.slack_alerts_enabled,
        "sms_incidents_enabled": s.sms_incidents_enabled,
    }


@router.patch("/notifications")
async def patch_notification_settings(
    data: NotificationPatch,
    db: AsyncSession = Depends(get_db),
    current_user: dict = Depends(require_permission(Permission.ORG_SETTINGS_MANAGE)),
):
    s = await _get_notification_settings(db, current_user["organization_id"])
    for field, value in data.model_dump(exclude_none=True).items():
        setattr(s, field, value)
    await db.commit()
    await db.refresh(s)
    return {
        "email_digest_enabled": s.email_digest_enabled,
        "slack_alerts_enabled": s.slack_alerts_enabled,
        "sms_incidents_enabled": s.sms_incidents_enabled,
    }


class IntegrationPatch(BaseModel):
    status: Optional[str] = None
    config: Optional[dict] = None


@router.get("/integrations")
async def get_integrations(
    db: AsyncSession = Depends(get_db),
    current_user: dict = Depends(require_portal_user),
):
    org_id = current_user["organization_id"]
    result = await db.execute(
        select(IntegrationORM).where(IntegrationORM.organization_id == org_id)
    )
    integrations = result.scalars().all()
    return [
        {"id": i.id, "provider": i.provider, "status": i.status, "config": i.config}
        for i in integrations
    ]


@router.patch("/integrations/{integration_id}")
async def patch_integration(
    integration_id: str,
    data: IntegrationPatch,
    db: AsyncSession = Depends(get_db),
    current_user: dict = Depends(require_permission(Permission.INTEGRATIONS_MANAGE)),
):
    result = await db.execute(
        select(IntegrationORM).where(
            IntegrationORM.id == integration_id,
            IntegrationORM.organization_id == current_user["organization_id"],
        )
    )
    integration = result.scalar_one_or_none()
    if not integration:
        raise HTTPException(status_code=404, detail="Integration not found")
    for field, value in data.model_dump(exclude_none=True).items():
        setattr(integration, field, value)
    await db.commit()
    await db.refresh(integration)
    return {"id": integration.id, "provider": integration.provider, "status": integration.status, "config": integration.config}


# ── Widget settings ───────────────────────────────────────────────────────────

class WidgetKeyCreate(BaseModel):
    name: str
    allowed_origins: list[str] | None = None


class WidgetKeyUpdate(BaseModel):
    name: str | None = None
    allowed_origins: list[str] | None = None


class WidgetKeyResponse(BaseModel):
    id: str
    name: str
    key_prefix: str
    allowed_origins: list[str] | None
    is_active: bool
    last_used_at: str | None = None
    created_at: str
    key: str | None = None  # shown once on creation


@router.get("/widget")
async def list_widget_keys(
    db: AsyncSession = Depends(get_db),
    current_user: dict = Depends(require_permission(Permission.WIDGET_KEYS_MANAGE)),
):
    org_id = current_user["organization_id"]
    keys = await widget_key_service.list_widget_keys(db, org_id)
    return [
        WidgetKeyResponse(
            id=k.id,
            name=k.name,
            key_prefix=k.key_prefix,
            allowed_origins=k.allowed_origins,
            is_active=k.is_active,
            last_used_at=k.last_used_at.isoformat() if k.last_used_at else None,
            created_at=k.created_at.isoformat(),
        )
        for k in keys
    ]


@router.post("/widget", status_code=201)
async def create_widget_key(
    data: WidgetKeyCreate,
    db: AsyncSession = Depends(get_db),
    current_user: dict = Depends(require_permission(Permission.WIDGET_KEYS_MANAGE)),
):
    org_id = current_user["organization_id"]
    key, full_key = await widget_key_service.create_widget_key(
        db, org_id, data.name, allowed_origins=data.allowed_origins
    )
    return WidgetKeyResponse(
        id=key.id,
        name=key.name,
        key_prefix=key.key_prefix,
        allowed_origins=key.allowed_origins,
        is_active=key.is_active,
        created_at=key.created_at.isoformat(),
        key=full_key,
    )


@router.patch("/widget/{key_id}")
async def update_widget_key_endpoint(
    key_id: str,
    data: WidgetKeyUpdate,
    db: AsyncSession = Depends(get_db),
    current_user: dict = Depends(require_permission(Permission.WIDGET_KEYS_MANAGE)),
):
    org_id = current_user["organization_id"]
    key = await widget_key_service.update_widget_key(
        db, key_id, org_id,
        name=data.name,
        allowed_origins=data.allowed_origins,
    )
    if not key:
        raise HTTPException(status_code=404, detail="Widget key not found")
    return WidgetKeyResponse(
        id=key.id,
        name=key.name,
        key_prefix=key.key_prefix,
        allowed_origins=key.allowed_origins,
        is_active=key.is_active,
        last_used_at=key.last_used_at.isoformat() if key.last_used_at else None,
        created_at=key.created_at.isoformat(),
    )


@router.delete("/widget/{key_id}", status_code=204)
async def revoke_widget_key_endpoint(
    key_id: str,
    db: AsyncSession = Depends(get_db),
    current_user: dict = Depends(require_permission(Permission.WIDGET_KEYS_REVOKE)),
):
    org_id = current_user["organization_id"]
    ok = await widget_key_service.revoke_widget_key(db, key_id, org_id)
    if not ok:
        raise HTTPException(status_code=404, detail="Widget key not found")


# ── Helpers ───────────────────────────────────────────────────────────────────

async def _get_org(db: AsyncSession, org_id: str) -> OrganizationORM:
    """Return the OrganizationORM for the given org_id.

    NEVER auto-creates an org. Missing org_id is always a caller/auth error.
    """
    result = await db.execute(select(OrganizationORM).where(OrganizationORM.id == org_id))
    org = result.scalar_one_or_none()
    if not org:
        raise HTTPException(status_code=404, detail="Organization not found")
    return org


async def _get_ai_settings(db: AsyncSession, org_id: str) -> OrganizationSettingsORM:
    result = await db.execute(
        select(OrganizationSettingsORM).where(OrganizationSettingsORM.organization_id == org_id)
    )
    s = result.scalar_one_or_none()
    if not s:
        await _get_org(db, org_id)
        s = OrganizationSettingsORM(organization_id=org_id)
        db.add(s)
        await db.commit()
        await db.refresh(s)
    return s


async def _get_notification_settings(db: AsyncSession, org_id: str) -> NotificationSettingsORM:
    result = await db.execute(
        select(NotificationSettingsORM).where(NotificationSettingsORM.organization_id == org_id)
    )
    s = result.scalar_one_or_none()
    if not s:
        await _get_org(db, org_id)
        s = NotificationSettingsORM(organization_id=org_id)
        db.add(s)
        await db.commit()
        await db.refresh(s)
    return s
