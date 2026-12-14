from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.db.models import TicketMessageORM


async def get_messages(db: AsyncSession, ticket_id: str) -> list[TicketMessageORM]:
    result = await db.execute(
        select(TicketMessageORM)
        .where(TicketMessageORM.ticket_id == ticket_id)
        .order_by(TicketMessageORM.created_at, TicketMessageORM.id)
    )
    return result.scalars().all()
