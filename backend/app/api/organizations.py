"""The caller's organization: read it, and request / cancel its closure.

Name and region updates keep using the existing ``PATCH /settings/workspace``
(admin only); the slug never changes after creation.
"""
from __future__ import annotations

from fastapi import APIRouter, Depends, Request
from pydantic import BaseModel
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.api.auth import require_permission, require_portal_user
from app.core.errors import api_error
from app.core.rbac import Permission
from app.db.database import get_db
from app.models.org import OrganizationORM
from app.services import organization_service as orgs

router = APIRouter(prefix="/organizations", tags=["organizations"])


class ClosureRequest(BaseModel):
    confirmation: str
    reason: str | None = None


def organization_response(org: OrganizationORM) -> dict:
    return {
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
    return organization_response(org)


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
    return organization_response(org)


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
    return organization_response(org)
