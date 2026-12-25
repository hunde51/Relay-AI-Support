from datetime import UTC, datetime, timedelta

from fastapi import APIRouter, Depends, HTTPException, Query
from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import AsyncSession

from app.api.auth import require_portal_user
from app.db.database import get_db
from app.models.ai import AISuggestedActionORM
from app.db.models import (
    AIRunORM,
    ApiKeyORM,
    KnowledgeDocumentORM,
    TicketEventORM,
    TicketORM,
    WebhookEndpointORM,
)
from app.services import dashboard_service
from app.services.billing_service import get_usage_vs_limits
from app.services.request_log_service import get_api_request_summary
from app.services.usage_service import get_usage_summary
from app.api.usage import can_see_costs

router = APIRouter(prefix="/dashboard", tags=["dashboard"])


@router.get("/overview")
async def get_overview(
    days: int = Query(30, description="Window in days: 7, 30 or 90"),
    db: AsyncSession = Depends(get_db),
    current_user: dict = Depends(require_portal_user),
):
    """Everything the portal dashboard shows, for one period (every role may read it).

    Request health (error rate, latency) is included only for roles that may read
    request logs (doc 16); it is ``null`` otherwise.
    """
    if days not in dashboard_service.PERIODS:
        raise HTTPException(status_code=422, detail="days must be 7, 30 or 90")
    return await dashboard_service.get_overview(
        db, current_user["organization_id"], days=days, include_api_health=can_see_costs(current_user),
    )


@router.get("/summary")
async def get_summary(
    db: AsyncSession = Depends(get_db),
    current_user: dict = Depends(require_portal_user),
):
    org_id = current_user["organization_id"]
    today_start = datetime.now(UTC).replace(hour=0, minute=0, second=0, microsecond=0, tzinfo=None)

    total = (
        await db.execute(select(func.count()).select_from(TicketORM).where(TicketORM.organization_id == org_id))
    ).scalar_one()
    open_count = (
        await db.execute(
            select(func.count()).select_from(TicketORM).where(
                TicketORM.organization_id == org_id, TicketORM.status == "open"
            )
        )
    ).scalar_one()
    in_progress = (
        await db.execute(
            select(func.count()).select_from(TicketORM).where(
                TicketORM.organization_id == org_id, TicketORM.status == "in_progress"
            )
        )
    ).scalar_one()
    resolved_today = (
        await db.execute(
            select(func.count()).select_from(TicketORM).where(
                TicketORM.organization_id == org_id,
                TicketORM.status == "resolved",
                TicketORM.resolved_at >= today_start,
            )
        )
    ).scalar_one()

    rows = (
        await db.execute(
            select(TicketORM.created_at, TicketORM.first_response_at).where(
                TicketORM.organization_id == org_id, TicketORM.first_response_at.isnot(None)
            )
        )
    ).all()
    avg_response = None
    if rows:
        diffs = [(r.first_response_at - r.created_at).total_seconds() / 60 for r in rows]
        avg_response = round(sum(diffs) / len(diffs), 1)

    completed_runs = (
        await db.execute(
            select(func.count()).select_from(AIRunORM).where(
                AIRunORM.organization_id == org_id, AIRunORM.status == "completed"
            )
        )
    ).scalar_one()
    auto_resolved = (
        await db.execute(
            select(func.count()).select_from(AISuggestedActionORM).where(
                # Doc 30 (F-31): proposals the AI actually executed on its own (P10), not the
                # v1 graph's "resolve" decision, which was only a suggestion.
                AISuggestedActionORM.organization_id == org_id, AISuggestedActionORM.approval_status == "executed",
                AISuggestedActionORM.decision_mode == "auto",
                # P10: an automatic internal note is not a resolution.
                AISuggestedActionORM.execution_result["status"].as_string() == "resolved",
            )
        )
    ).scalar_one()
    auto_resolution_rate = round(auto_resolved / completed_runs, 4) if completed_runs else 0.0

    usage = await get_usage_summary(db, org_id, include_costs=can_see_costs(current_user))

    return {
        "total_tickets": total,
        "open_tickets": open_count,
        "in_progress_tickets": in_progress,
        "resolved_today": resolved_today,
        "avg_first_response_minutes": avg_response,
        "auto_resolution_rate": auto_resolution_rate,
        "usage": usage,
    }


@router.get("/developer-overview")
async def get_developer_overview(
    db: AsyncSession = Depends(get_db),
    current_user: dict = Depends(require_portal_user),
):
    """Company-scoped integration health, API key summary, knowledge status, and quotas."""
    org_id = current_user["organization_id"]

    total_keys = int(
        (
            await db.execute(
                select(func.count()).select_from(ApiKeyORM).where(ApiKeyORM.organization_id == org_id)
            )
        ).scalar_one()
        or 0
    )
    active_keys = int(
        (
            await db.execute(
                select(func.count()).select_from(ApiKeyORM).where(
                    ApiKeyORM.organization_id == org_id, ApiKeyORM.is_active == True  # noqa: E712
                )
            )
        ).scalar_one()
        or 0
    )

    docs_rows = (
        await db.execute(
            select(KnowledgeDocumentORM.status, func.count().label("cnt"))
            .where(KnowledgeDocumentORM.organization_id == org_id, KnowledgeDocumentORM.status != "deleted")
            .group_by(KnowledgeDocumentORM.status)
        )
    ).all()
    doc_counts = {row.status: int(row.cnt) for row in docs_rows}
    docs_total = sum(doc_counts.values())

    active_webhooks = int(
        (
            await db.execute(
                select(func.count()).select_from(WebhookEndpointORM).where(
                    WebhookEndpointORM.organization_id == org_id,
                    WebhookEndpointORM.is_active == True,  # noqa: E712
                )
            )
        ).scalar_one()
        or 0
    )

    usage = await get_usage_summary(db, org_id, include_costs=can_see_costs(current_user))
    usage_limits = await get_usage_vs_limits(db, org_id)
    request_summary = await get_api_request_summary(db, org_id, days=30)

    return {
        "organization_id": org_id,
        "api_keys": {
            "total": total_keys,
            "active": active_keys,
            "revoked": max(0, total_keys - active_keys),
        },
        "knowledge": {
            "total": docs_total,
            "ingested": doc_counts.get("ingested", 0),
            "pending": doc_counts.get("pending", 0) + doc_counts.get("queued", 0) + doc_counts.get("ingesting", 0),
            "failed": doc_counts.get("failed", 0),
        },
        "webhooks": {
            "active_endpoints": active_webhooks,
        },
        "requests": request_summary,
        "usage": usage,
        "plan_limits": usage_limits,
    }


@router.get("/ticket-volume")
async def get_ticket_volume(
    db: AsyncSession = Depends(get_db),
    current_user: dict = Depends(require_portal_user),
):
    """Daily ticket creation count for the last 14 days."""
    org_id = current_user["organization_id"]
    cutoff = datetime.now(UTC).replace(tzinfo=None) - timedelta(days=14)
    result = await db.execute(
        select(
            func.date(TicketORM.created_at).label("day"),
            func.count().label("count"),
        )
        .where(TicketORM.organization_id == org_id, TicketORM.created_at >= cutoff)
        .group_by(func.date(TicketORM.created_at))
        .order_by(func.date(TicketORM.created_at))
    )
    return [{"day": str(row.day), "count": row.count} for row in result.all()]


@router.get("/ai-performance")
async def get_ai_performance(
    db: AsyncSession = Depends(get_db),
    current_user: dict = Depends(require_portal_user),
):
    org_id = current_user["organization_id"]
    total_runs = (
        await db.execute(select(func.count()).select_from(AIRunORM).where(AIRunORM.organization_id == org_id))
    ).scalar_one()
    completed = (
        await db.execute(
            select(func.count()).select_from(AIRunORM).where(
                AIRunORM.organization_id == org_id, AIRunORM.status == "completed"
            )
        )
    ).scalar_one()
    failed = (
        await db.execute(
            select(func.count()).select_from(AIRunORM).where(
                AIRunORM.organization_id == org_id, AIRunORM.status == "failed"
            )
        )
    ).scalar_one()
    auto_resolved = (
        await db.execute(
            select(func.count()).select_from(AISuggestedActionORM).where(
                # Doc 30 (F-31): proposals the AI actually executed on its own (P10), not the
                # v1 graph's "resolve" decision, which was only a suggestion.
                AISuggestedActionORM.organization_id == org_id, AISuggestedActionORM.approval_status == "executed",
                AISuggestedActionORM.decision_mode == "auto",
                # P10: an automatic internal note is not a resolution.
                AISuggestedActionORM.execution_result["status"].as_string() == "resolved",
            )
        )
    ).scalar_one()
    return {
        "total_runs": total_runs,
        "completed": completed,
        "failed": failed,
        "auto_resolved": auto_resolved,
        "auto_resolution_rate": round(auto_resolved / completed, 4) if completed else 0.0,
    }


@router.get("/recent-activity")
async def get_recent_activity(
    db: AsyncSession = Depends(get_db),
    current_user: dict = Depends(require_portal_user),
):
    org_id = current_user["organization_id"]
    result = await db.execute(
        select(TicketEventORM, TicketORM.title)
        .join(TicketORM, TicketEventORM.ticket_id == TicketORM.id)
        .where(TicketORM.organization_id == org_id)
        .order_by(TicketEventORM.created_at.desc())
        .limit(20)
    )
    rows = result.all()
    return [
        {
            "event_id": row.TicketEventORM.id,
            "ticket_id": row.TicketEventORM.ticket_id,
            "ticket_title": row.title,
            "event_type": row.TicketEventORM.event_type,
            "actor_type": row.TicketEventORM.actor_type,
            "old_value": row.TicketEventORM.old_value,
            "new_value": row.TicketEventORM.new_value,
            "created_at": row.TicketEventORM.created_at.isoformat(),
        }
        for row in rows
    ]
