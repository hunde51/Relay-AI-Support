from fastapi import APIRouter, Depends, HTTPException, Request
from pydantic import BaseModel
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
from app.services.billing_service import (
    get_limit_breakdown, get_usage_vs_limits, seat_usage, set_self_limits,
)

router = APIRouter(prefix="/settings", tags=["settings"])



class WorkspacePatch(BaseModel):
    name: Optional[str] = None
    region: Optional[str] = None


class AIPatch(BaseModel):
    ai_enabled: Optional[bool] = None
    # Doc 27: "auto_resolve_enabled" is the organization's opt-in to automatic execution of AI
    # proposals (D9); which proposal types may run automatically is auto_allowed_types.
    auto_resolve_enabled: Optional[bool] = None
    human_approval_threshold: Optional[str] = None
    # Doc 27: validated by core.ai_policy.OrgAIPolicySettings, stored in settings["ai_policy"].
    auto_allowed_types: Optional[list[str]] = None
    auto_resolve_after_reply: Optional[bool] = None
    auto_trigger_channels: Optional[list[str]] = None
    proposal_ttl_hours: Optional[int] = None


AI_COLUMN_FIELDS = ("ai_enabled", "auto_resolve_enabled", "human_approval_threshold")
AI_POLICY_FIELDS = ("auto_allowed_types", "auto_resolve_after_reply", "auto_trigger_channels", "proposal_ttl_hours")


def _stored_ai_policy(s) -> dict:
    """The organization's ``settings["ai_policy"]`` as valid values: anything invalid stored before
    doc 27 falls back to its default, field by field (never to something looser)."""
    from pydantic import ValidationError

    from app.core.ai_policy import OrgAIPolicySettings

    stored = ((s.settings or {}).get("ai_policy") or {}) if s is not None else {}
    values = OrgAIPolicySettings().model_dump()
    for name in AI_POLICY_FIELDS:
        if name in stored:
            try:
                values[name] = getattr(OrgAIPolicySettings(**{name: stored[name]}), name)
            except ValidationError:
                pass
    return values


def _ai_payload(s) -> dict:
    from app.core.config import settings as app_settings

    return {"auto_execution_available": bool(app_settings.AI_AUTO_EXECUTION_ENABLED), "ai_enabled": s.ai_enabled, "auto_resolve_enabled": s.auto_resolve_enabled,
            "human_approval_threshold": s.human_approval_threshold, **_stored_ai_policy(s)}


class PlanLimitPatch(BaseModel):
    """Company caps (doc 18): owner only, never above the entitlement; null removes a cap.

    The plan and the entitlements are platform decisions (POST /platform-admin/api/companies/
    {id}/plan and /limits); a ``plan`` field here is ignored.
    """
    monthly_ticket_limit: Optional[int] = None
    api_rate_limit: Optional[int] = None
    max_knowledge_docs: Optional[int] = None
    monthly_api_request_limit: Optional[int] = None
    max_members: Optional[int] = None
    monthly_ai_run_limit: Optional[int] = None  # doc 19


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


def _plan_payload(breakdown: dict, seats: dict) -> dict:
    return {
        "plan": breakdown["plan"],
        "plan_assignable": breakdown["plan_assignable"],
        "limits": breakdown["effective"],          # effective = min(entitlement, company cap)
        "entitlements": breakdown["entitlements"],  # plan defaults + platform overrides
        "self_limits": breakdown["self_limits"],    # company caps (owner)
        "seats": seats,
    }


@router.get("/plan")
async def get_plan_settings(
    db: AsyncSession = Depends(get_db),
    current_user: dict = Depends(require_portal_user),
):
    """The org's plan, entitlements, company caps, effective limits, seats and usage."""
    org_id = current_user["organization_id"]
    breakdown = await get_limit_breakdown(db, org_id)
    payload = _plan_payload(breakdown, await seat_usage(db, org_id))
    payload["usage_vs_limits"] = await get_usage_vs_limits(db, org_id)
    return payload


@router.patch("/plan")
async def patch_plan_settings(
    data: PlanLimitPatch,
    db: AsyncSession = Depends(get_db),
    current_user: dict = Depends(require_permission(Permission.BILLING_MANAGE)),
):
    """Set or remove company caps (owner only). Only the fields sent are changed; null removes
    the cap. 422 limit_above_entitlement when a cap exceeds the entitlement."""
    org_id = current_user["organization_id"]
    values = {f: getattr(data, f) for f in data.model_fields_set}
    breakdown = await set_self_limits(db, org_id, current_user["user_id"], values)
    return _plan_payload(breakdown, await seat_usage(db, org_id))


@router.get("/ai")
async def get_ai_settings(
    db: AsyncSession = Depends(get_db),
    current_user: dict = Depends(require_portal_user),
):
    s = await _get_ai_settings(db, current_user["organization_id"])
    return _ai_payload(s)


# Doc langgraph-all F-30: the approval threshold is a number in this range, stored as text.
# 1.00 means "never skip approval"; below 0.80 is refused.
AI_THRESHOLD_MIN = 0.80
AI_THRESHOLD_MAX = 1.00


def parse_approval_threshold(value: str) -> str | None:
    """Canonical text for a valid threshold, or None when it is not a number in range."""
    try:
        number = float(str(value).strip())
    except (TypeError, ValueError):
        return None
    if not (AI_THRESHOLD_MIN <= number <= AI_THRESHOLD_MAX):
        return None
    return f"{number:.2f}"


@router.patch("/ai")
async def patch_ai_settings(
    data: AIPatch,
    request: Request,
    db: AsyncSession = Depends(get_db),
    current_user: dict = Depends(require_permission(Permission.ORG_SETTINGS_MANAGE)),
):
    from app.services.audit_service import record_audit

    values = data.model_dump(exclude_none=True)
    if "human_approval_threshold" in values:
        canonical = parse_approval_threshold(values["human_approval_threshold"])
        if canonical is None:
            message = f"The approval threshold must be a number from {AI_THRESHOLD_MIN:.2f} to {AI_THRESHOLD_MAX:.2f}."
            raise api_error(request, 422, "invalid_threshold", message, {"human_approval_threshold": message})
        values["human_approval_threshold"] = canonical
    s = await _get_ai_settings(db, current_user["organization_id"])
    changes = {}
    for field in AI_COLUMN_FIELDS:
        if field in values:
            if getattr(s, field) != values[field]:
                changes[field] = {"from": getattr(s, field), "to": values[field]}
            setattr(s, field, values[field])
    policy_updates = {k: values[k] for k in AI_POLICY_FIELDS if k in values}
    if policy_updates:
        from pydantic import ValidationError

        from app.core.ai_policy import CUSTOMER_VISIBLE, OrgAIPolicySettings
        from app.core.config import settings as app_settings

        current = _stored_ai_policy(s)
        try:
            validated = OrgAIPolicySettings(**{**current, **policy_updates})
        except ValidationError as exc:
            errors = {str(e["loc"][0]): e["msg"] for e in exc.errors()}
            await db.rollback()
            raise api_error(request, 422, "invalid_ai_policy", "The AI policy settings are not valid.", errors)
        if (CUSTOMER_VISIBLE & set(validated.auto_allowed_types)
                and not app_settings.AI_CUSTOMER_REPLY_AUTOMATION_SIGNED_OFF):
            # D9: anything the customer sees needs the evaluation sign-off first (doc 31 §8).
            message = "Automatic messages to customers are not available yet."
            await db.rollback()
            raise api_error(request, 422, "auto_type_not_available", message, {"auto_allowed_types": message})
        new = validated.model_dump()
        for field in AI_POLICY_FIELDS:
            if new[field] != current[field]:
                changes[field] = {"from": current[field], "to": new[field]}
        s.settings = {**(s.settings or {}), "ai_policy": new}     # a new dict, so the change is saved
    if changes:
        record_audit(db, organization_id=current_user["organization_id"], actor_user_id=current_user["user_id"],
                     action="ai_settings_update", resource_type="organization_settings",
                     resource_id=current_user["organization_id"], metadata={"changes": changes})
    await db.commit()
    await db.refresh(s)
    return _ai_payload(s)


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
