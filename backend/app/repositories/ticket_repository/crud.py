"""Ticket persistence helpers. Business rules live in ``app.services.ticket_service``
and ``app.core.ticket_policy`` (doc 14); nothing here commits."""
import math

from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.tenant import resolve_org_id
from app.core.ticket_policy import Actor
from app.db.models import TicketEventORM, TicketORM
from app.models.base import utc_now
from app.schemas.ticket import TicketFilters


async def get_all(db: AsyncSession, filters: TicketFilters, current_user: dict | None = None):
    q = select(TicketORM).where(TicketORM.organization_id == resolve_org_id(current_user))
    if filters.status:
        q = q.where(TicketORM.status == filters.status)
    if filters.priority:
        q = q.where(TicketORM.priority == filters.priority)
    if filters.category:
        q = q.where(TicketORM.category == filters.category)
    if filters.assignee_id:
        q = q.where(TicketORM.assignee_id == filters.assignee_id)
    if filters.customer_id:
        q = q.where(TicketORM.customer_id == filters.customer_id)
    if filters.environment:
        q = q.where(TicketORM.environment == filters.environment)
    if filters.created_from:
        q = q.where(TicketORM.created_at >= filters.created_from)
    if filters.created_to:
        q = q.where(TicketORM.created_at <= filters.created_to)
    if filters.search:
        term = f"%{filters.search}%"
        q = q.where(TicketORM.title.ilike(term) | TicketORM.message.ilike(term) | TicketORM.id.ilike(term))

    total_result = await db.execute(select(func.count()).select_from(q.subquery()))
    total = total_result.scalar_one()

    if filters.sort == "created_at_asc":
        q = q.order_by(TicketORM.created_at.asc(), TicketORM.id.asc())
    elif filters.sort == "updated_at_desc":
        q = q.order_by(TicketORM.updated_at.desc(), TicketORM.id.desc())
    else:
        q = q.order_by(TicketORM.created_at.desc(), TicketORM.id.desc())

    offset = (filters.page - 1) * filters.page_size
    q = q.offset(offset).limit(filters.page_size)
    result = await db.execute(q)
    items = result.scalars().all()

    return items, total, math.ceil(total / filters.page_size) if total else 0


async def get_by_id(db: AsyncSession, ticket_id: str) -> TicketORM | None:
    result = await db.execute(select(TicketORM).where(TicketORM.id == ticket_id))
    return result.scalar_one_or_none()


async def get_by_id_scoped(
    db: AsyncSession, ticket_id: str, organization_id: str, environment: str | None = None,
) -> TicketORM | None:
    """Fetch a ticket with the tenant predicate baked in.

    This is the preferred read path: it cannot return another org's ticket
    even when a caller forgets a follow-up ownership check.
    """
    q = select(TicketORM).where(
        TicketORM.id == ticket_id,
        TicketORM.organization_id == organization_id,
    )
    if environment is not None:  # API keys: their own data environment only
        q = q.where(TicketORM.environment == environment)
    result = await db.execute(q)
    return result.scalar_one_or_none()


async def get_for_update(
    db: AsyncSession, ticket_id: str, organization_id: str | None = None,
) -> TicketORM | None:
    """Load and row-lock a ticket for a mutation (``SELECT … FOR UPDATE``).

    ``populate_existing`` refreshes an instance already in the session, so the
    rules always see the committed state, not a stale copy.
    """
    q = select(TicketORM).where(TicketORM.id == ticket_id)
    if organization_id is not None:
        q = q.where(TicketORM.organization_id == organization_id)
    result = await db.execute(q.with_for_update().execution_options(populate_existing=True))
    return result.scalar_one_or_none()


async def id_exists(db: AsyncSession, ticket_id: str) -> bool:
    result = await db.execute(select(TicketORM.id).where(TicketORM.id == ticket_id))
    return result.first() is not None


def add_event(
    db: AsyncSession,
    ticket: TicketORM,
    actor: Actor,
    event_type: str,
    old_value=None,
    new_value=None,
    metadata: dict | None = None,
) -> TicketEventORM:
    event = TicketEventORM(
        ticket_id=ticket.id,
        actor_type=actor.type,
        actor_user_id=actor.user_id,
        event_type=event_type,
        old_value=None if old_value is None else str(old_value),
        new_value=None if new_value is None else str(new_value),
        metadata_json=actor.event_metadata(metadata),
        created_at=utc_now(),
    )
    db.add(event)
    return event
