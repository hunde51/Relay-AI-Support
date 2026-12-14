"""Invitation lifecycle: create, list, resend/reissue, revoke, validate, accept.

Rules (docs/recovery/11-organizations-memberships-rbac.md):
* Tokens are ``secrets.token_urlsafe(32)``; only their SHA-256 is stored, the
  raw token exists only in the outgoing email.
* Invitations expire 7 days after (re)issue. At most one *pending* invitation
  per (organization, normalized email) — enforced by the partial unique index
  ``uq_invitations_org_email_pending``; expired/revoked/accepted rows are kept
  as history.
* Acceptance runs in ONE transaction: a compare-and-set moves the invitation
  from pending to accepted (only one concurrent acceptor can win), the user is
  created with the invitation's organization and role (never the request's),
  and the organization must be active.
"""
from __future__ import annotations

import hashlib
import secrets
from datetime import timedelta

from sqlalchemy import func, select, update
from sqlalchemy.exc import IntegrityError
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.identity import normalize_email, validate_email
from app.core.rbac import INVITABLE_ROLES, parse_role
from app.db.models import InvitationORM, OrganizationORM, UserORM, make_id, utc_now
from app.services.audit_service import record_audit

INVITE_TOKEN_BYTES = 32
INVITE_EXPIRY_DAYS = 7
ALLOWED_ROLES = INVITABLE_ROLES

STATUS_PENDING = "pending"
STATUS_ACCEPTED = "accepted"
STATUS_EXPIRED = "expired"
STATUS_REVOKED = "revoked"
DEFAULT_LIST_STATUSES = (STATUS_PENDING, STATUS_EXPIRED, STATUS_REVOKED)

EMAIL_REGISTERED_MESSAGE = "This email address is already registered with RelayAI."
PENDING_EXISTS_MESSAGE = "A pending invitation already exists for this email. Resend it instead."


class InvitationError(ValueError):
    """A business-rule failure that maps onto an API error envelope."""

    def __init__(self, code: str, message: str, status_code: int = 409) -> None:
        super().__init__(message)
        self.code = code
        self.message = message
        self.status_code = status_code


class InvitationConflict(InvitationError):
    """The invitation cannot proceed because the identity already exists."""


def _generate_token() -> tuple[str, str]:
    """Return (plain_token, token_hash)."""
    plain = secrets.token_urlsafe(INVITE_TOKEN_BYTES)
    return plain, _hash_token(plain)


def _hash_token(plain: str) -> str:
    return hashlib.sha256(plain.encode()).hexdigest()


async def _email_registered(db: AsyncSession, email: str) -> bool:
    """Users are globally unique by normalized email (one organization per user)."""
    result = await db.execute(select(UserORM.id).where(UserORM.email == email).limit(1))
    return result.first() is not None


async def _expire_stale(db: AsyncSession, organization_id: str, email: str | None = None) -> None:
    """Move pending invitations whose time is up to 'expired' (caller commits)."""
    conditions = [
        InvitationORM.organization_id == organization_id,
        InvitationORM.status == STATUS_PENDING,
        InvitationORM.expires_at <= utc_now(),
    ]
    if email is not None:
        conditions.append(InvitationORM.email == email)
    await db.execute(
        update(InvitationORM).where(*conditions).values(status=STATUS_EXPIRED)
        .execution_options(synchronize_session=False)
    )


def _validated_role(role: str) -> str:
    parsed = parse_role(role)
    if parsed is None or parsed.value not in ALLOWED_ROLES:
        raise InvitationError(
            "invalid_role", f"Invalid role: {role}. Must be one of {', '.join(ALLOWED_ROLES)}.", 422
        )
    return parsed.value


# ── Create ───────────────────────────────────────────────────────────────────

async def create_invitation(
    db: AsyncSession,
    organization_id: str,
    email: str,
    role: str,
    invited_by_user_id: str,
) -> tuple[InvitationORM, str]:
    """Create a pending invitation. Returns (orm, plain_token); COMMITS."""
    role = _validated_role(role)
    email = validate_email(email)  # raises IdentityValidationError

    if (await db.execute(select(UserORM.id).where(
        UserORM.organization_id == organization_id, UserORM.email == email,
    ))).first():
        raise InvitationConflict("member_exists", "A user with this email already exists in the organization")
    # Email belongs to a user in another organization: never create a second
    # account for it (multi-organization membership is not supported).
    if await _email_registered(db, email):
        raise InvitationConflict("email_already_registered", EMAIL_REGISTERED_MESSAGE)

    # A stale pending row would otherwise block the partial unique index.
    await _expire_stale(db, organization_id, email)
    if (await db.execute(select(InvitationORM.id).where(
        InvitationORM.organization_id == organization_id,
        InvitationORM.email == email,
        InvitationORM.status == STATUS_PENDING,
    ))).first():
        raise InvitationConflict("invitation_pending", PENDING_EXISTS_MESSAGE)

    plain_token, token_hash = _generate_token()
    invitation = InvitationORM(
        id=make_id("INV"),
        organization_id=organization_id,
        email=email,
        role=role,
        token_hash=token_hash,
        invited_by_user_id=invited_by_user_id,
        status=STATUS_PENDING,
        expires_at=utc_now() + timedelta(days=INVITE_EXPIRY_DAYS),
    )
    db.add(invitation)
    record_audit(db, organization_id=organization_id, actor_user_id=invited_by_user_id,
                 action="invitation.created", resource_type="invitation", resource_id=invitation.id,
                 metadata={"email": email, "role": role})
    try:
        await db.commit()
    except IntegrityError:
        # A concurrent request created the pending invitation first.
        await db.rollback()
        raise InvitationConflict("invitation_pending", PENDING_EXISTS_MESSAGE)
    await db.refresh(invitation)
    return invitation, plain_token


# ── Resend / reissue ─────────────────────────────────────────────────────────

async def resend_invitation(
    db: AsyncSession, invitation_id: str, organization_id: str, actor_user_id: str,
) -> tuple[InvitationORM, str]:
    """Issue a fresh token + 7-day expiry for a pending or expired invitation.

    The previous link stops working immediately. Revoked and accepted
    invitations cannot be resent (create a new invitation instead). COMMITS.
    """
    invitation = await get_invitation_by_id(db, invitation_id, organization_id)
    if not invitation:
        raise InvitationError("invitation_not_found", "Invitation not found", 404)
    if invitation.status not in (STATUS_PENDING, STATUS_EXPIRED):
        raise InvitationError(
            "invitation_not_resendable",
            f"A {invitation.status} invitation cannot be resent; create a new invitation instead.",
        )
    email = normalize_email(invitation.email)
    if await _email_registered(db, email):
        raise InvitationConflict("email_already_registered", EMAIL_REGISTERED_MESSAGE)

    was_expired = invitation.status == STATUS_EXPIRED or invitation.expires_at <= utc_now()
    plain_token, token_hash = _generate_token()
    invitation.token_hash = token_hash
    invitation.status = STATUS_PENDING
    invitation.expires_at = utc_now() + timedelta(days=INVITE_EXPIRY_DAYS)
    record_audit(db, organization_id=organization_id, actor_user_id=actor_user_id,
                 action="invitation.resent", resource_type="invitation", resource_id=invitation.id,
                 metadata={"email": email, "role": invitation.role, "reissued_after_expiry": was_expired})
    try:
        await db.commit()
    except IntegrityError:
        # Reissuing an expired invitation while another one is pending.
        await db.rollback()
        raise InvitationConflict("invitation_pending", PENDING_EXISTS_MESSAGE)
    await db.refresh(invitation)
    return invitation, plain_token


# ── Read ─────────────────────────────────────────────────────────────────────

async def validate_invitation_token(db: AsyncSession, plain_token: str) -> InvitationORM | None:
    """Return the invitation for a usable token, else None.

    The token is hashed and looked up by hash (the raw value is never stored
    or compared). Expired pendings are marked 'expired'.
    """
    if not plain_token:
        return None
    invitation = (await db.execute(
        select(InvitationORM).where(
            InvitationORM.token_hash == _hash_token(plain_token),
            InvitationORM.status == STATUS_PENDING,
        )
    )).scalar_one_or_none()
    if not invitation:
        return None
    if invitation.expires_at <= utc_now():
        invitation.status = STATUS_EXPIRED
        await db.commit()
        return None
    return invitation


async def get_invitation_by_id(
    db: AsyncSession, invitation_id: str, organization_id: str
) -> InvitationORM | None:
    result = await db.execute(
        select(InvitationORM).where(
            InvitationORM.id == invitation_id,
            InvitationORM.organization_id == organization_id,
        )
    )
    return result.scalar_one_or_none()


async def list_invitations(
    db: AsyncSession,
    organization_id: str,
    statuses: tuple[str, ...] = DEFAULT_LIST_STATUSES,
    limit: int = 50,
    offset: int = 0,
) -> tuple[list[InvitationORM], int]:
    """Organization-scoped, newest first. Returns (page, total)."""
    await _expire_stale(db, organization_id)
    await db.commit()
    where = (InvitationORM.organization_id == organization_id, InvitationORM.status.in_(statuses))
    total = (await db.execute(select(func.count()).select_from(InvitationORM).where(*where))).scalar_one()
    rows = await db.execute(
        select(InvitationORM).where(*where)
        .order_by(InvitationORM.created_at.desc(), InvitationORM.id.desc())
        .limit(limit).offset(offset)
    )
    return list(rows.scalars().all()), int(total)


async def list_pending_invitations(db: AsyncSession, organization_id: str) -> list[InvitationORM]:
    """Backward-compatible helper: pending + revoked (pre-Step-5 behaviour)."""
    rows, _ = await list_invitations(
        db, organization_id, (STATUS_PENDING, STATUS_REVOKED), limit=1000, offset=0
    )
    return rows


async def list_members(db: AsyncSession, organization_id: str) -> list[UserORM]:
    """Active members (used by the legacy ``GET /invitations/members``)."""
    result = await db.execute(
        select(UserORM)
        .where(
            UserORM.organization_id == organization_id,
            UserORM.is_active == True,  # noqa: E712
            UserORM.removed_at.is_(None),
        )
        .order_by(UserORM.created_at.desc())
    )
    return list(result.scalars().all())


# ── Revoke ───────────────────────────────────────────────────────────────────

async def revoke_invitation(
    db: AsyncSession, invitation_id: str, organization_id: str, actor_user_id: str | None = None,
) -> bool:
    invitation = await get_invitation_by_id(db, invitation_id, organization_id)
    if not invitation or invitation.status != STATUS_PENDING:
        return False
    invitation.status = STATUS_REVOKED
    record_audit(db, organization_id=organization_id, actor_user_id=actor_user_id,
                 action="invitation.revoked", resource_type="invitation", resource_id=invitation.id,
                 metadata={"email": invitation.email, "role": invitation.role})
    await db.commit()
    return True


# ── Accept ───────────────────────────────────────────────────────────────────

async def accept_invitation(
    db: AsyncSession,
    plain_token: str,
    name: str,
    password_hash: str,
) -> tuple[UserORM, str] | None:
    """Accept an invitation. Returns (user, organization_id), or None when the
    token is unknown / not pending / expired / already used.

    Raises ``InvitationError`` when the organization is suspended and
    ``InvitationConflict`` when the email is already registered. The caller
    hashes the password. The organization and role come ONLY from the stored
    invitation.
    """
    invitation = await validate_invitation_token(db, plain_token)
    if not invitation:
        return None
    invitation_id = invitation.id
    organization_id = invitation.organization_id
    role = _validated_role(invitation.role)
    email = normalize_email(invitation.email)

    org = (await db.execute(
        select(OrganizationORM).where(OrganizationORM.id == organization_id)
    )).scalar_one_or_none()
    if not org or getattr(org, "status", "active") != "active":
        raise InvitationError(
            "organization_unavailable",
            "This organization is not accepting new members right now.",
            403,
        )
    if await _email_registered(db, email):
        raise InvitationConflict("email_already_registered", EMAIL_REGISTERED_MESSAGE)

    now = utc_now()
    # Compare-and-set: exactly one concurrent acceptor moves it out of pending.
    claimed = await db.execute(
        update(InvitationORM)
        .where(
            InvitationORM.id == invitation_id,
            InvitationORM.status == STATUS_PENDING,
            InvitationORM.expires_at > now,
        )
        .values(status=STATUS_ACCEPTED, accepted_at=now, updated_at=now)
    )
    if claimed.rowcount != 1:
        await db.rollback()
        return None

    user = UserORM(
        id=make_id("USR"),
        organization_id=organization_id,
        email=email,
        name=name,
        role=role,
        is_active=True,
        password_hash=password_hash,
    )
    db.add(user)
    try:
        await db.flush()  # the audit row's actor FK needs the user row first
        record_audit(db, organization_id=organization_id, actor_user_id=user.id,
                     action="invitation.accepted", resource_type="invitation", resource_id=invitation_id,
                     metadata={"user_id": user.id, "role": role})
        await db.commit()
    except IntegrityError:
        # Lost a race with a concurrent signup/acceptance for the same email;
        # the invitation update is rolled back with it.
        await db.rollback()
        raise InvitationConflict("email_already_registered", EMAIL_REGISTERED_MESSAGE)
    await db.refresh(user)
    return user, organization_id
