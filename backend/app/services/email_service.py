"""Email integration service — Gmail & Outlook OAuth, polling, reply threading."""

import json
import logging
from email.utils import parseaddr
from datetime import UTC, datetime
from typing import Literal

import httpx
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.config import settings
from app.core.encrypt import decrypt_token, encrypt_token
from app.db.models import (
    EmailIntegrationORM,
    EmailMessageORM,
    OrganizationORM,
    TicketMessageORM,
    TicketORM,
)
from app.core import customer_policy as cp
from app.core import ticket_policy as tp
from app.schemas.ticket import MessageCreate, TicketCreate
from app.services import customer_service, ticket_service
from app.services.ai_run_service import start_automatic

logger = logging.getLogger(__name__)

_PROVIDER_GMAIL = "gmail"
_PROVIDER_OUTLOOK = "outlook"

# ── OAuth URLs ────────────────────────────────────────────────────────────────

GMAIL_AUTH_URL = "https://accounts.google.com/o/oauth2/v2/auth"
GMAIL_TOKEN_URL = "https://oauth2.googleapis.com/token"
GMAIL_SCOPE = "https://www.googleapis.com/auth/gmail.modify"

OUTLOOK_AUTH_URL = "https://login.microsoftonline.com/common/oauth2/v2.0/authorize"
OUTLOOK_TOKEN_URL = "https://login.microsoftonline.com/common/oauth2/v2.0/token"
OUTLOOK_SCOPE = "https://graph.microsoft.com/Mail.ReadWrite"


def _utc_now() -> datetime:
    return datetime.now(UTC).replace(tzinfo=None)


# ── OAuth URL builders ────────────────────────────────────────────────────────


def build_gmail_auth_url(state: str) -> str:
    params = (
        f"client_id={settings.GMAIL_CLIENT_ID}"
        f"&redirect_uri={settings.GMAIL_REDIRECT_URI}"
        f"&response_type=code"
        f"&scope={GMAIL_SCOPE}"
        f"&access_type=offline"
        f"&prompt=consent"
        f"&state={state}"
    )
    return f"{GMAIL_AUTH_URL}?{params}"


def build_outlook_auth_url(state: str) -> str:
    params = (
        f"client_id={settings.OUTLOOK_CLIENT_ID}"
        f"&redirect_uri={settings.OUTLOOK_REDIRECT_URI}"
        f"&response_type=code"
        f"&scope={OUTLOOK_SCOPE}"
        f"&access_type=offline"
        f"&prompt=consent"
        f"&state={state}"
    )
    return f"{OUTLOOK_AUTH_URL}?{params}"


# ── Token exchange ────────────────────────────────────────────────────────────


async def exchange_gmail_code(code: str) -> dict:
    async with httpx.AsyncClient() as client:
        resp = await client.post(
            GMAIL_TOKEN_URL,
            data={
                "code": code,
                "client_id": settings.GMAIL_CLIENT_ID,
                "client_secret": settings.GMAIL_CLIENT_SECRET,
                "redirect_uri": settings.GMAIL_REDIRECT_URI,
                "grant_type": "authorization_code",
            },
        )
        resp.raise_for_status()
        return resp.json()


async def exchange_outlook_code(code: str) -> dict:
    async with httpx.AsyncClient() as client:
        resp = await client.post(
            OUTLOOK_TOKEN_URL,
            data={
                "code": code,
                "client_id": settings.OUTLOOK_CLIENT_ID,
                "client_secret": settings.OUTLOOK_CLIENT_SECRET,
                "redirect_uri": settings.OUTLOOK_REDIRECT_URI,
                "grant_type": "authorization_code",
            },
        )
        resp.raise_for_status()
        return resp.json()


async def refresh_gmail_token(refresh_token: str) -> dict:
    async with httpx.AsyncClient() as client:
        resp = await client.post(
            GMAIL_TOKEN_URL,
            data={
                "client_id": settings.GMAIL_CLIENT_ID,
                "client_secret": settings.GMAIL_CLIENT_SECRET,
                "refresh_token": refresh_token,
                "grant_type": "refresh_token",
            },
        )
        resp.raise_for_status()
        return resp.json()


async def refresh_outlook_token(refresh_token: str) -> dict:
    async with httpx.AsyncClient() as client:
        resp = await client.post(
            OUTLOOK_TOKEN_URL,
            data={
                "client_id": settings.OUTLOOK_CLIENT_ID,
                "client_secret": settings.OUTLOOK_CLIENT_SECRET,
                "refresh_token": refresh_token,
                "grant_type": "refresh_token",
            },
        )
        resp.raise_for_status()
        return resp.json()


async def get_gmail_email(access_token: str) -> str:
    async with httpx.AsyncClient() as client:
        resp = await client.get(
            "https://gmail.googleapis.com/gmail/v1/users/me/profile",
            headers={"Authorization": f"Bearer {access_token}"},
        )
        resp.raise_for_status()
        return resp.json()["emailAddress"]


# ── Store integration ─────────────────────────────────────────────────────────


async def store_integration(
    db: AsyncSession,
    org_id: str,
    provider: str,
    email_address: str,
    token_data: dict,
) -> EmailIntegrationORM:
    from datetime import timedelta

    access_token = token_data["access_token"]
    refresh_token = token_data.get("refresh_token", "")
    expires_in = token_data.get("expires_in", 3600)

    integration = EmailIntegrationORM(
        organization_id=org_id,
        provider=provider,
        email_address=email_address,
        access_token_encrypted=encrypt_token(access_token),
        refresh_token_encrypted=encrypt_token(refresh_token) if refresh_token else "",
        token_expires_at=_utc_now().replace(tzinfo=None) + timedelta(seconds=expires_in) if expires_in else None,
    )
    db.add(integration)
    await db.commit()
    await db.refresh(integration)
    return integration


# ── Token refresh helper ──────────────────────────────────────────────────────


async def get_valid_access_token(db: AsyncSession, integration: EmailIntegrationORM) -> str:
    access = decrypt_token(integration.access_token_encrypted)
    refresh = decrypt_token(integration.refresh_token_encrypted) if integration.refresh_token_encrypted else ""

    if integration.token_expires_at and _utc_now() >= integration.token_expires_at and refresh:
        if integration.provider == _PROVIDER_GMAIL:
            token_data = await refresh_gmail_token(refresh)
        else:
            token_data = await refresh_outlook_token(refresh)
        access = token_data["access_token"]
        integration.access_token_encrypted = encrypt_token(access)
        if "refresh_token" in token_data:
            integration.refresh_token_encrypted = encrypt_token(token_data["refresh_token"])
        expires_in = token_data.get("expires_in", 3600)
        integration.token_expires_at = _utc_now().replace(tzinfo=None)
        await db.commit()

    return access


# ── Polling ────────────────────────────────────────────────────────────────────


async def poll_gmail(db: AsyncSession, integration: EmailIntegrationORM) -> int:
    """Poll Gmail for unread messages and create tickets. Returns count of new messages."""
    try:
        access = await get_valid_access_token(db, integration)
        headers = {"Authorization": f"Bearer {access}"}

        async with httpx.AsyncClient() as client:
            list_resp = await client.get(
                "https://gmail.googleapis.com/gmail/v1/users/me/messages",
                headers=headers,
                params={"q": "is:unread", "maxResults": 20},
            )
            list_resp.raise_for_status()
            data = list_resp.json()
            msg_ids = [m["id"] for m in data.get("messages", [])]

        count = 0
        for msg_id in msg_ids:
            try:
                created = await _process_gmail_message(db, integration, msg_id, headers)
                if created:
                    count += 1
            except Exception:
                pass

        integration.last_polled_at = _utc_now()
        integration.last_error = None
        await db.commit()
        return count
    except Exception as exc:
        integration.last_error = str(exc)[:500]
        await db.commit()
        raise


async def poll_outlook(db: AsyncSession, integration: EmailIntegrationORM) -> int:
    """Poll Outlook for unread messages and create tickets. Returns count of new messages."""
    try:
        access = await get_valid_access_token(db, integration)
        headers = {"Authorization": f"Bearer {access}"}

        async with httpx.AsyncClient() as client:
            list_resp = await client.get(
                "https://graph.microsoft.com/v1.0/me/messages",
                headers=headers,
                params={"$filter": "isRead eq false", "$top": 20, "$orderby": "receivedDateTime desc"},
            )
            list_resp.raise_for_status()
            data = list_resp.json()
            msgs = data.get("value", [])

        count = 0
        for msg in msgs:
            try:
                created = await _process_outlook_message(db, integration, msg, headers)
                if created:
                    count += 1
            except Exception:
                pass

        integration.last_polled_at = _utc_now()
        integration.last_error = None
        await db.commit()
        return count
    except Exception as exc:
        integration.last_error = str(exc)[:500]
        await db.commit()
        raise


async def _process_gmail_message(
    db: AsyncSession, integration: EmailIntegrationORM, msg_id: str, headers: dict
) -> bool:
    # Dedup
    existing = await db.execute(
        select(EmailMessageORM).where(EmailMessageORM.provider_message_id == msg_id)
    )
    if existing.scalar_one_or_none():
        return False

    async with httpx.AsyncClient() as client:
        get_resp = await client.get(
            f"https://gmail.googleapis.com/gmail/v1/users/me/messages/{msg_id}",
            headers=headers,
            params={"format": "full"},
        )
        get_resp.raise_for_status()
        msg = get_resp.json()

    headers_list = {h["name"].lower(): h["value"] for h in msg.get("payload", {}).get("headers", [])}
    subject = headers_list.get("subject", "(no subject)")
    from_ = headers_list.get("from", "")
    thread_id = msg.get("threadId", msg_id)
    body = _extract_gmail_body(msg)

    if not from_ or not body:
        return False

    created = await ingest_inbound_email(
        db, integration,
        provider="email_gmail", message_id=msg_id, thread_id=thread_id,
        from_email=_parse_email(from_), from_name=_display_name(from_),
        subject=subject, body=body,
    )
    await _gmail_mark_read(headers, msg_id)
    return created


async def _process_outlook_message(
    db: AsyncSession, integration: EmailIntegrationORM, msg: dict, headers: dict
) -> bool:
    msg_id = msg.get("id", "")
    existing = await db.execute(
        select(EmailMessageORM).where(EmailMessageORM.provider_message_id == msg_id)
    )
    if existing.scalar_one_or_none():
        return False

    subject = msg.get("subject", "(no subject)")
    from_addr = msg.get("from", {}).get("emailAddress", {}).get("address", "")
    from_name = msg.get("from", {}).get("emailAddress", {}).get("name", "")
    thread_id = msg.get("conversationId", msg_id)
    body = msg.get("body", {}).get("content", "") or msg.get("bodyPreview", "")

    if not from_addr or not body:
        return False

    created = await ingest_inbound_email(
        db, integration,
        provider="email_outlook", message_id=msg_id, thread_id=thread_id,
        from_email=from_addr.lower().strip(), from_name=from_name,
        subject=subject, body=body,
    )
    await _outlook_mark_read(headers, msg_id)
    return created


async def _thread_ticket(db: AsyncSession, integration: EmailIntegrationORM, thread_id: str) -> TicketORM | None:
    """The newest ticket already linked to this provider thread in this organization."""
    return (await db.execute(
        select(TicketORM)
        .join(EmailMessageORM, EmailMessageORM.ticket_id == TicketORM.id)
        .where(
            EmailMessageORM.email_integration_id == integration.id,
            EmailMessageORM.provider_thread_id == thread_id,
            TicketORM.organization_id == integration.organization_id,
        )
        .order_by(TicketORM.created_at.desc())
        .limit(1)
    )).scalars().first()


async def ingest_inbound_email(
    db: AsyncSession,
    integration: EmailIntegrationORM,
    *,
    provider: str,
    message_id: str,
    thread_id: str,
    from_email: str,
    from_name: str,
    subject: str,
    body: str,
) -> bool:
    """Turn one inbound email into a ticket or a reply on its thread's ticket (doc 14).

    * The thread already has a ticket that isn't closed → the email becomes a
      customer message on it (status side effects apply, nothing is emailed back).
    * The thread's ticket is closed → a new ticket, its first event naming the
      previous ticket.
    * The monthly ticket limit is reached (doc 19: beyond the 10 % inbound soft overage) → the
      email is stored with ``quota_blocked = true`` and no ticket. Maintenance turns it into a
      ticket, oldest first, once quota is available again (``release_quota_blocked_emails``).
    * The company is suspended (doc 20) → the email is stored with ``inbound_status =
      'org_suspended'`` and no ticket (no customer is created); restore processes the ones
      younger than 30 days. Closing or closed companies are not polled.
    Returns True when a ticket or message was created.
    """
    org_id = integration.organization_id
    integration_id, integration_address = integration.id, integration.email_address
    org_status = (await db.execute(select(OrganizationORM.status).where(OrganizationORM.id == org_id))).scalar_one_or_none()
    if org_status != "active":
        db.add(EmailMessageORM(
            email_integration_id=integration_id, provider_message_id=message_id, provider_thread_id=thread_id,
            from_address=(from_email or "")[:320], to_address=integration_address,
            subject=tp.clip_title(subject, fallback=tp.NO_SUBJECT), body_text=body, direction="inbound",
            ticket_id=None, inbound_status="org_suspended",
        ))
        await db.commit()
        logger.info("Inbound email %s for org %s held: organization %s", message_id, org_id, org_status)
        return False
    # Doc 15: the shared resolver (normalised + validated email, race-safe, never
    # overwrites an existing customer's name). Committed on its own: the sender is
    # a real contact even if the ticket is refused below (ticket limit).
    try:
        customer, _ = await customer_service.resolve_or_create(
            db, organization_id=org_id, environment=cp.EMAIL_ENVIRONMENT,
            email=from_email, name=from_name, source=provider,
        )
    except cp.CustomerRuleError as exc:
        await db.rollback()
        logger.warning("Inbound email %s for org %s skipped: %s", message_id, org_id, exc.code)
        db.add(EmailMessageORM(
            email_integration_id=integration_id, provider_message_id=message_id, provider_thread_id=thread_id,
            from_address=(from_email or "")[:320], to_address=integration_address,
            subject=tp.clip_title(subject, fallback=tp.NO_SUBJECT), body_text=body, direction="inbound",
            ticket_id=None,
        ))
        await db.commit()
        return False
    await db.commit()

    record = dict(
        email_integration_id=integration.id,
        provider_message_id=message_id,
        provider_thread_id=thread_id,
        from_address=from_email,
        to_address=integration.email_address,
        subject=tp.clip_title(subject, fallback=tp.NO_SUBJECT),
        body_text=body,
        direction="inbound",
    )
    actor = tp.Actor.customer(customer.id)
    previous = await _thread_ticket(db, integration, thread_id)
    try:
        if previous is not None and previous.status != tp.CLOSED:
            await ticket_service.add_message(
                db, previous.id, MessageCreate(body=tp.clip_body(body)),
                organization_id=org_id, actor=actor, deliver=False,
            )
            ticket_id = previous.id
        else:
            ticket = await ticket_service.create_ticket(
                db,
                TicketCreate(title=tp.clip_title(subject), message=tp.clip_body(body)),
                source=provider,
                customer_id=customer.id,
                organization_id=org_id,
                actor=actor,
                previous_ticket_id=previous.id if previous is not None else None,
            )
            ticket_id = ticket.id
    except tp.TicketRuleError as exc:
        await db.rollback()
        if exc.code != "ticket_limit_exceeded":
            raise
        logger.warning(
            "Inbound email %s for org %s held (quota_blocked): monthly ticket limit reached",
            message_id, org_id,
        )
        db.add(EmailMessageORM(ticket_id=None, quota_blocked=True, **record))
        await db.commit()
        return False

    db.add(EmailMessageORM(ticket_id=ticket_id, **record))
    await db.commit()
    await start_automatic(db, ticket_id, "email")      # only if the organization turned email on (doc 33)
    return True


async def release_quota_blocked_emails(db: AsyncSession, *, per_organization: int = 200) -> dict:
    """Turn quota_blocked emails into tickets, oldest first, while quota allows (doc 19).

    Runs from the maintenance task. Per organization it stops at the first email still refused
    by the ticket limit (new period, upgrade or raised entitlement frees quota). Commits per email.
    """
    rows = (await db.execute(
        select(EmailMessageORM.id, EmailIntegrationORM.organization_id)
        .join(EmailIntegrationORM, EmailIntegrationORM.id == EmailMessageORM.email_integration_id)
        .join(OrganizationORM, OrganizationORM.id == EmailIntegrationORM.organization_id)
        .where(EmailMessageORM.quota_blocked.is_(True), OrganizationORM.status == "active")
        .order_by(EmailMessageORM.created_at, EmailMessageORM.id)
    )).all()
    by_org: dict[str, list[str]] = {}
    for message_id, org_id in rows:
        by_org.setdefault(org_id, []).append(message_id)
    released = still_blocked = 0
    for org_id, message_ids in by_org.items():
        for index, message_id in enumerate(message_ids[:per_organization]):
            try:
                if not await _release_one(db, message_id):
                    still_blocked += len(message_ids) - index
                    break
                released += 1
            except Exception:
                await db.rollback()
                logger.exception("quota_blocked email %s could not be released", message_id)
                still_blocked += len(message_ids) - index
                break
    return {"released": released, "still_blocked": still_blocked}


async def release_suspended_emails(db: AsyncSession, organization_id: str | None = None, *,
                                   now: datetime | None = None, limit: int = 200) -> dict:
    """Doc 20: turn emails received while the company was suspended into tickets, oldest first,
    once it is active again — only those younger than 30 days; older ones stay as history. An
    email refused by the ticket limit becomes quota_blocked (released later by maintenance)."""
    from app.core.platform_rbac import SUSPENDED_EMAIL_MAX_AGE

    cutoff = (now or _utc_now().replace(tzinfo=None)) - SUSPENDED_EMAIL_MAX_AGE
    q = (select(EmailMessageORM.id)
         .join(EmailIntegrationORM, EmailIntegrationORM.id == EmailMessageORM.email_integration_id)
         .join(OrganizationORM, OrganizationORM.id == EmailIntegrationORM.organization_id)
         .where(EmailMessageORM.inbound_status == "org_suspended", OrganizationORM.status == "active",
                EmailMessageORM.created_at >= cutoff)
         .order_by(EmailMessageORM.created_at, EmailMessageORM.id).limit(limit))
    if organization_id:
        q = q.where(EmailIntegrationORM.organization_id == organization_id)
    released = blocked = 0
    for message_id in (await db.execute(q)).scalars().all():
        try:
            if await _release_one(db, message_id, held="suspended"):
                released += 1
            else:
                blocked += 1
        except Exception:
            await db.rollback()
            logger.exception("suspended-period email %s could not be released", message_id)
    return {"released": released, "quota_blocked": blocked}


async def _release_one(db: AsyncSession, message_id: str, *, held: str = "quota") -> bool:
    held_filter = (EmailMessageORM.inbound_status == "org_suspended" if held == "suspended"
                   else EmailMessageORM.quota_blocked.is_(True))
    msg = (await db.execute(
        select(EmailMessageORM).where(EmailMessageORM.id == message_id, held_filter)
    )).scalar_one_or_none()
    if msg is None:
        return True
    integration = await db.get(EmailIntegrationORM, msg.email_integration_id)
    org_id = integration.organization_id
    provider = "email_outlook" if integration.provider == "outlook" else "email_gmail"
    from_address, thread_id, subject, body = msg.from_address, msg.provider_thread_id, msg.subject, msg.body_text
    try:
        customer, _ = await customer_service.resolve_or_create(
            db, organization_id=org_id, environment=cp.EMAIL_ENVIRONMENT,
            email=from_address, name=None, source=provider,
        )
    except cp.CustomerRuleError:
        await db.rollback()
        await db.execute(
            EmailMessageORM.__table__.update().where(EmailMessageORM.id == message_id)
            .values(quota_blocked=False, inbound_status=None)
        )
        await db.commit()
        return True
    actor = tp.Actor.customer(customer.id)
    previous = await _thread_ticket(db, integration, thread_id)
    try:
        if previous is not None and previous.status != tp.CLOSED:
            await ticket_service.add_message(
                db, previous.id, MessageCreate(body=tp.clip_body(body)),
                organization_id=org_id, actor=actor, deliver=False,
            )
            ticket_id = previous.id
        else:
            ticket = await ticket_service.create_ticket(
                db, TicketCreate(title=tp.clip_title(subject), message=tp.clip_body(body)),
                source=provider, customer_id=customer.id, organization_id=org_id, actor=actor,
                previous_ticket_id=previous.id if previous is not None else None,
            )
            ticket_id = ticket.id
    except tp.TicketRuleError as exc:
        await db.rollback()
        if exc.code == "ticket_limit_exceeded":
            if held == "suspended":
                # Hand it to the quota-blocked release (doc 19).
                await db.execute(
                    EmailMessageORM.__table__.update().where(EmailMessageORM.id == message_id)
                    .values(quota_blocked=True, inbound_status=None)
                )
                await db.commit()
            return False
        raise
    await db.execute(
        EmailMessageORM.__table__.update().where(EmailMessageORM.id == message_id)
        .values(quota_blocked=False, inbound_status=None, ticket_id=ticket_id)
    )
    await db.commit()
    await start_automatic(db, ticket_id, "email")
    return True


# ── Reply threading ───────────────────────────────────────────────────────────


async def send_reply(db: AsyncSession, ticket_id: str, body: str) -> bool:
    """Send a reply to an email-sourced ticket via the correct provider."""
    ticket = await db.get(TicketORM, ticket_id)
    if not ticket or ticket.source not in ("email_gmail", "email_outlook"):
        return False
    # Doc 20: nothing is sent for a suspended, closing or closed company.
    org_status = (await db.execute(
        select(OrganizationORM.status).where(OrganizationORM.id == ticket.organization_id))).scalar_one_or_none()
    if org_status != "active":
        return False

    email_msg_result = await db.execute(
        select(EmailMessageORM)
        .where(EmailMessageORM.ticket_id == ticket_id, EmailMessageORM.direction == "inbound")
        .order_by(EmailMessageORM.created_at.asc())
        .limit(1)
    )
    email_msg = email_msg_result.scalar_one_or_none()
    if not email_msg:
        return False

    integration = await db.get(EmailIntegrationORM, email_msg.email_integration_id)
    if not integration or not integration.is_active:
        return False

    access = await get_valid_access_token(db, integration)
    thread_id = email_msg.provider_thread_id

    if integration.provider == _PROVIDER_GMAIL:
        await _gmail_send_reply(access, integration.email_address, email_msg.from_address, thread_id, body, email_msg.provider_message_id)
    else:
        await _outlook_send_reply(access, thread_id, body, email_msg.provider_message_id)

    db.add(EmailMessageORM(
        email_integration_id=integration.id,
        ticket_id=ticket_id,
        provider_message_id=f"reply-{_utc_now().timestamp()}",
        provider_thread_id=thread_id,
        from_address=integration.email_address,
        to_address=email_msg.from_address,
        subject=f"Re: {email_msg.subject}",
        body_text=body,
        direction="outbound",
    ))
    await db.commit()
    return True


async def _gmail_send_reply(access: str, from_email: str, to_email: str, thread_id: str, body: str, in_reply_to: str):
    raw_message = _build_gmail_reply(from_email, to_email, body, thread_id, in_reply_to)
    async with httpx.AsyncClient() as client:
        resp = await client.post(
            "https://gmail.googleapis.com/gmail/v1/users/me/messages/send",
            headers={"Authorization": f"Bearer {access}"},
            json={"raw": raw_message, "threadId": thread_id},
        )
        resp.raise_for_status()


async def _outlook_send_reply(access: str, thread_id: str, body: str, in_reply_to: str):
    async with httpx.AsyncClient() as client:
        resp = await client.post(
            f"https://graph.microsoft.com/v1.0/me/messages/{in_reply_to}/reply",
            headers={"Authorization": f"Bearer {access}"},
            json={"comment": body},
        )
        resp.raise_for_status()


# ── Helpers ───────────────────────────────────────────────────────────────────


def _display_name(from_header: str) -> str:
    """'"Doe, Jane" <jane@x.com>' → 'Doe, Jane'; '' when there is no display name (doc 15).

    The customer resolver turns an empty name into the part before ``@``, so
    "Name <email>" is never stored as a name.
    """
    name, _addr = parseaddr(from_header or "")
    return name.strip()


def _parse_email(from_header: str) -> str:
    """Extract the address from a From header ('Name <email>' or a bare address)."""
    _name, addr = parseaddr(from_header or "")
    return (addr or from_header or "").strip().lower()


def _extract_gmail_body(msg: dict) -> str:
    payload = msg.get("payload", {})
    parts = payload.get("parts") or [payload]
    for part in parts:
        if part.get("mimeType") == "text/plain" and part.get("body", {}).get("data"):
            import base64
            return base64.urlsafe_b64decode(part["body"]["data"]).decode("utf-8", errors="replace")
        if part.get("mimeType") == "text/html" and part.get("body", {}).get("data"):
            import base64
            return base64.urlsafe_b64decode(part["body"]["data"]).decode("utf-8", errors="replace")
    snippet = msg.get("snippet", "")
    return snippet


def _build_gmail_reply(from_email: str, to_email: str, body: str, thread_id: str, in_reply_to: str) -> str:
    import base64
    message = (
        f"From: {from_email}\r\n"
        f"To: {to_email}\r\n"
        f"Subject: \r\n"
        f"In-Reply-To: {in_reply_to}\r\n"
        f"References: {in_reply_to}\r\n"
        f"\r\n"
        f"{body}"
    )
    return base64.urlsafe_b64encode(message.encode()).decode()


async def _gmail_mark_read(headers: dict, msg_id: str):
    async with httpx.AsyncClient() as client:
        await client.post(
            f"https://gmail.googleapis.com/gmail/v1/users/me/messages/{msg_id}/modify",
            headers=headers,
            json={"removeLabelIds": ["UNREAD"]},
        )


async def _outlook_mark_read(headers: dict, msg_id: str):
    async with httpx.AsyncClient() as client:
        await client.patch(
            f"https://graph.microsoft.com/v1.0/me/messages/{msg_id}",
            headers=headers,
            json={"isRead": True},
        )


async def get_integration(db: AsyncSession, integration_id: str, org_id: str) -> EmailIntegrationORM | None:
    result = await db.execute(
        select(EmailIntegrationORM).where(
            EmailIntegrationORM.id == integration_id,
            EmailIntegrationORM.organization_id == org_id,
        )
    )
    return result.scalar_one_or_none()


async def update_integration(
    db: AsyncSession, integration_id: str, org_id: str, is_active: bool | None = None
) -> EmailIntegrationORM | None:
    integration = await get_integration(db, integration_id, org_id)
    if not integration:
        return None
    if is_active is not None:
        integration.is_active = is_active
    await db.commit()
    await db.refresh(integration)
    return integration


async def get_integrations_for_org(db: AsyncSession, org_id: str) -> list[EmailIntegrationORM]:
    result = await db.execute(
        select(EmailIntegrationORM)
        .where(EmailIntegrationORM.organization_id == org_id)
        .order_by(EmailIntegrationORM.created_at.desc())
    )
    return result.scalars().all()


async def disconnect_integration(db: AsyncSession, integration_id: str, org_id: str) -> bool:
    result = await db.execute(
        select(EmailIntegrationORM).where(
            EmailIntegrationORM.id == integration_id,
            EmailIntegrationORM.organization_id == org_id,
        )
    )
    integration = result.scalar_one_or_none()
    if not integration:
        return False
    await db.delete(integration)
    await db.commit()
    return True
