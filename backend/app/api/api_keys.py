"""Portal management of organization-owned API keys (doc 12).

Reading key metadata: any member. Creating, revoking, rotating:
``API_KEYS_WRITE`` (admins and developers). Responses never contain the
secret hash; the full secret appears only in the create / rotate response.
"""
from fastapi import APIRouter, Body, Depends, HTTPException, Query, Request
from pydantic import BaseModel, Field
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.api.auth import ensure_email_verified, require_permission, require_portal_user
from app.core.errors import api_error
from app.core.rbac import Permission
from app.db.database import get_db
from app.db.models import ApiKeyORM, utc_now
from app.models.org import UserORM
from app.services import api_key_service
from app.services.api_key_service import ApiKeyError

router = APIRouter(prefix="/api-keys", tags=["api-keys"])

_writer = require_permission(Permission.API_KEYS_WRITE)


def _iso(value):
    return value.isoformat() if value else None


def _key_response(key: ApiKeyORM, full_key: str | None = None, creators: dict | None = None) -> dict:
    status = api_key_service.key_status(key, utc_now())
    r = {
        "id": key.id,
        "name": key.name,
        "key_prefix": key.key_prefix,  # non-secret lookup id
        "masked_key": api_key_service.masked_key(key),
        "scopes": key.scopes,
        "environment": key.environment,
        "description": key.description,
        "status": status,
        # Kept for existing clients: true while the key authenticates.
        "is_active": status in (api_key_service.STATUS_ACTIVE, api_key_service.STATUS_ROTATION_PENDING),
        "last_used_at": _iso(key.last_used_at),
        "expires_at": _iso(key.expires_at),
        "revoked_at": _iso(key.revoked_at),
        "rotation_deadline": _iso(key.rotation_deadline),
        "replaced_by_key_id": key.replaced_by_key_id,
        "rotated_from_key_id": key.rotated_from_key_id,
        "created_by_user_id": key.created_by_user_id,
        "created_at": key.created_at.isoformat(),
    }
    if creators is not None:
        r["created_by_name"] = creators.get(key.created_by_user_id)
    if full_key:
        r["key"] = full_key  # shown once only
    return r


async def _creator_names(db: AsyncSession, keys: list[ApiKeyORM]) -> dict:
    ids = {k.created_by_user_id for k in keys if k.created_by_user_id}
    if not ids:
        return {}
    rows = await db.execute(select(UserORM.id, UserORM.name).where(UserORM.id.in_(ids)))
    return {uid: name for uid, name in rows.all()}


def _error(request: Request, exc: ApiKeyError):
    field = {
        "scopes_required": "scopes", "invalid_scope": "scopes", "scope_not_available": "scopes",
        "invalid_environment": "environment", "invalid_expiration": "expires_in_days", "invalid_name": "name",
    }.get(exc.code)
    return api_error(request, exc.status_code, exc.code, exc.message, {field: exc.message} if field else None)


class CreateKeyRequest(BaseModel):
    name: str = Field(..., min_length=1, max_length=120)
    # Required in practice: an empty or missing list is refused (no default grant).
    scopes: list[str] | None = None
    environment: str = "production"
    description: str | None = Field(default=None, max_length=300)
    # Optional: defaults to 30 (test) / 90 (production) days; max 90 / 365.
    expires_in_days: int | None = Field(default=None, ge=1, le=3650)


class RotateKeyRequest(BaseModel):
    expires_in_days: int | None = Field(default=None, ge=1, le=3650)


@router.get("")
async def list_keys(
    db: AsyncSession = Depends(get_db),
    current_user: dict = Depends(require_portal_user),
):
    keys = await api_key_service.list_api_keys(db, current_user["organization_id"])
    creators = await _creator_names(db, keys)
    return [_key_response(k, creators=creators) for k in keys]


@router.get("/usage")
async def organization_key_usage(
    days: int = Query(30, ge=1, le=90),
    db: AsyncSession = Depends(get_db),
    current_user: dict = Depends(require_portal_user),
):
    """Company-wide /v1 usage, split by environment and by key (revoked keys included)."""
    return await api_key_service.organization_key_usage(db, current_user["organization_id"], days)


@router.get("/{key_id}")
async def get_key(
    key_id: str,
    db: AsyncSession = Depends(get_db),
    current_user: dict = Depends(require_portal_user),
):
    key = await api_key_service.get_api_key(db, key_id, current_user["organization_id"])
    if not key:
        raise HTTPException(status_code=404, detail="API key not found")
    return _key_response(key, creators=await _creator_names(db, [key]))


@router.get("/{key_id}/usage")
async def get_key_usage(
    key_id: str,
    days: int = Query(30, ge=1, le=90),
    db: AsyncSession = Depends(get_db),
    current_user: dict = Depends(require_portal_user),
):
    key = await api_key_service.get_api_key(db, key_id, current_user["organization_id"])
    if not key:
        raise HTTPException(status_code=404, detail="API key not found")
    return await api_key_service.key_usage(db, current_user["organization_id"], key, days)


@router.post("", status_code=201)
async def create_key(
    data: CreateKeyRequest,
    request: Request,
    db: AsyncSession = Depends(get_db),
    current_user: dict = Depends(_writer),
):
    if (data.environment or "").strip().lower() == "production":
        ensure_email_verified(request, current_user)
    try:
        key, full_key = await api_key_service.create_api_key(
            db,
            current_user["organization_id"],
            data.name,
            scopes=data.scopes,
            created_by_user_id=current_user.get("user_id"),
            environment=data.environment,
            description=data.description,
            expires_in_days=data.expires_in_days,
        )
    except ApiKeyError as exc:
        raise _error(request, exc)
    return _key_response(key, full_key=full_key)


@router.delete("/{key_id}", status_code=204)
async def revoke_key(
    key_id: str,
    db: AsyncSession = Depends(get_db),
    current_user: dict = Depends(_writer),
):
    ok = await api_key_service.revoke_api_key(
        db, key_id, current_user["organization_id"], actor_user_id=current_user.get("user_id")
    )
    if not ok:
        raise HTTPException(status_code=404, detail="API key not found")


@router.post("/{key_id}/rotate", status_code=201)
async def rotate_key(
    key_id: str,
    request: Request,
    data: RotateKeyRequest | None = Body(default=None),
    db: AsyncSession = Depends(get_db),
    current_user: dict = Depends(_writer),
):
    """Issue a replacement key (shown once).

    Production: the old key keeps working for up to 24 h (never past its own
    expiry). Test: the old key stops working immediately.
    """
    try:
        result = await api_key_service.rotate_api_key_detailed(
            db, key_id, current_user["organization_id"], actor_user_id=current_user.get("user_id"),
            expires_in_days=data.expires_in_days if data else None,
        )
    except ApiKeyError as exc:
        raise _error(request, exc)
    if not result:
        raise HTTPException(status_code=404, detail="API key not found")
    body = _key_response(result.new_key, full_key=result.full_key)
    body["previous_key"] = _key_response(result.old_key)
    return body
