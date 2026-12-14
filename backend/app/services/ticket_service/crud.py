from sqlalchemy.ext.asyncio import AsyncSession
from app.schemas.ticket import TicketCreate, TicketFilters, TicketUpdate
from app.repositories import ticket_repository
from app.core.ws_manager import manager
from app.services.ticket_service.webhook import _fire_webhook
from app.services.usage_service import increment_tickets_created
from app.services.billing_service import check_ticket_limit


async def create_ticket(
    db: AsyncSession,
    data: TicketCreate,
    current_user: dict | None = None,
    source: str | None = None,
    customer_id: str | None = None,
    organization_id: str | None = None,
    environment: str = "production",
):
    org_id = organization_id or (
        current_user.get("organization_id") if current_user else None
    )
    if org_id:
        await check_ticket_limit(db, org_id)

    ticket = await ticket_repository.create(
        db, data, current_user=current_user, source=source, customer_id=customer_id,
        organization_id=org_id, environment=environment,
    )
    if org_id:
        await manager.broadcast_ticket(org_id, {"event": "ticket_created", "ticket_id": ticket.id, "status": ticket.status})
    await _fire_webhook(db, ticket, "ticket.created")
    if org_id:
        await increment_tickets_created(db, org_id)
    return ticket


async def get_all_tickets(db: AsyncSession, filters: TicketFilters, current_user: dict | None = None):
    return await ticket_repository.get_all(db, filters, current_user=current_user)


async def get_ticket(
    db: AsyncSession, ticket_id: str, organization_id: str | None = None, environment: str | None = None,
):
    if organization_id:
        return await ticket_repository.get_by_id_scoped(db, ticket_id, organization_id, environment)
    return await ticket_repository.get_by_id(db, ticket_id)


async def update_ticket(db: AsyncSession, ticket_id: str, data: TicketUpdate):
    ticket = await ticket_repository.update(db, ticket_id, data)
    if ticket:
        await manager.broadcast_ticket(ticket.organization_id or "", {"event": "ticket_updated", "ticket_id": ticket.id, "status": ticket.status})
        await _fire_webhook(db, ticket, "ticket.updated")
    return ticket
