"""Invitation management endpoints (docs 11 and 18)."""
import logging
import math

from fastapi import APIRouter, Depends, HTTPException, Query, Request, Response
from pydantic import BaseModel, EmailStr
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.api.auth import (
    ensure_email_verified,
    require_permission,
    require_portal_user,
    _hash_password,
    validation_error,
)
from app.core.errors import api_error
from app.core.identity import IdentityValidationError, validate_password, validate_person_name
from app.services import auth_session_service as sessions
from app.core.rbac import Permission
from app.db.database import get_db
from app.db.models import (
    InvitationORM,
    UserORM,
    OrganizationORM,
    make_id,
)
from app.core import team_policy as tp
from app.services import invitation_service
from app.services.email_sender import is_email_configured, send_invitation_email
from app.core.config import settings

logger = logging.getLogger(__name__)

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
    invited_by_user_id: str | None = None
    email_status: str = tp.EMAIL_SENT
    email_last_sent_at: str | None = None
    email_send_count: int = 0
    email_last_error_code: str | None = None
    revoked_at: str | None = None
    accepted_at: str | None = None
    accepted_user_id: str | None = None


class InviteLinkResponse(BaseModel):
    invitation: InviteResponse
    url: str
    expires_at: str


class InviteValidateRequest(BaseModel):
    token: str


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

def _iso(value) -> str | None:
    return value.isoformat() if value else None


def _invite_response(inv: InvitationORM) -> InviteResponse:
    return InviteResponse(
        id=inv.id,
        email=inv.email,
        role=inv.role,
        status=inv.status,
        expires_at=inv.expires_at.isoformat(),
        created_at=inv.created_at.isoformat(),
        invited_by_user_id=inv.invited_by_user_id,
        email_status=inv.email_status or tp.EMAIL_SENT,
        email_last_sent_at=_iso(inv.email_last_sent_at),
        email_send_count=inv.email_send_count or 0,
        email_last_error_code=inv.email_last_error_code,
        revoked_at=_iso(inv.revoked_at),
        accepted_at=_iso(inv.accepted_at),
        accepted_user_id=inv.accepted_user_id,
    )


def _accept_url(plain_token: str) -> str:
    base = getattr(settings, "FRONTEND_URL", "http://localhost:5173").rstrip("/")
    return f"{base}/accept-invite?token={plain_token}"


def _deprecated(response: Response, successor: str) -> None:
    response.headers["Deprecation"] = "true"
    response.headers["Link"] = f'<{successor}>; rel="successor-version"'



# ── Endpoints ──────────────────────────────────────────────────────────────────


def _service_error(request: Request, exc: invitation_service.InvitationError, field: str | None = "email"):
    return api_error(request, exc.status_code, exc.code, exc.message,
                     {field: exc.message} if field else None)


async def _send_invitation(db: AsyncSession, invitation: InvitationORM, plain_token: str,
                           inviter_id: str | None) -> tuple[str, str | None]:
    """Email the raw token AFTER the commit. It is never stored, logged or returned by the API.

    Returns (email_status, error_code): ``sent``; ``not_configured`` when no SMTP server is
    configured (the development sender only logs, the admin should copy the link);
    ``failed`` when the sender reported a failure or raised.
    """
    org = (await db.execute(
        select(OrganizationORM).where(OrganizationORM.id == invitation.organization_id)
    )).scalar_one_or_none()
    inviter = (await db.execute(select(UserORM).where(UserORM.id == inviter_id))).scalar_one_or_none() \
        if inviter_id else None
    configured = is_email_configured()
    try:
        ok = send_invitation_email(
            to=invitation.email,
            org_name=org.name if org else "RelayAI",
            inviter_name=inviter.name if inviter else "An admin",
            role=invitation.role,
            plain_token=plain_token,
        )
    except Exception:  # never let a mail failure turn into a 500 after the commit
        logger.warning("Invitation email failed invitation_id=%s", invitation.id, exc_info=False)
        return tp.EMAIL_FAILED, "send_exception"
    if not ok:
        return tp.EMAIL_FAILED, "send_failed"
    if not configured:
        return tp.EMAIL_NOT_CONFIGURED, "email_not_configured"
    return tp.EMAIL_SENT, None


@router.get("")
async def list_invitations(
    response: Response,
    status: list[str] | None = Query(default=None, description="Filter: pending, expired, revoked, accepted"),
    page: int = Query(default=1, ge=1),
    page_size: int = Query(default=tp.PAGE_SIZE_DEFAULT, ge=1, le=tp.PAGE_SIZE_MAX),
    db: AsyncSession = Depends(get_db),
    current_user: dict = Depends(require_permission(Permission.INVITATIONS_MANAGE)),
):
    """The organization's invitations (admin only), newest first, paginated (doc 18).

    Default statuses: pending, expired, revoked. Returns {items, total, page, page_size, pages}.
    """
    org_id = current_user["organization_id"]
    allowed = {"pending", "expired", "revoked", "accepted"}
    statuses = tuple(s for s in (status or []) if s in allowed) or invitation_service.DEFAULT_LIST_STATUSES
    invitations, total = await invitation_service.list_invitations(
        db, org_id, statuses, page_size, (page - 1) * page_size,
    )
    response.headers["X-Total-Count"] = str(total)
    return {
        "items": [_invite_response(i) for i in invitations],
        "total": total, "page": page, "page_size": page_size,
        "pages": max(1, math.ceil(total / page_size)),
    }


@router.post("", status_code=201)
async def create_invitation(
    data: InviteCreateRequest,
    request: Request,
    db: AsyncSession = Depends(get_db),
    current_user: dict = Depends(require_permission(Permission.INVITATIONS_MANAGE)),
):
    """Invite someone to the caller's organization (admin only)."""
    ensure_email_verified(request, current_user)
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

    email_status, error = await _send_invitation(db, invitation, plain_token, user_id)
    invitation = await invitation_service.record_email_result(db, invitation.id, email_status, error)
    return _invite_response(invitation)


@router.post("/{invitation_id}/resend")
async def resend_invitation(
    invitation_id: str,
    request: Request,
    db: AsyncSession = Depends(get_db),
    current_user: dict = Depends(require_permission(Permission.INVITATIONS_MANAGE)),
):
    """Send a pending invitation again, or reissue an expired one (admin only).

    Pending: the new link replaces the old one only if the email is sent; when sending fails
    the old link keeps working (``email_status`` says what happened). Expired: reissued with a
    new 7-day expiry (needs a free seat). 429 after 1 send per minute or 5 resends per day.
    Revoked or accepted invitations → 409 (create a new one instead).
    """
    try:
        invitation, plain_token, pending_hash = await invitation_service.resend_invitation(
            db, invitation_id, current_user["organization_id"], current_user["user_id"],
        )
    except invitation_service.InvitationError as exc:
        raise _service_error(request, exc, None)
    email_status, error = await _send_invitation(db, invitation, plain_token, current_user["user_id"])
    invitation = await invitation_service.record_email_result(
        db, invitation.id, email_status, error, pending_token_hash=pending_hash,
    )
    return _invite_response(invitation)


@router.post("/{invitation_id}/link", response_model=InviteLinkResponse)
async def create_invitation_link(
    invitation_id: str,
    request: Request,
    db: AsyncSession = Depends(get_db),
    current_user: dict = Depends(require_permission(Permission.INVITATIONS_MANAGE)),
):
    """Copy-link fallback (admin only): a fresh acceptance link, shown once.

    The token is rotated, so a link sent earlier by email stops working. An expired
    invitation is reissued (needs a free seat). Audited as ``invitation.link_created``.
    """
    try:
        invitation, plain_token = await invitation_service.create_link(
            db, invitation_id, current_user["organization_id"], current_user["user_id"],
        )
    except invitation_service.InvitationError as exc:
        raise _service_error(request, exc, None)
    return InviteLinkResponse(
        invitation=_invite_response(invitation),
        url=_accept_url(plain_token),
        expires_at=invitation.expires_at.isoformat(),
    )


@router.delete("/{invitation_id}", status_code=204)
async def revoke_invitation(
    invitation_id: str,
    db: AsyncSession = Depends(get_db),
    current_user: dict = Depends(require_permission(Permission.INVITATIONS_MANAGE)),
):
    """Revoke a pending invitation (admin only).

    404 invitation_not_found; 409 invitation_already_accepted (with accepted_user_id) when an
    acceptance won the race; 409 invitation_not_pending otherwise.
    """
    await invitation_service.revoke_invitation(
        db, invitation_id, current_user["organization_id"], current_user["user_id"],
    )
    return Response(status_code=204)


async def _validate(db: AsyncSession, token: str) -> InviteValidateResponse:
    invitation = await invitation_service.validate_invitation_token(db, token)
    if not invitation:
        return InviteValidateResponse(valid=False, message="Invalid or expired invitation token")
    org = (await db.execute(
        select(OrganizationORM).where(OrganizationORM.id == invitation.organization_id)
    )).scalar_one_or_none()
    from app.services.organization_service import accepts_new_members
    if not accepts_new_members(org):
        return InviteValidateResponse(valid=False, message="This organization is not accepting new members right now.")
    return InviteValidateResponse(
        valid=True,
        email=invitation.email,
        organization_name=org.name if org else None,
        role=invitation.role,
        expires_at=invitation.expires_at.isoformat(),
        message="Invitation is valid",
    )


@router.post("/validate", response_model=InviteValidateResponse)
async def validate_invitation_post(data: InviteValidateRequest, db: AsyncSession = Depends(get_db)):
    """Validate an invitation token (public). The token travels in the body, never the URL."""
    return await _validate(db, data.token)


@router.get("/validate/{token}", deprecated=True)
async def validate_invitation(
    token: str,
    response: Response,
    db: AsyncSession = Depends(get_db),
):
    """DEPRECATED (doc 18): use ``POST /invitations/validate``. The token in the path ends up
    in proxy and access logs; the request log redacts it here."""
    _deprecated(response, "/invitations/validate")
    return await _validate(db, token)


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
    try:
        name = validate_person_name(data.name)
    except IdentityValidationError as exc:
        raise validation_error(request, exc, "name")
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


@router.get("/members", deprecated=True)
async def list_members(
    response: Response,
    db: AsyncSession = Depends(get_db),
    current_user: dict = Depends(require_permission(Permission.MEMBERS_MANAGE)),
):
    """DEPRECATED (doc 18): use ``GET /members``. Active members, admin only."""
    _deprecated(response, "/members")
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
