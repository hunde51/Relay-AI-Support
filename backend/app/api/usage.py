"""Usage endpoints (doc 16).

Counts are visible to every role. Cost fields, the AI cost breakdown and the request-log
endpoints need ``Permission.USAGE_COSTS_READ`` (admin): other roles get the same counts with
cost fields set to null. GET endpoints never write.
"""

from fastapi import APIRouter, Depends, Query
from sqlalchemy.ext.asyncio import AsyncSession

from app.api.auth import require_permission, require_portal_user
from app.core.rbac import Permission, has_permission
from app.db.database import get_db
from app.services.request_log_service import get_api_request_summary, list_api_requests
from app.services.usage_service import (
    get_ai_costs_breakdown,
    get_usage_history,
    get_usage_limits,
    get_usage_summary,
)

router = APIRouter(prefix="/usage", tags=["usage"])


def can_see_costs(current_user: dict) -> bool:
    return has_permission(current_user.get("role"), Permission.USAGE_COSTS_READ)


@router.get("/summary")
async def usage_summary(
    period: str | None = Query(None, max_length=7),
    db: AsyncSession = Depends(get_db),
    current_user: dict = Depends(require_portal_user),
):
    org_id = current_user["organization_id"]
    return await get_usage_summary(db, org_id, period=period, include_costs=can_see_costs(current_user))


@router.get("/history")
async def usage_history(
    months: int = 12,
    db: AsyncSession = Depends(get_db),
    current_user: dict = Depends(require_portal_user),
):
    org_id = current_user["organization_id"]
    return await get_usage_history(db, org_id, months=months, include_costs=can_see_costs(current_user))


@router.get("/ai-costs")
async def usage_ai_costs(
    months: int = 6,
    db: AsyncSession = Depends(get_db),
    current_user: dict = Depends(require_permission(Permission.USAGE_COSTS_READ)),
):
    org_id = current_user["organization_id"]
    return await get_ai_costs_breakdown(db, org_id, months=months)


@router.get("/limits")
async def usage_limits(
    period: str | None = Query(None, max_length=7),
    db: AsyncSession = Depends(get_db),
    current_user: dict = Depends(require_portal_user),
):
    org_id = current_user["organization_id"]
    return await get_usage_limits(db, org_id, period=period)


@router.get("/requests")
async def usage_requests(
    page: int = Query(1, ge=1),
    page_size: int = Query(25, ge=1, le=100),
    status_group: str | None = Query(None, pattern="^(2xx|4xx|5xx)$"),
    api_key_id: str | None = Query(None),
    environment: str | None = Query(None, pattern="^(test|production)$"),
    db: AsyncSession = Depends(get_db),
    current_user: dict = Depends(require_permission(Permission.USAGE_COSTS_READ)),
):
    org_id = current_user["organization_id"]
    items, total, pages = await list_api_requests(
        db,
        org_id,
        page=page,
        page_size=page_size,
        status_group=status_group,
        api_key_id=api_key_id,
        environment=environment,
    )
    return {
        "items": [
            {
                "id": item.id,
                "api_key_id": item.api_key_id,
                "request_id": item.request_id,
                "method": item.method,
                "path": item.path,
                "status_code": item.status_code,
                "latency_ms": item.latency_ms,
                "error_code": item.error_code,
                "environment": item.environment,
                "billable": bool(item.billable),
                "created_at": item.created_at.isoformat(),
            }
            for item in items
        ],
        "total": total,
        "page": page,
        "page_size": page_size,
        "pages": pages,
    }


@router.get("/requests/summary")
async def usage_requests_summary(
    days: int = Query(30, ge=1, le=90),
    db: AsyncSession = Depends(get_db),
    current_user: dict = Depends(require_permission(Permission.USAGE_COSTS_READ)),
):
    org_id = current_user["organization_id"]
    return await get_api_request_summary(db, org_id, days=days)
