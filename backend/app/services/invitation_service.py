"""Invitation token generation, verification, and management."""
from __future__ import annotations

import hashlib
import secrets
from datetime import datetime, timedelta

from sqlalchemy import select, or_
from sqlalchemy.exc import IntegrityError
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.identity import normalize_email, validate_email
from app.db.models import InvitationORM, UserORM, OrganizationORM, make_id, utc_now


class InvitationConflict(ValueError):
    """The invitation cannot proceed because the identity already exists."""

    def __init__(self, code: str, message: str) -> None:
        super().__init__(message)
        self.code = code
        self.message = message


EMAIL_REGISTERED_MESSAGE = "This email address is already registered with RelayAI."


async def _email_registered(db: AsyncSession, email: str) -> bool:
    """Users are globally unique by normalized email (one organization per user)."""
    result = await db.execute(select(UserORM.id).where(UserORM.email == email).limit(1))
    return result.first() is not None

INVITE_TOKEN_BYTES = 32
INVITE_EXPIRY_DAYS = 7
from app.core.rbac import INVITABLE_ROLES

ALLOWED_ROLES = INVITABLE_ROLES


def _generate_token() -> tuple[str, str]:
    """Return (plain_token, token_hash)."""
    plain = secrets.token_urlsafe(INVITE_TOKEN_BYTES)
    token_hash = hashlib.sha256(plain.encode()).hexdigest()
    return plain, token_hash


def _hash_token(plain: str) -> str:
    return hashlib.sha256(plain.encode()).hexdigest()


async def create_invitation(
    db: AsyncSession,
    organization_id: str,
    email: str,
    role: str,
    invited_by_user_id: str,
) -> tuple[InvitationORM, str]:
    """Create a pending invitation. Returns (orm, plain_token). plain_token shown once."""
    if role not in ALLOWED_ROLES:
        raise ValueError(f"Invalid role: {role}. Must be one of {ALLOWED_ROLES}")

    email = validate_email(email)  # raises IdentityValidationError

    existing = await db.execute(
        select(InvitationORM).where(
            InvitationORM.organization_id == organization_id,
            InvitationORM.email == email,
            InvitationORM.status == "pending",
        )
    )
    if existing.scalar_one_or_none():
        raise ValueError("A pending invitation already exists for this email")

    existing_user = await db.execute(
        select(UserORM).where(
            UserORM.organization_id == organization_id,
            UserORM.email == email,
        )
    )
    if existing_user.scalar_one_or_none():
        raise ValueError("A user with this email already exists in the organization")

    # Email belongs to a user in another organization: never create a second
    # account for it (multi-organization membership is not supported).
    if await _email_registered(db, email):
        raise InvitationConflict("email_already_registered", EMAIL_REGISTERED_MESSAGE)

    plain_token, token_hash = _generate_token()
    expires_at = utc_now() + timedelta(days=INVITE_EXPIRY_DAYS)

    invitation = InvitationORM(
        id=make_id("INV"),
        organization_id=organization_id,
        email=email,
        role=role,
        token_hash=token_hash,
        invited_by_user_id=invited_by_user_id,
        status="pending",
        expires_at=expires_at,
    )
    db.add(invitation)
    await db.commit()
    await db.refresh(invitation)
    return invitation, plain_token


async def validate_invitation_token(db: AsyncSession, plain_token: str) -> InvitationORM | None:
    """Validate a plain invitation token. Returns the InvitationORM if valid, None otherwise."""
    token_hash = _hash_token(plain_token)
    now = utc_now()

    result = await db.execute(
        select(InvitationORM).where(
            InvitationORM.token_hash == token_hash,
            InvitationORM.status == "pending",
        )
    )
    invitation = result.scalar_one_or_none()
    if not invitation:
        return None
    if invitation.expires_at < now:
        invitation.status = "expired"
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


async def list_pending_invitations(
    db: AsyncSession, organization_id: str
) -> list[InvitationORM]:
    now = utc_now()
    # Mark expired invitations lazily
    expired = await db.execute(
        select(InvitationORM).where(
            InvitationORM.organization_id == organization_id,
            InvitationORM.status == "pending",
            InvitationORM.expires_at < now,
        )
    )
    expired_rows = list(expired.scalars().all())
    for inv in expired_rows:
        inv.status = "expired"
    if expired_rows:
        await db.commit()

    result = await db.execute(
        select(InvitationORM)
        .where(
            InvitationORM.organization_id == organization_id,
            or_(InvitationORM.status == "pending", InvitationORM.status == "revoked"),
        )
        .order_by(InvitationORM.created_at.desc())
    )
    return list(result.scalars().all())


async def list_members(db: AsyncSession, organization_id: str) -> list[UserORM]:
    result = await db.execute(
        select(UserORM)
        .where(
            UserORM.organization_id == organization_id,
            UserORM.is_active == True,  # noqa: E712
        )
        .order_by(UserORM.created_at.desc())
    )
    return list(result.scalars().all())


async def revoke_invitation(db: AsyncSession, invitation_id: str, organization_id: str) -> bool:
    invitation = await get_invitation_by_id(db, invitation_id, organization_id)
    if not invitation:
        return False
    if invitation.status != "pending":
        return False
    invitation.status = "revoked"
    await db.commit()
    return True


async def accept_invitation(
    db: AsyncSession,
    plain_token: str,
    name: str,
    password_hash: str,
) -> tuple[UserORM, str] | None:
    """Accept an invitation. Returns (user, organization_id) if successful, None otherwise.

    Raises ``InvitationConflict`` when the invited email is already registered
    (in this or any other organization) — no duplicate user is ever created.
    Caller must hash the password before calling this function.
    """
    invitation = await validate_invitation_token(db, plain_token)
    if not invitation:
        return None

    # Normalize defensively: invitations created before normalization was
    # enforced may carry mixed-case addresses.
    email = normalize_email(invitation.email)

    # Global check (users are unique by email across RelayAI)
    if await _email_registered(db, email):
        raise InvitationConflict("email_already_registered", EMAIL_REGISTERED_MESSAGE)

    user = UserORM(
        id=make_id("USR"),
        organization_id=invitation.organization_id,
        email=email,
        name=name,
        role=invitation.role,
        is_active=True,
        password_hash=password_hash,
    )
    db.add(user)
    invitation.status = "accepted"
    invitation.accepted_at = utc_now()
    try:
        await db.commit()
    except IntegrityError:
        # Lost a race with a concurrent signup/acceptance for the same email:
        # the database unique index is the final authority.
        await db.rollback()
        raise InvitationConflict("email_already_registered", EMAIL_REGISTERED_MESSAGE)
    await db.refresh(user)
    return user, invitation.organization_id
