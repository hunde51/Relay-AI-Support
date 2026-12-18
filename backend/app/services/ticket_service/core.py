"""Shared machinery for ticket mutations (doc 14).

Every mutation:
1. loads the ticket with ``SELECT … FOR UPDATE`` (organization-scoped when the
   caller knows the organization);
2. applies the rules from ``app.core.ticket_policy``;
3. writes timeline events with the real actor (none for no-op changes);
4. stages webhook delivery rows in the same transaction;
5. commits, then runs WebSocket broadcasts and queues webhook deliveries
   (best effort, failures logged).
"""
from __future__ import annotations

import logging
from dataclasses import dataclass, field

from sqlalchemy.ext.asyncio import AsyncSession

from app.core import ticket_policy as tp
from app.core.ticket_policy import Actor, TicketRuleError
from app.models.base import utc_now
from app.models.ticket import TicketORM
from app.repositories import ticket_repository as repo

logger = logging.getLogger(__name__)


@dataclass
class Effects:
    """Side effects collected during a transaction and run only after commit."""

    organization_id: str | None = None
    broadcasts: list[dict] = field(default_factory=list)
    deliveries: list[str] = field(default_factory=list)
    # (ticket_id, event) pairs for the ticket's widget sockets: customer-visible messages only.
    widget_events: list[tuple[str, dict]] = field(default_factory=list)

    def broadcast(self, data: dict) -> None:
        self.broadcasts.append(data)

    def widget(self, ticket_id: str, data: dict) -> None:
        """Queue an event for the end customer's widget (doc langgraph-all D11). Callers must
        only pass customer-visible content."""
        self.widget_events.append((ticket_id, data))

    async def webhook(
        self,
        db: AsyncSession,
        ticket: TicketORM,
        event_type: str,
        extra: dict | None = None,
        changes: dict | None = None,
    ) -> None:
        """Stage payload v1 deliveries (doc 17) in the ticket's transaction.

        ``extra`` keeps the legacy top-level keys; ``changes`` is ``{field: {from, to}}``.
        """
        from app.services.webhook_service import build_ticket_event, stage_deliveries

        payload = build_ticket_event(event_type, ticket, changes=changes, extra=extra)
        self.deliveries.extend(await stage_deliveries(db, ticket.organization_id, event_type, payload))

    async def run(self, db: AsyncSession) -> None:
        if self.broadcasts and self.organization_id:
            from app.core.ws_manager import manager

            for data in self.broadcasts:
                try:
                    await manager.broadcast_ticket(self.organization_id, data)
                except Exception:
                    logger.warning("Ticket broadcast failed: %s", data.get("event"), exc_info=True)
        if self.widget_events and self.organization_id:
            from app.core.ws_manager import manager

            for ticket_id, data in self.widget_events:
                try:
                    await manager.stream_widget_event(self.organization_id, ticket_id, data)
                except Exception:
                    logger.warning("Widget event failed: %s", data.get("event"), exc_info=True)
        if self.deliveries:
            from app.services.webhook_service import dispatch_deliveries

            await dispatch_deliveries(db, self.deliveries)


async def load_locked(db: AsyncSession, ticket_id: str, organization_id: str | None) -> TicketORM:
    ticket = await repo.get_for_update(db, ticket_id, organization_id)
    if ticket is None:
        raise TicketRuleError("ticket_not_found", 404)
    return ticket


async def commit(db: AsyncSession, fx: Effects, *objects) -> None:
    await db.commit()
    for obj in objects:
        await db.refresh(obj)
    await fx.run(db)


def touch(ticket: TicketORM) -> None:
    ticket.updated_at = utc_now()


async def apply_status(
    db: AsyncSession,
    fx: Effects,
    ticket: TicketORM,
    new_status: str,
    actor: Actor,
    *,
    via_reopen: bool = False,
    trigger: str | None = None,
) -> bool:
    """Validate and apply one status change; return False for a same-status no-op."""
    old = ticket.status
    if new_status == old:
        return False
    if not tp.can_transition(old, new_status, via_reopen=via_reopen):
        raise TicketRuleError(
            "invalid_status_transition", 409,
            message=f"A ticket cannot move from {old} to {new_status}.",
            **{"from": old, "to": new_status},
        )
    now = utc_now()
    if old == tp.CLOSED and ticket.closed_at is not None:
        age_days = (now - ticket.closed_at).total_seconds() / 86400
        if age_days > tp.REOPEN_WINDOW_DAYS:
            raise TicketRuleError("ticket_closed_final", 409, closed_at=ticket.closed_at.isoformat())

    ticket.status = new_status
    ticket.updated_at = now
    meta = {"trigger": trigger} if trigger else None
    if tp.is_reopen(old, new_status):
        ticket.resolved_at = None
        ticket.closed_at = None
        event_type, change, ws_event = "ticket_reopened", "reopened", "ticket_reopened"
    elif new_status == tp.RESOLVED:
        ticket.resolved_at = now
        event_type, change, ws_event = "ticket_resolved", "resolved", "ticket_resolved"
    elif new_status == tp.CLOSED:
        ticket.closed_at = now
        if ticket.resolved_at is None:
            ticket.resolved_at = now
        event_type, change, ws_event = "ticket_closed", "closed", "ticket_closed"
    else:
        event_type, change, ws_event = "status_changed", "status_changed", "ticket_updated"

    repo.add_event(db, ticket, actor, event_type, old, new_status, meta)
    changes = {"status": {"from": old, "to": new_status}}
    if new_status == tp.RESOLVED:
        await fx.webhook(db, ticket, "ticket.resolved", {"status": new_status}, changes)
    else:
        # Existing subscribers listen to ticket.updated; ``change`` says what happened.
        await fx.webhook(db, ticket, "ticket.updated", {"status": new_status, "change": change}, changes)
        # Doc 17: the specific events fire next to ticket.updated.
        if change == "reopened":
            await fx.webhook(db, ticket, "ticket.reopened", {"status": new_status}, changes)
        elif change == "closed":
            await fx.webhook(db, ticket, "ticket.closed", {"status": new_status}, changes)
    fx.broadcast({"event": ws_event, "ticket_id": ticket.id, "status": new_status})
    return True
