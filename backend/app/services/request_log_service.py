"""Privacy-conscious API request ledger and telemetry summaries."""
from __future__ import annotations

import math
from datetime import timedelta

from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import AsyncSession

from app.models.api_request_log import ApiRequestLogORM
from app.models.base import utc_now
from app.services.usage_service import record_api_request_usage


async def record_api_request(
    db: AsyncSession,
    *,
    organization_id: str,
    api_key_id: str | None,
    request_id: str,
    method: str,
    path: str,
    status_code: int,
    latency_ms: int,
    error_code: str | None = None,
    environment: str | None = None,
    quota_period: str | None = None,
    admitted_at=None,
) -> ApiRequestLogORM:
    """Persist safe request metadata; billable requests count toward ``api_requests`` in the same commit.

    Billable (doc 16): production key, status not 5xx and not 429 (``usage_policy``).
    ``quota_period`` (doc 19): the request reserved its unit of the monthly quota at admission;
    the row is then dated at admission, so it counts in the period it was admitted in.
    """
    entry = ApiRequestLogORM(
        organization_id=organization_id,
        api_key_id=api_key_id,
        request_id=request_id,
        method=method.upper()[:12],
        path=path,
        status_code=status_code,
        latency_ms=max(0, latency_ms),
        error_code=error_code,
        environment=environment,
        created_at=admitted_at if (quota_period and admitted_at) else utc_now(),
    )
    await record_api_request_usage(db, entry, quota_period)
    db.add(entry)
    await db.commit()
    await db.refresh(entry)
    return entry


async def list_api_requests(
    db: AsyncSession,
    organization_id: str,
    *,
    page: int = 1,
    page_size: int = 25,
    status_group: str | None = None,
    api_key_id: str | None = None,
    environment: str | None = None,
) -> tuple[list[ApiRequestLogORM], int, int]:
    """Return (items, total, pages) scoped to organization_id."""
    filters = [ApiRequestLogORM.organization_id == organization_id]
    if status_group == "2xx":
        filters.append(ApiRequestLogORM.status_code >= 200)
        filters.append(ApiRequestLogORM.status_code < 300)
    elif status_group == "4xx":
        filters.append(ApiRequestLogORM.status_code >= 400)
        filters.append(ApiRequestLogORM.status_code < 500)
    elif status_group == "5xx":
        filters.append(ApiRequestLogORM.status_code >= 500)
    if api_key_id:
        filters.append(ApiRequestLogORM.api_key_id == api_key_id)
    if environment:
        filters.append(ApiRequestLogORM.environment == environment)

    total_res = await db.execute(
        select(func.count()).select_from(ApiRequestLogORM).where(*filters)
    )
    total = int(total_res.scalar_one() or 0)
    pages = max(1, math.ceil(total / page_size))
    offset = (page - 1) * page_size

    rows_res = await db.execute(
        select(ApiRequestLogORM)
        .where(*filters)
        .order_by(ApiRequestLogORM.created_at.desc())
        .offset(offset)
        .limit(page_size)
    )
    return list(rows_res.scalars().all()), total, pages


async def get_api_request_summary(
    db: AsyncSession,
    organization_id: str,
    *,
    days: int = 30,
) -> dict:
    """Compute real aggregate metrics from ApiRequestLogORM."""
    cutoff = utc_now() - timedelta(days=days)
    base_filter = [
        ApiRequestLogORM.organization_id == organization_id,
        ApiRequestLogORM.created_at >= cutoff,
    ]

    total = int(
        (await db.execute(select(func.count()).select_from(ApiRequestLogORM).where(*base_filter))).scalar_one()
        or 0
    )
    success_count = int(
        (
            await db.execute(
                select(func.count())
                .select_from(ApiRequestLogORM)
                .where(*base_filter, ApiRequestLogORM.status_code < 400)
            )
        ).scalar_one()
        or 0
    )
    error_4xx = int(
        (
            await db.execute(
                select(func.count())
                .select_from(ApiRequestLogORM)
                .where(
                    *base_filter,
                    ApiRequestLogORM.status_code >= 400,
                    ApiRequestLogORM.status_code < 500,
                )
            )
        ).scalar_one()
        or 0
    )
    error_5xx = int(
        (
            await db.execute(
                select(func.count())
                .select_from(ApiRequestLogORM)
                .where(*base_filter, ApiRequestLogORM.status_code >= 500)
            )
        ).scalar_one()
        or 0
    )
    avg_latency_raw = (
        await db.execute(select(func.avg(ApiRequestLogORM.latency_ms)).where(*base_filter))
    ).scalar_one()
    avg_latency_ms = round(float(avg_latency_raw), 1) if avg_latency_raw is not None else None

    routes_res = await db.execute(
        select(
            ApiRequestLogORM.method,
            ApiRequestLogORM.path,
            func.count().label("count"),
        )
        .where(*base_filter)
        .group_by(ApiRequestLogORM.method, ApiRequestLogORM.path)
        .order_by(func.count().desc())
        .limit(10)
    )

    return {
        "days": days,
        "total_requests": total,
        "success_count": success_count,
        "error_count": error_4xx + error_5xx,
        "error_4xx": error_4xx,
        "error_5xx": error_5xx,
        "avg_latency_ms": avg_latency_ms,
        "top_routes": [
            {"method": r.method, "path": r.path, "count": int(r.count)}
            for r in routes_res.all()
        ],
    }
