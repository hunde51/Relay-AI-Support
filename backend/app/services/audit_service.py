"""Company audit trail (``audit_logs``) for administrative actions.

Platform-admin actions keep their own trail (``platform_audit_logs`` via
``platform_admin_service.record_platform_audit``).

Never put secrets in ``metadata``: passwords, raw invitation tokens, API key
secrets, session/refresh tokens. ``record_audit`` drops any key that looks
like one as a last line of defence.
"""
from __future__ import annotations

import hashlib

from sqlalchemy.ext.asyncio import AsyncSession

from app.models.audit import AuditLogORM

_FORBIDDEN_KEY_PARTS = ("password", "token", "secret", "hash", "authorization", "raw_key", "credential")


def _safe(metadata: dict | None) -> dict:
    return {
        k: v for k, v in (metadata or {}).items()
        if not any(part in k.lower() for part in _FORBIDDEN_KEY_PARTS)
    }


def email_fingerprint(email: str) -> str:
    """Stable, non-reversible reference to an email that is no longer stored."""
    return hashlib.sha256(email.encode("utf-8")).hexdigest()[:16]


def record_audit(
    db: AsyncSession,
    *,
    organization_id: str | None,
    actor_user_id: str | None,
    action: str,
    resource_type: str,
    resource_id: str,
    metadata: dict | None = None,
) -> AuditLogORM:
    """Stage an audit row in the caller's transaction (caller commits)."""
    entry = AuditLogORM(
        organization_id=organization_id,
        actor_type="user" if actor_user_id else "system",
        actor_user_id=actor_user_id,
        action=action,
        resource_type=resource_type,
        resource_id=resource_id,
        metadata_json=_safe(metadata),
    )
    db.add(entry)
    return entry
