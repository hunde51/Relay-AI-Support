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
        # Doc 20: what the company sees while suspended or closing (never the internal reason).
        "customer_message": org.suspended_customer_message if org.status in ("suspended", "closing") else None,
        "closure_scheduled_for": org.closure_scheduled_for.isoformat() if org.closure_scheduled_for else None,
        "restricted": bool(current_user and current_user.get("restricted")),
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


# ── Data export (doc 20) ─────────────────────────────────────────────────────

def _require_owner(request: Request, current_user: dict) -> None:
    if not current_user.get("is_owner"):
        raise api_error(request, 403, "owner_required", "Only the organization owner can export its data.")


@router.post("/current/export", status_code=202)
async def request_data_export(
    request: Request,
    db: AsyncSession = Depends(get_db),
    current_user: dict = Depends(require_portal_user),
):
    """Owner only, while the company is active, suspended or closing. One export at a time; the
    zip (JSON Lines + knowledge files) is downloadable for 7 days with a signed link."""
    from app.core.platform_rbac import PlatformRuleError
    from app.services import organization_lifecycle_service as lifecycle
    from app.services.audit_service import record_audit

    _require_owner(request, current_user)
    org = await orgs.lock_organization(db, current_user["organization_id"])
    try:
        export = await lifecycle.request_export(db, org, current_user["user_id"])
    except PlatformRuleError:
        await db.rollback()
        raise
    record_audit(db, organization_id=org.id, actor_user_id=current_user["user_id"],
                 action="organization.export_requested", resource_type="organization_export",
                 resource_id=export.id)
    await db.commit()
    if not lifecycle.dispatch_export(export.id):
        await lifecycle.build_export(db, export.id)
    await db.refresh(export)
    return lifecycle.export_dict(export)


@router.get("/current/export")
async def latest_data_export(
    request: Request,
    db: AsyncSession = Depends(get_db),
    current_user: dict = Depends(require_portal_user),
):
    from app.models.export import OrganizationExportORM
    from app.services import organization_lifecycle_service as lifecycle

    _require_owner(request, current_user)
    export = (await db.execute(
        select(OrganizationExportORM).where(OrganizationExportORM.organization_id == current_user["organization_id"])
        .order_by(OrganizationExportORM.created_at.desc()).limit(1)
    )).scalar_one_or_none()
    return {"export": lifecycle.export_dict(export) if export else None}


@router.get("/current/export/{export_id}/download")
async def download_data_export(
    export_id: str,
    request: Request,
    expires: int,
    sig: str,
    db: AsyncSession = Depends(get_db),
    current_user: dict = Depends(require_portal_user),
):
    """The owner's signed download (link valid until the export expires)."""
    from fastapi.responses import Response

    from app.models.export import OrganizationExportORM
    from app.services import organization_lifecycle_service as lifecycle
    from app.services.audit_service import record_audit
    from app.services.storage_service import read_export_bytes

    _require_owner(request, current_user)
    export = await db.get(OrganizationExportORM, export_id)
    if (export is None or export.organization_id != current_user["organization_id"] or export.status != "ready"
            or not lifecycle.verify_download(export_id, expires, sig)):
        raise api_error(request, 404, "export_not_found", "This export link is invalid or has expired.")
    try:
        content = read_export_bytes(export.storage_key)
    except (OSError, ValueError):
        raise api_error(request, 404, "export_not_found", "This export link is invalid or has expired.")
    record_audit(db, organization_id=export.organization_id, actor_user_id=current_user["user_id"],
                 action="organization.export_downloaded", resource_type="organization_export", resource_id=export.id)
    await db.commit()
    return Response(content, media_type="application/zip",
                    headers={"Content-Disposition": f'attachment; filename="relayai-export-{export.id}.zip"'})
