"""Membership lifecycle: role changes, deactivation, reactivation, removal.

One organization per user (no membership table): a member is a ``users`` row
with ``organization_id``, ``role``, ``is_active`` and ``removed_at``.

Invariants
* Every organization keeps at least one ACTIVE admin. All operations that can
  reduce the active-admin count first take a row lock on the organization
  (``lock_organization``) so concurrent demotions/deactivations serialise.
* Owner (doc 18): the organization's owner can't be demoted, deactivated or
  removed (409 owner_protected; transfer ownership first). Granting admin rights
  (promotion, reactivating an admin) and demoting / deactivating / removing
  ANOTHER admin are owner-only (403 owner_required), checked against the locked
  organization row so a concurrent ownership transfer can't slip in between.
* Seats: reactivation needs a free seat (``billing_service.ensure_seat_available``).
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

import hashlib
import secrets
from dataclasses import dataclass, field
from datetime import timedelta

from sqlalchemy import func, select, update
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.rbac import CompanyRole, parse_role
from app.core.team_policy import PAGE_SIZE_DEFAULT, SEARCH_MAX_LENGTH, TeamRuleError
from app.models.org import OrganizationORM, RefreshSessionORM
from app.core.ticket_policy import ASSIGNABLE_ROLES
from app.models.api_key import ApiKeyORM
from app.models.base import utc_now
from app.models.org import UserORM
from app.models.password_reset import PasswordResetTokenORM
from app.services import auth_session_service as sessions
from app.services.audit_service import email_fingerprint, record_audit
from app.services.organization_service import count_active_admins, lock_organization
from app.services.billing_service import ensure_seat_available
from app.services.ticket_service.assign import unassign_member_tickets

LAST_ADMIN_MESSAGE = "The organization must keep at least one active admin."
# An admin-initiated reset link: the member didn't ask for it, so it lives longer than the
# 30-minute self-service link.
REACTIVATION_RESET_TTL = timedelta(hours=24)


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
    # Reactivation with a password reset: the raw reset token, emailed after commit, never stored.
    reset_token: str | None = None
    organization_name: str | None = None


async def _guard_admin_change(
    db: AsyncSession, org: OrganizationORM | None, actor_user_id: str, target: UserORM,
    *, granting_admin: bool = False, self_allowed: bool = False,
) -> None:
    """Owner protection and owner-only admin changes; rolls back before raising."""
    owner_id = org.owner_user_id if org else None
    if owner_id and target.id == owner_id:
        await db.rollback()
        raise TeamRuleError("owner_protected", 409)
    touches_admin = granting_admin or target.role == CompanyRole.ADMIN.value
    if not touches_admin or (self_allowed and target.id == actor_user_id):
        return
    if not owner_id or owner_id != actor_user_id:
        await db.rollback()
        raise TeamRuleError("owner_required", 403)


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
    db: AsyncSession, organization_id: str, status: str = "all", limit: int = PAGE_SIZE_DEFAULT,
    offset: int = 0, *, role: str | None = None, search: str | None = None, sort: str = "created_at_asc",
) -> tuple[list[UserORM], int]:
    where = [UserORM.organization_id == organization_id, UserORM.removed_at.is_(None)]
    if status == "active":
        where.append(UserORM.is_active == True)  # noqa: E712
    elif status == "deactivated":
        where.append(UserORM.is_active == False)  # noqa: E712
    if role:
        where.append(UserORM.role == role)
    term = " ".join((search or "").split())[:SEARCH_MAX_LENGTH].lower()
    if term:
        like = "%" + term.replace("\\", "\\\\").replace("%", "\\%").replace("_", "\\_") + "%"
        where.append(func.lower(UserORM.name).like(like, escape="\\")
                     | func.lower(UserORM.email).like(like, escape="\\"))
    order = ((func.lower(UserORM.name).asc(), UserORM.id.asc()) if sort == "name_asc"
             else (UserORM.created_at.asc(), UserORM.id.asc()))
    total = (await db.execute(select(func.count()).select_from(UserORM).where(*where))).scalar_one()
    rows = await db.execute(select(UserORM).where(*where).order_by(*order).limit(limit).offset(offset))
    return list(rows.scalars().all()), int(total)


async def last_logins(db: AsyncSession, user_ids: list[str]) -> dict[str, object]:
    """Latest sign-in per user: the newest refresh-session family root (rotations excluded)."""
    if not user_ids:
        return {}
    rows = await db.execute(
        select(RefreshSessionORM.user_id, func.max(RefreshSessionORM.created_at))
        .where(RefreshSessionORM.user_id.in_(user_ids), RefreshSessionORM.rotated_from.is_(None))
        .group_by(RefreshSessionORM.user_id)
    )
    return {uid: ts for uid, ts in rows}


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

    org = await lock_organization(db, organization_id)
    target = await get_member(db, organization_id, target_user_id)
    if target.role == role.value:
        await db.commit()  # no-op; commit (not rollback) releases the lock without expiring ``target``
        return MembershipChange(target)
    # Promotion to admin and demotion of another admin are owner-only; the owner can't be
    # demoted; a non-owner admin may step down themselves.
    await _guard_admin_change(db, org, actor_user_id, target,
                              granting_admin=role == CompanyRole.ADMIN, self_allowed=True)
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
    org = await lock_organization(db, organization_id)
    target = await get_member(db, organization_id, target_user_id)
    await _guard_admin_change(db, org, actor_user_id, target)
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
    require_password_reset: bool = False,
) -> MembershipChange:
    """Give a deactivated member access again. COMMITS; the caller emails the member.

    Needs a free seat. Reactivating an admin is owner-only. With ``require_password_reset``
    the old password stops working, unused reset links and every session are revoked, and a
    fresh reset token is returned for the email.
    """
    org = await lock_organization(db, organization_id)
    if not org or getattr(org, "status", "active") != "active":
        await db.rollback()
        raise MembershipError("organization_suspended",
                              "Members cannot be reactivated while the organization is suspended.", 403)
    target = await get_member(db, organization_id, target_user_id)
    if target.is_active:
        await db.rollback()
        raise MembershipError("member_already_active", "This member is already active.")
    await _guard_admin_change(db, org, actor_user_id, target)
    await ensure_seat_available(db, organization_id)
    target.is_active = True
    reset_token: str | None = None
    if require_password_reset:
        now = utc_now()
        target.password_hash = None
        await db.execute(
            update(PasswordResetTokenORM)
            .where(PasswordResetTokenORM.user_id == target.id, PasswordResetTokenORM.used_at.is_(None))
            .values(used_at=now)
            .execution_options(synchronize_session=False)
        )
        await sessions.revoke_all_sessions(db, target.id)
        reset_token = secrets.token_urlsafe(32)
        db.add(PasswordResetTokenORM(
            user_id=target.id,
            token_hash=hashlib.sha256(reset_token.encode()).hexdigest(),
            expires_at=now + REACTIVATION_RESET_TTL,
        ))
    record_audit(db, organization_id=organization_id, actor_user_id=actor_user_id,
                 action="member.reactivated", resource_type="user", resource_id=target.id,
                 metadata={"role": target.role, "sign_in_reset_required": require_password_reset})
    org_name = org.name
    await db.commit()
    if require_password_reset:
        await db.refresh(target)  # token_version was bumped in SQL
    return MembershipChange(target, reset_token=reset_token, organization_name=org_name)


# ── Remove ───────────────────────────────────────────────────────────────────

async def remove_member(
    db: AsyncSession, *, organization_id: str, actor_user_id: str, target_user_id: str,
) -> MembershipChange:
    if target_user_id == actor_user_id:
        raise MembershipError("cannot_remove_self", "You cannot remove your own account.")
    org = await lock_organization(db, organization_id)
    target = await get_member(db, organization_id, target_user_id)
    await _guard_admin_change(db, org, actor_user_id, target)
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
