"""Plan enforcement service — limit checks, usage vs limits, plan defaults.

This is the single source of truth for what each plan allows.
All enforcement goes through this service before any protected action.
"""

from __future__ import annotations

from fastapi import HTTPException
from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import AsyncSession

from app.models.org import OrganizationORM, OrganizationSettingsORM
from app.models.knowledge import KnowledgeDocumentORM
from app.core import usage_policy as up
from app.services.usage_service import (
    get_current_period,
    read_record,
)

# ── Plan-level default limits ─────────────────────────────────────────────────
# These apply when organization_settings has no explicit override.
# api_rate_limit is requests per MINUTE (enforced by the Redis limiter);
# monthly_api_request_limit is billable /v1 requests per calendar month (None = unlimited, doc 16).
PLAN_LIMITS: dict[str, dict[str, int | None]] = {
    "starter": {
        "monthly_ticket_limit": 500,
        "api_rate_limit": 100,
        "max_knowledge_docs": 50,
        "monthly_api_request_limit": None,
    },
    "pro": {
        "monthly_ticket_limit": 5_000,
        "api_rate_limit": 500,
        "max_knowledge_docs": 500,
        "monthly_api_request_limit": None,
    },
    "enterprise": {
        "monthly_ticket_limit": 50_000,
        "api_rate_limit": 2_000,
        "max_knowledge_docs": 5_000,
        "monthly_api_request_limit": None,
    },
}
LIMIT_KEYS = ("monthly_ticket_limit", "api_rate_limit", "max_knowledge_docs", "monthly_api_request_limit")

VALID_PLANS = frozenset(PLAN_LIMITS.keys())


def validate_plan(plan: str) -> str:
    """Raise ValueError if plan is not a known tier."""
    if plan not in VALID_PLANS:
        raise ValueError(f"Invalid plan '{plan}'. Must be one of {sorted(VALID_PLANS)}")
    return plan


async def get_org_plan(db: AsyncSession, organization_id: str) -> str:
    """Return the organization's plan tier string."""
    result = await db.execute(
        select(OrganizationORM.plan).where(OrganizationORM.id == organization_id)
    )
    plan = result.scalar_one_or_none()
    return plan or "starter"


async def get_org_limits(db: AsyncSession, organization_id: str) -> dict[str, int | None]:
    """Return effective limits for an org (plan defaults overridden by settings).
    
    Returns a dict with keys: monthly_ticket_limit, api_rate_limit (per minute), max_knowledge_docs,
    monthly_api_request_limit.
    None means unlimited.
    """
    plan = await get_org_plan(db, organization_id)
    defaults = dict(PLAN_LIMITS.get(plan, PLAN_LIMITS["starter"]))

    result = await db.execute(
        select(OrganizationSettingsORM).where(
            OrganizationSettingsORM.organization_id == organization_id
        )
    )
    settings = result.scalar_one_or_none()
    if not settings:
        return defaults

    for key in LIMIT_KEYS:
        val = getattr(settings, key, None)
        if val is not None:
            defaults[key] = val

    return defaults


async def get_org_rate_limit(db: AsyncSession, organization_id: str) -> int:
    """Return the per-minute API rate limit for an org."""
    limits = await get_org_limits(db, organization_id)
    return limits.get("api_rate_limit") or 100


# ── Ticket limit enforcement ─────────────────────────────────────────────────


async def check_ticket_limit(db: AsyncSession, organization_id: str) -> None:
    """Raise 402 if the org has reached its monthly ticket limit (read-only, advisory).

    Enforcement happens in ``reserve_ticket_quota`` under a row lock; this unlocked check is only
    for callers that want to fail early. It never creates a usage row.
    """
    period = get_current_period()
    record = await read_record(db, organization_id, period)
    used = record.tickets_created if record else 0
    limits = await get_org_limits(db, organization_id)

    limit = limits.get("monthly_ticket_limit")
    if limit is None:
        return  # unlimited

    if used >= limit:
        raise HTTPException(
            status_code=402,
            detail={
                "code": "ticket_limit_exceeded",
                "message": (
                    f"Your organization has reached its monthly ticket limit "
                    f"({limit}). Upgrade your plan to create more tickets."
                ),
                "current": used,
                "limit": limit,
                "plan": await get_org_plan(db, organization_id),
            },
        )


async def reserve_ticket_quota(db: AsyncSession, organization_id: str, environment: str = up.PRODUCTION) -> str:
    """Lock this period's usage row and check ``monthly_ticket_limit`` (docs 14, 16).

    Production: ensures the period row exists (INSERT … ON CONFLICT DO NOTHING), locks it
    (SELECT … FOR UPDATE), checks the limit (402 ticket_limit_exceeded). The caller then inserts the
    ticket and calls ``usage_service.record_ticket_created`` in the same transaction, so concurrent
    creates cannot exceed the limit. Test environment: no lock, no limit. Returns the period.
    """
    from app.core.ticket_policy import TicketRuleError
    from app.services.usage_service import lock_record

    period = get_current_period()
    if environment != up.PRODUCTION:
        return period
    record = await lock_record(db, organization_id, period)
    limits = await get_org_limits(db, organization_id)
    limit = limits.get("monthly_ticket_limit")
    if limit is not None and record.tickets_created >= limit:
        raise TicketRuleError(
            "ticket_limit_exceeded",
            402,
            message=(
                f"Your organization has reached its monthly ticket limit "
                f"({limit}). Upgrade your plan to create more tickets."
            ),
            current=record.tickets_created,
            limit=limit,
            plan=await get_org_plan(db, organization_id),
        )
    return period


# ── Knowledge document limit enforcement ──────────────────────────────────────


async def check_knowledge_doc_limit(db: AsyncSession, organization_id: str) -> None:
    """Raise 402 if the org has reached its max knowledge documents."""
    limits = await get_org_limits(db, organization_id)
    limit = limits.get("max_knowledge_docs")
    if limit is None:
        return  # unlimited

    result = await db.execute(
        select(func.count()).select_from(KnowledgeDocumentORM).where(
            KnowledgeDocumentORM.organization_id == organization_id,
            # Deleting/deleted documents no longer count toward the plan limit.
            KnowledgeDocumentORM.status.not_in(("deleting", "deleted")),
        )
    )
    current_count: int = result.scalar_one()

    if current_count >= limit:
        raise HTTPException(
            status_code=402,
            detail={
                "code": "knowledge_doc_limit_exceeded",
                "message": (
                    f"Your organization has reached its knowledge document limit "
                    f"({limit}). Upgrade your plan to add more documents."
                ),
                "current": current_count,
                "limit": limit,
                "plan": await get_org_plan(db, organization_id),
            },
        )


# ── Usage vs limits report (consolidated) ─────────────────────────────────────


async def get_usage_vs_limits(
    db: AsyncSession, organization_id: str, period: str | None = None
) -> dict:
    """Usage, limits and remaining capacity for every tracked metric (read-only).

    The per-minute rate limit and the monthly API quota are separate items with their units;
    monthly usage is never compared with the per-minute limit (doc 16).
    """
    period = up.validate_period(period)
    limits = await get_org_limits(db, organization_id)
    plan = await get_org_plan(db, organization_id)
    record = await read_record(db, organization_id, period)
    tickets = record.tickets_created if record else 0
    ai_runs = record.ai_runs_executed if record else 0
    api_requests = record.api_requests if record else 0

    result = await db.execute(
        select(func.count()).select_from(KnowledgeDocumentORM).where(
            KnowledgeDocumentORM.organization_id == organization_id,
            # Deleting/deleted documents no longer count toward the plan limit.
            KnowledgeDocumentORM.status.not_in(("deleting", "deleted")),
        )
    )
    knowledge_docs: int = result.scalar_one()

    def _remaining(limit: int | None, used: int) -> int | None:
        return None if limit is None else max(0, limit - used)

    ticket_limit = limits.get("monthly_ticket_limit")
    api_quota = limits.get("monthly_api_request_limit")
    doc_limit = limits.get("max_knowledge_docs")
    rate_limit = limits.get("api_rate_limit")
    return {
        "period": period,
        "plan": plan,
        "usage": {
            "tickets_created": tickets,
            "ai_runs_executed": ai_runs,
            "api_requests": api_requests,
            "knowledge_docs": knowledge_docs,
        },
        "limits": {
            "monthly_ticket_limit": ticket_limit,
            "api_rate_limit": rate_limit,
            "max_knowledge_docs": doc_limit,
            "monthly_api_request_limit": api_quota,
        },
        "remaining": {
            "tickets": _remaining(ticket_limit, tickets),
            "knowledge_docs": _remaining(doc_limit, knowledge_docs),
            "api_requests": _remaining(api_quota, api_requests),
        },
        # Doc 16: one entry per limit, with its unit. ``used`` is null for the rate limit
        # (a per-minute window, not a monthly total).
        "items": [
            {"metric": "tickets", "used": tickets, "limit": ticket_limit,
             "remaining": _remaining(ticket_limit, tickets), "unit": up.UNITS["tickets"]},
            {"metric": "api_requests", "used": api_requests, "limit": api_quota,
             "remaining": _remaining(api_quota, api_requests), "unit": up.UNITS["api_requests"]},
            {"metric": "api_rate_limit", "used": None, "limit": rate_limit, "remaining": None,
             "unit": up.UNITS["api_rate_limit"]},
            {"metric": "knowledge_docs", "used": knowledge_docs, "limit": doc_limit,
             "remaining": _remaining(doc_limit, knowledge_docs), "unit": up.UNITS["knowledge_docs"]},
            {"metric": "ai_runs", "used": ai_runs, "limit": None, "remaining": None,
             "unit": up.UNITS["ai_runs"]},
        ],
    }
