"""Company member management (admin only).

The organization is always the caller's (from the verified session); member
ids from another organization behave exactly like unknown ids (404).
"""
from __future__ import annotations

import logging
import math

from fastapi import APIRouter, Body, Depends, Query, Request, Response
from pydantic import BaseModel
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.api.auth import require_permission
from app.core import team_policy as tp
from app.core.config import settings
from app.core.errors import api_error
from app.core.rbac import Permission
from app.db.database import get_db
from app.models.org import OrganizationORM, UserORM
from app.services import membership_service as members
from app.services.email_sender import send_member_reactivated_email
from app.services.membership_service import MembershipChange, MembershipError

logger = logging.getLogger(__name__)

router = APIRouter(prefix="/members", tags=["members"])

_admin = require_permission(Permission.MEMBERS_MANAGE)


class RoleChangeRequest(BaseModel):
    role: str


class ReactivateRequest(BaseModel):
    require_password_reset: bool = False


async def _owner_id(db: AsyncSession, organization_id: str) -> str | None:
    return (await db.execute(
        select(OrganizationORM.owner_user_id).where(OrganizationORM.id == organization_id)
    )).scalar_one_or_none()


def _member(user: UserORM, owner_id: str | None = None, last_login=None) -> dict:
    return {
        "id": user.id,
        "name": user.name,
        "email": user.email,
        "role": user.role,
        "status": members.member_status(user),
        "is_active": user.is_active,
        "is_owner": bool(owner_id) and user.id == owner_id,
        "created_at": user.created_at.isoformat(),
        "last_login_at": last_login.isoformat() if last_login else None,
    }


def _change(result: MembershipChange, owner_id: str | None = None) -> dict:
    return {
        **_member(result.member, owner_id),
        # Org-owned keys this member created; they keep working (see
        # membership_service docstring) — listed so an admin can review/rotate.
        "api_keys_created_by_member": result.api_keys_created_by_member,
    }


def _error(request: Request, exc: MembershipError):
    field = {"invalid_role": "role"}.get(exc.code)
    return api_error(request, exc.status_code, exc.code, exc.message, {field: exc.message} if field else None)


@router.get("")
async def list_members(
    response: Response,
    status: str = Query(default="all", pattern="^(all|active|deactivated)$"),
    role: str | None = Query(default=None, pattern="^(admin|developer|viewer)$"),
    search: str | None = Query(default=None, max_length=tp.SEARCH_MAX_LENGTH),
    sort: str = Query(default="created_at_asc", pattern="^(created_at_asc|name_asc)$"),
    page: int = Query(default=1, ge=1),
    page_size: int = Query(default=tp.PAGE_SIZE_DEFAULT, ge=1, le=tp.PAGE_SIZE_MAX),
    db: AsyncSession = Depends(get_db),
    current_user: dict = Depends(_admin),
):
    """Members of the caller's organization (removed members are excluded), paginated (doc 18).

    Returns {items, total, page, page_size, pages}; each item has is_owner and last_login_at.
    """
    org_id = current_user["organization_id"]
    rows, total = await members.list_members(
        db, org_id, status, page_size, (page - 1) * page_size, role=role, search=search, sort=sort,
    )
    owner_id = await _owner_id(db, org_id)
    logins = await members.last_logins(db, [u.id for u in rows])
    response.headers["X-Total-Count"] = str(total)
    return {
        "items": [_member(u, owner_id, logins.get(u.id)) for u in rows],
        "total": total, "page": page, "page_size": page_size,
        "pages": max(1, math.ceil(total / page_size)),
    }


@router.get("/{member_id}")
async def get_member(
    member_id: str, request: Request,
    db: AsyncSession = Depends(get_db), current_user: dict = Depends(_admin),
):
    org_id = current_user["organization_id"]
    try:
        user = await members.get_member(db, org_id, member_id)
    except MembershipError as exc:
        raise _error(request, exc)
    logins = await members.last_logins(db, [user.id])
    return _member(user, await _owner_id(db, org_id), logins.get(user.id))


@router.patch("/{member_id}/role")
async def change_member_role(
    member_id: str, data: RoleChangeRequest, request: Request,
    db: AsyncSession = Depends(get_db), current_user: dict = Depends(_admin),
):
    try:
        result = await members.change_role(
            db, organization_id=current_user["organization_id"], actor_user_id=current_user["user_id"],
            target_user_id=member_id, new_role=data.role,
        )
    except MembershipError as exc:
        raise _error(request, exc)
    return _change(result, await _owner_id(db, current_user["organization_id"]))


@router.post("/{member_id}/deactivate")
async def deactivate_member(
    member_id: str, request: Request,
    db: AsyncSession = Depends(get_db), current_user: dict = Depends(_admin),
):
    try:
        result = await members.deactivate_member(
            db, organization_id=current_user["organization_id"], actor_user_id=current_user["user_id"],
            target_user_id=member_id,
        )
    except MembershipError as exc:
        raise _error(request, exc)
    return _change(result)


@router.post("/{member_id}/reactivate")
async def reactivate_member(
    member_id: str, request: Request,
    data: ReactivateRequest | None = Body(default=None),
    db: AsyncSession = Depends(get_db), current_user: dict = Depends(_admin),
):
    """Give a deactivated member access again (needs a free seat; admins: owner only).

    The member is always emailed. ``require_password_reset`` clears the password, revokes
    every session and reset link, and emails a fresh 24-hour reset link instead.
    """
    require_reset = bool(data and data.require_password_reset)
    try:
        result = await members.reactivate_member(
            db, organization_id=current_user["organization_id"], actor_user_id=current_user["user_id"],
            target_user_id=member_id, require_password_reset=require_reset,
        )
    except MembershipError as exc:
        raise _error(request, exc)
    reset_link = None
    if result.reset_token:
        base = getattr(settings, "FRONTEND_URL", "http://localhost:5173").rstrip("/")
        reset_link = f"{base}/reset-password?token={result.reset_token}"
    try:
        email_sent = bool(send_member_reactivated_email(
            result.member.email, result.organization_name or "your organization",
            current_user.get("name") or "An admin", reset_link,
        ))
    except Exception:
        logger.warning("Reactivation email failed member_id=%s", member_id)
        email_sent = False
    return {**_change(result, await _owner_id(db, current_user["organization_id"])),
            "require_password_reset": require_reset, "notification_email_sent": email_sent}


@router.delete("/{member_id}")
async def remove_member(
    member_id: str, request: Request,
    db: AsyncSession = Depends(get_db), current_user: dict = Depends(_admin),
):
    """Soft-remove a member: access ends, history is kept, the email is released."""
    try:
        result = await members.remove_member(
            db, organization_id=current_user["organization_id"], actor_user_id=current_user["user_id"],
            target_user_id=member_id,
        )
    except MembershipError as exc:
        raise _error(request, exc)
    return _change(result)
