from datetime import UTC, datetime, timedelta

from fastapi import APIRouter, Depends
from sqlalchemy import extract, func, select
from sqlalchemy.ext.asyncio import AsyncSession

from app.api.auth import require_portal_user
from app.db.database import get_db
from app.db.models import AIRunORM, TicketORM
from app.models.ai import AISuggestedActionORM

router = APIRouter(prefix="/analytics", tags=["analytics"])


@router.get("/categories")
async def category_distribution(
    db: AsyncSession = Depends(get_db),
    current_user: dict = Depends(require_portal_user),
):
    org_id = current_user["organization_id"]
    result = await db.execute(
        select(TicketORM.category, func.count().label("count"))
        .where(TicketORM.organization_id == org_id)
        .group_by(TicketORM.category)
    )
    return [{"category": row.category, "count": row.count} for row in result.all()]


@router.get("/resolution-trend")
async def resolution_trend(
    db: AsyncSession = Depends(get_db),
    current_user: dict = Depends(require_portal_user),
):
    """Daily resolved ticket count for the last 14 days."""
    org_id = current_user["organization_id"]
    cutoff = datetime.now(UTC).replace(tzinfo=None) - timedelta(days=14)
    result = await db.execute(
        select(
            func.date(TicketORM.resolved_at).label("day"),
            func.count().label("count"),
        )
        .where(TicketORM.organization_id == org_id, TicketORM.resolved_at >= cutoff)
        .group_by(func.date(TicketORM.resolved_at))
        .order_by(func.date(TicketORM.resolved_at))
    )
    return [{"day": str(row.day), "count": row.count} for row in result.all()]


@router.get("/auto-resolution-rate")
async def auto_resolution_rate(
    db: AsyncSession = Depends(get_db),
    current_user: dict = Depends(require_portal_user),
):
    org_id = current_user["organization_id"]
    total = (
        await db.execute(select(func.count()).select_from(AIRunORM).where(AIRunORM.organization_id == org_id))
    ).scalar_one()
    resolved = (
        await db.execute(
            select(func.count()).select_from(AISuggestedActionORM).where(
                # Doc 30 (F-31): proposals the AI actually executed on its own (P10), not the
                # v1 graph's "resolve" decision, which was only a suggestion.
                AISuggestedActionORM.organization_id == org_id, AISuggestedActionORM.approval_status == "executed",
                AISuggestedActionORM.decision_mode == "auto",
            )
        )
    ).scalar_one()
    rate = round(resolved / total, 4) if total else 0.0
    return {"total_ai_runs": total, "auto_resolved": resolved, "rate": rate}


@router.get("/peak-hours")
async def peak_hours(
    db: AsyncSession = Depends(get_db),
    current_user: dict = Depends(require_portal_user),
):
    """Ticket count grouped by hour-of-day (0–23)."""
    org_id = current_user["organization_id"]
    dialect = db.bind.dialect.name if db.bind else "sqlite"
    hour_expr = (
        func.strftime("%H", TicketORM.created_at)
        if dialect == "sqlite"
        else extract("hour", TicketORM.created_at)
    )
    result = await db.execute(
        select(hour_expr.label("hour"), func.count().label("count"))
        .where(TicketORM.organization_id == org_id)
        .group_by(hour_expr)
        .order_by(hour_expr)
    )
    return [{"hour": int(row.hour), "count": row.count} for row in result.all()]


@router.get("/sla-performance")
async def sla_performance(
    db: AsyncSession = Depends(get_db),
    current_user: dict = Depends(require_portal_user),
):
    org_id = current_user["organization_id"]
    total = (
        await db.execute(
            select(func.count()).select_from(TicketORM).where(
                TicketORM.organization_id == org_id, TicketORM.sla_due_at.isnot(None)
            )
        )
    ).scalar_one()
    breached = (
        await db.execute(
            select(func.count()).select_from(TicketORM).where(
                TicketORM.organization_id == org_id,
                TicketORM.sla_due_at.isnot(None),
                TicketORM.resolved_at > TicketORM.sla_due_at,
            )
        )
    ).scalar_one()
    met = total - breached
    return {"total_with_sla": total, "met": met, "breached": breached}


@router.get("/agent-performance")
async def agent_performance(
    db: AsyncSession = Depends(get_db),
    current_user: dict = Depends(require_portal_user),
):
    org_id = current_user["organization_id"]
    result = await db.execute(
        select(AIRunORM.final_decision, func.count().label("count"))
        .where(AIRunORM.organization_id == org_id, AIRunORM.status == "completed")
        .group_by(AIRunORM.final_decision)
    )
    return [{"decision": row.final_decision, "count": row.count} for row in result.all()]
