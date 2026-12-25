"""Housekeeping for self-signups waiting for their email code."""
from __future__ import annotations

from sqlalchemy import delete
from sqlalchemy.ext.asyncio import AsyncSession

from app.models.base import utc_now
from app.models.pending_signup import PendingSignupORM


async def purge_expired_pending_signups(db: AsyncSession) -> int:
    """Delete signups whose code was never entered in time. COMMITS.

    A pending row holds a password hash, a name and a company name for someone
    who never finished signing up; it must not outlive its expiry.
    """
    result = await db.execute(delete(PendingSignupORM).where(PendingSignupORM.expires_at <= utc_now()))
    await db.commit()
    return int(result.rowcount or 0)
