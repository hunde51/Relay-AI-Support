from fastapi import APIRouter, Depends, HTTPException
from sqlalchemy.ext.asyncio import AsyncSession

from app.api.auth import require_portal_roles, require_portal_user
from app.core.rbac import ROLE_AI_WRITE
from app.db.database import get_db
from app.repositories import ticket_repository
from app.services import agent_service

router = APIRouter(prefix="/agent", tags=["agent"])


@router.post("/process/{ticket_id}")
async def process_ticket(
    ticket_id: str,
    db: AsyncSession = Depends(get_db),
    current_user: dict = Depends(require_portal_roles(*ROLE_AI_WRITE)),
):
    ticket = await ticket_repository.get_by_id_scoped(db, ticket_id, current_user["organization_id"])
    if not ticket or ticket.organization_id != current_user["organization_id"]:
        raise HTTPException(status_code=404, detail="Ticket not found")

    return await agent_service.process_ticket(
        ticket_id=ticket.id,
        title=ticket.title,
        message=ticket.message,
        category=ticket.category,
        priority=ticket.priority,
    )


@router.get("/logs/{ticket_id}")
async def get_logs(
    ticket_id: str,
    db: AsyncSession = Depends(get_db),
    current_user: dict = Depends(require_portal_user),
):
    ticket = await ticket_repository.get_by_id_scoped(db, ticket_id, current_user["organization_id"])
    if not ticket or ticket.organization_id != current_user["organization_id"]:
        raise HTTPException(status_code=404, detail="Ticket not found")
    logs = agent_service.get_logs(ticket_id)
    if not logs:
        raise HTTPException(status_code=404, detail="No agent logs found for this ticket")
    return logs
