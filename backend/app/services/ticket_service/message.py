"""Messages: sender identity, visibility, first response, status side effects,
email delivery (doc 14 stage 4)."""
from __future__ import annotations

import logging

from sqlalchemy.ext.asyncio import AsyncSession

from app.core import ticket_policy as tp
from app.core.ticket_policy import Actor, TicketRuleError
from app.models.base import utc_now
from app.models.ticket import TicketMessageORM
from app.repositories import ticket_repository
from app.repositories import ticket_repository as repo
from app.schemas.ticket import MessageCreate
from app.services.ticket_service.core import Effects, apply_status, commit, load_locked

logger = logging.getLogger(__name__)


async def add_message(
    db: AsyncSession,
    ticket_id: str,
    data: MessageCreate,
    *,
    organization_id: str | None = None,
    actor: Actor | None = None,
    deliver: bool = True,
) -> TicketMessageORM:
    """Add a message as ``actor``; ``data.sender_type`` is ignored (deprecated).

    ``deliver=False`` is for messages that came in through email (never echo
    them back to the customer).
    """
    actor = actor or Actor.system()
    ticket = await load_locked(db, ticket_id, organization_id)
    if ticket.status == tp.CLOSED:
        await db.rollback()
        raise TicketRuleError("ticket_closed", 409)

    sender = actor.sender_type
    internal = bool(data.is_internal)
    if internal and sender not in tp.INTERNAL_NOTE_SENDERS:
        await db.rollback()
        raise TicketRuleError("internal_not_allowed", 422)

    fx = Effects(ticket.organization_id)
    now = utc_now()
    msg = TicketMessageORM(
        ticket_id=ticket.id,
        sender_type=sender,
        sender_user_id=actor.user_id,
        sender_customer_id=(actor.customer_id or ticket.customer_id) if sender == tp.SENDER_CUSTOMER else None,
        body=data.body,
        is_internal=internal,
    )
    db.add(msg)

    customer_visible_reply = not internal and sender in tp.RESPONDER_SENDERS
    if customer_visible_reply and ticket.first_response_at is None:
        ticket.first_response_at = now
    system = Actor.system()
    if customer_visible_reply and ticket.status in (tp.OPEN, tp.IN_PROGRESS):
        await apply_status(db, fx, ticket, tp.WAITING, system, trigger="agent_reply")
    elif sender == tp.SENDER_CUSTOMER and ticket.status == tp.WAITING:
        await apply_status(db, fx, ticket, tp.IN_PROGRESS, system, trigger="customer_reply")
    elif sender == tp.SENDER_CUSTOMER and ticket.status == tp.RESOLVED:
        await apply_status(db, fx, ticket, tp.OPEN, system, trigger="customer_reply")
    ticket.updated_at = now

    send_email = deliver and customer_visible_reply and ticket.source in tp.EMAIL_SOURCES
    await db.flush()
    fx.broadcast({"event": "ticket_message", "ticket_id": ticket.id, "message_id": msg.id})
    if customer_visible_reply and ticket.source == "widget":
        # The visitor's widget gets the committed reply itself (doc langgraph-all D11); it never
        # receives AI steps, drafts or internal notes. Shape matches widget.js handleWSEvent.
        fx.widget(ticket.id, {"event": "ticket_message_added", "message_id": msg.id,
                              "sender_type": sender, "message": data.body})
    await commit(db, fx, msg, ticket)

    if send_email:
        msg = await _deliver_email(db, ticket, msg)
    return msg


async def _deliver_email(db: AsyncSession, ticket, msg: TicketMessageORM) -> TicketMessageORM:
    """Email a committed reply. Failure never loses the message (doc 14)."""
    from app.services import email_service
    from app.models.ticket import TicketORM

    ticket_id, msg_id, body = ticket.id, msg.id, msg.body
    try:
        sent = await email_service.send_reply(db, ticket_id, body)
    except Exception:
        logger.warning("Email reply for ticket %s failed", ticket_id, exc_info=True)
        await db.rollback()  # expires loaded objects: re-read them below
        sent = False
    msg = await db.get(TicketMessageORM, msg_id, populate_existing=True)
    msg.delivery_status = tp.DELIVERY_SENT if sent else tp.DELIVERY_FAILED
    if not sent:
        ticket = await db.get(TicketORM, ticket_id, populate_existing=True)
        repo.add_event(db, ticket, Actor.system(), "message_delivery_failed", None, msg_id, {"message_id": msg_id})
    await db.commit()
    await db.refresh(msg)
    return msg


async def get_messages(db: AsyncSession, ticket_id: str):
    return await ticket_repository.get_messages(db, ticket_id)
