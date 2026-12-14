"""Invitation management endpoints."""
from fastapi import APIRouter, Depends, HTTPException, Query, Request, Response
from pydantic import BaseModel, EmailStr
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.api.auth import (
    require_permission,
    require_portal_user,
    _hash_password,
    validation_error,
)
from app.core.errors import api_error
from app.core.identity import IdentityValidationError, validate_password
from app.services import auth_session_service as sessions
from app.core.rbac import Permission
from app.db.database import get_db
from app.db.models import (
    InvitationORM,
    UserORM,
    OrganizationORM,
    make_id,
)
from app.services import invitation_service
from app.services.email_sender import send_invitation_email
from app.core.config import settings

router = APIRouter(prefix="/invitations", tags=["invitations"])


# ── Schemas ────────────────────────────────────────────────────────────────────

class InviteCreateRequest(BaseModel):
    email: str
    # The organization is never taken from the request: it is the inviter's.
    role: str = "viewer"


class InviteResponse(BaseModel):
    id: str
    email: str
    role: str
    status: str
    expires_at: str
    created_at: str


class InviteValidateResponse(BaseModel):
    valid: bool
    email: str | None = None
    organization_name: str | None = None
    role: str | None = None
    expires_at: str | None = None
    message: str | None = None


class InviteAcceptRequest(BaseModel):
    token: str
    name: str
    password: str


class InviteAcceptResponse(BaseModel):
    access_token: str
    token_type: str = "bearer"
    user_id: str
    organization_id: str
    role: str
    expires_in: int | None = None
    refresh_token: str | None = None


# ── Helpers ────────────────────────────────────────────────────────────────────

def _invite_response(inv: InvitationORM) -> InviteResponse:
    return InviteResponse(
        id=inv.id,
        email=inv.email,
        role=inv.role,
        status=inv.status,
        expires_at=inv.expires_at.isoformat(),
        created_at=inv.created_at.isoformat(),
    )


# ── Endpoints ──────────────────────────────────────────────────────────────────


def _service_error(request: Request, exc: invitation_service.InvitationError, field: str | None = "email"):
    return api_error(request, exc.status_code, exc.code, exc.message,
                     {field: exc.message} if field else None)


async def _send_invitation(db: AsyncSession, invitation: InvitationORM, plain_token: str, inviter_id: str | None):
    """Email the raw token. It is never stored, logged or returned by the API."""
    org = (await db.execute(
        select(OrganizationORM).where(OrganizationORM.id == invitation.organization_id)
    )).scalar_one_or_none()
    inviter = (await db.execute(select(UserORM).where(UserORM.id == inviter_id))).scalar_one_or_none() \
        if inviter_id else None
    send_invitation_email(
        to=invitation.email,
        org_name=org.name if org else "RelayAI",
        inviter_name=inviter.name if inviter else "An admin",
        role=invitation.role,
        plain_token=plain_token,
    )


@router.get("")
async def list_invitations(
    response: Response,
    status: list[str] | None = Query(default=None, description="Filter: pending, expired, revoked, accepted"),
    limit: int = Query(default=50, ge=1, le=200),
    offset: int = Query(default=0, ge=0),
    db: AsyncSession = Depends(get_db),
    current_user: dict = Depends(require_permission(Permission.INVITATIONS_MANAGE)),
):
    """List the organization's invitations (admin only), newest first.

    Default statuses: pending, expired, revoked. The total count is returned in
    the ``X-Total-Count`` header so the response body stays a plain list.
    """
    org_id = current_user["organization_id"]
    allowed = {"pending", "expired", "revoked", "accepted"}
    statuses = tuple(s for s in (status or []) if s in allowed) or invitation_service.DEFAULT_LIST_STATUSES
    invitations, total = await invitation_service.list_invitations(db, org_id, statuses, limit, offset)
    response.headers["X-Total-Count"] = str(total)
    return [_invite_response(i) for i in invitations]


@router.post("", status_code=201)
async def create_invitation(
    data: InviteCreateRequest,
    request: Request,
    db: AsyncSession = Depends(get_db),
    current_user: dict = Depends(require_permission(Permission.INVITATIONS_MANAGE)),
):
    """Invite someone to the caller's organization (admin only)."""
    org_id = current_user["organization_id"]
    user_id = current_user.get("user_id")

    try:
        invitation, plain_token = await invitation_service.create_invitation(
            db, org_id, data.email, data.role, invited_by_user_id=user_id,
        )
    except IdentityValidationError as exc:
        raise validation_error(request, exc, "email")
    except invitation_service.InvitationError as exc:
        raise _service_error(request, exc, "role" if exc.code == "invalid_role" else "email")

    await _send_invitation(db, invitation, plain_token, user_id)  # failures are logged, not raised
    return _invite_response(invitation)


@router.post("/{invitation_id}/resend")
async def resend_invitation(
    invitation_id: str,
    request: Request,
    db: AsyncSession = Depends(get_db),
    current_user: dict = Depends(require_permission(Permission.INVITATIONS_MANAGE)),
):
    """Send a pending invitation again, or reissue an expired one (admin only).

    A new token and a fresh 7-day expiry are issued; the previous link stops
    working. Revoked or accepted invitations → 409 (create a new one instead).
    """
    try:
        invitation, plain_token = await invitation_service.resend_invitation(
            db, invitation_id, current_user["organization_id"], current_user["user_id"],
        )
    except invitation_service.InvitationError as exc:
        raise _service_error(request, exc, None)
    await _send_invitation(db, invitation, plain_token, current_user["user_id"])
    return _invite_response(invitation)


@router.delete("/{invitation_id}", status_code=204)
async def revoke_invitation(
    invitation_id: str,
    db: AsyncSession = Depends(get_db),
    current_user: dict = Depends(require_permission(Permission.INVITATIONS_MANAGE)),
):
    """Revoke a pending invitation (admin only)."""
    org_id = current_user["organization_id"]
    ok = await invitation_service.revoke_invitation(db, invitation_id, org_id, current_user["user_id"])
    if not ok:
        raise HTTPException(status_code=404, detail="Invitation not found or already processed")


@router.get("/validate/{token}")
async def validate_invitation(
    token: str,
    db: AsyncSession = Depends(get_db),
):
    """Validate an invitation token (public)."""
    invitation = await invitation_service.validate_invitation_token(db, token)
    if not invitation:
        return InviteValidateResponse(valid=False, message="Invalid or expired invitation token")

    org_result = await db.execute(
        select(OrganizationORM).where(OrganizationORM.id == invitation.organization_id)
    )
    org = org_result.scalar_one_or_none()
    if not org or getattr(org, "status", "active") != "active":
        return InviteValidateResponse(valid=False, message="This organization is not accepting new members right now.")

    return InviteValidateResponse(
        valid=True,
        email=invitation.email,
        organization_name=org.name if org else None,
        role=invitation.role,
        expires_at=invitation.expires_at.isoformat(),
        message="Invitation is valid",
    )


@router.post("/accept", response_model=InviteAcceptResponse)
async def accept_invitation(
    data: InviteAcceptRequest,
    request: Request,
    db: AsyncSession = Depends(get_db),
):
    """Accept an invitation and create a user account (public).

    Only the token, name and password are read from the request: the
    organization and role always come from the stored invitation.
    """
    name = " ".join((data.name or "").split())
    if not name:
        raise api_error(request, 422, "invalid_name", "Your name is required.", {"name": "Your name is required."})
    try:
        validate_password(data.password)
    except IdentityValidationError as exc:
        raise validation_error(request, exc, "password")

    password_hash = _hash_password(data.password)
    try:
        result = await invitation_service.accept_invitation(db, data.token, name, password_hash)
    except invitation_service.InvitationError as exc:
        raise _service_error(request, exc, "email" if exc.status_code == 409 else None)
    if not result:
        raise HTTPException(status_code=400, detail="Invalid or expired invitation token")

    user, org_id = result
    issued = await sessions.start_session(db, user)
    await db.commit()
    return InviteAcceptResponse(
        access_token=issued.access_token,
        refresh_token=issued.refresh_token,
        expires_in=issued.expires_in,
        token_type="bearer",
        user_id=user.id,
        organization_id=org_id,
        role=user.role,
    )


@router.get("/members")
async def list_members(
    db: AsyncSession = Depends(get_db),
    current_user: dict = Depends(require_permission(Permission.MEMBERS_MANAGE)),
):
    """List organization members (admin/developer/manager)."""
    org_id = current_user["organization_id"]
    members = await invitation_service.list_members(db, org_id)
    return [
        {
            "id": m.id,
            "name": m.name,
            "email": m.email,
            "role": m.role,
            "is_active": m.is_active,
            "created_at": m.created_at.isoformat(),
        }
        for m in members
    ]
