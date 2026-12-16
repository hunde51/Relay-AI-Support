"""Ticket creation and field updates (doc 14 stages 5–7)."""
from __future__ import annotations

import hashlib
import json
import logging
from datetime import timedelta

from sqlalchemy import delete, select
from sqlalchemy.exc import IntegrityError
from sqlalchemy.ext.asyncio import AsyncSession

from app.services import customer_service
from app.core import ticket_policy as tp
from app.core.ticket_policy import Actor, TicketRuleError
from app.models.base import utc_now
from app.models.ticket import TicketIdempotencyKeyORM, TicketORM
from app.repositories import ticket_repository
from app.repositories import ticket_repository as repo
from app.schemas.ticket import TicketCreate, TicketFilters, TicketUpdate
from app.services.ticket_service.core import Effects, apply_status, commit, load_locked, touch

logger = logging.getLogger(__name__)


# ── Idempotency ───────────────────────────────────────────────────────────────

def request_hash(data: TicketCreate, extra: dict | None = None) -> str:
    body = {**data.model_dump(mode="json"), **(extra or {})}
    return hashlib.sha256(json.dumps(body, sort_keys=True).encode()).hexdigest()


def validate_idempotency_key(key: str | None) -> str | None:
    if key is None:
        return None
    key = key.strip()
    if not key or len(key) > tp.IDEMPOTENCY_KEY_MAX or not key.isprintable():
        raise TicketRuleError("invalid_idempotency_key", 422)
    return key


async def _replay(db: AsyncSession, organization_id: str, environment: str, key: str, req_hash: str):
    """The ticket stored for this key, None when the key is unused (or expired → deleted)."""
    row = (await db.execute(
        select(TicketIdempotencyKeyORM).where(
            TicketIdempotencyKeyORM.organization_id == organization_id,
            TicketIdempotencyKeyORM.environment == environment,
            TicketIdempotencyKeyORM.key == key,
        )
    )).scalar_one_or_none()
    if row is None:
        return None
    if row.created_at < utc_now() - timedelta(hours=tp.IDEMPOTENCY_TTL_HOURS):
        await db.execute(delete(TicketIdempotencyKeyORM).where(TicketIdempotencyKeyORM.id == row.id))
        await db.flush()
        return None
    if row.request_hash != req_hash:
        raise TicketRuleError("idempotency_key_reused", 409)
    return await db.get(TicketORM, row.ticket_id)


async def purge_idempotency_keys(db: AsyncSession) -> int:
    cutoff = utc_now() - timedelta(hours=tp.IDEMPOTENCY_TTL_HOURS)
    result = await db.execute(delete(TicketIdempotencyKeyORM).where(TicketIdempotencyKeyORM.created_at < cutoff))
    await db.commit()
    return result.rowcount or 0


# ── Creation ──────────────────────────────────────────────────────────────────

async def _allocate_id(db: AsyncSession) -> str:
    for _ in range(tp.TICKET_ID_ATTEMPTS):
        candidate = tp.new_ticket_id()
        if not await repo.id_exists(db, candidate):
            return candidate
    raise TicketRuleError("ticket_id_unavailable", 503)


async def create_ticket_idempotent(
    db: AsyncSession,
    data: TicketCreate,
    *,
    organization_id: str,
    actor: Actor,
    source: str = "manual",
    environment: str = "production",
    customer_id: str | None = None,
    idempotency_key: str | None = None,
    hash_extra: dict | None = None,
    previous_ticket_id: str | None = None,
) -> tuple[TicketORM, bool]:
    """Create a ticket; returns (ticket, replayed).

    One transaction: production tickets lock this period's usage row, check the
    monthly limit and increment ``tickets_created`` (test tickets are not
    counted); the ticket, its first event, the idempotency record and webhook
    delivery rows commit together.
    """
    from app.services.billing_service import reserve_ticket_quota
    from app.services.usage_service import record_ticket_created

    if source not in tp.SOURCES:
        raise ValueError(f"unknown ticket source {source!r}")
    customer_id = data.customer_id or customer_id
    if customer_id:
        # Doc 15: same organization AND environment, not erased; merged → its target.
        customer_id = await customer_service.resolve_link(
            db, organization_id, environment, customer_id, actor_user_id=actor.user_id,
        )
    key = validate_idempotency_key(idempotency_key)
    req_hash = request_hash(data, hash_extra) if key else None

    counted = environment == "production"
    period = None
    for locked in ((False, True) if counted else (False,)):
        if locked:
            # Row lock on this period's usage record: serialises concurrent creates,
            # so the limit check and the increment below are atomic.
            period = await reserve_ticket_quota(
                db, organization_id, environment, soft_overage=source in tp.INBOUND_SOURCES,
            )
        if key:
            # Checked before the quota (a replay is never refused for the limit)
            # and again under the lock (a concurrent twin may have just committed).
            existing = await _replay(db, organization_id, environment, key, req_hash)
            if existing is not None:
                await db.commit()
                return existing, True

    now = utc_now()
    priority = getattr(data.priority, "value", data.priority)
    ticket = TicketORM(
        id=await _allocate_id(db),
        organization_id=organization_id,
        title=data.title,
        message=data.message,
        priority=priority,
        category=getattr(data.category, "value", data.category),
        source=source,
        customer_id=customer_id,
        environment=environment,
        status=tp.OPEN,
        sla_due_at=tp.sla_due(now, priority),
        created_at=now,
        updated_at=now,
    )
    db.add(ticket)
    await db.flush()
    meta = {"source": source}
    if previous_ticket_id:
        meta["previous_ticket_id"] = previous_ticket_id
    repo.add_event(db, ticket, actor, "ticket_created", None, ticket.status, meta)
    # Doc 16: ledger row ``ticket_created:<id>`` (+1 for production) in the ticket's transaction;
    # test tickets are recorded as non-billable.
    if await record_ticket_created(db, organization_id, ticket.id, environment, period=period):
        # Doc 19: 80 % / 100 % / soft-overage alerts, once per period, in this transaction.
        from app.services.billing_service import after_ticket_counted

        await after_ticket_counted(db, organization_id, period, source)

    fx = Effects(organization_id)
    await fx.webhook(db, ticket, "ticket.created")
    fx.broadcast({"event": "ticket_created", "ticket_id": ticket.id, "status": ticket.status})
    if key:
        db.add(TicketIdempotencyKeyORM(
            organization_id=organization_id, environment=environment, key=key, request_hash=req_hash,
            ticket_id=ticket.id, api_key_id=actor.api_key_id, user_id=actor.user_id,
        ))
        try:
            await db.flush()
        except IntegrityError:
            # A concurrent request with the same key won: return its ticket.
            await db.rollback()
            existing = await _replay(db, organization_id, environment, key, req_hash)
            await db.commit()
            if existing is None:
                raise
            return existing, True
    await commit(db, fx, ticket)
    return ticket, False


async def create_ticket(
    db: AsyncSession,
    data: TicketCreate,
    current_user: dict | None = None,
    source: str | None = None,
    customer_id: str | None = None,
    organization_id: str | None = None,
    environment: str = "production",
    *,
    actor: Actor | None = None,
    previous_ticket_id: str | None = None,
) -> TicketORM:
    org_id = organization_id or (current_user.get("organization_id") if current_user else None)
    if not org_id:
        raise ValueError("organization_id is required to create a ticket")
    ticket, _ = await create_ticket_idempotent(
        db, data,
        organization_id=org_id,
        actor=actor or Actor.from_principal(current_user),
        source=source or (current_user.get("source") if current_user else None) or "manual",
        environment=environment,
        customer_id=customer_id,
        previous_ticket_id=previous_ticket_id,
    )
    return ticket


# ── Reads ─────────────────────────────────────────────────────────────────────

async def get_all_tickets(db: AsyncSession, filters: TicketFilters, current_user: dict | None = None):
    return await ticket_repository.get_all(db, filters, current_user=current_user)


async def get_ticket(
    db: AsyncSession, ticket_id: str, organization_id: str | None = None, environment: str | None = None,
):
    if organization_id:
        return await ticket_repository.get_by_id_scoped(db, ticket_id, organization_id, environment)
    return await ticket_repository.get_by_id(db, ticket_id)


# ── Field updates ─────────────────────────────────────────────────────────────

async def update_ticket(
    db: AsyncSession,
    ticket_id: str,
    data: TicketUpdate,
    *,
    organization_id: str | None = None,
    actor: Actor | None = None,
):
    """PATCH: status through the state machine, priority (recomputes the SLA), category."""
    actor = actor or Actor.system()
    ticket = await load_locked(db, ticket_id, organization_id)
    fx = Effects(ticket.organization_id)
    changed = False
    if data.status is not None:
        changed |= await apply_status(db, fx, ticket, getattr(data.status, "value", data.status), actor)

    fields: dict[str, str | None] = {}
    changes: dict[str, dict] = {}
    if "customer_id" in data.model_fields_set:
        new_customer = data.customer_id
        if new_customer:
            new_customer = await customer_service.resolve_link(
                db, ticket.organization_id, ticket.environment, new_customer, actor_user_id=actor.user_id,
            )
        if new_customer != ticket.customer_id:
            repo.add_event(db, ticket, actor, "customer_changed", ticket.customer_id, new_customer)
            changes["customer_id"] = {"from": ticket.customer_id, "to": new_customer}
            ticket.customer_id = new_customer
            fields["customer_id"] = new_customer
    for name in ("priority", "category"):
        value = getattr(data, name)
        if value is None:
            continue
        value = getattr(value, "value", value)
        old = getattr(ticket, name)
        if value == old:
            continue
        setattr(ticket, name, value)
        changes[name] = {"from": old, "to": value}
        repo.add_event(db, ticket, actor, f"{name}_changed", old, value)
        fields[name] = value
    if "priority" in fields:
        ticket.sla_due_at = tp.sla_due(ticket.created_at, fields["priority"])
    if fields:
        touch(ticket)
        await fx.webhook(db, ticket, "ticket.updated", {**fields, "status": ticket.status, "change": "fields"}, changes)
        fx.broadcast({"event": "ticket_updated", "ticket_id": ticket.id, "status": ticket.status})
        changed = True

    if changed:
        await commit(db, fx, ticket)
    else:
        await db.commit()
    return ticket
