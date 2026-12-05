from datetime import timedelta

from fastapi import APIRouter, Depends, HTTPException
from pydantic import BaseModel, Field
from sqlalchemy.ext.asyncio import AsyncSession

from app.api.auth import require_portal_roles, require_portal_user
from app.core.rbac import (
    ROLE_AI_APPROVAL,
    ROLE_AI_WRITE,
    ROLE_BILLING_OVERRIDE,
    ROLE_EMAIL_INTEGRATION,
    ROLE_KB_WRITE,
    ROLE_KEY_WRITE,
    ROLE_SETTINGS_WRITE,
    ROLE_TICKET_WRITE,
    ROLE_WIDGET_KEY,
    ROLE_WIDGET_REVOKE,
)
from app.db.database import get_db
from app.db.models import ApiKeyORM, utc_now
from app.services import api_key_service

router = APIRouter(prefix="/api-keys", tags=["api-keys"])



def _key_response(key: ApiKeyORM, full_key: str | None = None) -> dict:
    r = {
        "id": key.id,
        "name": key.name,
        "key_prefix": key.key_prefix,
        "scopes": key.scopes,
        "environment": getattr(key, "environment", "production"),
        "description": getattr(key, "description", None),
        "is_active": key.is_active,
        "last_used_at": key.last_used_at.isoformat() if key.last_used_at else None,
        "expires_at": key.expires_at.isoformat() if key.expires_at else None,
        "revoked_at": key.revoked_at.isoformat() if getattr(key, "revoked_at", None) else None,
        "created_at": key.created_at.isoformat(),
    }
    if full_key:
        r["key"] = full_key  # shown once only
    return r


class CreateKeyRequest(BaseModel):
    name: str = Field(..., min_length=1, max_length=120)
    scopes: list[str] | None = None
    environment: str = "production"
    description: str | None = Field(default=None, max_length=300)
    expires_in_days: int | None = Field(default=None, ge=1, le=3650)


@router.get("")
async def list_keys(
    db: AsyncSession = Depends(get_db),
    current_user: dict = Depends(require_portal_user),
):
    org_id = current_user["organization_id"]
    keys = await api_key_service.list_api_keys(db, org_id)
    return [_key_response(k) for k in keys]


@router.post("", status_code=201)
async def create_key(
    data: CreateKeyRequest,
    db: AsyncSession = Depends(get_db),
    current_user: dict = Depends(require_portal_roles(*ROLE_KEY_WRITE)),
):
    org_id = current_user["organization_id"]
    user_id = current_user.get("user_id")
    expires_at = (
        utc_now() + timedelta(days=data.expires_in_days)
        if data.expires_in_days is not None
        else None
    )
    try:
        key, full_key = await api_key_service.create_api_key(
            db,
            org_id,
            data.name,
            scopes=data.scopes,
            created_by_user_id=user_id,
            expires_at=expires_at,
            environment=data.environment,
            description=data.description,
        )
    except ValueError as exc:
        raise HTTPException(status_code=422, detail=str(exc))
    return _key_response(key, full_key=full_key)


@router.delete("/{key_id}", status_code=204)
async def revoke_key(
    key_id: str,
    db: AsyncSession = Depends(get_db),
    current_user: dict = Depends(require_portal_roles("admin", "developer")),
):
    org_id = current_user["organization_id"]
    ok = await api_key_service.revoke_api_key(
        db, key_id, org_id, actor_user_id=current_user.get("user_id")
    )
    if not ok:
        raise HTTPException(status_code=404, detail="API key not found")


@router.post("/{key_id}/rotate", status_code=201)
async def rotate_key(
    key_id: str,
    db: AsyncSession = Depends(get_db),
    current_user: dict = Depends(require_portal_roles(*ROLE_KEY_WRITE)),
):
    org_id = current_user["organization_id"]
    result = await api_key_service.rotate_api_key(
        db, key_id, org_id, actor_user_id=current_user.get("user_id")
    )
    if not result:
        raise HTTPException(status_code=404, detail="API key not found")
    key, full_key = result
    return _key_response(key, full_key=full_key)
