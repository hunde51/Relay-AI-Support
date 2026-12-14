"""Organization-owned API keys: generation, verification, lifecycle, usage.

Policy (doc 12)
* Secret: ``relayai_live_<8hex>_<secret>`` / ``relayai_test_<8hex>_<secret>``
  (legacy ``relay_<8hex>_<secret>`` keys still verify until they expire).
  Only SHA-256(full key) is stored; the full key is returned once, by
  ``create_api_key`` / ``rotate_api_key``, and never logged or audited.
* Scopes are explicit and must be grantable (``app/core/api_scopes.py``).
* Expiry is mandatory: test 30 d default / 90 d max, production 90 d / 365 d.
* At most N active keys per (organization, environment); rotation-pending
  keys count as active. The count runs under a row lock on the
  organization, so concurrent creations cannot overshoot.
* Status is computed (``key_status``); authentication applies the same rules
  directly (``verify_api_key``), so an old rotated key stops working at its
  deadline without any background job.
"""
from __future__ import annotations

import hashlib
import hmac
import secrets
from dataclasses import dataclass
from datetime import datetime, timedelta

from sqlalchemy import and_, case, func, or_, select, update
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.api_scopes import (
    ALL_SCOPES,
    ENV_BY_KEY_PREFIX,
    ENVIRONMENTS,
    GRANTABLE_SCOPES,
    KEY_PREFIX_BY_ENV,
    LEGACY_KEY_PREFIX,
    RESERVED_SCOPES,
    APIKeyEnvironment,
)
from app.core.config import settings
from app.db.models import ApiKeyORM, make_id, utc_now
from app.models.api_request_log import ApiRequestLogORM
from app.services.audit_service import record_audit

TEST = APIKeyEnvironment.TEST.value
PRODUCTION = APIKeyEnvironment.PRODUCTION.value

DEFAULT_LIFETIME_DAYS = {TEST: 30, PRODUCTION: 90}
MAX_LIFETIME_DAYS = {TEST: 90, PRODUCTION: 365}
LAST_USED_WRITE_INTERVAL = timedelta(seconds=60)

STATUS_ACTIVE = "active"
STATUS_EXPIRED = "expired"
STATUS_REVOKED = "revoked"
STATUS_ROTATION_PENDING = "rotation_pending"
STATUS_ROTATED = "rotated"

# Kept for backward compatibility with older imports; reserved scopes are
# refused for new keys (see validate_scopes).
ALLOWED_API_SCOPES = GRANTABLE_SCOPES
ALLOWED_ENVIRONMENTS = ENVIRONMENTS


class ApiKeyError(ValueError):
    """Business-rule violation with a stable code and HTTP status."""

    def __init__(self, code: str, message: str, status_code: int = 422):
        super().__init__(message)
        self.code = code
        self.message = message
        self.status_code = status_code


# ── policy helpers ───────────────────────────────────────────────────────────

def max_active_keys(environment: str) -> int:
    return int(settings.API_KEY_MAX_ACTIVE_TEST if environment == TEST else settings.API_KEY_MAX_ACTIVE_PRODUCTION)


def key_rate_limit(environment: str) -> int:
    return int(
        settings.API_KEY_RATE_LIMIT_TEST_PER_MINUTE if environment == TEST
        else settings.API_KEY_RATE_LIMIT_PRODUCTION_PER_MINUTE
    )


def validate_scopes(scopes: list[str] | None) -> list[str]:
    """Explicit, known, grantable scopes only. Never a default grant."""
    cleaned = [s.strip() for s in (scopes or []) if isinstance(s, str) and s.strip()]
    if not cleaned:
        raise ApiKeyError("scopes_required", "Select at least one scope for this key.")
    unknown = sorted({s for s in cleaned if s not in ALL_SCOPES})
    if unknown:
        raise ApiKeyError("invalid_scope", f"Unknown scopes: {', '.join(unknown)}")
    reserved = sorted({s for s in cleaned if s in RESERVED_SCOPES})
    if reserved:
        raise ApiKeyError(
            "scope_not_available",
            f"Scopes not available yet (no API endpoint uses them): {', '.join(reserved)}",
        )
    return list(dict.fromkeys(cleaned))


def validate_environment(environment: str | None) -> str:
    env = (environment or PRODUCTION).strip().lower()
    if env not in ENVIRONMENTS:
        raise ApiKeyError("invalid_environment", "environment must be 'test' or 'production'")
    return env


def resolve_expiry(environment: str, expires_in_days: int | None, now: datetime) -> datetime:
    """Server-side lifetime: default when omitted, refused above the maximum."""
    if expires_in_days is None:
        return now + timedelta(days=DEFAULT_LIFETIME_DAYS[environment])
    maximum = MAX_LIFETIME_DAYS[environment]
    if not 1 <= int(expires_in_days) <= maximum:
        raise ApiKeyError(
            "invalid_expiration",
            f"{environment} keys must expire within 1 to {maximum} days.",
        )
    return now + timedelta(days=int(expires_in_days))


def key_status(key: ApiKeyORM, now: datetime | None = None) -> str:
    """revoked > rotated > rotation_pending > expired > active."""
    now = now or utc_now()
    if key.revoked_at is not None:
        return STATUS_REVOKED
    if key.replaced_by_key_id:
        if key.rotation_deadline is None or key.rotation_deadline <= now:
            return STATUS_ROTATED
        if key.expires_at is not None and key.expires_at <= now:
            return STATUS_ROTATED
        return STATUS_ROTATION_PENDING
    if not key.is_active:
        # ``is_active=False`` without revoked_at only exists on legacy rows.
        return STATUS_REVOKED
    if key.expires_at is None or key.expires_at <= now:
        return STATUS_EXPIRED
    return STATUS_ACTIVE


def usable_key_filter(now: datetime):
    """SQL form of 'authenticates right now' (active or rotation_pending)."""
    return and_(
        ApiKeyORM.is_active == True,  # noqa: E712
        ApiKeyORM.revoked_at.is_(None),
        ApiKeyORM.expires_at > now,
        or_(ApiKeyORM.rotation_deadline.is_(None), ApiKeyORM.rotation_deadline > now),
    )


def masked_key(key: ApiKeyORM) -> str:
    """Display form that identifies a key without revealing any secret."""
    prefix = KEY_PREFIX_BY_ENV.get(key.environment, LEGACY_KEY_PREFIX)
    return f"{prefix}{key.key_prefix}_••••"


# ── secrets ──────────────────────────────────────────────────────────────────

def _generate_raw_key(environment: str) -> tuple[str, str, str]:
    """Return (full_key, lookup_prefix, key_hash)."""
    lookup = secrets.token_hex(4)  # 8 hex chars, non-secret lookup id
    secret = secrets.token_urlsafe(32)  # 256 bits
    full_key = f"{KEY_PREFIX_BY_ENV[environment]}{lookup}_{secret}"
    return full_key, lookup, hashlib.sha256(full_key.encode()).hexdigest()


def _parse_key(full_key: str) -> tuple[str | None, str] | None:
    """Return (environment or None for legacy keys, lookup prefix)."""
    for marker, env in ENV_BY_KEY_PREFIX.items():
        if full_key.startswith(marker):
            rest = full_key[len(marker):]
            lookup, sep, secret = rest.partition("_")
            return (env, lookup) if sep and len(lookup) == 8 and secret else None
    if full_key.startswith(LEGACY_KEY_PREFIX):
        parts = full_key.split("_", 2)
        return (None, parts[1]) if len(parts) == 3 and parts[1] and parts[2] else None
    return None


# ── audit ────────────────────────────────────────────────────────────────────

def _audit(db, key: ApiKeyORM, action: str, actor_user_id: str | None, **extra) -> None:
    record_audit(
        db, organization_id=key.organization_id, actor_user_id=actor_user_id,
        action=action, resource_type="api_key", resource_id=key.id,
        metadata={"name": key.name, "environment": key.environment, "scopes": key.scopes, **extra},
    )


# ── create ───────────────────────────────────────────────────────────────────

async def count_active_keys(db: AsyncSession, organization_id: str, environment: str) -> int:
    return int((await db.execute(
        select(func.count()).select_from(ApiKeyORM).where(
            ApiKeyORM.organization_id == organization_id,
            ApiKeyORM.environment == environment,
            usable_key_filter(utc_now()),
        )
    )).scalar_one())


async def _new_key(
    db: AsyncSession, *, organization_id: str, name: str, scopes: list[str], environment: str,
    expires_at: datetime, created_by_user_id: str | None, description: str | None,
    rotated_from_key_id: str | None = None,
) -> tuple[ApiKeyORM, str]:
    full_key, lookup, key_hash = _generate_raw_key(environment)
    key = ApiKeyORM(
        id=make_id("AK"),
        organization_id=organization_id,
        name=name,
        key_prefix=lookup,
        key_hash=key_hash,
        scopes=scopes,
        environment=environment,
        description=description,
        is_active=True,
        expires_at=expires_at,
        created_by_user_id=created_by_user_id,
        rotated_from_key_id=rotated_from_key_id,
    )
    db.add(key)
    await db.flush()
    return key, full_key


async def create_api_key(
    db: AsyncSession,
    organization_id: str,
    name: str,
    scopes: list[str] | None = None,
    created_by_user_id: str | None = None,
    expires_at: datetime | None = None,
    environment: str = PRODUCTION,
    description: str | None = None,
    *,
    expires_in_days: int | None = None,
) -> tuple[ApiKeyORM, str]:
    """Create a key. Returns (orm, full_key); the full key is shown once only."""
    from app.services.organization_service import lock_organization

    clean_name = (name or "").strip()
    if not clean_name:
        raise ApiKeyError("invalid_name", "A key name is required.")
    validated_scopes = validate_scopes(scopes)
    env = validate_environment(environment)
    now = utc_now()
    if expires_at is not None:
        if expires_at <= now or expires_at > now + timedelta(days=MAX_LIFETIME_DAYS[env]):
            raise ApiKeyError("invalid_expiration",
                              f"{env} keys must expire within 1 to {MAX_LIFETIME_DAYS[env]} days.")
        expiry = expires_at
    else:
        expiry = resolve_expiry(env, expires_in_days, now)

    # Serialize creations per organization so the cap cannot be overshot.
    await lock_organization(db, organization_id)
    limit = max_active_keys(env)
    if await count_active_keys(db, organization_id, env) >= limit:
        await db.rollback()
        raise ApiKeyError(
            "api_key_limit_reached",
            f"Your organization already has {limit} active {env} keys. Revoke one before creating another.",
            409,
        )

    key, full_key = await _new_key(
        db, organization_id=organization_id, name=clean_name, scopes=validated_scopes,
        environment=env, expires_at=expiry, created_by_user_id=created_by_user_id,
        description=description.strip() if description else None,
    )
    _audit(db, key, "api_key.created", created_by_user_id, expires_at=expiry.isoformat())
    await db.commit()
    return key, full_key


# ── verify ───────────────────────────────────────────────────────────────────

async def verify_api_key(db: AsyncSession, full_key: str) -> ApiKeyORM | None:
    """Return the key if it authenticates right now, else None (no reason given)."""
    if not full_key or len(full_key) > 200:
        return None
    parsed = _parse_key(full_key)
    if not parsed:
        return None
    env_in_key, lookup = parsed
    key_hash = hashlib.sha256(full_key.encode()).hexdigest()

    key = (await db.execute(
        select(ApiKeyORM).where(ApiKeyORM.key_prefix == lookup, ApiKeyORM.key_hash == key_hash)
    )).scalar_one_or_none()
    if not key or not hmac.compare_digest(key.key_hash, key_hash):
        return None
    if env_in_key is not None and env_in_key != key.environment:
        return None
    now = utc_now()
    if key_status(key, now) not in (STATUS_ACTIVE, STATUS_ROTATION_PENDING):
        return None

    # last_used_at at most once a minute per key: no write on every request.
    if key.last_used_at is None or now - key.last_used_at >= LAST_USED_WRITE_INTERVAL:
        await db.execute(update(ApiKeyORM).where(ApiKeyORM.id == key.id).values(last_used_at=now))
        await db.commit()
        key.last_used_at = now
    return key


# ── read ─────────────────────────────────────────────────────────────────────

async def list_api_keys(db: AsyncSession, organization_id: str) -> list[ApiKeyORM]:
    result = await db.execute(
        select(ApiKeyORM)
        .where(ApiKeyORM.organization_id == organization_id)
        .order_by(ApiKeyORM.created_at.desc())
    )
    return list(result.scalars().all())


async def get_api_key(db: AsyncSession, key_id: str, organization_id: str) -> ApiKeyORM | None:
    return (await db.execute(
        select(ApiKeyORM).where(ApiKeyORM.id == key_id, ApiKeyORM.organization_id == organization_id)
    )).scalar_one_or_none()


async def _lock_key(db: AsyncSession, key_id: str, organization_id: str) -> ApiKeyORM | None:
    return (await db.execute(
        select(ApiKeyORM)
        .where(ApiKeyORM.id == key_id, ApiKeyORM.organization_id == organization_id)
        .with_for_update()
    )).scalar_one_or_none()


# ── revoke ───────────────────────────────────────────────────────────────────

async def revoke_api_key(
    db: AsyncSession,
    key_id: str,
    organization_id: str,
    actor_user_id: str | None = None,
) -> bool:
    """Revoke immediately (also ends a rotation grace period). Idempotent."""
    key = await _lock_key(db, key_id, organization_id)
    if not key:
        return False
    if key.revoked_at is not None:
        await db.commit()
        return True
    previous = key_status(key)
    key.is_active = False
    key.revoked_at = utc_now()
    _audit(db, key, "api_key.revoked", actor_user_id, previous_status=previous)
    await db.commit()
    return True


# ── rotate ───────────────────────────────────────────────────────────────────

@dataclass
class RotationResult:
    new_key: ApiKeyORM
    full_key: str
    old_key: ApiKeyORM


async def rotate_api_key(
    db: AsyncSession,
    key_id: str,
    organization_id: str,
    actor_user_id: str | None = None,
    *,
    expires_in_days: int | None = None,
) -> tuple[ApiKeyORM, str] | None:
    """Replace an active key. Returns (new_key, full_key), or None if not found.

    Production: the old key keeps working until min(now + grace, its expiry).
    Test: the old key stops working immediately. Only ``active`` keys can be
    rotated; the row lock makes concurrent rotations of one key collide.
    """
    result = await rotate_api_key_detailed(
        db, key_id, organization_id, actor_user_id, expires_in_days=expires_in_days
    )
    return (result.new_key, result.full_key) if result else None


async def rotate_api_key_detailed(
    db: AsyncSession,
    key_id: str,
    organization_id: str,
    actor_user_id: str | None = None,
    *,
    expires_in_days: int | None = None,
) -> RotationResult | None:
    old = await _lock_key(db, key_id, organization_id)
    if not old:
        return None
    now = utc_now()
    status = key_status(old, now)
    if status != STATUS_ACTIVE:
        await db.rollback()
        raise ApiKeyError("api_key_not_rotatable", f"Only active keys can be rotated (this key is {status}).", 409)

    env = old.environment
    expiry = resolve_expiry(env, expires_in_days, now)
    scopes = [s for s in (old.scopes or []) if s in ALL_SCOPES]
    new, full_key = await _new_key(
        db, organization_id=organization_id, name=old.name, scopes=scopes, environment=env,
        expires_at=expiry, created_by_user_id=actor_user_id or old.created_by_user_id,
        description=old.description, rotated_from_key_id=old.id,
    )
    if env == PRODUCTION:
        grace = timedelta(hours=int(settings.API_KEY_ROTATION_GRACE_HOURS))
        old.rotation_deadline = min(now + grace, old.expires_at)
    else:
        old.rotation_deadline = now
        old.is_active = False
    old.replaced_by_key_id = new.id

    _audit(db, old, "api_key.rotated", actor_user_id,
           replaced_by_key_id=new.id, old_key_valid_until=old.rotation_deadline.isoformat())
    _audit(db, new, "api_key.created", actor_user_id,
           rotated_from_key_id=old.id, expires_at=expiry.isoformat())
    await db.commit()
    return RotationResult(new_key=new, full_key=full_key, old_key=old)


# ── usage ────────────────────────────────────────────────────────────────────

def _usage_columns():
    errors = func.sum(case((ApiRequestLogORM.status_code >= 400, 1), else_=0))
    rate_limited = func.sum(case((ApiRequestLogORM.status_code == 429, 1), else_=0))
    return (
        func.count().label("requests"),
        errors.label("errors"),
        rate_limited.label("rate_limited"),
        func.avg(ApiRequestLogORM.latency_ms).label("avg_latency_ms"),
        func.max(ApiRequestLogORM.created_at).label("last_request_at"),
    )


def _usage_row(row) -> dict:
    requests = int(row.requests or 0)
    errors = int(row.errors or 0)
    last = row.last_request_at
    return {
        "requests": requests,
        "errors": errors,
        "error_rate": round(errors / requests, 4) if requests else 0.0,
        "rate_limited": int(row.rate_limited or 0),
        "avg_latency_ms": round(float(row.avg_latency_ms), 1) if row.avg_latency_ms is not None else None,
        "last_request_at": (last.isoformat() if hasattr(last, "isoformat") else last) if last else None,
    }


async def key_usage(db: AsyncSession, organization_id: str, key: ApiKeyORM, days: int) -> dict:
    cutoff = utc_now() - timedelta(days=days)
    row = (await db.execute(
        select(*_usage_columns()).where(
            ApiRequestLogORM.organization_id == organization_id,
            ApiRequestLogORM.api_key_id == key.id,
            ApiRequestLogORM.created_at >= cutoff,
        )
    )).one()
    return {
        "key_id": key.id,
        "environment": key.environment,
        "days": days,
        "last_used_at": key.last_used_at.isoformat() if key.last_used_at else None,
        **_usage_row(row),
    }


async def organization_key_usage(db: AsyncSession, organization_id: str, days: int) -> dict:
    """Company total, per-environment and per-key breakdown (revoked keys included)."""
    cutoff = utc_now() - timedelta(days=days)
    base = [
        ApiRequestLogORM.organization_id == organization_id,
        ApiRequestLogORM.created_at >= cutoff,
        ApiRequestLogORM.api_key_id.is_not(None),
    ]
    total = (await db.execute(select(*_usage_columns()).where(*base))).one()
    by_env = (await db.execute(
        select(ApiRequestLogORM.environment, *_usage_columns()).where(*base)
        .group_by(ApiRequestLogORM.environment)
    )).all()
    by_key = (await db.execute(
        select(ApiRequestLogORM.api_key_id, *_usage_columns()).where(*base)
        .group_by(ApiRequestLogORM.api_key_id)
    )).all()
    return {
        "days": days,
        "organization": _usage_row(total),
        "by_environment": {
            (r.environment or PRODUCTION): _usage_row(r) for r in by_env
        },
        "by_key": [{"key_id": r.api_key_id, **_usage_row(r)} for r in by_key],
    }
