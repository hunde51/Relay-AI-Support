"""Customers (doc 15): identity, safe creation from every channel, lifecycle, lists.

Every place that creates or links a customer goes through this module: portal
(``api/customers.py``), ``/v1`` (``api/external.py``), the widget
(``widget_service``), Gmail/Outlook (``email_service``) and ticket links
(``ticket_service``). Rules live in ``app/core/customer_policy.py``.

Functions named ``*_customer`` / ``merge`` / ``archive`` / ``erase`` are request
level and commit. ``resolve_or_create`` and ``resolve_link`` never commit: the
caller's transaction (usually a ticket create) decides.
"""
from __future__ import annotations

import logging
import math
from datetime import datetime

from sqlalchemy import and_, func, or_, select, update
from sqlalchemy.exc import IntegrityError
from sqlalchemy.ext.asyncio import AsyncSession

from app.core import customer_policy as cp
from app.core.customer_policy import CustomerRuleError
from app.models.base import make_id, utc_now
from app.models.customer import CustomerORM
from app.models.ticket import TicketEventORM, TicketMessageORM, TicketORM
from app.services.audit_service import email_fingerprint, record_audit

logger = logging.getLogger(__name__)


# ── Reads / locks ─────────────────────────────────────────────────────────────

async def get_customer(
    db: AsyncSession, organization_id: str, customer_id: str, environment: str | None = None,
) -> CustomerORM:
    """The organization's customer (any status) or 404 ``customer_not_found``."""
    q = select(CustomerORM).where(CustomerORM.id == customer_id, CustomerORM.organization_id == organization_id)
    if environment:
        q = q.where(CustomerORM.environment == environment)
    customer = (await db.execute(q)).scalar_one_or_none()
    if customer is None:
        raise CustomerRuleError("customer_not_found", 404)
    return customer


async def _lock(db: AsyncSession, organization_id: str, *customer_ids: str) -> dict[str, CustomerORM]:
    """``SELECT … FOR UPDATE`` in id order (no deadlock between two merges)."""
    rows = (await db.execute(
        select(CustomerORM)
        .where(CustomerORM.id.in_(customer_ids), CustomerORM.organization_id == organization_id)
        .order_by(CustomerORM.id)
        .with_for_update()
        .execution_options(populate_existing=True)
    )).scalars().all()
    return {c.id: c for c in rows}


async def _lock_one(db: AsyncSession, organization_id: str, customer_id: str,
                    environment: str | None = None) -> CustomerORM:
    customer = (await _lock(db, organization_id, customer_id)).get(customer_id)
    if customer is None or (environment and customer.environment != environment):
        await db.rollback()
        raise CustomerRuleError("customer_not_found", 404)
    return customer


async def follow_merges(db: AsyncSession, customer: CustomerORM) -> CustomerORM:
    """The live customer a merged one now lives in (chains are flattened on merge)."""
    seen = 0
    while customer.status == cp.MERGED and customer.merged_into_id and seen < cp.MERGE_CHAIN_MAX:
        nxt = await db.get(CustomerORM, customer.merged_into_id)
        if nxt is None:
            break
        customer, seen = nxt, seen + 1
    return customer


async def _live_one(db: AsyncSession, organization_id: str, environment: str, **where) -> CustomerORM | None:
    q = select(CustomerORM).where(
        CustomerORM.organization_id == organization_id,
        CustomerORM.environment == environment,
        CustomerORM.status.in_(cp.LIVE_STATUSES),
    )
    for column, value in where.items():
        q = q.where(getattr(CustomerORM, column) == value)
    return (await db.execute(q.order_by(CustomerORM.created_at, CustomerORM.id).limit(1))).scalars().first()


async def _match(
    db: AsyncSession, organization_id: str, environment: str, email: str, external_id: str | None,
) -> CustomerORM | None:
    """Matching order: external_id → email → a merged record's target.

    external_id on A and email on B → 409 ``customer_identity_conflict`` (never a
    silent merge). Erased customers never match (their email is replaced).
    """
    by_ext = await _live_one(db, organization_id, environment, external_id=external_id) if external_id else None
    by_email = await _live_one(db, organization_id, environment, email=email)
    if by_ext is not None and by_email is not None and by_ext.id != by_email.id:
        raise CustomerRuleError("customer_identity_conflict", 409,
                                external_id_customer_id=by_ext.id, email_customer_id=by_email.id)
    if by_ext is not None:
        return by_ext
    if by_email is not None:
        if external_id and by_email.external_id and by_email.external_id != external_id:
            raise CustomerRuleError("customer_identity_conflict", 409, email_customer_id=by_email.id)
        return by_email

    conds = [CustomerORM.email == email]
    if external_id:
        conds.append(CustomerORM.external_id == external_id)
    merged = (await db.execute(
        select(CustomerORM).where(
            CustomerORM.organization_id == organization_id,
            CustomerORM.environment == environment,
            CustomerORM.status == cp.MERGED,
            or_(*conds),
        ).order_by(CustomerORM.created_at).limit(1)
    )).scalars().first()
    if merged is not None:
        target = await follow_merges(db, merged)
        if target.status in cp.LIVE_STATUSES:
            return target
    return None


def _insert_stmt(db: AsyncSession):
    dialect = db.bind.dialect.name if db.bind is not None else "sqlite"
    if dialect == "postgresql":
        from sqlalchemy.dialects.postgresql import insert
    else:
        from sqlalchemy.dialects.sqlite import insert
    return insert(CustomerORM.__table__)


async def _insert_or_nothing(db: AsyncSession, **values) -> str | None:
    """``INSERT … ON CONFLICT DO NOTHING RETURNING id``: None when a unique index refused it.

    No conflict target: the partial unique indexes on email and external_id both
    count. On PostgreSQL a concurrent twin makes this wait for the other
    transaction, then return nothing; the transaction stays usable.
    """
    now = utc_now()
    new_id = make_id("CUS")
    stmt = _insert_stmt(db).values(
        id=new_id, created_at=now, updated_at=now, status=cp.ACTIVE, **values,
    ).on_conflict_do_nothing().returning(CustomerORM.__table__.c.id)
    return (await db.execute(stmt)).scalar_one_or_none()


# ── Resolve or create (every channel) ─────────────────────────────────────────

async def _reactivate(db: AsyncSession, customer: CustomerORM, source: str, actor_user_id: str | None) -> None:
    customer.status = cp.ACTIVE
    customer.archived_at = None
    record_audit(db, organization_id=customer.organization_id, actor_user_id=actor_user_id,
                 action="customer.reactivated", resource_type="customer", resource_id=customer.id,
                 metadata={"source": source})


async def resolve_or_create(
    db: AsyncSession,
    *,
    organization_id: str,
    environment: str,
    email: str,
    source: str,
    name: str | None = None,
    external_id: str | None = None,
    company: str | None = None,
    metadata: dict | None = None,
    fill_empty: bool = False,
    actor_user_id: str | None = None,
) -> tuple[CustomerORM, bool]:
    """Find the customer for this identity or create it; returns (customer, created).

    * Never commits (flushes only).
    * Existing data is never overwritten. An empty name is filled in; with
      ``fill_empty`` (``/v1``) empty external_id/company/metadata are too.
    * An archived customer becomes active again (audit ``customer.reactivated``).
    * A merged customer resolves to its target; an erased email creates a new one.
    """
    if source not in cp.SOURCES:
        raise ValueError(f"unknown customer source {source!r}")
    environment = cp.clean_environment(environment)
    email = cp.clean_email(email)
    external_id = cp.clean_external_id(external_id)
    company = cp.clean_company(company)
    metadata = cp.clean_metadata(metadata)

    for _ in range(3):
        customer = await _match(db, organization_id, environment, email, external_id)
        if customer is not None:
            if customer.status == cp.ARCHIVED:
                await _reactivate(db, customer, source, actor_user_id)
            if not (customer.name or "").strip():
                customer.name = cp.clean_name(name, email)
            if fill_empty:
                if external_id and not customer.external_id:
                    customer.external_id = external_id
                if company and not customer.company:
                    customer.company = company
                if metadata and not customer.metadata_json:
                    customer.metadata_json = metadata
            await db.flush()
            return customer, False
        new_id = await _insert_or_nothing(
            db, organization_id=organization_id, environment=environment, email=email,
            name=cp.clean_name(name, email), external_id=external_id, company=company,
            metadata=metadata,
        )
        if new_id is not None:
            return await db.get(CustomerORM, new_id), True
        # A concurrent insert won the unique index: match again.
    raise CustomerRuleError("customer_exists", 409)


async def resolve_link(
    db: AsyncSession, organization_id: str, environment: str, customer_id: str, *, source: str = "ticket",
    actor_user_id: str | None = None,
) -> str:
    """Validate a ``customer_id`` given with a ticket; returns the id to store.

    Same organization and environment, not erased (422 ``invalid_customer``);
    a merged id resolves to its target; an archived customer is reactivated.
    """
    customer = (await db.execute(select(CustomerORM).where(
        CustomerORM.id == customer_id, CustomerORM.organization_id == organization_id,
    ))).scalar_one_or_none()
    if customer is None or customer.environment != environment:
        raise CustomerRuleError("invalid_customer", 422)
    customer = await follow_merges(db, customer)
    if customer.status not in cp.LIVE_STATUSES:
        raise CustomerRuleError("invalid_customer", 422, message="This customer was erased.")
    if customer.status == cp.ARCHIVED:
        await _reactivate(db, customer, source, actor_user_id)
        await db.flush()
    return customer.id


# ── Portal / API writes (commit) ──────────────────────────────────────────────

async def _existing_conflict(
    db: AsyncSession, organization_id: str, environment: str, email: str | None, external_id: str | None,
    exclude_id: str | None = None,
) -> CustomerORM | None:
    conds = []
    if email:
        conds.append(CustomerORM.email == email)
    if external_id:
        conds.append(CustomerORM.external_id == external_id)
    if not conds:
        return None
    q = select(CustomerORM).where(
        CustomerORM.organization_id == organization_id,
        CustomerORM.environment == environment,
        CustomerORM.status.in_(cp.LIVE_STATUSES),
        or_(*conds),
    )
    if exclude_id:
        q = q.where(CustomerORM.id != exclude_id)
    return (await db.execute(q.limit(1))).scalars().first()


async def create_customer(
    db: AsyncSession,
    *,
    organization_id: str,
    environment: str,
    email: str,
    name: str | None = None,
    external_id: str | None = None,
    company: str | None = None,
    metadata: dict | None = None,
    actor_user_id: str | None = None,
) -> CustomerORM:
    """Portal create: an existing email or external_id → 409 ``customer_exists`` (with its id)."""
    environment = cp.clean_environment(environment)
    email = cp.clean_email(email)
    external_id = cp.clean_external_id(external_id)
    company = cp.clean_company(company)
    metadata = cp.clean_metadata(metadata)
    existing = await _existing_conflict(db, organization_id, environment, email, external_id)
    if existing is None:
        merged = (await db.execute(select(CustomerORM).where(
            CustomerORM.organization_id == organization_id, CustomerORM.environment == environment,
            CustomerORM.status == cp.MERGED, CustomerORM.email == email,
        ).limit(1))).scalars().first()
        if merged is not None:
            target = await follow_merges(db, merged)
            if target.status in cp.LIVE_STATUSES:
                existing = target
    if existing is not None:
        raise CustomerRuleError("customer_exists", 409, customer_id=existing.id)
    new_id = await _insert_or_nothing(
        db, organization_id=organization_id, environment=environment, email=email,
        name=cp.clean_name(name, email), external_id=external_id, company=company, metadata=metadata,
    )
    if new_id is None:
        await db.rollback()
        winner = await _existing_conflict(db, organization_id, environment, email, external_id)
        raise CustomerRuleError("customer_exists", 409, customer_id=winner.id if winner else None)
    record_audit(db, organization_id=organization_id, actor_user_id=actor_user_id,
                 action="customer.created", resource_type="customer", resource_id=new_id,
                 metadata={"environment": environment})
    await db.commit()
    return await get_customer(db, organization_id, new_id)


def _check_editable(customer: CustomerORM) -> None:
    if customer.status == cp.MERGED:
        raise CustomerRuleError("customer_merged", 409, merged_into_id=customer.merged_into_id)
    if customer.status == cp.ERASED:
        raise CustomerRuleError("customer_erased", 409)


UPDATABLE = ("name", "email", "company", "external_id", "metadata")


async def update_customer(
    db: AsyncSession,
    organization_id: str,
    customer_id: str,
    changes: dict,
    *,
    actor_user_id: str | None = None,
    environment: str | None = None,
) -> CustomerORM:
    """PATCH: only the given fields; identity rules apply (409 ``customer_exists``)."""
    customer = await _lock_one(db, organization_id, customer_id, environment)
    try:
        _check_editable(customer)
        values: dict = {}
        if "email" in changes:
            values["email"] = cp.clean_email(changes["email"])
        if "external_id" in changes:
            values["external_id"] = cp.clean_external_id(changes["external_id"])
        if "company" in changes:
            values["company"] = cp.clean_company(changes["company"])
        if "metadata" in changes:
            values["metadata_json"] = cp.clean_metadata(changes["metadata"])
        if "name" in changes:
            name = cp.clean_name(changes["name"])
            if not name:
                raise CustomerRuleError("validation_error", 422, message="name: must not be empty.",
                                        field_errors={"name": "Must not be empty."})
            values["name"] = name
        values = {k: v for k, v in values.items() if getattr(customer, k) != v}
        if not values:
            await db.commit()
            return customer
        clash = await _existing_conflict(
            db, organization_id, customer.environment,
            values.get("email"), values.get("external_id"), exclude_id=customer.id,
        )
        if clash is not None:
            raise CustomerRuleError("customer_exists", 409, customer_id=clash.id)
    except CustomerRuleError:
        await db.rollback()
        raise

    old_email = customer.email
    for k, v in values.items():
        setattr(customer, k, v)
    audit_meta: dict = {"fields": sorted(k if k != "metadata_json" else "metadata" for k in values)}
    if "email" in values:
        # Never the plain addresses in the audit log.
        audit_meta["old_email_fingerprint"] = email_fingerprint(old_email)
        audit_meta["new_email_fingerprint"] = email_fingerprint(values["email"])
    record_audit(db, organization_id=organization_id, actor_user_id=actor_user_id,
                 action="customer.email_changed" if "email" in values else "customer.updated",
                 resource_type="customer", resource_id=customer.id, metadata=audit_meta)
    try:
        await db.commit()
    except IntegrityError:
        await db.rollback()
        clash = await _existing_conflict(db, organization_id, customer.environment,
                                         values.get("email"), values.get("external_id"), exclude_id=customer_id)
        raise CustomerRuleError("customer_exists", 409, customer_id=clash.id if clash else None)
    return customer


async def merge_customers(
    db: AsyncSession, organization_id: str, target_id: str, source_id: str, *, actor_user_id: str | None,
) -> tuple[CustomerORM, dict]:
    """Merge ``source`` into ``target`` in one transaction; idempotent when repeated.

    Tickets and customer messages move to the target; the source becomes
    ``merged`` (``merged_into_id`` = target); customers merged into the source
    are re-pointed (chains stay one hop); the target keeps its fields and only
    empty ones are filled from the source.
    """
    if target_id == source_id:
        raise CustomerRuleError("invalid_merge", 422, message="A customer cannot be merged into itself.")
    rows = await _lock(db, organization_id, target_id, source_id)
    target, source = rows.get(target_id), rows.get(source_id)
    try:
        if target is None or source is None:
            raise CustomerRuleError("customer_not_found", 404)
        if source.status == cp.MERGED and source.merged_into_id == target.id:
            await db.commit()
            return target, {"tickets_moved": 0, "messages_moved": 0, "already_merged": True}
        if target.environment != source.environment:
            raise CustomerRuleError("invalid_merge", 422,
                                    message="Customers in different environments cannot be merged.")
        for c in (target, source):
            _check_editable(c)
    except CustomerRuleError:
        await db.rollback()
        raise

    tickets_moved = (await db.execute(
        update(TicketORM)
        .where(TicketORM.customer_id == source.id, TicketORM.organization_id == organization_id)
        .values(customer_id=target.id)
    )).rowcount or 0
    messages_moved = (await db.execute(
        update(TicketMessageORM).where(TicketMessageORM.sender_customer_id == source.id)
        .values(sender_customer_id=target.id)
    )).rowcount or 0
    await db.execute(
        update(CustomerORM)
        .where(CustomerORM.merged_into_id == source.id, CustomerORM.organization_id == organization_id)
        .values(merged_into_id=target.id)
    )
    source_external_id = source.external_id
    source.status = cp.MERGED
    source.merged_into_id = target.id
    await db.flush()  # the source leaves the live unique indexes before the target takes its values
    if not target.company and source.company:
        target.company = source.company
    if not target.external_id and source_external_id:
        target.external_id = source_external_id
    if source.metadata_json:
        target.metadata_json = {**source.metadata_json, **(target.metadata_json or {})}
    if not (target.name or "").strip():
        target.name = source.name
    target.updated_at = utc_now()
    summary = {"tickets_moved": tickets_moved, "messages_moved": messages_moved, "already_merged": False}
    record_audit(db, organization_id=organization_id, actor_user_id=actor_user_id,
                 action="customer.merged", resource_type="customer", resource_id=target.id,
                 metadata={"source_customer_id": source.id, **summary})
    await db.commit()
    return target, summary


async def set_archived(
    db: AsyncSession, organization_id: str, customer_id: str, archived: bool, *, actor_user_id: str | None,
) -> CustomerORM:
    customer = await _lock_one(db, organization_id, customer_id)
    try:
        _check_editable(customer)
    except CustomerRuleError:
        await db.rollback()
        raise
    want = cp.ARCHIVED if archived else cp.ACTIVE
    if customer.status != want:
        customer.status = want
        customer.archived_at = utc_now() if archived else None
        record_audit(db, organization_id=organization_id, actor_user_id=actor_user_id,
                     action="customer.archived" if archived else "customer.unarchived",
                     resource_type="customer", resource_id=customer.id)
    await db.commit()
    return customer


def _erase_fields(customer: CustomerORM, now: datetime) -> None:
    customer.name = cp.ERASED_NAME
    customer.email = cp.erased_email(customer.id)
    customer.company = None
    customer.external_id = None
    customer.metadata_json = None
    customer.status = cp.ERASED
    customer.merged_into_id = None
    customer.erased_at = now


async def _erase_locked(db: AsyncSession, customer: CustomerORM, *, actor_user_id: str | None, reason: str) -> int:
    """Erase ``customer`` and every customer merged into it (the same person). No commit."""
    now = utc_now()
    merged_sources = (await db.execute(
        select(CustomerORM).where(CustomerORM.merged_into_id == customer.id).with_for_update()
    )).scalars().all()
    for c in merged_sources:
        _erase_fields(c, now)
    fingerprint = email_fingerprint(customer.email)
    _erase_fields(customer, now)
    record_audit(db, organization_id=customer.organization_id, actor_user_id=actor_user_id,
                 action="customer.erased", resource_type="customer", resource_id=customer.id,
                 metadata={"email_fingerprint": fingerprint, "merged_records_erased": len(merged_sources),
                           "reason": reason})
    return 1 + len(merged_sources)


async def erase_customer(db: AsyncSession, organization_id: str, customer_id: str, *, actor_user_id: str | None) -> None:
    """Remove personal data; tickets and messages stay linked. Repeat → no-op."""
    customer = await _lock_one(db, organization_id, customer_id)
    if customer.status == cp.ERASED:
        await db.commit()
        return
    await _erase_locked(db, customer, actor_user_id=actor_user_id, reason="request")
    await db.commit()


async def erase_closed_organizations(db: AsyncSession, now: datetime | None = None,
        organization_ids: list[str] | None = None) -> dict:
    """Erase the customers of organizations closed for 30 days (same rule as knowledge, doc 13)."""
    from app.services.knowledge_service import closed_organization_ids

    summary = {"organizations": 0, "customers_erased": 0}
    for org_id in await closed_organization_ids(db, now, organization_ids):
        ids = (await db.execute(select(CustomerORM.id).where(
            CustomerORM.organization_id == org_id, CustomerORM.status != cp.ERASED,
        ))).scalars().all()
        if not ids:
            continue
        rows = await _lock(db, org_id, *ids)
        now_ts = utc_now()
        for c in rows.values():
            if c.status != cp.ERASED:
                _erase_fields(c, now_ts)
        record_audit(db, organization_id=org_id, actor_user_id=None, action="customers.organization_erased",
                     resource_type="organization", resource_id=org_id, metadata={"customers": len(rows)})
        await db.commit()
        summary["organizations"] += 1
        summary["customers_erased"] += len(rows)
    return summary


# ── Lists ─────────────────────────────────────────────────────────────────────

def _page(total: int, page: int, page_size: int) -> dict:
    return {"total": total, "page": page, "page_size": page_size,
            "pages": max(1, math.ceil(total / page_size)) if page_size else 1}


def to_dict(c: CustomerORM, ticket_count: int = 0, last_ticket_at: datetime | None = None) -> dict:
    return {
        "id": c.id,
        "name": c.name,
        "email": c.email,
        "company": c.company,
        "external_id": c.external_id,
        "metadata": c.metadata_json,
        "organization_id": c.organization_id,
        "environment": c.environment,
        "status": c.status,
        "merged_into_id": c.merged_into_id,
        "archived_at": c.archived_at,
        "erased_at": c.erased_at,
        "ticket_count": int(ticket_count or 0),
        "last_ticket_at": last_ticket_at,
        "created_at": c.created_at,
        "updated_at": c.updated_at,
    }


def _ticket_stats():
    return (
        select(
            TicketORM.customer_id.label("cid"),
            func.count(TicketORM.id).label("ticket_count"),
            func.max(TicketORM.created_at).label("last_ticket_at"),
        )
        .where(TicketORM.customer_id.is_not(None))
        .group_by(TicketORM.customer_id)
        .subquery()
    )


async def customer_dict(db: AsyncSession, customer: CustomerORM) -> dict:
    count, last = (await db.execute(
        select(func.count(TicketORM.id), func.max(TicketORM.created_at)).where(TicketORM.customer_id == customer.id)
    )).one()
    return to_dict(customer, count, last)


async def list_customers(
    db: AsyncSession,
    organization_id: str,
    *,
    environment: str = cp.PRODUCTION,
    status: str = cp.ACTIVE,
    search: str | None = None,
    external_id: str | None = None,
    sort: str = "created_at_desc",
    page: int = 1,
    page_size: int = cp.PAGE_SIZE_DEFAULT,
) -> dict:
    stats = _ticket_stats()
    conds = [CustomerORM.organization_id == organization_id, CustomerORM.environment == environment]
    if status != "all":
        conds.append(CustomerORM.status == status)
    if external_id:
        conds.append(CustomerORM.external_id == external_id.strip())
    term = (search or "").strip()
    if term:
        like = f"%{term.lower()}%"
        conds.append(or_(
            func.lower(CustomerORM.name).like(like),
            CustomerORM.email.like(like),
            func.lower(func.coalesce(CustomerORM.company, "")).like(like),
            func.lower(func.coalesce(CustomerORM.external_id, "")).like(like),
        ))
    where = and_(*conds)
    total = (await db.execute(select(func.count()).select_from(CustomerORM).where(where))).scalar_one()
    order = {
        "created_at_desc": (CustomerORM.created_at.desc(), CustomerORM.id.desc()),
        "created_at_asc": (CustomerORM.created_at.asc(), CustomerORM.id.asc()),
        "name_asc": (func.lower(CustomerORM.name).asc(), CustomerORM.id.asc()),
    }[sort]
    rows = (await db.execute(
        select(CustomerORM, stats.c.ticket_count, stats.c.last_ticket_at)
        .outerjoin(stats, stats.c.cid == CustomerORM.id)
        .where(where)
        .order_by(*order)
        .offset((page - 1) * page_size)
        .limit(page_size)
    )).all()
    return {"items": [to_dict(c, n, last) for c, n, last in rows], **_page(total, page, page_size)}


async def list_customer_tickets(
    db: AsyncSession, organization_id: str, customer_id: str, *, page: int, page_size: int,
) -> dict:
    await get_customer(db, organization_id, customer_id)
    where = and_(TicketORM.customer_id == customer_id, TicketORM.organization_id == organization_id)
    total = (await db.execute(select(func.count()).select_from(TicketORM).where(where))).scalar_one()
    rows = (await db.execute(
        select(TicketORM).where(where).order_by(TicketORM.created_at.desc(), TicketORM.id.desc())
        .offset((page - 1) * page_size).limit(page_size)
    )).scalars().all()
    items = [{
        "id": t.id, "title": t.title, "status": t.status, "priority": t.priority,
        "category": t.category, "environment": t.environment, "created_at": t.created_at,
    } for t in rows]
    return {"items": items, **_page(total, page, page_size)}


async def customer_timeline(
    db: AsyncSession, organization_id: str, customer_id: str, *, page: int, page_size: int,
) -> dict:
    await get_customer(db, organization_id, customer_id)
    where = and_(TicketORM.customer_id == customer_id, TicketORM.organization_id == organization_id)
    total = (await db.execute(
        select(func.count()).select_from(TicketEventORM).join(TicketORM, TicketEventORM.ticket_id == TicketORM.id)
        .where(where)
    )).scalar_one()
    rows = (await db.execute(
        select(TicketEventORM, TicketORM.title)
        .join(TicketORM, TicketEventORM.ticket_id == TicketORM.id)
        .where(where)
        .order_by(TicketEventORM.created_at.desc(), TicketEventORM.id.desc())
        .offset((page - 1) * page_size).limit(page_size)
    )).all()
    items = [{
        "event_id": ev.id,
        "ticket_id": ev.ticket_id,
        "ticket_title": title,
        "event_type": ev.event_type,
        "actor_type": ev.actor_type,
        "old_value": ev.old_value,
        "new_value": ev.new_value,
        "created_at": ev.created_at.isoformat(),
    } for ev, title in rows]
    return {"items": items, **_page(total, page, page_size)}
