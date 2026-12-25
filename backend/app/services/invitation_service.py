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

Doc 18 additions:
* Delivery: ``email_status`` (pending_send → sent / failed / not_configured) is
  recorded after the commit that created the invitation; the email is never sent
  inside the transaction.
* Resend of a PENDING invitation stores the new token in ``pending_token_hash``
  and swaps it in only when the email was sent, so a failed resend never kills
  the working link. An EXPIRED invitation has no working link: it is reissued
  (new token, new expiry, seat check) before sending.
* Throttles: 60 s between sends of one invitation, 5 resends per 24 h, 50 new
  invitations per organization per hour.
* Copy-link fallback (``create_link``) rotates the token and returns it once.
* Revoke is a conditional UPDATE (pending → revoked); it can't overwrite an
  acceptance that won the race.
* Seats (``billing_service.ensure_seat_available``) are checked under
  ``lock_organization`` on create, reissue, link of an expired invitation and
  accept.
* Audit metadata carries ``email_fingerprint``, never the address; non-pending
  invitations older than 90 days are anonymised.
"""
from __future__ import annotations

import hashlib
import secrets
from datetime import datetime, timedelta

from sqlalchemy import func, select, update
from sqlalchemy.exc import IntegrityError
from sqlalchemy.ext.asyncio import AsyncSession

from app.core import team_policy as tp
from app.core.identity import normalize_email, validate_email
from app.core.rbac import INVITABLE_ROLES, CompanyRole, parse_role
from app.core.team_policy import TeamRuleError
from app.db.models import InvitationORM, OrganizationORM, UserORM, make_id, utc_now
from app.models.audit import AuditLogORM
from app.services.audit_service import email_fingerprint, record_audit
from app.services.billing_service import ensure_seat_available
from app.services.organization_service import accepts_new_members, lock_organization

INVITE_TOKEN_BYTES = 32
INVITE_EXPIRY_DAYS = 7
ALLOWED_ROLES = INVITABLE_ROLES

STATUS_PENDING = "pending"
STATUS_ACCEPTED = "accepted"
STATUS_EXPIRED = "expired"
STATUS_REVOKED = "revoked"
DEFAULT_LIST_STATUSES = (STATUS_PENDING, STATUS_EXPIRED, STATUS_REVOKED)

# Neutral (doc 18, T7): must not reveal that the address belongs to an account.
EMAIL_REGISTERED_MESSAGE = tp.EMAIL_NOT_INVITABLE_MESSAGE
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


# ── Shared checks ────────────────────────────────────────────────────────────

async def _locked_available_org(db: AsyncSession, organization_id: str) -> OrganizationORM:
    """Lock the organization; 403 organization_unavailable when suspended or closing."""
    org = await lock_organization(db, organization_id)
    if not accepts_new_members(org):
        await db.rollback()
        raise TeamRuleError("organization_unavailable", 403)
    return org


async def _require_owner_for_admin(db: AsyncSession, org: OrganizationORM, role: str, actor_user_id: str) -> None:
    """Admin invitations grant admin rights: owner only (doc 18)."""
    if role == CompanyRole.ADMIN.value and (not org.owner_user_id or org.owner_user_id != actor_user_id):
        await db.rollback()
        raise TeamRuleError("owner_required", 403)


async def _check_hourly_rate(db: AsyncSession, organization_id: str) -> None:
    since = utc_now() - timedelta(hours=1)
    created = (await db.execute(
        select(func.count()).select_from(InvitationORM).where(
            InvitationORM.organization_id == organization_id, InvitationORM.created_at > since,
        )
    )).scalar_one()
    if created >= tp.INVITATIONS_PER_HOUR:
        await db.rollback()
        raise TeamRuleError("invitation_rate_limited", 429, headers={"Retry-After": "3600"},
                            limit=tp.INVITATIONS_PER_HOUR)


async def _other_pending_exists(db: AsyncSession, invitation: InvitationORM) -> bool:
    return (await db.execute(select(InvitationORM.id).where(
        InvitationORM.organization_id == invitation.organization_id,
        InvitationORM.email == invitation.email,
        InvitationORM.status == STATUS_PENDING,
        InvitationORM.id != invitation.id,
    ))).first() is not None


def _is_expired(invitation: InvitationORM, now: datetime) -> bool:
    return invitation.status == STATUS_EXPIRED or (
        invitation.status == STATUS_PENDING and invitation.expires_at <= now
    )


def _audit_meta(invitation: InvitationORM, **extra) -> dict:
    return {"email_fingerprint": email_fingerprint(invitation.email), "role": invitation.role, **extra}


# ── Create ───────────────────────────────────────────────────────────────────

async def create_invitation(
    db: AsyncSession,
    organization_id: str,
    email: str,
    role: str,
    invited_by_user_id: str,
) -> tuple[InvitationORM, str]:
    """Create a pending invitation (email_status pending_send). Returns (orm, plain_token);
    COMMITS. The caller sends the email and calls ``record_email_result``."""
    role = _validated_role(role)
    email = validate_email(email)  # raises IdentityValidationError

    org = await _locked_available_org(db, organization_id)
    await _require_owner_for_admin(db, org, role, invited_by_user_id)
    if (await db.execute(select(UserORM.id).where(
        UserORM.organization_id == organization_id, UserORM.email == email,
    ))).first():
        await db.rollback()
        raise InvitationConflict("member_exists", "A user with this email already exists in the organization")
    # Email belongs to a user in another organization: never create a second
    # account for it (multi-organization membership is not supported).
    if await _email_registered(db, email):
        await db.rollback()
        raise InvitationConflict("email_already_registered", EMAIL_REGISTERED_MESSAGE)

    # A stale pending row would otherwise block the partial unique index.
    await _expire_stale(db, organization_id, email)
    if (await db.execute(select(InvitationORM.id).where(
        InvitationORM.organization_id == organization_id,
        InvitationORM.email == email,
        InvitationORM.status == STATUS_PENDING,
    ))).first():
        await db.rollback()
        raise InvitationConflict("invitation_pending", PENDING_EXISTS_MESSAGE)
    await _check_hourly_rate(db, organization_id)
    await ensure_seat_available(db, organization_id)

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
        email_status=tp.EMAIL_PENDING_SEND,
        email_send_count=0,
        invited_as_owner=False,
    )
    db.add(invitation)
    record_audit(db, organization_id=organization_id, actor_user_id=invited_by_user_id,
                 action="invitation.created", resource_type="invitation", resource_id=invitation.id,
                 metadata=_audit_meta(invitation))
    try:
        await db.commit()
    except IntegrityError:
        # A concurrent request created the pending invitation first.
        await db.rollback()
        raise InvitationConflict("invitation_pending", PENDING_EXISTS_MESSAGE)
    await db.refresh(invitation)
    return invitation, plain_token


# ── Delivery result ──────────────────────────────────────────────────────────

async def record_email_result(
    db: AsyncSession, invitation_id: str, email_status: str, error_code: str | None = None,
    *, pending_token_hash: str | None = None,
) -> InvitationORM | None:
    """Persist the outcome of an invitation email sent after commit. COMMITS.

    With ``pending_token_hash`` (resend of a pending invitation) the new token replaces the
    old one — with a fresh 7-day expiry — only if the email was sent and the invitation is
    still pending with that same pending token; otherwise the pending token is dropped and
    the previous link keeps working.
    """
    now = utc_now()
    sent = email_status == tp.EMAIL_SENT
    values: dict = {"email_status": email_status, "email_last_error_code": None if sent else error_code,
                    "updated_at": now}
    if sent:
        values.update(email_last_sent_at=now, email_send_count=InvitationORM.email_send_count + 1)
    where = [InvitationORM.id == invitation_id]
    if pending_token_hash is not None:
        where += [InvitationORM.pending_token_hash == pending_token_hash, InvitationORM.status == STATUS_PENDING]
        values["pending_token_hash"] = None
        if sent:
            values.update(token_hash=pending_token_hash,
                          expires_at=now + timedelta(days=INVITE_EXPIRY_DAYS))
    await db.execute(update(InvitationORM).where(*where).values(**values)
                     .execution_options(synchronize_session=False))
    await db.commit()
    return (await db.execute(
        select(InvitationORM).where(InvitationORM.id == invitation_id).execution_options(populate_existing=True)
    )).scalar_one_or_none()


# ── Resend / reissue ─────────────────────────────────────────────────────────

async def _resend_throttle(db: AsyncSession, invitation: InvitationORM, now: datetime) -> None:
    attempts = (await db.execute(
        select(AuditLogORM.created_at).where(
            AuditLogORM.resource_type == "invitation",
            AuditLogORM.resource_id == invitation.id,
            AuditLogORM.action == "invitation.resent",
            AuditLogORM.created_at > now - tp.RESEND_WINDOW,
        )
    )).scalars().all()
    last = max([t for t in [invitation.email_last_sent_at, *attempts] if t is not None], default=None)
    if last is not None and now - last < tp.RESEND_MIN_INTERVAL:
        await db.rollback()
        wait = max(1, int((tp.RESEND_MIN_INTERVAL - (now - last)).total_seconds()) + 1)
        raise TeamRuleError("invitation_resend_too_soon", 429, headers={"Retry-After": str(wait)},
                            retry_after_seconds=wait)
    if len(attempts) >= tp.RESEND_MAX_PER_WINDOW:
        await db.rollback()
        raise TeamRuleError("invitation_resend_limit", 429, headers={"Retry-After": "3600"},
                            limit=tp.RESEND_MAX_PER_WINDOW)


async def resend_invitation(
    db: AsyncSession, invitation_id: str, organization_id: str, actor_user_id: str,
) -> tuple[InvitationORM, str, str | None]:
    """Prepare a resend. Returns (invitation, plain_token, pending_token_hash); COMMITS.

    * pending → the new token is parked in ``pending_token_hash``; ``record_email_result``
      swaps it in only if the email is sent (``pending_token_hash`` is returned for that).
    * expired → reissued at once (new token, 7-day expiry, seat check); ``None`` is returned.
    Revoked or accepted invitations → 409 (create a new one instead).
    """
    org = await _locked_available_org(db, organization_id)
    invitation = await get_invitation_by_id(db, invitation_id, organization_id)
    if not invitation:
        await db.rollback()
        raise InvitationError("invitation_not_found", "Invitation not found", 404)
    if invitation.status not in (STATUS_PENDING, STATUS_EXPIRED):
        status = invitation.status
        await db.rollback()
        raise InvitationError(
            "invitation_not_resendable",
            f"A {status} invitation cannot be resent; create a new invitation instead.",
        )
    await _require_owner_for_admin(db, org, invitation.role, actor_user_id)
    if await _email_registered(db, normalize_email(invitation.email)):
        await db.rollback()
        raise InvitationConflict("email_already_registered", EMAIL_REGISTERED_MESSAGE)
    now = utc_now()
    await _resend_throttle(db, invitation, now)

    was_expired = _is_expired(invitation, now)
    plain_token, token_hash = _generate_token()
    pending_hash: str | None
    if was_expired:
        if await _other_pending_exists(db, invitation):
            await db.rollback()
            raise InvitationConflict("invitation_pending", PENDING_EXISTS_MESSAGE)
        invitation.status = STATUS_EXPIRED  # not counted as a seat by the check below
        await db.flush()
        await ensure_seat_available(db, organization_id)
        invitation.token_hash = token_hash
        invitation.pending_token_hash = None
        invitation.status = STATUS_PENDING
        invitation.expires_at = now + timedelta(days=INVITE_EXPIRY_DAYS)
        pending_hash = None
    else:
        invitation.pending_token_hash = token_hash
        pending_hash = token_hash
    invitation.email_status = tp.EMAIL_PENDING_SEND
    record_audit(db, organization_id=organization_id, actor_user_id=actor_user_id,
                 action="invitation.resent", resource_type="invitation", resource_id=invitation.id,
                 metadata=_audit_meta(invitation, reissued_after_expiry=was_expired))
    try:
        await db.commit()
    except IntegrityError:
        # Reissuing an expired invitation while another one became pending.
        await db.rollback()
        raise InvitationConflict("invitation_pending", PENDING_EXISTS_MESSAGE)
    await db.refresh(invitation)
    return invitation, plain_token, pending_hash


# ── Copy-link fallback ───────────────────────────────────────────────────────

async def create_link(
    db: AsyncSession, invitation_id: str, organization_id: str, actor_user_id: str,
) -> tuple[InvitationORM, str]:
    """Issue a fresh token for the admin to hand over themselves. COMMITS.

    The token is rotated (only its hash is stored, the old one can't be shown again), so a
    link sent earlier by email stops working. An expired invitation is reissued (seat check).
    """
    org = await _locked_available_org(db, organization_id)
    invitation = await get_invitation_by_id(db, invitation_id, organization_id)
    if not invitation:
        await db.rollback()
        raise TeamRuleError("invitation_not_found", 404)
    if invitation.status not in (STATUS_PENDING, STATUS_EXPIRED):
        status = invitation.status
        await db.rollback()
        raise TeamRuleError("invitation_not_resendable", 409, status=status)
    await _require_owner_for_admin(db, org, invitation.role, actor_user_id)
    if await _email_registered(db, normalize_email(invitation.email)):
        await db.rollback()
        raise InvitationConflict("email_already_registered", EMAIL_REGISTERED_MESSAGE)
    now = utc_now()
    was_expired = _is_expired(invitation, now)
    if was_expired:
        if await _other_pending_exists(db, invitation):
            await db.rollback()
            raise InvitationConflict("invitation_pending", PENDING_EXISTS_MESSAGE)
        invitation.status = STATUS_EXPIRED
        await db.flush()
        await ensure_seat_available(db, organization_id)
        invitation.expires_at = now + timedelta(days=INVITE_EXPIRY_DAYS)
    plain_token, token_hash = _generate_token()
    invitation.token_hash = token_hash
    invitation.pending_token_hash = None
    invitation.status = STATUS_PENDING
    record_audit(db, organization_id=organization_id, actor_user_id=actor_user_id,
                 action="invitation.link_created", resource_type="invitation", resource_id=invitation.id,
                 metadata=_audit_meta(invitation, reissued_after_expiry=was_expired))
    try:
        await db.commit()
    except IntegrityError:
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
) -> InvitationORM:
    """pending → revoked as ONE conditional UPDATE. COMMITS.

    404 invitation_not_found (unknown or another organization's), 409
    invitation_already_accepted (with accepted_user_id) when an acceptance won,
    409 invitation_not_pending otherwise.
    """
    # Same lock order as accept (organization row, then invitation row): without it the
    # audit row's FK to organizations would wait on accept's FOR UPDATE → deadlock.
    await lock_organization(db, organization_id)
    now = utc_now()
    result = await db.execute(
        update(InvitationORM)
        .where(
            InvitationORM.id == invitation_id,
            InvitationORM.organization_id == organization_id,
            InvitationORM.status == STATUS_PENDING,
        )
        .values(status=STATUS_REVOKED, revoked_at=now, revoked_by_user_id=actor_user_id,
                pending_token_hash=None, updated_at=now)
        .execution_options(synchronize_session=False)
    )
    invitation = (await db.execute(
        select(InvitationORM).where(
            InvitationORM.id == invitation_id, InvitationORM.organization_id == organization_id,
        ).execution_options(populate_existing=True)
    )).scalar_one_or_none()
    if result.rowcount != 1:
        status = invitation.status if invitation else None
        accepted_user_id = invitation.accepted_user_id if invitation else None
        await db.rollback()
        if status is None:
            raise TeamRuleError("invitation_not_found", 404)
        if status == STATUS_ACCEPTED:
            raise TeamRuleError("invitation_already_accepted", 409, accepted_user_id=accepted_user_id)
        raise TeamRuleError("invitation_not_pending", 409, status=status)
    record_audit(db, organization_id=organization_id, actor_user_id=actor_user_id,
                 action="invitation.revoked", resource_type="invitation", resource_id=invitation_id,
                 metadata=_audit_meta(invitation))
    await db.commit()
    return invitation


# ── Accept ───────────────────────────────────────────────────────────────────

async def accept_invitation(
    db: AsyncSession,
    plain_token: str,
    name: str,
    password_hash: str,
) -> tuple[UserORM, str] | None:
    """Accept an invitation. Returns (user, organization_id), or None when the
    token is unknown / not pending / expired / already used.

    Raises 403 organization_unavailable (suspended or closing), 409 seat_limit_reached and
    ``InvitationConflict`` when the email is already registered. The caller hashes the
    password. The organization and role come ONLY from the stored invitation.
    """
    invitation = await validate_invitation_token(db, plain_token)
    if not invitation:
        return None
    invitation_id = invitation.id
    organization_id = invitation.organization_id
    role = _validated_role(invitation.role)
    email = normalize_email(invitation.email)
    as_owner = bool(invitation.invited_as_owner) and role == CompanyRole.ADMIN.value

    org = await lock_organization(db, organization_id)
    if not accepts_new_members(org):
        await db.rollback()
        raise InvitationError(
            "organization_unavailable",
            "This organization is not accepting new members right now.",
            403,
        )
    if await _email_registered(db, email):
        await db.rollback()
        raise InvitationConflict("email_already_registered", EMAIL_REGISTERED_MESSAGE)

    now = utc_now()
    user_id = make_id("USR")
    # Compare-and-set: exactly one concurrent acceptor moves it out of pending.
    claimed = await db.execute(
        update(InvitationORM)
        .where(
            InvitationORM.id == invitation_id,
            InvitationORM.status == STATUS_PENDING,
            InvitationORM.expires_at > now,
        )
        .values(status=STATUS_ACCEPTED, accepted_at=now, pending_token_hash=None, updated_at=now)
    )
    if claimed.rowcount != 1:
        await db.rollback()
        return None
    # The invitation held a seat; it becomes a member only while members stay within the
    # limit (other pending invitations don't block it). Rolls back on failure.
    await ensure_seat_available(db, organization_id, count_pending=False)

    user = UserORM(
        id=user_id,
        organization_id=organization_id,
        email=email,
        name=name,
        role=role,
        is_active=True,
        password_hash=password_hash,
        email_verified_at=utc_now(),  # the invitation link reached this address
    )
    db.add(user)
    try:
        await db.flush()  # the audit row's actor FK (and accepted_user_id's) needs the user row first
        await db.execute(
            update(InvitationORM).where(InvitationORM.id == invitation_id).values(accepted_user_id=user.id)
        )
        if as_owner:
            org.owner_user_id = user.id
        record_audit(db, organization_id=organization_id, actor_user_id=user.id,
                     action="invitation.accepted", resource_type="invitation", resource_id=invitation_id,
                     metadata={"user_id": user.id, "role": role, "as_owner": as_owner})
        from app.services import notification_service

        notification_service.add(
            db, organization_id, "member_joined", f"{name or email} joined your team",
            f"{email} accepted the invitation as {role}.", link="/team")
        await db.commit()
    except IntegrityError:
        # Lost a race with a concurrent signup/acceptance for the same email;
        # the invitation update is rolled back with it.
        await db.rollback()
        raise InvitationConflict("email_already_registered", EMAIL_REGISTERED_MESSAGE)
    await db.refresh(user)
    return user, organization_id


# ── Retention (doc 18) ───────────────────────────────────────────────────────

ANONYMISED_EMAIL_DOMAIN = "anonymised.invalid"


async def anonymise_old_invitations(db: AsyncSession, now: datetime | None = None, batch: int = 500) -> int:
    """Replace the email of non-pending invitations untouched for 90 days. COMMITS.

    Pending invitations are never touched (they still need their address).
    """
    cutoff = (now or utc_now()) - tp.INVITATION_ANONYMISE_AFTER
    rows = (await db.execute(
        select(InvitationORM).where(
            InvitationORM.status != STATUS_PENDING,
            InvitationORM.updated_at < cutoff,
            InvitationORM.email.not_like(f"%@{ANONYMISED_EMAIL_DOMAIN}"),
        ).limit(batch)
    )).scalars().all()
    for inv in rows:
        inv.email = f"invitation+{inv.id.lower()}@{ANONYMISED_EMAIL_DOMAIN}"
        inv.pending_token_hash = None
    if rows:
        await db.commit()
    return len(rows)


async def purge_closed_organizations(db: AsyncSession, now: datetime | None = None,
        organization_ids: list[str] | None = None) -> int:
    """Closure purge (30 days, shared rule with docs 13/15/17): delete every invitation of
    closed organizations, one audited commit per organization. Returns the rows deleted."""
    from sqlalchemy import delete

    from app.services.knowledge_service import closed_organization_ids

    total = 0
    for org_id in await closed_organization_ids(db, now, organization_ids):
        result = await db.execute(
            delete(InvitationORM).where(InvitationORM.organization_id == org_id)
            .execution_options(synchronize_session=False)
        )
        deleted = int(result.rowcount or 0)
        if not deleted:
            continue
        total += deleted
        record_audit(db, organization_id=org_id, actor_user_id=None, action="invitations.organization_purged",
                     resource_type="organization", resource_id=org_id, metadata={"invitations": deleted})
        await db.commit()
    return total
