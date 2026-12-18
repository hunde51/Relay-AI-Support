"""Status changes (doc 14 stage 2) and escalation (stage 7)."""
from __future__ import annotations

from sqlalchemy.ext.asyncio import AsyncSession

from app.core import ticket_policy as tp
from app.core.ticket_policy import Actor, TicketRuleError
from app.repositories import ticket_repository as repo
from app.services.ticket_service.core import Effects, apply_status, commit, load_locked, touch


async def change_status(
    db: AsyncSession,
    ticket_id: str,
    new_status: str,
    *,
    organization_id: str | None = None,
    actor: Actor | None = None,
    via_reopen: bool = False,
):
    """The one status-changing function (PATCH, resolve, close, reopen, AI, tools)."""
    actor = actor or Actor.system()
    ticket = await load_locked(db, ticket_id, organization_id)
    fx = Effects(ticket.organization_id)
    if await apply_status(db, fx, ticket, new_status, actor, via_reopen=via_reopen):
        await commit(db, fx, ticket)
    else:
        await db.commit()  # releases the row lock
    return ticket


async def resolve_ticket(db: AsyncSession, ticket_id: str, *, organization_id: str | None = None, actor: Actor | None = None):
    return await change_status(db, ticket_id, tp.RESOLVED, organization_id=organization_id, actor=actor)


async def close_ticket(db: AsyncSession, ticket_id: str, *, organization_id: str | None = None, actor: Actor | None = None):
    return await change_status(db, ticket_id, tp.CLOSED, organization_id=organization_id, actor=actor)


async def reopen_ticket(db: AsyncSession, ticket_id: str, *, organization_id: str | None = None, actor: Actor | None = None):
    """Resolved or closed → open (closed only within the reopen window)."""
    actor = actor or Actor.system()
    ticket = await load_locked(db, ticket_id, organization_id)
    status = ticket.status
    if status not in tp.DONE_STATUSES:
        await db.rollback()
        raise TicketRuleError(
            "invalid_status_transition", 409,
            message="Only resolved or closed tickets can be reopened.",
            **{"from": status, "to": tp.OPEN},
        )
    fx = Effects(ticket.organization_id)
    await apply_status(db, fx, ticket, tp.OPEN, actor, via_reopen=True)
    await commit(db, fx, ticket)
    return ticket


async def escalate_ticket(db: AsyncSession, ticket_id: str, *, organization_id: str | None = None, actor: Actor | None = None):
    """Raise priority one level, move open/waiting tickets to in_progress, recompute the SLA."""
    actor = actor or Actor.system()
    ticket = await load_locked(db, ticket_id, organization_id)
    fx = Effects(ticket.organization_id)
    try:
        changed = await escalate_tx(db, fx, ticket, actor)
    except TicketRuleError:
        await db.rollback()
        raise
    if not changed:
        await db.commit()                                   # releases the row lock
        return ticket                                       # already critical and in progress
    await commit(db, fx, ticket)
    return ticket


async def escalate_tx(db: AsyncSession, fx: Effects, ticket, actor: Actor) -> bool:
    """The rules of ``escalate_ticket`` on a ticket the caller has locked; **does not commit**
    (doc langgraph-all §18.6). False when there is nothing to escalate. Raises
    ``TicketRuleError``; the caller rolls back."""
    status = ticket.status
    if status in tp.DONE_STATUSES:
        raise TicketRuleError(
            "invalid_status_transition", 409,
            message=f"A {status} ticket cannot be escalated.",
            **{"from": status, "to": "escalated"},
        )
    old_priority, old_status = ticket.priority, ticket.status
    new_priority = tp.escalated_priority(old_priority)
    new_status = tp.IN_PROGRESS if old_status in (tp.OPEN, tp.WAITING) else old_status
    if new_priority == old_priority and new_status == old_status:
        return False

    ticket.priority = new_priority
    ticket.status = new_status
    ticket.sla_due_at = tp.sla_due(ticket.created_at, new_priority)
    touch(ticket)
    repo.add_event(
        db, ticket, actor, "ticket_escalated", old_priority, new_priority,
        {"status_from": old_status, "status_to": new_status},
    )
    changes = {"priority": {"from": old_priority, "to": new_priority}}
    if new_status != old_status:
        changes["status"] = {"from": old_status, "to": new_status}
    extra = {"status": new_status, "priority": new_priority, "change": "escalated"}
    await fx.webhook(db, ticket, "ticket.updated", extra, changes)
    await fx.webhook(db, ticket, "ticket.escalated", extra, changes)
    fx.broadcast({"event": "ticket_escalated", "ticket_id": ticket.id, "status": new_status, "priority": new_priority})
    return True
