"""The caller's organization: read it, and request / cancel its closure.

Name and region updates keep using the existing ``PATCH /settings/workspace``
(admin only); the slug never changes after creation.
"""
from __future__ import annotations

import logging

from fastapi import APIRouter, Depends, Request
from pydantic import BaseModel
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.api.auth import _verify_password, require_permission, require_portal_user
from app.core.team_policy import TeamRuleError
from app.core.errors import api_error
from app.core.rbac import Permission
from app.db.database import get_db
from app.models.org import OrganizationORM, UserORM
from app.services import organization_service as orgs
from app.services.email_sender import send_ownership_changed_email

logger = logging.getLogger(__name__)

router = APIRouter(prefix="/organizations", tags=["organizations"])


class ClosureRequest(BaseModel):
    confirmation: str
    reason: str | None = None


class TransferOwnershipRequest(BaseModel):
    new_owner_user_id: str
    password: str


def organization_response(org: OrganizationORM, current_user: dict | None = None) -> dict:
    return {
        "owner_user_id": org.owner_user_id,
        "is_owner": bool(current_user and org.owner_user_id and org.owner_user_id == current_user.get("user_id")),
        "id": org.id,
        "name": org.name,
        "slug": org.slug,
        "status": org.status,
        "plan": org.plan,
        "region": org.region,
        "closure_requested_at": org.closure_requested_at.isoformat() if org.closure_requested_at else None,
        "created_at": org.created_at.isoformat(),
    }


@router.get("/current")
async def get_current_organization(
    db: AsyncSession = Depends(get_db),
    current_user: dict = Depends(require_portal_user),
):
    org = (await db.execute(
        select(OrganizationORM).where(OrganizationORM.id == current_user["organization_id"])
    )).scalar_one()
    return organization_response(org, current_user)


@router.post("/current/closure-request")
async def request_organization_closure(
    data: ClosureRequest,
    request: Request,
    db: AsyncSession = Depends(get_db),
    current_user: dict = Depends(require_permission(Permission.ORG_CLOSURE)),
):
    try:
        org = await orgs.request_closure(
            db, organization_id=current_user["organization_id"], actor_user_id=current_user["user_id"],
            confirmation=data.confirmation, reason=data.reason,
        )
    except orgs.OrganizationError as exc:
        field = "confirmation" if exc.code == "confirmation_mismatch" else None
        raise api_error(request, exc.status_code, exc.code, exc.message, {field: exc.message} if field else None)
    return organization_response(org, current_user)


@router.delete("/current/closure-request")
async def cancel_organization_closure(
    request: Request,
    db: AsyncSession = Depends(get_db),
    current_user: dict = Depends(require_permission(Permission.ORG_CLOSURE)),
):
    try:
        org = await orgs.cancel_closure(
            db, organization_id=current_user["organization_id"], actor_user_id=current_user["user_id"],
        )
    except orgs.OrganizationError as exc:
        raise api_error(request, exc.status_code, exc.code, exc.message)
    return organization_response(org, current_user)


@router.post("/current/transfer-ownership")
async def transfer_ownership(
    data: TransferOwnershipRequest,
    db: AsyncSession = Depends(get_db),
    current_user: dict = Depends(require_permission(Permission.ORG_OWNERSHIP_TRANSFER)),
):
    """Owner only: make another active admin the owner (doc 18). The caller re-enters their
    password (401 invalid_password); the previous owner stays an admin. Both are emailed."""
    actor = (await db.execute(select(UserORM).where(UserORM.id == current_user["user_id"]))).scalar_one()
    if not actor.password_hash or not _verify_password(data.password or "", actor.password_hash):
        raise TeamRuleError("invalid_password", 401, field="password")
    org, previous, new_owner = await orgs.transfer_ownership(
        db, organization_id=current_user["organization_id"], actor_user_id=current_user["user_id"],
        new_owner_user_id=data.new_owner_user_id,
    )
    emails = {}
    for user, is_new in ((new_owner, True), (previous, False)):
        try:
            emails[user.id] = bool(send_ownership_changed_email(user.email, org.name, new_owner.name,
                                                                is_new_owner=is_new))
        except Exception:
            logger.warning("Ownership email failed organization_id=%s", org.id)
            emails[user.id] = False
    return {**organization_response(org, current_user), "previous_owner_user_id": previous.id,
            "notification_emails_sent": emails}
