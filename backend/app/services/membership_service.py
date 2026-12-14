"""Membership lifecycle: role changes, deactivation, reactivation, removal.

One organization per user (no membership table): a member is a ``users`` row
with ``organization_id``, ``role``, ``is_active`` and ``removed_at``.

Invariants
* Every organization keeps at least one ACTIVE admin. All operations that can
  reduce the active-admin count first take a row lock on the organization
  (``lock_organization``) so concurrent demotions/deactivations serialise.
* Admins cannot deactivate or remove themselves (avoids accidental lock-out;
  another admin must do it). Self-demotion is allowed only while another
  active admin remains.
* Deactivation and removal revoke every refresh session and bump
  ``token_version`` → all access tokens die on the next request.
* API keys are ORGANIZATION-owned (``api_keys.organization_id``;
  ``created_by_user_id`` is provenance only). They keep working when their
  creator leaves — revoking them would silently break the company's
  integrations. The keys created by the member are reported back (and
  recorded in the audit trail) so an admin can review or rotate them.
* Deactivation, removal and demotion to viewer unassign the member's
  unresolved tickets in the same transaction (doc 14).
* Removal is soft: the row stays (tickets, messages, audit logs and API keys
  reference it). The email is replaced by a non-routable placeholder so the
  person can be invited again or join another organization; the audit log
  keeps only a SHA-256 fingerprint of the old address.
"""
from __future__ import annotations

from dataclasses import dataclass, field

from sqlalchemy import func, select, update
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.rbac import CompanyRole, parse_role
from app.core.ticket_policy import ASSIGNABLE_ROLES
from app.models.api_key import ApiKeyORM
from app.models.base import utc_now
from app.models.org import UserORM
from app.models.password_reset import PasswordResetTokenORM
from app.services import auth_session_service as sessions
from app.services.audit_service import email_fingerprint, record_audit
from app.services.organization_service import count_active_admins, lock_organization
from app.services.ticket_service.assign import unassign_member_tickets

LAST_ADMIN_MESSAGE = "The organization must keep at least one active admin."


class MembershipError(Exception):
    def __init__(self, code: str, message: str, status_code: int = 409):
        super().__init__(message)
        self.code = code
        self.message = message
        self.status_code = status_code


@dataclass
class MembershipChange:
    member: UserORM
    api_keys_created_by_member: list[str] = field(default_factory=list)


def member_status(user: UserORM) -> str:
    if user.removed_at is not None:
        return "removed"
    return "active" if user.is_active else "deactivated"


async def get_member(db: AsyncSession, organization_id: str, user_id: str) -> UserORM:
    """A non-removed member of *this* organization, else 404 (no cross-org leak)."""
    user = (await db.execute(
        select(UserORM).where(
            UserORM.id == user_id,
            UserORM.organization_id == organization_id,
            UserORM.removed_at.is_(None),
        )
    )).scalar_one_or_none()
    if not user:
        raise MembershipError("member_not_found", "Member not found", 404)
    return user


async def list_members(
    db: AsyncSession, organization_id: str, status: str = "all", limit: int = 50, offset: int = 0,
) -> tuple[list[UserORM], int]:
    where = [UserORM.organization_id == organization_id, UserORM.removed_at.is_(None)]
    if status == "active":
        where.append(UserORM.is_active == True)  # noqa: E712
    elif status == "deactivated":
        where.append(UserORM.is_active == False)  # noqa: E712
    total = (await db.execute(select(func.count()).select_from(UserORM).where(*where))).scalar_one()
    rows = await db.execute(
        select(UserORM).where(*where).order_by(UserORM.created_at.asc(), UserORM.id.asc())
        .limit(limit).offset(offset)
    )
    return list(rows.scalars().all()), int(total)


async def _keys_created_by(db: AsyncSession, organization_id: str, user_id: str) -> list[str]:
    rows = await db.execute(
        select(ApiKeyORM.id).where(
            ApiKeyORM.organization_id == organization_id,
            ApiKeyORM.created_by_user_id == user_id,
            ApiKeyORM.is_active == True,  # noqa: E712
            ApiKeyORM.revoked_at.is_(None),
        )
    )
    return [r[0] for r in rows]


async def _would_orphan_admins(db: AsyncSession, organization_id: str, target: UserORM) -> bool:
    """True if taking ``target`` out of the active-admin set leaves none."""
    if target.role != CompanyRole.ADMIN.value or not target.is_active:
        return False
    return await count_active_admins(db, organization_id) <= 1


# ── Role change ──────────────────────────────────────────────────────────────

async def change_role(
    db: AsyncSession, *, organization_id: str, actor_user_id: str, target_user_id: str, new_role: str,
) -> MembershipChange:
    role = parse_role(new_role)
    if role is None:
        raise MembershipError("invalid_role", "Role must be one of: admin, developer, viewer.", 422)

    await lock_organization(db, organization_id)
    target = await get_member(db, organization_id, target_user_id)
    if target.role == role.value:
        await db.commit()  # no-op; commit (not rollback) releases the lock without expiring ``target``
        return MembershipChange(target)
    if role != CompanyRole.ADMIN and await _would_orphan_admins(db, organization_id, target):
        await db.rollback()
        code = "last_admin_self_demotion" if target_user_id == actor_user_id else "last_admin"
        raise MembershipError(code, LAST_ADMIN_MESSAGE)

    previous = target.role
    target.role = role.value
    if role.value not in ASSIGNABLE_ROLES:
        # Viewers can't own tickets (doc 14).
        await unassign_member_tickets(db, organization_id, target.id, reason="member_demoted")
    record_audit(db, organization_id=organization_id, actor_user_id=actor_user_id,
                 action="member.role_changed", resource_type="user", resource_id=target.id,
                 metadata={"from": previous, "to": role.value})
    await db.commit()
    return MembershipChange(target)


# ── Deactivate / reactivate ──────────────────────────────────────────────────

async def deactivate_member(
    db: AsyncSession, *, organization_id: str, actor_user_id: str, target_user_id: str,
) -> MembershipChange:
    if target_user_id == actor_user_id:
        raise MembershipError("cannot_deactivate_self", "You cannot deactivate your own account.")
    await lock_organization(db, organization_id)
    target = await get_member(db, organization_id, target_user_id)
    if not target.is_active:
        await db.rollback()
        raise MembershipError("member_already_deactivated", "This member is already deactivated.")
    if await _would_orphan_admins(db, organization_id, target):
        await db.rollback()
        raise MembershipError("last_admin", LAST_ADMIN_MESSAGE)

    keys = await _keys_created_by(db, organization_id, target.id)
    target.is_active = False
    await sessions.revoke_all_sessions(db, target.id)
    await unassign_member_tickets(db, organization_id, target.id, reason="member_deactivated")
    record_audit(db, organization_id=organization_id, actor_user_id=actor_user_id,
                 action="member.deactivated", resource_type="user", resource_id=target.id,
                 metadata={"role": target.role, "api_keys_created_by_member": keys})
    await db.commit()
    return MembershipChange(target, keys)


async def reactivate_member(
    db: AsyncSession, *, organization_id: str, actor_user_id: str, target_user_id: str,
) -> MembershipChange:
    org = await lock_organization(db, organization_id)
    if not org or getattr(org, "status", "active") != "active":
        await db.rollback()
        raise MembershipError("organization_suspended",
                              "Members cannot be reactivated while the organization is suspended.", 403)
    target = await get_member(db, organization_id, target_user_id)
    if target.is_active:
        await db.rollback()
        raise MembershipError("member_already_active", "This member is already active.")
    target.is_active = True
    record_audit(db, organization_id=organization_id, actor_user_id=actor_user_id,
                 action="member.reactivated", resource_type="user", resource_id=target.id,
                 metadata={"role": target.role})
    await db.commit()
    return MembershipChange(target)


# ── Remove ───────────────────────────────────────────────────────────────────

async def remove_member(
    db: AsyncSession, *, organization_id: str, actor_user_id: str, target_user_id: str,
) -> MembershipChange:
    if target_user_id == actor_user_id:
        raise MembershipError("cannot_remove_self", "You cannot remove your own account.")
    await lock_organization(db, organization_id)
    target = await get_member(db, organization_id, target_user_id)
    if await _would_orphan_admins(db, organization_id, target):
        await db.rollback()
        raise MembershipError("last_admin", LAST_ADMIN_MESSAGE)

    now = utc_now()
    keys = await _keys_created_by(db, organization_id, target.id)
    fingerprint = email_fingerprint(target.email)
    previous_role = target.role
    target.is_active = False
    target.removed_at = now
    target.password_hash = None
    target.email = f"removed+{target.id.lower()}@removed.invalid"
    await sessions.revoke_all_sessions(db, target.id)
    await db.execute(
        update(PasswordResetTokenORM)
        .where(PasswordResetTokenORM.user_id == target.id, PasswordResetTokenORM.used_at.is_(None))
        .values(used_at=now)
        .execution_options(synchronize_session=False)
    )
    await unassign_member_tickets(db, organization_id, target.id, reason="member_removed")
    record_audit(db, organization_id=organization_id, actor_user_id=actor_user_id,
                 action="member.removed", resource_type="user", resource_id=target.id,
                 metadata={"role": previous_role, "email_fingerprint": fingerprint,
                           "api_keys_created_by_member": keys})
    await db.commit()
    return MembershipChange(target, keys)
