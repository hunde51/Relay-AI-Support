from datetime import datetime
from typing import Optional

from fastapi import APIRouter, Depends, Header, HTTPException, Query, Response
from pydantic import BaseModel, Field
from sqlalchemy.ext.asyncio import AsyncSession

from app.api.auth import require_permission, require_portal_user
from app.core import ticket_policy as tp
from app.core.rbac import Permission
from app.core.ticket_policy import Actor
from app.db.database import get_db
from app.models.ticket import TicketCategory, TicketPriority, TicketStatus
from app.schemas.ticket import (
    MessageCreate,
    MessageResponse,
    PaginatedTickets,
    TicketCreate,
    TicketEventResponse,
    TicketFilters,
    TicketResponse,
    TicketUpdate,
)
from app.services import ticket_service

router = APIRouter(prefix="/tickets", tags=["tickets"])

# Business-rule errors (TicketRuleError) are rendered by the handler in
# app/main.py as {"detail": {"code": ..., "message": ...}} (doc 14).


async def _get_org_ticket_or_404(db: AsyncSession, ticket_id: str, organization_id: str):
    # Tenant predicate baked into the query — cannot leak cross-org tickets.
    ticket = await ticket_service.get_ticket(db, ticket_id, organization_id=organization_id)
    if not ticket:
        raise HTTPException(status_code=404, detail="Ticket not found")
    return ticket


def _actor(current_user: dict) -> Actor:
    return Actor.from_principal(current_user)


@router.post("", status_code=201, response_model=TicketResponse)
async def create_ticket(
    data: TicketCreate,
    response: Response,
    idempotency_key: Optional[str] = Header(None, alias="Idempotency-Key"),
    db: AsyncSession = Depends(get_db),
    current_user: dict = Depends(require_permission(Permission.TICKETS_WRITE)),
):
    """Portal tickets are production tickets; Idempotency-Key replays for 24 h."""
    ticket, replayed = await ticket_service.create_ticket_idempotent(
        db, data,
        organization_id=current_user["organization_id"],
        actor=_actor(current_user),
        source="manual",
        environment="production",
        idempotency_key=idempotency_key,
    )
    if replayed:
        response.status_code = 200
        response.headers["Idempotent-Replay"] = "true"
    return ticket


@router.get("", response_model=PaginatedTickets)
async def list_tickets(
    status: Optional[TicketStatus] = Query(None),
    priority: Optional[TicketPriority] = Query(None),
    category: Optional[TicketCategory] = Query(None),
    assignee_id: Optional[str] = Query(None),
    customer_id: Optional[str] = Query(None),
    # Production by default; pass environment=test to see test-key tickets (doc 14).
    environment: str = Query("production", pattern="^(test|production)$"),
    search: Optional[str] = Query(None, max_length=tp.SEARCH_MAX),
    created_from: Optional[datetime] = Query(None),
    created_to: Optional[datetime] = Query(None),
    sort: Optional[str] = Query(None),
    page: int = Query(1, ge=1),
    page_size: int = Query(25, ge=1, le=100),
    db: AsyncSession = Depends(get_db),
    current_user: dict = Depends(require_portal_user),
):
    filters = TicketFilters(
        status=status,
        priority=priority,
        category=category,
        assignee_id=assignee_id,
        customer_id=customer_id,
        environment=environment,
        search=search.strip() if search else None,
        created_from=created_from,
        created_to=created_to,
        sort=sort,
        page=page,
        page_size=page_size,
    )
    items, total, pages = await ticket_service.get_all_tickets(db, filters, current_user=current_user)
    return PaginatedTickets(items=items, total=total, page=page, page_size=page_size, pages=pages)


@router.get("/assignees")
async def list_assignees(
    db: AsyncSession = Depends(get_db),
    current_user: dict = Depends(require_permission(Permission.TICKETS_WRITE)),
):
    """Members who can be assigned a ticket: active admins and developers (doc 14)."""
    users = await ticket_service.list_assignable_members(db, current_user["organization_id"])
    return [{"id": u.id, "name": u.name, "email": u.email, "role": u.role} for u in users]


@router.get("/{ticket_id}", response_model=TicketResponse)
async def get_ticket(
    ticket_id: str,
    db: AsyncSession = Depends(get_db),
    current_user: dict = Depends(require_portal_user),
):
    return await _get_org_ticket_or_404(db, ticket_id, current_user["organization_id"])


@router.patch("/{ticket_id}", response_model=TicketResponse)
async def update_ticket(
    ticket_id: str,
    data: TicketUpdate,
    db: AsyncSession = Depends(get_db),
    current_user: dict = Depends(require_permission(Permission.TICKETS_WRITE)),
):
    return await ticket_service.update_ticket(
        db, ticket_id, data, organization_id=current_user["organization_id"], actor=_actor(current_user),
    )


@router.post("/{ticket_id}/messages", response_model=MessageResponse, status_code=201)
async def add_message(
    ticket_id: str,
    data: MessageCreate,
    db: AsyncSession = Depends(get_db),
    current_user: dict = Depends(require_permission(Permission.TICKETS_WRITE)),
):
    # The sender is the authenticated member; data.sender_type is ignored.
    return await ticket_service.add_message(
        db, ticket_id, data, organization_id=current_user["organization_id"], actor=_actor(current_user),
    )


@router.get("/{ticket_id}/messages", response_model=list[MessageResponse])
async def get_messages(
    ticket_id: str,
    db: AsyncSession = Depends(get_db),
    current_user: dict = Depends(require_portal_user),
):
    await _get_org_ticket_or_404(db, ticket_id, current_user["organization_id"])
    return await ticket_service.get_messages(db, ticket_id)


@router.get("/{ticket_id}/timeline", response_model=list[TicketEventResponse])
async def get_timeline(
    ticket_id: str,
    db: AsyncSession = Depends(get_db),
    current_user: dict = Depends(require_portal_user),
):
    await _get_org_ticket_or_404(db, ticket_id, current_user["organization_id"])
    return await ticket_service.get_timeline(db, ticket_id)


class AssignRequest(BaseModel):
    # null unassigns
    assignee_id: Optional[str] = Field(..., max_length=64)


@router.post("/{ticket_id}/assign", response_model=TicketResponse)
async def assign_ticket(
    ticket_id: str,
    data: AssignRequest,
    db: AsyncSession = Depends(get_db),
    current_user: dict = Depends(require_permission(Permission.TICKETS_WRITE)),
):
    return await ticket_service.assign_ticket(
        db, ticket_id, data.assignee_id,
        organization_id=current_user["organization_id"], actor=_actor(current_user),
    )


async def _status_action(action, db: AsyncSession, ticket_id: str, current_user: dict):
    return await action(db, ticket_id, organization_id=current_user["organization_id"], actor=_actor(current_user))


@router.post("/{ticket_id}/resolve", response_model=TicketResponse)
async def resolve_ticket(
    ticket_id: str,
    db: AsyncSession = Depends(get_db),
    current_user: dict = Depends(require_permission(Permission.TICKETS_WRITE)),
):
    return await _status_action(ticket_service.resolve_ticket, db, ticket_id, current_user)


@router.post("/{ticket_id}/close", response_model=TicketResponse)
async def close_ticket(
    ticket_id: str,
    db: AsyncSession = Depends(get_db),
    current_user: dict = Depends(require_permission(Permission.TICKETS_WRITE)),
):
    return await _status_action(ticket_service.close_ticket, db, ticket_id, current_user)


@router.post("/{ticket_id}/reopen", response_model=TicketResponse)
async def reopen_ticket(
    ticket_id: str,
    db: AsyncSession = Depends(get_db),
    current_user: dict = Depends(require_permission(Permission.TICKETS_WRITE)),
):
    """Resolved → open; closed → open within 30 days of closing (admin/developer)."""
    return await _status_action(ticket_service.reopen_ticket, db, ticket_id, current_user)


@router.post("/{ticket_id}/escalate", response_model=TicketResponse)
async def escalate_ticket(
    ticket_id: str,
    db: AsyncSession = Depends(get_db),
    current_user: dict = Depends(require_permission(Permission.TICKETS_WRITE)),
):
    return await _status_action(ticket_service.escalate_ticket, db, ticket_id, current_user)
