"""Plan enforcement service — limit checks, usage vs limits, plan defaults.

This is the single source of truth for what each plan allows.
All enforcement goes through this service before any protected action.
"""

from __future__ import annotations

import logging

from fastapi import HTTPException
from sqlalchemy import event, func, select
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy.orm import Session

from app.models.org import OrganizationORM, OrganizationSettingsORM
from app.models.knowledge import KnowledgeDocumentORM
from app.core import usage_policy as up
from app.services.usage_service import (
    get_current_period,
    read_record,
)

logger = logging.getLogger("app.billing")

# ── Plan catalog (doc 18: the ONLY one; platform_admin reads it from here) ────
# Entitlement = plan default, replaced by a platform override (organization_settings limit
# columns, written only by platform-admin endpoints). Effective = min(entitlement, company cap)
# where the company cap is organization_settings.self_limits (owner only, never above the
# entitlement). None means unlimited.
# api_rate_limit is requests per MINUTE (enforced by the Redis limiter);
# monthly_api_request_limit is billable /v1 requests per calendar month (doc 16);
# max_members is seats: active members + pending unexpired invitations (doc 18);
# monthly_ai_run_limit is successful production AI runs per calendar month (doc 19).
PLAN_LIMITS: dict[str, dict[str, int | None]] = {
    "starter": {
        "monthly_ticket_limit": 500,
        "api_rate_limit": 100,
        "max_knowledge_docs": 50,
        "monthly_api_request_limit": None,
        "max_members": 5,
        "monthly_ai_run_limit": 1_000,
    },
    "pro": {
        "monthly_ticket_limit": 5_000,
        "api_rate_limit": 500,
        "max_knowledge_docs": 500,
        "monthly_api_request_limit": None,
        "max_members": 25,
        "monthly_ai_run_limit": 10_000,
    },
    "enterprise": {
        "monthly_ticket_limit": 50_000,
        "api_rate_limit": 2_000,
        "max_knowledge_docs": 5_000,
        "monthly_api_request_limit": None,
        "max_members": None,
        "monthly_ai_run_limit": None,
    },
    # Legacy plans from the former platform catalog: kept for organizations already on them
    # (same numbers as before), never assignable again.
    "growth": {
        "monthly_ticket_limit": 5_000,
        "api_rate_limit": 200,
        "max_knowledge_docs": 50,
        "monthly_api_request_limit": None,
        "max_members": 10,
        "monthly_ai_run_limit": 5_000,
    },
    "business": {
        "monthly_ticket_limit": 25_000,
        "api_rate_limit": 500,
        "max_knowledge_docs": 200,
        "monthly_api_request_limit": None,
        "max_members": 50,
        "monthly_ai_run_limit": 20_000,
    },
}
ASSIGNABLE_PLANS: tuple[str, ...] = ("starter", "pro", "enterprise")
LEGACY_PLANS: tuple[str, ...] = ("growth", "business")
LIMIT_KEYS = ("monthly_ticket_limit", "api_rate_limit", "max_knowledge_docs", "monthly_api_request_limit",
              "max_members", "monthly_ai_run_limit")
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


async def reserve_ticket_quota(db: AsyncSession, organization_id: str, environment: str = up.PRODUCTION, *,
                               soft_overage: bool = False) -> str:
    """Lock this period's usage row and check ``monthly_ticket_limit`` (docs 14, 16).

    Production: ensures the period row exists (INSERT … ON CONFLICT DO NOTHING), locks it
    (SELECT … FOR UPDATE), checks the limit (402 ticket_limit_exceeded). The caller then inserts the
    ticket and calls ``usage_service.record_ticket_created`` in the same transaction, so concurrent
    creates cannot exceed the limit. Test environment: no lock, no limit. Returns the period.

    ``soft_overage`` (doc 19, inbound customer channels: widget, Gmail, Outlook): allowed up to
    ``billing_policy.soft_limit(limit)`` (limit + 10 %), so end customers are not cut off at the
    exact limit. The error stays ``ticket_limit_exceeded``; callers decide what the customer sees.
    """
    from app.core.ticket_policy import TicketRuleError
    from app.services.usage_service import lock_record

    period = get_current_period()
    if environment != up.PRODUCTION:
        return period
    record = await lock_record(db, organization_id, period)
    limits = await get_org_limits(db, organization_id)
    limit = limits.get("monthly_ticket_limit")
    if limit is not None and soft_overage:
        from app.core.billing_policy import soft_limit

        allowed = soft_limit(limit)
    else:
        allowed = limit
    if limit is not None and record.tickets_created >= allowed:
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
    """Raise 402 if the org has reached its max knowledge documents.

    Unlocked: the upload endpoint calls it early (fast 402) and again under
    ``lock_organization`` right before inserting, so concurrent uploads can't overshoot (doc 19).
    """
    limits = await get_org_limits(db, organization_id)
    limit = limits.get("max_knowledge_docs")
    if limit is None:
        return  # unlimited

    # Both environments count; deleting/deleted documents don't (doc 19).
    current_count = await knowledge_doc_count(db, organization_id)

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


async def knowledge_doc_count(db: AsyncSession, organization_id: str) -> int:
    """Documents that count toward max_knowledge_docs: both environments (test documents also use
    storage and embedding cost), excluding deleting/deleted. New versions of a document don't add."""
    result = await db.execute(
        select(func.count()).select_from(KnowledgeDocumentORM).where(
            KnowledgeDocumentORM.organization_id == organization_id,
            KnowledgeDocumentORM.status.not_in(("deleting", "deleted")),
        )
    )
    return int(result.scalar_one())


async def blocked_email_count(db: AsyncSession, organization_id: str) -> int:
    """Inbound emails waiting for ticket quota (doc 19)."""
    from app.models.email import EmailIntegrationORM, EmailMessageORM

    return int((await db.execute(
        select(func.count()).select_from(EmailMessageORM)
        .join(EmailIntegrationORM, EmailIntegrationORM.id == EmailMessageORM.email_integration_id)
        .where(EmailIntegrationORM.organization_id == organization_id, EmailMessageORM.quota_blocked.is_(True))
    )).scalar_one())


def _limit_state(used: int | None, limit: int | None) -> tuple[float | None, str]:
    if used is None:
        return None, "n/a"
    if limit is None:
        return None, "unlimited"
    percent = round(used * 100 / limit, 1) if limit else 100.0
    if used > limit:
        return percent, "over"
    if used >= limit:
        return percent, "reached"
    if percent >= 80:
        return percent, "warning"
    return percent, "ok"


async def get_usage_vs_limits(
    db: AsyncSession, organization_id: str, period: str | None = None
) -> dict:
    """Usage, limits and remaining capacity for every tracked metric (read-only).

    The per-minute rate limit and the monthly API quota are separate items with their units;
    monthly usage is never compared with the per-minute limit (doc 16). Doc 19: every item also
    carries its entitlement, company cap, percent and state (ok / warning ≥ 80 % / reached / over).
    """
    period = up.validate_period(period)
    breakdown = await get_limit_breakdown(db, organization_id)
    limits = breakdown["effective"]
    plan = breakdown["plan"]
    record = await read_record(db, organization_id, period)
    tickets = record.tickets_created if record else 0
    ai_runs = record.ai_runs_executed if record else 0
    api_requests = record.api_requests if record else 0
    knowledge_docs = await knowledge_doc_count(db, organization_id)
    seats = await seat_usage(db, organization_id)

    def _remaining(limit: int | None, used: int) -> int | None:
        return None if limit is None else max(0, limit - used)

    def _item(metric: str, key: str, used: int | None, unit: str) -> dict:
        limit = limits.get(key)
        percent, state = _limit_state(used, limit)
        return {
            "metric": metric, "limit_key": key, "used": used, "limit": limit,
            "remaining": None if used is None else _remaining(limit, used),
            "entitlement": breakdown["entitlements"].get(key), "cap": breakdown["self_limits"].get(key),
            "unit": unit, "percent": percent, "state": state,
        }

    ticket_limit = limits.get("monthly_ticket_limit")
    api_quota = limits.get("monthly_api_request_limit")
    doc_limit = limits.get("max_knowledge_docs")
    rate_limit = limits.get("api_rate_limit")
    ai_limit = limits.get("monthly_ai_run_limit")
    ticket_item = _item("tickets", "monthly_ticket_limit", tickets, up.UNITS["tickets"])
    from app.core.billing_policy import COUNTING_RULES, soft_limit
    ticket_item["inbound_soft_limit"] = soft_limit(ticket_limit) if ticket_limit is not None else None
    return {
        "period": period,
        "plan": plan,
        "usage": {
            "tickets_created": tickets,
            "ai_runs_executed": ai_runs,
            "api_requests": api_requests,
            "knowledge_docs": knowledge_docs,
            "seats": seats["used"],
        },
        "limits": {
            "monthly_ticket_limit": ticket_limit,
            "api_rate_limit": rate_limit,
            "max_knowledge_docs": doc_limit,
            "monthly_api_request_limit": api_quota,
            "monthly_ai_run_limit": ai_limit,
            "max_members": seats["limit"],
        },
        "remaining": {
            "tickets": _remaining(ticket_limit, tickets),
            "knowledge_docs": _remaining(doc_limit, knowledge_docs),
            "api_requests": _remaining(api_quota, api_requests),
            "ai_runs": _remaining(ai_limit, ai_runs),
            "seats": _remaining(seats["limit"], seats["used"]),
        },
        # Doc 16: one entry per limit, with its unit. ``used`` is null for the rate limit
        # (a per-minute window, not a monthly total).
        "items": [
            ticket_item,
            _item("api_requests", "monthly_api_request_limit", api_requests, up.UNITS["api_requests"]),
            _item("ai_runs", "monthly_ai_run_limit", ai_runs, up.UNITS["ai_runs"]),
            _item("api_rate_limit", "api_rate_limit", None, up.UNITS["api_rate_limit"]),
            _item("knowledge_docs", "max_knowledge_docs", knowledge_docs, up.UNITS["knowledge_docs"]),
            _item("seats", "max_members", seats["used"], "seats"),
        ],
        "blocked_emails": await blocked_email_count(db, organization_id),
        "counting_rules": [dict(r) for r in COUNTING_RULES],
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
    await db.flush()
    await evaluate_over_limits(db, organization_id)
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


# ── Notifications sent after commit (doc 19) ──────────────────────────────────

_AFTER_COMMIT_KEY = "billing_after_commit"


def after_commit(db: AsyncSession, callback) -> None:
    """Run ``callback()`` once the session's current transaction commits; dropped on rollback.

    Used for emails, so a notice never goes out for a change that was rolled back.
    """
    db.sync_session.info.setdefault(_AFTER_COMMIT_KEY, []).append(callback)


@event.listens_for(Session, "after_commit")
def _run_after_commit(session) -> None:
    for callback in session.info.pop(_AFTER_COMMIT_KEY, []):
        try:
            callback()
        except Exception:
            logger.exception("billing: post-commit notification failed")


@event.listens_for(Session, "after_rollback")
def _drop_after_commit(session) -> None:
    session.info.pop(_AFTER_COMMIT_KEY, None)


async def _recipients(db: AsyncSession, organization_id: str, *, owner_only: bool = False) -> list[tuple[str, str]]:
    """(user_id, email) of the owner and active admins (or the owner only)."""
    from app.models.org import UserORM

    org = await db.get(OrganizationORM, organization_id)
    q = select(UserORM.id, UserORM.email).where(
        UserORM.organization_id == organization_id, UserORM.role == "admin",
        UserORM.is_active == True,  # noqa: E712
        UserORM.removed_at.is_(None),
    )
    if owner_only:
        if not org or not org.owner_user_id:
            return []
        q = q.where(UserORM.id == org.owner_user_id)
    return [(r.id, r.email) for r in (await db.execute(q)).all()]


async def notify_organization(
    db: AsyncSession, organization_id: str, ntype: str, title: str, body: str, *, owner_only: bool = False,
) -> int:
    """In-app notification for each recipient now (caller commits), email after commit."""
    from app.models.audit import NotificationORM

    recipients = await _recipients(db, organization_id, owner_only=owner_only)
    org = await db.get(OrganizationORM, organization_id)
    org_name = org.name if org else organization_id
    for user_id, _email in recipients:
        db.add(NotificationORM(organization_id=organization_id, user_id=user_id, type=ntype, title=title, body=body))
    emails = [email for _uid, email in recipients]

    def _send() -> None:
        from app.services import email_sender

        for email in emails:
            try:
                email_sender.send_billing_notice_email(email, org_name, title, body)
            except Exception:
                logger.exception("billing: notice email failed type=%s", ntype)

    if emails:
        after_commit(db, _send)
    return len(recipients)


# ── Usage alerts: 80 % / 100 % / soft overage / over limit, once per period ────

_METRIC_LABELS = {
    "tickets": "tickets", "api_requests": "API requests", "ai_runs": "AI runs",
    "knowledge_docs": "knowledge documents", "seats": "seats",
}


async def _insert_alert(db: AsyncSession, organization_id: str, period: str, metric: str, threshold: str,
                        used: float | None, limit: float | None) -> bool:
    """True only for the first caller (unique row per organization, period, metric, threshold)."""
    from app.models.billing import UsageAlertORM
    from app.models.base import make_id
    from app.services.usage_service import _dialect_insert

    insert = _dialect_insert(db)
    result = await db.execute(
        insert(UsageAlertORM.__table__)
        .values(id=make_id("UAL"), organization_id=organization_id, period=period, metric=metric,
                threshold=threshold, used=used, limit_value=limit, created_at=up.utc_now())
        .on_conflict_do_nothing(index_elements=["organization_id", "period", "metric", "threshold"])
        .returning(UsageAlertORM.__table__.c.id)
    )
    return result.scalar_one_or_none() is not None


async def record_usage_alerts(
    db: AsyncSession, organization_id: str, metric: str, used: int, limit: int | None, *,
    period: str | None = None, previous: int | None = None,
) -> list[str]:
    """Fire the 80 % and 100 % alerts of a monthly limit once per period (caller commits).

    ``previous``: the usage before this increment; when given, only thresholds crossed by this
    increment are tried (no insert attempt on every request past 80 %).
    """
    from app.core import billing_policy as bp

    if limit is None or limit < 1:
        return []
    period = period or get_current_period()
    label = _METRIC_LABELS.get(metric, metric)
    fired: list[str] = []
    for percent in bp.ALERT_THRESHOLDS:
        mark = bp.threshold_count(limit, percent)
        if used < mark or (previous is not None and previous >= mark):
            continue
        if not await _insert_alert(db, organization_id, period, metric, str(percent), used, limit):
            continue
        fired.append(str(percent))
        if percent >= 100:
            title = f"Monthly {label} limit reached"
            body = (f"Your organization has used {used:,} of {limit:,} {label} this month ({period}). "
                    f"New {label} are blocked until next month, a higher plan or a higher cap.")
            if metric == "tickets":
                body += " Customer emails and the widget can go 10% over before they are paused."
        else:
            title = f"{label[:1].upper()}{label[1:]} at {percent}% of the monthly limit"
            body = f"Your organization has used {used:,} of {limit:,} {label} this month ({period})."
        await notify_organization(db, organization_id, f"usage.{metric}.{percent}", title, body)
    return fired


async def record_soft_overage_alert(db: AsyncSession, organization_id: str, used: int, limit: int,
                                    period: str | None = None) -> bool:
    """Inbound channels went past the ticket limit into the 10 % overage (once per period)."""
    from app.core import billing_policy as bp

    period = period or get_current_period()
    if not await _insert_alert(db, organization_id, period, "tickets", bp.SOFT_OVERAGE, used, limit):
        return False
    await notify_organization(
        db, organization_id, "usage.tickets.soft_overage", "Customer channels are using the overage",
        f"Your organization passed its monthly ticket limit ({limit:,}). Customer emails and the widget "
        f"can still create up to {bp.soft_limit(limit) - limit:,} more tickets this month; after that new "
        "customer emails wait and the widget shows a 'temporarily unavailable' message.",
    )
    return True


async def after_ticket_counted(db: AsyncSession, organization_id: str, period: str, source: str) -> None:
    """Alerts after a production ticket was counted (same transaction as the ticket)."""
    from app.core import ticket_policy as tp

    record = await read_record(db, organization_id, period)
    limit = (await get_org_limits(db, organization_id)).get("monthly_ticket_limit")
    if record is None or limit is None:
        return
    used = record.tickets_created
    await record_usage_alerts(db, organization_id, "tickets", used, limit, period=period, previous=used - 1)
    if used > limit and source in tp.INBOUND_SOURCES:
        await record_soft_overage_alert(db, organization_id, used, limit, period)


async def evaluate_over_limits(db: AsyncSession, organization_id: str) -> list[str]:
    """After a plan change, override or cap: fire any monthly alert now reached and notify about
    non-monthly limits (documents, seats) the organization is now over. Nothing is deleted or
    deactivated; only new usage is blocked. Caller commits. Returns the metrics over their limit.
    """
    report = await get_usage_vs_limits(db, organization_id)
    period = report["period"]
    over: list[str] = []
    for item in report["items"]:
        used, limit, metric = item["used"], item["limit"], item["metric"]
        if used is None or limit is None:
            continue
        if metric in ("tickets", "api_requests", "ai_runs"):
            await record_usage_alerts(db, organization_id, metric, used, limit, period=period)
            if used > limit:
                over.append(metric)
        elif used > limit:
            over.append(metric)
            if await _insert_alert(db, organization_id, period, metric, "over_limit", used, limit):
                label = _METRIC_LABELS.get(metric, metric)
                await notify_organization(
                    db, organization_id, f"usage.{metric}.over_limit", f"Over the {label} limit",
                    f"Your organization has {used:,} {label} and the limit is now {limit:,}. Nothing was "
                    f"removed and existing {label} keep working; new {label} are blocked until you are "
                    "below the limit.",
                )
    return over


async def record_ai_cost_alert(db: AsyncSession, organization_id: str, period: str, cost_usd: float) -> bool:
    """Platform-only alert when an organization's AI cost passes AI_COST_ALERT_USD (once per period)."""
    from app.core.config import settings
    from app.core import billing_policy as bp

    threshold = float(getattr(settings, "AI_COST_ALERT_USD", 50.0) or 0)
    if threshold <= 0 or cost_usd < threshold:
        return False
    if not await _insert_alert(db, organization_id, period, bp.AI_COST, "usd", round(cost_usd, 6), threshold):
        return False
    logger.warning("platform alert: AI cost org=%s period=%s cost_usd=%.2f threshold=%.2f",
                   organization_id, period, cost_usd, threshold)
    return True


# ── The one plan-change function (doc 19) ─────────────────────────────────────


async def change_plan(
    db: AsyncSession,
    org: OrganizationORM,
    plan: str,
    *,
    source: str,
    actor: str,
    reason: str | None,
    overrides: dict | None = None,
) -> dict:
    """Move ``org`` to an assignable ``plan``; used by the platform, Stripe and grace expiry.

    * Every platform override (all LIMIT_KEYS) goes back to the new plan's default, unless
      ``overrides`` are given (platform only). Company caps are kept (effective = min).
    * The same transition gives the same entitlements whatever the source.
    * Platform: ``billing_source`` becomes manual; platform audit entry. Stripe/system: an
      ``audit_logs`` entry with actor_type stripe/system. Both carry before/after plan and limits.
    * Organization status is untouched. Over-limit evaluation runs afterwards.
    Does NOT commit.
    """
    from app.core import billing_policy as bp
    from app.models.audit import AuditLogORM
    from app.models.platform_admin import PlatformAuditLogORM

    if source not in bp.CHANGE_SOURCES:
        raise ValueError(f"unknown plan-change source {source!r}")
    if plan in LEGACY_PLANS:
        raise bp.BillingRuleError("plan_not_assignable", 422)
    if plan not in ASSIGNABLE_PLANS:
        raise bp.BillingRuleError("invalid_plan", 422, f"Unknown plan. Assignable plans: {list(ASSIGNABLE_PLANS)}")
    if overrides and source != "platform":
        raise ValueError("only the platform can set overrides with a plan change")
    before = await get_limit_breakdown(db, org.id)
    previous_plan, previous_source = org.plan, org.billing_source
    await set_platform_overrides(db, org.id, {k: (overrides or {}).get(k) for k in LIMIT_KEYS})
    org.plan = plan
    if source == "platform":
        org.billing_source = "manual"
    await db.flush()
    after = await get_limit_breakdown(db, org.id)
    before_state = {"plan": previous_plan, "billing_source": previous_source,
                    "overrides": before["overrides"], "entitlements": before["entitlements"]}
    after_state = {"plan": plan, "billing_source": org.billing_source,
                   "overrides": after["overrides"], "entitlements": after["entitlements"]}
    if source == "platform":
        db.add(PlatformAuditLogORM(
            actor_admin_id=actor, action="company.plan_change", target_type="organization",
            target_id=org.id, company_id=org.id, reason=reason,
            before_state=before_state, after_state=after_state, outcome="success",
        ))
    else:
        db.add(AuditLogORM(
            organization_id=org.id, actor_type=source, actor_user_id=None,
            action="organization.plan_changed", resource_type="organization", resource_id=org.id,
            metadata_json={"actor": actor, "reason": reason, "before": before_state, "after": after_state},
        ))
    over = await evaluate_over_limits(db, org.id)
    logger.info("billing: plan change org=%s %s -> %s source=%s", org.id, previous_plan, plan, source)
    return {"plan": plan, "previous_plan": previous_plan, "before": before_state, "after": after_state,
            "over_limits": over}


async def set_billing_source(db: AsyncSession, org: OrganizationORM, billing_source: str, *,
                             admin_id: str, reason: str) -> dict:
    """Platform switch of who drives the plan (audited, caller commits)."""
    from app.core import billing_policy as bp
    from app.models.platform_admin import PlatformAuditLogORM

    if billing_source not in bp.BILLING_SOURCES:
        raise bp.BillingRuleError("invalid_billing_source", 422)
    before = org.billing_source
    org.billing_source = billing_source
    db.add(PlatformAuditLogORM(
        actor_admin_id=admin_id, action="company.billing_source_changed", target_type="organization",
        target_id=org.id, company_id=org.id, reason=reason,
        before_state={"billing_source": before}, after_state={"billing_source": billing_source}, outcome="success",
    ))
    await db.flush()
    return {"billing_source": billing_source, "previous_billing_source": before}


def billing_state(org: OrganizationORM) -> dict:
    """The billing fields shown to the company and the platform (no Stripe secrets)."""
    from app.core.config import settings

    return {
        "billing_mode": getattr(settings, "BILLING_MODE", "manual"),
        "plan": org.plan,
        "billing_source": org.billing_source,
        "subscription_status": org.subscription_status,
        "current_period_end": org.current_period_end,
        "trial_end": org.trial_end,
        "grace_until": org.grace_until,
        "stripe_customer_linked": bool(org.stripe_customer_id),
    }
