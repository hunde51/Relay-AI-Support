"""Widget-specific business logic — ticket creation, customer upsert, origin enforcement."""
from __future__ import annotations

from dataclasses import replace

from sqlalchemy.ext.asyncio import AsyncSession

from app.core import ticket_policy as tp
from app.core.ticket_policy import Actor

from app.core import customer_policy as cp
from app.services import customer_service
from app.services.ticket_service import add_message, create_ticket, get_ticket
from app.services.ai_service import run_ai_on_ticket
from app.schemas.ticket import TicketCreate, MessageCreate
from app.services.widget_session import create_session


async def create_widget_ticket(
    db: AsyncSession,
    organization_id: str,
    visitor_name: str,
    visitor_email: str,
    message: str,
    page_url: str | None = None,
    browser_context: dict | None = None,
) -> dict:
    """Create a ticket from a widget submission. Returns ticket info + session token."""
    _ = browser_context  # available for future metadata use

    # Visitor input is unverified (doc 15 §2): link by email, never overwrite the
    # customer's data, and mark the ticket's first event identity_verified=false.
    customer, _ = await customer_service.resolve_or_create(
        db, organization_id=organization_id, environment=cp.WIDGET_ENVIRONMENT,
        email=visitor_email, name=visitor_name, source="widget",
    )

    body = tp.clip_body(message)
    ticket_data = TicketCreate(
        title=tp.clip_title(f"Support request from {visitor_name}"),
        message=body,
        priority="medium",
        category="general",
    )
    actor = Actor.customer(customer.id)
    try:
        ticket = await create_ticket(
            db,
            ticket_data,
            source="widget",
            customer_id=customer.id,
            organization_id=organization_id,
            actor=replace(actor, metadata={**actor.metadata, "identity_verified": False}),
        )
    except tp.TicketRuleError as exc:
        if exc.code != "ticket_limit_exceeded":
            raise
        # Doc 19: past the 10 % soft overage. End customers get a neutral message, never the
        # plan or limit details.
        await db.rollback()
        from app.core.billing_policy import BillingRuleError

        raise BillingRuleError("support_unavailable", 503, headers={"Retry-After": "3600"}) from exc

    # Create the initial message from this customer
    await add_message(
        db,
        ticket.id,
        MessageCreate(body=body, is_internal=False),
        organization_id=organization_id,
        actor=actor,
    )

    # Generate session token for the visitor
    session_token = create_session(ticket.id, organization_id)

    # Read the response before starting the AI run: the run may roll the session back, which
    # expires every loaded object (doc 24).
    response = {
        "ticket_id": ticket.id,
        "session_token": session_token,
        "status": ticket.status,
        "created_at": ticket.created_at.isoformat() if hasattr(ticket.created_at, "isoformat") else str(ticket.created_at),
    }

    # Queue AI run (fire and forget). Doc 19: skipped (ticket event) over the AI-run limit.
    await run_ai_on_ticket(db, response["ticket_id"], automatic=True, trigger="widget_ticket")
    return response


async def add_widget_message(
    db: AsyncSession,
    ticket_id: str,
    organization_id: str,
    body: str,
) -> dict:
    """Add a follow-up message from the widget visitor (409 ticket_closed on closed tickets)."""
    ticket = await get_ticket(db, ticket_id, organization_id=organization_id)
    msg = await add_message(
        db,
        ticket_id,
        MessageCreate(body=tp.clip_body(body), is_internal=False),
        organization_id=organization_id,
        actor=Actor.customer(ticket.customer_id if ticket else None),
    )
    # Read the response before starting the AI run (it may roll the session back, doc 24).
    response = {
        "message_id": msg.id if msg else None,
        "body": body,
        "created_at": msg.created_at.isoformat() if msg and hasattr(msg.created_at, "isoformat") else "",
    }
    if msg:
        # Queue a new AI run on the follow-up (skipped over the AI-run limit, doc 19)
        await run_ai_on_ticket(db, ticket_id, automatic=True, trigger="widget_message")
    return response


def check_widget_origin(widget_key: WidgetKeyORM, origin: str | None) -> bool:
    """Validate that the request origin is allowed for this widget key.

    If allowed_origins is empty, all origins are accepted (careful!).
    If '*' is in allowed_origins, all origins are accepted.
    """
    if not widget_key.allowed_origins:
        return True
    if "*" in widget_key.allowed_origins:
        return True
    if not origin:
        return False
    return origin in widget_key.allowed_origins
