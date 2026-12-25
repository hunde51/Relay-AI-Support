"""Portal session security: short-lived access JWTs + rotating refresh sessions.

* Access tokens are HS256 JWTs (same secret/library as before) carrying
  ``ver`` = ``users.token_version``, ``sid`` = refresh-session id and
  ``typ`` = "access". ``require_portal_user`` already loads the user row on
  every request, so comparing ``ver`` costs no extra query.
* Refresh tokens are opaque random strings. Only their SHA-256 hash is stored.
  Each refresh rotates the token; presenting a token that was already rotated
  is treated as theft: every session of that user is revoked and the user's
  ``token_version`` is bumped, which also kills all outstanding access tokens.

Functions here never commit unless their docstring says so; the caller owns
the transaction boundary.
"""
from __future__ import annotations

import hashlib
import secrets
from dataclasses import dataclass
from datetime import datetime, timedelta, timezone

import jwt
from sqlalchemy import select, update
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.config import settings
from app.models.base import utc_now
from app.models.org import OrganizationORM, RefreshSessionORM, UserORM

ACCESS_TOKEN_TYPE = "access"

STATUS_ACTIVE = "active"
STATUS_ROTATED = "rotated"
STATUS_REVOKED = "revoked"


class SessionError(Exception):
    """A refresh/logout failure that maps onto an API error envelope."""

    def __init__(self, status_code: int, code: str, message: str):
        super().__init__(message)
        self.status_code = status_code
        self.code = code
        self.message = message


@dataclass
class IssuedTokens:
    access_token: str
    refresh_token: str | None
    expires_in: int
    session_id: str | None

    def as_response(self) -> dict:
        body = {"access_token": self.access_token, "token_type": "bearer", "expires_in": self.expires_in}
        if self.refresh_token is not None:
            body["refresh_token"] = self.refresh_token
        return body


def access_token_ttl_seconds() -> int:
    return int(settings.ACCESS_TOKEN_TTL_MINUTES) * 60


def hash_refresh_token(raw: str) -> str:
    return hashlib.sha256(raw.encode("utf-8")).hexdigest()


def issue_access_token(user: UserORM, session_id: str | None) -> tuple[str, int]:
    ttl = access_token_ttl_seconds()
    now = datetime.now(timezone.utc)
    payload = {
        "sub": user.id,
        "org": user.organization_id,
        "role": user.role,
        "ver": int(user.token_version or 0),
        "typ": ACCESS_TOKEN_TYPE,
        "iat": now,
        "exp": now + timedelta(seconds=ttl),
    }
    if session_id:
        payload["sid"] = session_id
    return jwt.encode(payload, settings.JWT_SECRET, algorithm="HS256"), ttl


def session_deadline(signed_in_at: datetime) -> datetime:
    """The moment a sign-in ends for good, however often it was refreshed."""
    return signed_in_at + timedelta(days=int(settings.SESSION_MAX_LIFETIME_DAYS))


def _new_session(
    user: UserORM, rotated_from: str | None = None, signed_in_at: datetime | None = None
) -> tuple[RefreshSessionORM, str]:
    raw = secrets.token_urlsafe(48)
    now = utc_now()
    started = signed_in_at or now
    # Idle expiry slides with each refresh, but never past the absolute cap.
    expires_at = min(now + timedelta(days=int(settings.REFRESH_TOKEN_TTL_DAYS)), session_deadline(started))
    record = RefreshSessionORM(
        user_id=user.id,
        organization_id=user.organization_id,
        token_hash=hash_refresh_token(raw),
        status=STATUS_ACTIVE,
        expires_at=expires_at,
        rotated_from=rotated_from,
        signed_in_at=started,
    )
    return record, raw


async def start_session(db: AsyncSession, user: UserORM) -> IssuedTokens:
    """Create a refresh session + access token for ``user`` (caller commits).

    ``user`` must already be flushed so that its id and token_version exist.
    """
    record, raw = _new_session(user)
    db.add(record)
    await db.flush()
    access, ttl = issue_access_token(user, record.id)
    return IssuedTokens(access_token=access, refresh_token=raw, expires_in=ttl, session_id=record.id)


async def revoke_all_sessions(db: AsyncSession, user_id: str) -> None:
    """Revoke every live session of the user and invalidate all access tokens.

    Uses an in-database increment so concurrent bumps are never lost.
    """
    now = utc_now()
    await db.execute(
        update(RefreshSessionORM)
        .where(RefreshSessionORM.user_id == user_id, RefreshSessionORM.status == STATUS_ACTIVE)
        .values(status=STATUS_REVOKED, revoked_at=now, updated_at=now)
    )
    await bump_token_version(db, user_id)


async def bump_token_version(db: AsyncSession, user_id: str) -> None:
    await db.execute(
        update(UserORM)
        .where(UserORM.id == user_id)
        .values(token_version=UserORM.token_version + 1)
        .execution_options(synchronize_session=False)
    )


async def _load_active_principal(db: AsyncSession, user_id: str, org_id: str) -> UserORM:
    user = (
        await db.execute(
            select(UserORM).where(
                UserORM.id == user_id,
                UserORM.organization_id == org_id,
                UserORM.is_active == True,  # noqa: E712
            )
        )
    ).scalar_one_or_none()
    if not user:
        raise SessionError(401, "invalid_refresh_token", "Your session has ended. Please sign in again.")
    org = (await db.execute(select(OrganizationORM).where(OrganizationORM.id == org_id))).scalar_one_or_none()
    if not org:
        raise SessionError(401, "invalid_refresh_token", "Your session has ended. Please sign in again.")
    # Doc 20: only the owner of a suspended or closing company keeps a (restricted) session.
    if org.status != "active" and not (org.status in ("suspended", "closing") and org.owner_user_id == user.id):
        raise SessionError(403, "organization_suspended",
                           "This account has been suspended. Contact support for assistance.")
    return user


async def rotate_refresh_token(db: AsyncSession, raw: str) -> tuple[UserORM, IssuedTokens]:
    """Exchange a refresh token for a new pair. COMMITS on every outcome that
    changes state (rotation, reuse revocation, expiry).
    """
    ended = SessionError(401, "invalid_refresh_token", "Your session has ended. Please sign in again.")
    if not raw:
        raise ended

    record = (
        await db.execute(select(RefreshSessionORM).where(RefreshSessionORM.token_hash == hash_refresh_token(raw)))
    ).scalar_one_or_none()
    if not record:
        raise ended

    now = utc_now()
    if record.status == STATUS_ROTATED:
        # Replay of a token that was already exchanged: assume it was stolen.
        await revoke_all_sessions(db, record.user_id)
        await db.commit()
        raise SessionError(401, "refresh_token_reused", "Your session has ended. Please sign in again.")
    if record.status != STATUS_ACTIVE:
        raise ended
    signed_in_at = record.signed_in_at or record.created_at
    if record.expires_at <= now or (signed_in_at and session_deadline(signed_in_at) <= now):
        record.status = STATUS_REVOKED
        record.revoked_at = now
        await db.commit()
        raise SessionError(401, "refresh_token_expired", "Your session has expired. Please sign in again.")

    # Raises 401/403 without consuming the token (a suspended org may be reactivated).
    user = await _load_active_principal(db, record.user_id, record.organization_id)

    # Atomic compare-and-set: exactly one concurrent caller can consume the token.
    consumed = await db.execute(
        update(RefreshSessionORM)
        .where(RefreshSessionORM.id == record.id, RefreshSessionORM.status == STATUS_ACTIVE)
        .values(status=STATUS_ROTATED, revoked_at=now, updated_at=now)
        .execution_options(synchronize_session=False)
    )
    if consumed.rowcount != 1:
        # Lost the race: someone else presented the same token at the same time.
        # rollback() expires loaded instances, so capture the id first.
        owner_id = record.user_id
        await db.rollback()
        await revoke_all_sessions(db, owner_id)
        await db.commit()
        raise SessionError(401, "refresh_token_reused", "Your session has ended. Please sign in again.")

    new_record, new_raw = _new_session(user, rotated_from=record.id, signed_in_at=signed_in_at)
    db.add(new_record)
    await db.flush()
    access, ttl = issue_access_token(user, new_record.id)
    await db.commit()
    return user, IssuedTokens(access_token=access, refresh_token=new_raw, expires_in=ttl, session_id=new_record.id)


async def logout(
    db: AsyncSession,
    *,
    user_id: str | None,
    session_id: str | None,
    raw_refresh_token: str | None,
    all_sessions: bool,
) -> bool:
    """Revoke the caller's session (or all of them). COMMITS.

    Identity comes from a verified access token (``user_id``/``session_id``) or
    from possession of a refresh token. Returns False when neither identifies
    anything — the endpoint still answers 204 so it can't be used as an oracle.
    """
    target_session: RefreshSessionORM | None = None
    if raw_refresh_token:
        target_session = (
            await db.execute(
                select(RefreshSessionORM).where(RefreshSessionORM.token_hash == hash_refresh_token(raw_refresh_token))
            )
        ).scalar_one_or_none()
        if target_session and user_id and target_session.user_id != user_id:
            target_session = None  # never let one user revoke another's session
    if target_session is None and session_id:
        target_session = (
            await db.execute(select(RefreshSessionORM).where(RefreshSessionORM.id == session_id))
        ).scalar_one_or_none()
        if target_session and user_id and target_session.user_id != user_id:
            target_session = None

    owner = user_id or (target_session.user_id if target_session else None)
    if not owner:
        return False

    now = utc_now()
    if all_sessions:
        await db.execute(
            update(RefreshSessionORM)
            .where(RefreshSessionORM.user_id == owner, RefreshSessionORM.status == STATUS_ACTIVE)
            .values(status=STATUS_REVOKED, revoked_at=now, updated_at=now)
        )
    elif target_session is not None and target_session.status == STATUS_ACTIVE:
        target_session.status = STATUS_REVOKED
        target_session.revoked_at = now
    # Outstanding access tokens for this user die immediately; other devices
    # transparently obtain a fresh one with their own refresh token.
    await bump_token_version(db, owner)
    await db.commit()
    return True
