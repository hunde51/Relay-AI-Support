from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import AsyncSession

from app.db.models import TicketMessageORM


async def get_messages(db: AsyncSession, ticket_id: str) -> list[TicketMessageORM]:
    result = await db.execute(
        select(TicketMessageORM)
        .where(TicketMessageORM.ticket_id == ticket_id)
        .order_by(TicketMessageORM.created_at, TicketMessageORM.id)
    )
    return result.scalars().all()


async def get_public_messages(db: AsyncSession, ticket_id: str, *, page: int, page_size: int) -> tuple[list, int]:
    """One page of the messages the customer can see, oldest first, and their total."""
    visible = (TicketMessageORM.ticket_id == ticket_id, TicketMessageORM.is_internal.is_(False))
    total = (await db.execute(select(func.count()).select_from(TicketMessageORM).where(*visible))).scalar_one()
    rows = (await db.execute(
        select(TicketMessageORM).where(*visible).order_by(TicketMessageORM.created_at, TicketMessageORM.id)
        .offset((page - 1) * page_size).limit(page_size)
    )).scalars().all()
    return list(rows), total
