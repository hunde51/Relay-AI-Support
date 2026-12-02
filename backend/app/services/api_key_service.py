"""API key generation, verification, rotation, and audit logging."""
from __future__ import annotations

import hashlib
import secrets
from datetime import datetime

from sqlalchemy import select, update
from sqlalchemy.ext.asyncio import AsyncSession

from app.db.models import ApiKeyORM, AuditLogORM, make_id, utc_now

DEFAULT_SCOPES = ["tickets:write", "tickets:read", "customers:write"]
ALLOWED_API_SCOPES = frozenset({
    "tickets:read",
    "tickets:write",
    "knowledge:read",
    "knowledge:write",
    "customers:write",
})
ALLOWED_ENVIRONMENTS = frozenset({"test", "production"})


def _generate_raw_key(prefix: str) -> tuple[str, str, str]:
    """Return (full_key, key_prefix, key_hash)."""
    secret = secrets.token_urlsafe(32)[:32]
    full_key = f"relay_{prefix}_{secret}"
    key_hash = hashlib.sha256(full_key.encode()).hexdigest()
    return full_key, prefix, key_hash


def validate_scopes(scopes: list[str] | None) -> list[str]:
    if not scopes:
        return list(DEFAULT_SCOPES)
    cleaned = [s.strip() for s in scopes if s and s.strip()]
    if not cleaned:
        raise ValueError("At least one scope is required")
    invalid = [s for s in cleaned if s not in ALLOWED_API_SCOPES]
    if invalid:
        raise ValueError(f"Unsupported scopes: {', '.join(invalid)}")
    return list(dict.fromkeys(cleaned))


def validate_environment(environment: str | None) -> str:
    env = (environment or "production").strip().lower()
    if env not in ALLOWED_ENVIRONMENTS:
        raise ValueError("environment must be 'test' or 'production'")
    return env


async def _record_key_audit(
    db: AsyncSession,
    *,
    organization_id: str,
    actor_user_id: str | None,
    action: str,
    key_id: str,
    metadata: dict,
) -> None:
    db.add(
        AuditLogORM(
            organization_id=organization_id,
            actor_type="user" if actor_user_id else "system",
            actor_user_id=actor_user_id,
            action=action,
            resource_type="api_key",
            resource_id=key_id,
            metadata_json=metadata,
        )
    )


async def create_api_key(
    db: AsyncSession,
    organization_id: str,
    name: str,
    scopes: list[str] | None = None,
    created_by_user_id: str | None = None,
    expires_at: datetime | None = None,
    environment: str = "production",
    description: str | None = None,
) -> tuple[ApiKeyORM, str]:
    """Create a new API key. Returns (orm, full_key). full_key is shown once only."""
    validated_scopes = validate_scopes(scopes)
    validated_env = validate_environment(environment)
    prefix = secrets.token_hex(4)  # 8 hex chars
    full_key, key_prefix, key_hash = _generate_raw_key(prefix)

    key = ApiKeyORM(
        id=make_id("AK"),
        organization_id=organization_id,
        name=name.strip(),
        key_prefix=key_prefix,
        key_hash=key_hash,
        scopes=validated_scopes,
        environment=validated_env,
        description=description.strip() if description else None,
        is_active=True,
        expires_at=expires_at,
        created_by_user_id=created_by_user_id,
    )
    db.add(key)
    await db.flush()
    await _record_key_audit(
        db,
        organization_id=organization_id,
        actor_user_id=created_by_user_id,
        action="api_key.created",
        key_id=key.id,
        metadata={"name": key.name, "environment": key.environment, "scopes": key.scopes},
    )
    await db.commit()
    await db.refresh(key)
    return key, full_key


async def verify_api_key(db: AsyncSession, full_key: str) -> ApiKeyORM | None:
    """Look up and verify an API key. Returns the ORM if valid, None otherwise."""
    parts = full_key.split("_", 2)
    if len(parts) != 3 or parts[0] != "relay":
        return None
    prefix = parts[1]
    key_hash = hashlib.sha256(full_key.encode()).hexdigest()

    result = await db.execute(
        select(ApiKeyORM).where(
            ApiKeyORM.key_prefix == prefix,
            ApiKeyORM.key_hash == key_hash,
            ApiKeyORM.is_active == True,  # noqa: E712
        )
    )
    key = result.scalar_one_or_none()
    if not key:
        return None
    if key.expires_at and key.expires_at < utc_now():
        return None
    await db.execute(
        update(ApiKeyORM).where(ApiKeyORM.id == key.id).values(last_used_at=utc_now())
    )
    await db.commit()
    return key


async def list_api_keys(db: AsyncSession, organization_id: str) -> list[ApiKeyORM]:
    result = await db.execute(
        select(ApiKeyORM)
        .where(ApiKeyORM.organization_id == organization_id)
        .order_by(ApiKeyORM.created_at.desc())
    )
    return list(result.scalars().all())


async def revoke_api_key(
    db: AsyncSession,
    key_id: str,
    organization_id: str,
    actor_user_id: str | None = None,
) -> bool:
    result = await db.execute(
        select(ApiKeyORM).where(ApiKeyORM.id == key_id, ApiKeyORM.organization_id == organization_id)
    )
    key = result.scalar_one_or_none()
    if not key:
        return False
    key.is_active = False
    key.revoked_at = utc_now()
    await _record_key_audit(
        db,
        organization_id=organization_id,
        actor_user_id=actor_user_id,
        action="api_key.revoked",
        key_id=key.id,
        metadata={"name": key.name, "environment": key.environment},
    )
    await db.commit()
    return True


async def rotate_api_key(
    db: AsyncSession,
    key_id: str,
    organization_id: str,
    actor_user_id: str | None = None,
) -> tuple[ApiKeyORM, str] | None:
    """Revoke old key and issue a new one with the same name/scopes/environment."""
    result = await db.execute(
        select(ApiKeyORM).where(ApiKeyORM.id == key_id, ApiKeyORM.organization_id == organization_id)
    )
    old = result.scalar_one_or_none()
    if not old:
        return None
    old.is_active = False
    old.revoked_at = utc_now()
    await _record_key_audit(
        db,
        organization_id=organization_id,
        actor_user_id=actor_user_id,
        action="api_key.rotated",
        key_id=old.id,
        metadata={"name": old.name, "environment": old.environment},
    )
    await db.flush()
    return await create_api_key(
        db,
        organization_id,
        old.name,
        scopes=old.scopes,
        created_by_user_id=actor_user_id or old.created_by_user_id,
        expires_at=old.expires_at,
        environment=old.environment,
        description=old.description,
    )
