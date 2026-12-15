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

# ── Plan catalog (doc 18: the ONLY one; platform_admin reads it from here) ────
# Entitlement = plan default, replaced by a platform override (organization_settings limit
# columns, written only by platform-admin endpoints). Effective = min(entitlement, company cap)
# where the company cap is organization_settings.self_limits (owner only, never above the
# entitlement). None means unlimited.
# api_rate_limit is requests per MINUTE (enforced by the Redis limiter);
# monthly_api_request_limit is billable /v1 requests per calendar month (doc 16);
# max_members is seats: active members + pending unexpired invitations (doc 18).
PLAN_LIMITS: dict[str, dict[str, int | None]] = {
    "starter": {
        "monthly_ticket_limit": 500,
        "api_rate_limit": 100,
        "max_knowledge_docs": 50,
        "monthly_api_request_limit": None,
        "max_members": 5,
    },
    "pro": {
        "monthly_ticket_limit": 5_000,
        "api_rate_limit": 500,
        "max_knowledge_docs": 500,
        "monthly_api_request_limit": None,
        "max_members": 25,
    },
    "enterprise": {
        "monthly_ticket_limit": 50_000,
        "api_rate_limit": 2_000,
        "max_knowledge_docs": 5_000,
        "monthly_api_request_limit": None,
        "max_members": None,
    },
    # Legacy plans from the former platform catalog: kept for organizations already on them
    # (same numbers as before), never assignable again.
    "growth": {
        "monthly_ticket_limit": 5_000,
        "api_rate_limit": 200,
        "max_knowledge_docs": 50,
        "monthly_api_request_limit": None,
        "max_members": 10,
    },
    "business": {
        "monthly_ticket_limit": 25_000,
        "api_rate_limit": 500,
        "max_knowledge_docs": 200,
        "monthly_api_request_limit": None,
        "max_members": 50,
    },
}
ASSIGNABLE_PLANS: tuple[str, ...] = ("starter", "pro", "enterprise")
LEGACY_PLANS: tuple[str, ...] = ("growth", "business")
LIMIT_KEYS = ("monthly_ticket_limit", "api_rate_limit", "max_knowledge_docs", "monthly_api_request_limit",
              "max_members")
LIMIT_MAX = 1_000_000_000

# Assignable plans (Stripe and the platform admin can only move organizations onto these).
VALID_PLANS = frozenset(ASSIGNABLE_PLANS)
KNOWN_PLANS = frozenset(PLAN_LIMITS.keys())


def validate_plan(plan: str) -> str:
    """Raise ValueError if plan is not an assignable tier."""
    if plan not in VALID_PLANS:
        raise ValueError(f"Invalid plan '{plan}'. Must be one of {sorted(VALID_PLANS)}")
    return plan


def plan_catalog() -> list[dict]:
    """Every plan with its defaults; legacy plans are listed but not assignable."""
    return [
        {"id": plan, "assignable": plan in ASSIGNABLE_PLANS, "legacy": plan in LEGACY_PLANS,
         "entitlements": dict(PLAN_LIMITS[plan])}
        for plan in (*ASSIGNABLE_PLANS, *LEGACY_PLANS)
    ]


def plan_defaults(plan: str | None) -> dict[str, int | None]:
    return dict(PLAN_LIMITS.get(plan or "starter", PLAN_LIMITS["starter"]))


async def get_org_plan(db: AsyncSession, organization_id: str) -> str:
    """Return the organization's plan tier string."""
    result = await db.execute(
        select(OrganizationORM.plan).where(OrganizationORM.id == organization_id)
    )
    plan = result.scalar_one_or_none()
    return plan or "starter"


async def _org_settings(db: AsyncSession, organization_id: str) -> OrganizationSettingsORM | None:
    result = await db.execute(
        select(OrganizationSettingsORM).where(OrganizationSettingsORM.organization_id == organization_id)
    )
    return result.scalar_one_or_none()


def clean_self_limits(raw) -> dict[str, int]:
    """Only known keys with positive integer values (defensive against hand-edited JSON)."""
    if not isinstance(raw, dict):
        return {}
    return {k: int(v) for k, v in raw.items()
            if k in LIMIT_KEYS and isinstance(v, int) and not isinstance(v, bool) and v >= 1}


def effective_limit(entitlement: int | None, cap: int | None) -> int | None:
    if cap is None:
        return entitlement
    return cap if entitlement is None else min(entitlement, cap)


async def get_limit_breakdown(db: AsyncSession, organization_id: str) -> dict:
    """Plan defaults, platform overrides, entitlements, company caps and effective limits."""
    plan = await get_org_plan(db, organization_id)
    defaults = plan_defaults(plan)
    settings = await _org_settings(db, organization_id)
    overrides = {k: getattr(settings, k, None) for k in LIMIT_KEYS} if settings else {k: None for k in LIMIT_KEYS}
    entitlements = {k: (overrides[k] if overrides[k] is not None else defaults[k]) for k in LIMIT_KEYS}
    caps = clean_self_limits(settings.self_limits if settings else None)
    effective = {k: effective_limit(entitlements[k], caps.get(k)) for k in LIMIT_KEYS}
    return {
        "plan": plan,
        "plan_assignable": plan in ASSIGNABLE_PLANS,
        "plan_defaults": defaults,
        "overrides": overrides,
        "entitlements": entitlements,
        "self_limits": caps,
        "effective": effective,
    }


async def get_org_limits(db: AsyncSession, organization_id: str) -> dict[str, int | None]:
    """Effective limits (min of entitlement and company cap); None means unlimited.

    Keys: monthly_ticket_limit, api_rate_limit (per minute), max_knowledge_docs,
    monthly_api_request_limit, max_members.
    """
    return (await get_limit_breakdown(db, organization_id))["effective"]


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


# ── Seats (doc 18) ────────────────────────────────────────────────────────────


async def seat_usage(db: AsyncSession, organization_id: str) -> dict[str, int | None]:
    """Seats used = active members + pending, unexpired invitations; and the effective limit."""
    from app.models.base import utc_now
    from app.models.invitation import InvitationORM
    from app.models.org import UserORM

    members = (await db.execute(
        select(func.count()).select_from(UserORM).where(
            UserORM.organization_id == organization_id,
            UserORM.is_active == True,  # noqa: E712
            UserORM.removed_at.is_(None),
        )
    )).scalar_one()
    pending = (await db.execute(
        select(func.count()).select_from(InvitationORM).where(
            InvitationORM.organization_id == organization_id,
            InvitationORM.status == "pending",
            InvitationORM.expires_at > utc_now(),
        )
    )).scalar_one()
    limit = (await get_org_limits(db, organization_id)).get("max_members")
    return {"members": int(members), "pending_invitations": int(pending),
            "used": int(members) + int(pending), "limit": limit}


async def ensure_seat_available(db: AsyncSession, organization_id: str, *, count_pending: bool = True) -> None:
    """Raise 409 seat_limit_reached if one more seat would exceed ``max_members``.

    Call it while holding ``lock_organization`` so concurrent invites, accepts and
    reactivations are serialised. ``count_pending=False`` is for accepting an invitation, which
    turns its own reserved seat into a member (only members are counted then). ROLLS BACK the
    caller's transaction (releasing the lock) before raising.
    """
    from app.core.team_policy import TeamRuleError

    seats = await seat_usage(db, organization_id)
    limit = seats["limit"]
    if limit is None:
        return
    taken = seats["used"] if count_pending else seats["members"]
    if taken + 1 > limit:
        await db.rollback()
        raise TeamRuleError("seat_limit_reached", 409, limit=limit, used=seats["used"])


# ── Company caps and platform overrides (doc 18) ──────────────────────────────


def _validated_limit_values(values: dict) -> dict[str, int | None]:
    from app.core.team_policy import TeamRuleError

    out: dict[str, int | None] = {}
    for key, value in values.items():
        if key not in LIMIT_KEYS:
            raise TeamRuleError("invalid_limit", 422, f"Unknown limit: {key}.", field=key)
        if value is not None and (isinstance(value, bool) or not isinstance(value, int)
                                  or value < 1 or value > LIMIT_MAX):
            raise TeamRuleError("invalid_limit", 422, field=key)
        out[key] = value
    return out


async def set_self_limits(
    db: AsyncSession, organization_id: str, actor_user_id: str, values: dict[str, int | None],
) -> dict:
    """Owner-set caps below the entitlement; None removes a cap. COMMITS."""
    from app.core.team_policy import TeamRuleError
    from app.services.audit_service import record_audit
    from app.services.organization_service import lock_organization

    values = _validated_limit_values(values)
    await lock_organization(db, organization_id)
    breakdown = await get_limit_breakdown(db, organization_id)
    for key, value in values.items():
        entitlement = breakdown["entitlements"][key]
        if value is not None and entitlement is not None and value > entitlement:
            await db.rollback()
            raise TeamRuleError("limit_above_entitlement", 422, field=key, entitlement=entitlement)
    settings = await _org_settings(db, organization_id)
    if settings is None:
        settings = OrganizationSettingsORM(organization_id=organization_id)
        db.add(settings)
    before = clean_self_limits(settings.self_limits)
    after = dict(before)
    for key, value in values.items():
        if value is None:
            after.pop(key, None)
        else:
            after[key] = value
    settings.self_limits = after or None
    record_audit(db, organization_id=organization_id, actor_user_id=actor_user_id,
                 action="organization.limits_capped", resource_type="organization",
                 resource_id=organization_id, metadata={"before": before, "after": after})
    await db.commit()
    return await get_limit_breakdown(db, organization_id)


async def set_platform_overrides(
    db: AsyncSession, organization_id: str, values: dict[str, int | None],
) -> tuple[dict, dict]:
    """Write platform overrides (None = back to the plan default). Does NOT commit.

    Returns (before, after) override maps for the platform audit entry.
    """
    values = _validated_limit_values(values)
    settings = await _org_settings(db, organization_id)
    if settings is None:
        settings = OrganizationSettingsORM(organization_id=organization_id)
        db.add(settings)
    before = {k: getattr(settings, k, None) for k in LIMIT_KEYS}
    for key, value in values.items():
        setattr(settings, key, value)
    after = {k: getattr(settings, k, None) for k in LIMIT_KEYS}
    await db.flush()
    return before, after
