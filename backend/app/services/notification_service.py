"""In-app notifications: what the portal's bell shows.

Every notification has a type, a short title, an optional body and the portal page it opens
(``link``). ``user_id`` None means the whole company; otherwise one person. Who has read what is
kept per person in ``notification_reads``.
"""

from __future__ import annotations

import logging
import re

from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from app.models.audit import NotificationORM

logger = logging.getLogger(__name__)

TITLE_MAX = 200
BODY_MAX = 2000

_TICKET_ID = re.compile(r"\bTKT-[0-9A-Fa-f]+\b")

# Where older notifications (stored without a link) lead, by type prefix.
_DEFAULT_LINKS = (
    ("usage.", "/usage"),
    ("billing.", "/settings#section-billing"),
    ("organization.", "/settings#section-organization"),
    ("webhook_", "/integrations"),
    ("kb_", "/knowledge-base"),
    ("member_", "/team"),
)


def ticket_link(ticket_id: str) -> str:
    return f"/tickets/{ticket_id}"


def link_for(n: NotificationORM) -> str | None:
    """The stored link, or the page an older notification of this type belongs to."""
    if n.link:
        return n.link
    if n.type.startswith(("ai_", "ticket_")):
        found = _TICKET_ID.search(n.body or "")
        return ticket_link(found.group(0)) if found else "/tickets"
    for prefix, link in _DEFAULT_LINKS:
        if n.type.startswith(prefix):
            return link
    return None


def add(
    db: AsyncSession,
    organization_id: str,
    ntype: str,
    title: str,
    body: str | None = None,
    *,
    link: str | None = None,
    user_id: str | None = None,
) -> NotificationORM:
    """Add a notification to the caller's transaction (the caller commits)."""
    n = NotificationORM(
        organization_id=organization_id, user_id=user_id, type=ntype,
        title=title[:TITLE_MAX], body=body[:BODY_MAX] if body else None, link=link,
    )
    db.add(n)
    return n


async def add_now(db: AsyncSession, organization_id: str, ntype: str, title: str, body: str | None = None,
                  *, link: str | None = None, user_id: str | None = None) -> None:
    """Commit a notification in its own session; never raises (a lost notice is only logged)."""
    try:
        async with async_sessionmaker(db.bind, expire_on_commit=False)() as own:
            add(own, organization_id, ntype, title, body, link=link, user_id=user_id)
            await own.commit()
    except Exception:
        logger.warning("notification.add_failed", extra={"org": organization_id, "type": ntype}, exc_info=True)
