"""Company member management (admin only).

The organization is always the caller's (from the verified session); member
ids from another organization behave exactly like unknown ids (404).
"""
from __future__ import annotations

from fastapi import APIRouter, Depends, Query, Request, Response
from pydantic import BaseModel
from sqlalchemy.ext.asyncio import AsyncSession

from app.api.auth import require_permission
from app.core.errors import api_error
from app.core.rbac import Permission
from app.db.database import get_db
from app.models.org import UserORM
from app.services import membership_service as members
from app.services.membership_service import MembershipChange, MembershipError

router = APIRouter(prefix="/members", tags=["members"])

_admin = require_permission(Permission.MEMBERS_MANAGE)


class RoleChangeRequest(BaseModel):
    role: str


def _member(user: UserORM) -> dict:
    return {
        "id": user.id,
        "name": user.name,
        "email": user.email,
        "role": user.role,
        "status": members.member_status(user),
        "is_active": user.is_active,
        "created_at": user.created_at.isoformat(),
    }


def _change(result: MembershipChange) -> dict:
    return {
        **_member(result.member),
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
    limit: int = Query(default=50, ge=1, le=200),
    offset: int = Query(default=0, ge=0),
    db: AsyncSession = Depends(get_db),
    current_user: dict = Depends(_admin),
):
    """Members of the caller's organization (removed members are excluded)."""
    rows, total = await members.list_members(db, current_user["organization_id"], status, limit, offset)
    response.headers["X-Total-Count"] = str(total)
    return [_member(u) for u in rows]


@router.get("/{member_id}")
async def get_member(
    member_id: str, request: Request,
    db: AsyncSession = Depends(get_db), current_user: dict = Depends(_admin),
):
    try:
        return _member(await members.get_member(db, current_user["organization_id"], member_id))
    except MembershipError as exc:
        raise _error(request, exc)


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
    return _change(result)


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
    db: AsyncSession = Depends(get_db), current_user: dict = Depends(_admin),
):
    try:
        result = await members.reactivate_member(
            db, organization_id=current_user["organization_id"], actor_user_id=current_user["user_id"],
            target_user_id=member_id,
        )
    except MembershipError as exc:
        raise _error(request, exc)
    return _change(result)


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
