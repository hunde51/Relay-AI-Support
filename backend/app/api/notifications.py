"""The portal's notifications: the company's notices plus the signed-in person's own.

Read state is per person (``notification_reads``): one teammate reading a company-wide notice
does not hide it from the others.
"""

from fastapi import APIRouter, Depends, HTTPException
from sqlalchemy import exists, func, or_, select
from sqlalchemy.exc import IntegrityError
from sqlalchemy.ext.asyncio import AsyncSession

from app.api.auth import require_portal_user
from app.db.database import get_db
from app.db.models import NotificationORM, NotificationReadORM
from app.models.base import utc_now
from app.services.notification_service import link_for

router = APIRouter(prefix="/notifications", tags=["notifications"])

LIST_LIMIT = 50


def _visible(org_id: str, user_id: str):
    return (
        NotificationORM.organization_id == org_id,
        or_(NotificationORM.user_id.is_(None), NotificationORM.user_id == user_id),
    )


def _unread(user_id: str):
    return ~exists().where(
        NotificationReadORM.notification_id == NotificationORM.id, NotificationReadORM.user_id == user_id,
    )


@router.get("")
async def list_notifications(
    db: AsyncSession = Depends(get_db),
    current_user: dict = Depends(require_portal_user),
):
    org_id, user_id = current_user["organization_id"], current_user["user_id"]
    rows = (await db.execute(
        select(NotificationORM, NotificationReadORM.read_at)
        .outerjoin(NotificationReadORM, (NotificationReadORM.notification_id == NotificationORM.id)
                   & (NotificationReadORM.user_id == user_id))
        .where(*_visible(org_id, user_id))
        .order_by(NotificationORM.created_at.desc(), NotificationORM.id.desc())
        .limit(LIST_LIMIT)
    )).all()
    return [
        {
            "id": n.id,
            "organization_id": n.organization_id,
            "user_id": n.user_id,
            "type": n.type,
            "title": n.title,
            "body": n.body,
            "link": link_for(n),
            "read_at": read_at,
            "created_at": n.created_at,
        }
        for n, read_at in rows
    ]


@router.get("/unread-count")
async def unread_count(
    db: AsyncSession = Depends(get_db),
    current_user: dict = Depends(require_portal_user),
):
    org_id, user_id = current_user["organization_id"], current_user["user_id"]
    count = (await db.execute(
        select(func.count()).select_from(NotificationORM).where(*_visible(org_id, user_id), _unread(user_id))
    )).scalar_one()
    return {"unread": count}


async def _mark(db: AsyncSession, org_id: str, user_id: str, ids: list[str]) -> int:
    now = utc_now()
    for nid in ids:
        db.add(NotificationReadORM(notification_id=nid, user_id=user_id, organization_id=org_id, read_at=now))
    try:
        await db.commit()
    except IntegrityError:                                    # read meanwhile (another tab): one by one
        await db.rollback()
        done = 0
        for nid in ids:
            db.add(NotificationReadORM(notification_id=nid, user_id=user_id, organization_id=org_id, read_at=now))
            try:
                await db.commit()
                done += 1
            except IntegrityError:
                await db.rollback()
        return done
    return len(ids)


@router.post("/{notification_id}/read")
async def mark_notification_read(
    notification_id: str,
    db: AsyncSession = Depends(get_db),
    current_user: dict = Depends(require_portal_user),
):
    org_id, user_id = current_user["organization_id"], current_user["user_id"]
    n = (await db.execute(
        select(NotificationORM).where(NotificationORM.id == notification_id, *_visible(org_id, user_id))
    )).scalar_one_or_none()
    if n is None:                                             # other companies' and other people's look absent
        raise HTTPException(status_code=404, detail="Notification not found")
    read_at = (await db.execute(select(NotificationReadORM.read_at).where(
        NotificationReadORM.notification_id == n.id, NotificationReadORM.user_id == user_id,
    ))).scalar_one_or_none()
    if read_at is None:
        await _mark(db, org_id, user_id, [n.id])
        read_at = (await db.execute(select(NotificationReadORM.read_at).where(
            NotificationReadORM.notification_id == notification_id, NotificationReadORM.user_id == user_id,
        ))).scalar_one()
    return {"id": notification_id, "read_at": read_at}


@router.post("/read-all")
async def mark_all_read(
    db: AsyncSession = Depends(get_db),
    current_user: dict = Depends(require_portal_user),
):
    org_id, user_id = current_user["organization_id"], current_user["user_id"]
    ids = (await db.execute(
        select(NotificationORM.id).where(*_visible(org_id, user_id), _unread(user_id))
    )).scalars().all()
    return {"marked": await _mark(db, org_id, user_id, list(ids))}
