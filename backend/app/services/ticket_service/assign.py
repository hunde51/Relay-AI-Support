"""Assignment rules (doc 14 stage 3)."""
from __future__ import annotations

from sqlalchemy import select, update
from sqlalchemy.ext.asyncio import AsyncSession

from app.core import ticket_policy as tp
from app.core.ticket_policy import Actor, TicketRuleError
from app.models.org import UserORM
from app.models.ticket import TicketAssignmentORM, TicketORM
from app.repositories import ticket_repository as repo
from app.services.ticket_service.core import Effects, commit, load_locked, touch


async def _assignable_user(db: AsyncSession, organization_id: str, user_id: str) -> UserORM | None:
    return (await db.execute(
        select(UserORM).where(
            UserORM.id == user_id,
            UserORM.organization_id == organization_id,
            UserORM.is_active == True,  # noqa: E712
            UserORM.removed_at.is_(None),
            UserORM.role.in_(tp.ASSIGNABLE_ROLES),
        )
    )).scalar_one_or_none()


async def list_assignable_members(db: AsyncSession, organization_id: str) -> list[UserORM]:
    rows = await db.execute(
        select(UserORM).where(
            UserORM.organization_id == organization_id,
            UserORM.is_active == True,  # noqa: E712
            UserORM.removed_at.is_(None),
            UserORM.role.in_(tp.ASSIGNABLE_ROLES),
        ).order_by(UserORM.name.asc(), UserORM.id.asc())
    )
    return list(rows.scalars().all())


async def _end_active_assignments(db: AsyncSession, ticket_id: str) -> None:
    await db.execute(
        update(TicketAssignmentORM)
        .where(TicketAssignmentORM.ticket_id == ticket_id, TicketAssignmentORM.is_active == True)  # noqa: E712
        .values(is_active=False)
        .execution_options(synchronize_session=False)
    )


async def assign_ticket(
    db: AsyncSession,
    ticket_id: str,
    assignee_id: str | None,
    *,
    organization_id: str | None = None,
    actor: Actor | None = None,
):
    """Assign to an active admin/developer of the ticket's organization; ``None`` unassigns."""
    actor = actor or Actor.system()
    ticket = await load_locked(db, ticket_id, organization_id)
    assignee_id = (assignee_id or "").strip() or None
    if assignee_id is not None and await _assignable_user(db, ticket.organization_id, assignee_id) is None:
        await db.rollback()
        # Unknown, foreign, inactive, removed and viewer ids get the same answer.
        raise TicketRuleError("invalid_assignee", 422)
    if assignee_id == ticket.assignee_id:
        await db.commit()
        return ticket

    fx = Effects(ticket.organization_id)
    old = ticket.assignee_id
    await _end_active_assignments(db, ticket.id)
    if assignee_id:
        db.add(TicketAssignmentORM(
            ticket_id=ticket.id, user_id=assignee_id, assigned_by_user_id=actor.user_id, is_active=True,
        ))
    ticket.assignee_id = assignee_id
    touch(ticket)
    change = "assigned" if assignee_id else "unassigned"
    repo.add_event(db, ticket, actor, change, old, assignee_id)
    changes = {"assignee_id": {"from": old, "to": assignee_id}}
    await fx.webhook(db, ticket, "ticket.updated", {"assignee_id": assignee_id, "change": change}, changes)
    # Doc 17: also for unassignment (data.ticket.assignee_id is then null).
    await fx.webhook(db, ticket, "ticket.assigned", {"assignee_id": assignee_id, "change": change}, changes)
    fx.broadcast({"event": "ticket_assigned", "ticket_id": ticket.id, "assignee_id": assignee_id})
    if assignee_id and assignee_id != actor.user_id:          # nobody is told about their own choice
        from app.services import notification_service

        notification_service.add(
            db, ticket.organization_id, "ticket_assigned", f"Assigned to you: {ticket.title}",
            f"Ticket {ticket.id} is now yours.", link=notification_service.ticket_link(ticket.id),
            user_id=assignee_id)
    await commit(db, fx, ticket)
    return ticket


async def unassign_member_tickets(db: AsyncSession, organization_id: str, user_id: str, reason: str) -> int:
    """Unassign a member's unresolved tickets. Part of the caller's transaction (no commit)."""
    tickets = (await db.execute(
        select(TicketORM)
        .where(
            TicketORM.organization_id == organization_id,
            TicketORM.assignee_id == user_id,
            TicketORM.status.in_(tp.ACTIVE_STATUSES),
        )
        .with_for_update()
        .execution_options(populate_existing=True)
    )).scalars().all()
    actor = Actor.system(reason=reason)
    for ticket in tickets:
        await _end_active_assignments(db, ticket.id)
        ticket.assignee_id = None
        touch(ticket)
        repo.add_event(db, ticket, actor, "unassigned", user_id, None)
    return len(tickets)
