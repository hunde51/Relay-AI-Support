"""Organization overview for the portal dashboard (one request, one period).

Every number is computed from the organization's own records for a window of
``days`` ending now, with the same window before it for comparison. Tickets
are counted in the production environment, like the ticket list (test-key
traffic would distort the picture).

API traffic is counted as *billable production requests*, the same rule as the
monthly plan meter, so the dashboard never shows two different "this month"
numbers. Only aggregate counts leave this module; the request log itself, error
rates and latency stay admin-only (doc 16).
"""
from __future__ import annotations

from datetime import date, datetime, timedelta
from statistics import median

from sqlalchemy import and_, case, func, select
from sqlalchemy.ext.asyncio import AsyncSession

from app.models.ai import AIRunORM, AISuggestedActionORM
from app.models.api_key import ApiKeyORM
from app.models.audit import AuditLogORM
from app.models.base import utc_now
from app.models.knowledge import KnowledgeChunkORM, KnowledgeDocumentORM
from app.models.org import OrganizationORM, OrganizationSettingsORM, UserORM
from app.models.ticket import TicketEventORM, TicketORM
from app.models.api_request_log import ApiRequestLogORM
from app.models.webhook import WebhookDeliveryORM, WebhookEndpointORM
from app.services.billing_service import get_usage_vs_limits, seat_usage

PERIODS = (7, 30, 90)
ENVIRONMENT = "production"
BACKLOG_STATUSES = ("open", "in_progress", "waiting_on_customer")
URGENT_PRIORITIES = ("high", "critical")
KEY_EXPIRY_WARNING_DAYS = 7
ACTIVITY_LIMIT = 10
DOC_GONE = ("deleting", "deleted")
DOC_PROCESSING = ("pending", "processing")
DOC_FAILED = ("failed", "empty_content")  # empty_content: nothing searchable was found in the file
# Public API features, matched on the logged path (most specific first). Label order = display order.
API_FEATURES = (
    ("rag_search", "RAG search"),
    ("ticket_create", "Ticket creation"),
    ("ticket_read", "Ticket lookups"),
    ("customers", "Customer records"),
    ("knowledge", "Knowledge listing"),
    ("other", "Other endpoints"),
)
# Audit actions shown in recent activity, with their display title.
ACTIVITY_AUDIT = {
    "api_key.created": "API key created",
    "api_key.rotated": "API key rotated",
    "api_key.revoked": "API key revoked",
    "invitation.created": "Team member invited",
    "invitation.accepted": "Invitation accepted",
    "member.role_changed": "Member role changed",
    "member.removed": "Team member removed",
    "knowledge.document_deleted": "Document deleted",
}
# The plan meters shown on the dashboard, in display order (doc 16 metric names).
PLAN_METRICS = ("tickets", "ai_runs", "api_requests", "knowledge_docs", "seats")


async def _count(db: AsyncSession, model, *where) -> int:
    return int((await db.execute(select(func.count()).select_from(model).where(*where))).scalar_one() or 0)


def _ticket_scope(org_id: str):
    return (TicketORM.organization_id == org_id, TicketORM.environment == ENVIRONMENT)


async def _median_minutes(db: AsyncSession, org_id: str, end_col, start: datetime, end: datetime) -> float | None:
    """Median of ``end_col - created_at`` in minutes, for tickets whose ``end_col`` falls in [start, end)."""
    where = (*_ticket_scope(org_id), end_col.is_not(None), end_col >= start, end_col < end)
    if db.get_bind().dialect.name == "postgresql":
        seconds = func.extract("epoch", end_col - TicketORM.created_at)
        value = (await db.execute(
            select(func.percentile_cont(0.5).within_group(seconds)).where(*where)
        )).scalar_one()
        return None if value is None else round(float(value) / 60, 1)
    rows = (await db.execute(select(TicketORM.created_at, end_col).where(*where))).all()
    if not rows:
        return None
    return round(median((done - made).total_seconds() / 60 for made, done in rows), 1)


def _days(start: datetime, end: datetime) -> list[date]:
    first, last = start.date(), end.date()
    return [first + timedelta(days=i) for i in range((last - first).days + 1)]


async def _daily_counts(db: AsyncSession, org_id: str, col, start: datetime) -> dict[str, int]:
    day = func.date(col)
    rows = (await db.execute(
        select(day, func.count()).where(*_ticket_scope(org_id), col.is_not(None), col >= start).group_by(day)
    )).all()
    return {str(d)[:10]: int(n) for d, n in rows}


async def _tickets(db: AsyncSession, org_id: str, start: datetime, prev_start: datetime, now: datetime) -> dict:
    scope = _ticket_scope(org_id)

    async def created(a, b):
        return await _count(db, TicketORM, *scope, TicketORM.created_at >= a, TicketORM.created_at < b)

    async def resolved(a, b):
        # By resolution time, whatever the status is now (a resolved ticket may since be closed).
        return await _count(db, TicketORM, *scope, TicketORM.resolved_at >= a, TicketORM.resolved_at < b)

    status_rows = (await db.execute(
        select(TicketORM.status, func.count()).where(*scope, TicketORM.status.in_(BACKLOG_STATUSES))
        .group_by(TicketORM.status)
    )).all()
    backlog = {s: 0 for s in BACKLOG_STATUSES} | {s: int(n) for s, n in status_rows}
    open_scope = (*scope, TicketORM.status.in_(BACKLOG_STATUSES))

    created_by_day = await _daily_counts(db, org_id, TicketORM.created_at, start)
    resolved_by_day = await _daily_counts(db, org_id, TicketORM.resolved_at, start)
    volume = [
        {"day": d.isoformat(), "created": created_by_day.get(d.isoformat(), 0),
         "resolved": resolved_by_day.get(d.isoformat(), 0)}
        for d in _days(start, now)
    ]
    return {
        "created": await created(start, now),
        "created_previous": await created(prev_start, start),
        "resolved": await resolved(start, now),
        "resolved_previous": await resolved(prev_start, start),
        "backlog": {**backlog, "total": sum(backlog.values())},
        "unassigned": await _count(db, TicketORM, *open_scope, TicketORM.assignee_id.is_(None)),
        "urgent": await _count(db, TicketORM, *open_scope, TicketORM.priority.in_(URGENT_PRIORITIES)),
        "overdue": await _count(db, TicketORM, *open_scope, TicketORM.sla_due_at.is_not(None),
                                TicketORM.sla_due_at < now),
        "first_response_minutes": await _median_minutes(db, org_id, TicketORM.first_response_at, start, now),
        "first_response_minutes_previous": await _median_minutes(
            db, org_id, TicketORM.first_response_at, prev_start, start),
        "resolution_minutes": await _median_minutes(db, org_id, TicketORM.resolved_at, start, now),
        "volume": volume,
    }


async def _ai(db: AsyncSession, org_id: str, start: datetime, now: datetime, resolved_tickets: int) -> dict:
    run_scope = (
        AIRunORM.organization_id == org_id, AIRunORM.created_at >= start,
        TicketORM.environment == ENVIRONMENT,
    )
    run_rows = (await db.execute(
        select(AIRunORM.status, func.count()).join(TicketORM, TicketORM.id == AIRunORM.ticket_id)
        .where(*run_scope).group_by(AIRunORM.status)
    )).all()
    runs = {s: int(n) for s, n in run_rows}
    action_scope = (AISuggestedActionORM.organization_id == org_id,
                    AISuggestedActionORM.environment == ENVIRONMENT)
    # Doc 30 (F-31): only proposals the AI executed on its own that resolved the ticket.
    resolved_by_ai = await _count(
        db, AISuggestedActionORM, *action_scope,
        AISuggestedActionORM.approval_status == "executed", AISuggestedActionORM.decision_mode == "auto",
        AISuggestedActionORM.execution_result["status"].as_string() == "resolved",
        AISuggestedActionORM.executed_at >= start,
    )
    pending = await _count(
        db, AISuggestedActionORM, *action_scope, AISuggestedActionORM.approval_status == "pending",
        (AISuggestedActionORM.expires_at.is_(None)) | (AISuggestedActionORM.expires_at > now),
    )
    return {
        "runs": sum(runs.values()),
        "completed": runs.get("completed", 0),
        "failed": runs.get("failed", 0),
        "resolved_by_ai": resolved_by_ai,
        # Share of the period's resolved tickets that the AI resolved itself.
        "resolution_rate": round(resolved_by_ai / resolved_tickets, 4) if resolved_tickets else None,
        "pending_approvals": pending,
    }


async def _api_health(db: AsyncSession, org_id: str, start: datetime) -> dict:
    scope = (ApiRequestLogORM.organization_id == org_id, ApiRequestLogORM.environment == ENVIRONMENT,
             ApiRequestLogORM.created_at >= start)
    total, client_errors, server_errors, avg_latency = (await db.execute(
        select(
            func.count(),
            func.count().filter(and_(ApiRequestLogORM.status_code >= 400, ApiRequestLogORM.status_code < 500)),
            func.count().filter(ApiRequestLogORM.status_code >= 500),
            func.avg(ApiRequestLogORM.latency_ms),
        ).where(*scope)
    )).one()
    total = int(total or 0)
    errors = int(client_errors or 0) + int(server_errors or 0)
    return {
        "requests": total,
        "client_errors": int(client_errors or 0),
        "server_errors": int(server_errors or 0),
        "error_rate": round(errors / total, 4) if total else None,
        "avg_latency_ms": None if avg_latency is None else round(float(avg_latency)),
    }


async def _attention(db: AsyncSession, org_id: str, start: datetime, now: datetime) -> dict:
    docs_failed = await _count(db, KnowledgeDocumentORM, KnowledgeDocumentORM.organization_id == org_id,
                               KnowledgeDocumentORM.status.in_(DOC_FAILED))
    docs_processing = await _count(db, KnowledgeDocumentORM, KnowledgeDocumentORM.organization_id == org_id,
                                   KnowledgeDocumentORM.status.in_(("pending", "processing")))
    webhooks_disabled = await _count(db, WebhookEndpointORM, WebhookEndpointORM.organization_id == org_id,
                                     WebhookEndpointORM.status == "disabled")
    deliveries_failed = int((await db.execute(
        select(func.count()).select_from(WebhookDeliveryORM)
        .join(WebhookEndpointORM, WebhookEndpointORM.id == WebhookDeliveryORM.endpoint_id)
        .where(WebhookEndpointORM.organization_id == org_id, WebhookDeliveryORM.status == "failed",
               WebhookDeliveryORM.created_at >= start)
    )).scalar_one() or 0)
    keys_expiring = await _count(
        db, ApiKeyORM, ApiKeyORM.organization_id == org_id, ApiKeyORM.is_active == True,  # noqa: E712
        ApiKeyORM.revoked_at.is_(None), ApiKeyORM.expires_at.is_not(None), ApiKeyORM.expires_at > now,
        ApiKeyORM.expires_at <= now + timedelta(days=KEY_EXPIRY_WARNING_DAYS),
    )
    return {
        "knowledge_failed": docs_failed,
        "knowledge_processing": docs_processing,
        "webhooks_disabled": webhooks_disabled,
        "webhook_deliveries_failed": deliveries_failed,
        "api_keys_expiring": keys_expiring,
    }


def _billable(org_id: str):
    return (ApiRequestLogORM.organization_id == org_id, ApiRequestLogORM.environment == ENVIRONMENT,
            ApiRequestLogORM.billable == True)  # noqa: E712


def _month_bounds(now: datetime) -> tuple[datetime, datetime, datetime]:
    """(start of this month, start of last month, the same elapsed point in last month)."""
    month_start = now.replace(day=1, hour=0, minute=0, second=0, microsecond=0)
    prev_start = (month_start - timedelta(days=1)).replace(day=1)
    prev_same_point = min(prev_start + (now - month_start), month_start)
    return month_start, prev_start, prev_same_point


async def _api_usage(db: AsyncSession, org_id: str, start: datetime, now: datetime, month_used: int) -> dict:
    path, method = ApiRequestLogORM.path, ApiRequestLogORM.method
    feature = case(
        (path == "/v1/knowledge/search", "rag_search"),
        (and_(method == "POST", path == "/v1/tickets"), "ticket_create"),
        (path.like("/v1/tickets%"), "ticket_read"),
        (path.like("/v1/customers%"), "customers"),
        (path.like("/v1/knowledge%"), "knowledge"),
        else_="other",
    )
    period_scope = (*_billable(org_id), ApiRequestLogORM.created_at >= start)
    by_feature = dict((await db.execute(
        select(feature, func.count()).where(*period_scope).group_by(feature)
    )).all())
    day = func.date(ApiRequestLogORM.created_at)
    by_day = {str(d)[:10]: int(n) for d, n in (await db.execute(
        select(day, func.count()).where(*period_scope).group_by(day)
    )).all()}
    month_start, prev_start, prev_point = _month_bounds(now)
    this_month = await _count(db, ApiRequestLogORM, *_billable(org_id), ApiRequestLogORM.created_at >= month_start)
    last_month = await _count(db, ApiRequestLogORM, *_billable(org_id), ApiRequestLogORM.created_at >= prev_start,
                              ApiRequestLogORM.created_at < prev_point)
    test_requests = await _count(db, ApiRequestLogORM, ApiRequestLogORM.organization_id == org_id,
                                 ApiRequestLogORM.environment == "test", ApiRequestLogORM.created_at >= start)
    return {
        # The plan meter's count (what the quota is enforced on).
        "month_requests": month_used,
        # Month to date against the same stretch of last month; None when last month had none.
        "month_change": round((this_month - last_month) / last_month, 4) if last_month else None,
        "requests": sum(by_day.values()),
        "test_requests": test_requests,
        "daily": [{"day": d.isoformat(), "requests": by_day.get(d.isoformat(), 0)} for d in _days(start, now)],
        "features": [{"key": k, "label": label, "requests": int(by_feature.get(k, 0))} for k, label in API_FEATURES],
    }


async def _knowledge(db: AsyncSession, org_id: str) -> dict:
    rows = (await db.execute(
        select(KnowledgeDocumentORM.status, func.count())
        .where(KnowledgeDocumentORM.organization_id == org_id, KnowledgeDocumentORM.status.not_in(DOC_GONE))
        .group_by(KnowledgeDocumentORM.status)
    )).all()
    by_status = {s: int(n) for s, n in rows}
    chunks = int((await db.execute(
        select(func.count()).select_from(KnowledgeChunkORM)
        .join(KnowledgeDocumentORM, KnowledgeDocumentORM.id == KnowledgeChunkORM.document_id)
        .where(KnowledgeDocumentORM.organization_id == org_id, KnowledgeDocumentORM.status == "ingested",
               KnowledgeChunkORM.version_id == KnowledgeDocumentORM.active_version_id)
    )).scalar_one() or 0)
    return {
        "total": sum(by_status.values()),
        "ingested": by_status.get("ingested", 0),
        "processing": sum(by_status.get(s, 0) for s in DOC_PROCESSING),
        "failed": sum(by_status.get(s, 0) for s in DOC_FAILED),
        "chunks": chunks,
    }


async def _company(db: AsyncSession, org_id: str) -> dict:
    org = await db.get(OrganizationORM, org_id)
    return {
        "name": org.name,
        "status": org.status,
        "closure_requested": org.closure_requested_at is not None,
        "active_since": org.created_at.isoformat() if org.created_at else None,
        "suspended_at": org.suspended_at.isoformat() if org.suspended_at else None,
    }


async def _onboarding(db: AsyncSession, org_id: str, knowledge: dict) -> dict:
    settings = await db.get(OrganizationSettingsORM, org_id)
    ai_enabled = True if settings is None else bool(settings.ai_enabled)
    has_key = await _count(db, ApiKeyORM, ApiKeyORM.organization_id == org_id, ApiKeyORM.is_active == True,  # noqa: E712
                           ApiKeyORM.revoked_at.is_(None))
    has_request = (await db.execute(
        select(ApiRequestLogORM.id).where(ApiRequestLogORM.organization_id == org_id).limit(1)
    )).first() is not None
    return {
        "api_key": has_key > 0,
        "knowledge_uploaded": knowledge["total"] > 0,
        "ai_enabled": ai_enabled,
        # RAG is ready once at least one document is indexed and AI answers are switched on.
        "rag_ready": knowledge["ingested"] > 0 and ai_enabled,
        "first_request": has_request,
    }


async def _workflow(db: AsyncSession, org_id: str, knowledge: dict, ai: dict, searches: int) -> dict:
    running = int((await db.execute(
        select(func.count()).select_from(AIRunORM).join(TicketORM, TicketORM.id == AIRunORM.ticket_id)
        .where(AIRunORM.organization_id == org_id, TicketORM.environment == ENVIRONMENT,
               AIRunORM.status.in_(("queued", "running")))
    )).scalar_one() or 0)
    return {
        "documents": knowledge["total"],
        "processing": knowledge["processing"],
        "failed": knowledge["failed"],
        "chunks": knowledge["chunks"],
        "searches": searches,
        "ai_runs": ai["runs"],
        "ai_running": running,
        "ai_failed": ai["failed"],
        "responses": ai["completed"],
    }


async def _activity(db: AsyncSession, org_id: str) -> list[dict]:
    """Latest company events from the audit log, knowledge documents and tickets, newest first."""
    items: list[dict] = []
    audit_rows = (await db.execute(
        select(AuditLogORM, UserORM.name)
        .outerjoin(UserORM, UserORM.id == AuditLogORM.actor_user_id)
        .where(AuditLogORM.organization_id == org_id, AuditLogORM.action.in_(tuple(ACTIVITY_AUDIT)))
        .order_by(AuditLogORM.created_at.desc()).limit(ACTIVITY_LIMIT * 2)
    )).all()
    for log, actor in audit_rows:
        meta = log.metadata_json or {}
        if log.action == "api_key.created" and meta.get("rotated_from_key_id"):
            continue  # a rotation also logs the new key; "API key rotated" already says it
        if log.resource_type == "api_key":
            env = "test" if meta.get("environment") == "test" else "live"
            detail, link = f"{meta.get('name') or 'Unnamed key'} ({env})", "/api-keys"
        elif log.action.startswith("knowledge."):
            detail, link = meta.get("title"), "/knowledge-base"
        else:
            detail, link = (f"Role: {meta['role']}" if meta.get("role") else None), "/team"
        items.append({"id": log.id, "kind": log.action, "title": ACTIVITY_AUDIT[log.action], "detail": detail,
                      "actor": actor, "link": link, "created_at": log.created_at})

    docs = (await db.execute(
        select(KnowledgeDocumentORM)
        .where(KnowledgeDocumentORM.organization_id == org_id, KnowledgeDocumentORM.status.not_in(DOC_GONE))
        .order_by(KnowledgeDocumentORM.updated_at.desc()).limit(ACTIVITY_LIMIT)
    )).scalars().all()
    for doc in docs:
        items.append({"id": f"{doc.id}:uploaded", "kind": "document.uploaded", "title": "Document uploaded",
                      "detail": doc.title, "actor": None, "link": "/knowledge-base", "created_at": doc.created_at})
        finished = doc.status == "ingested" or doc.status in DOC_FAILED
        if finished and doc.updated_at and doc.updated_at > doc.created_at:
            ok = doc.status == "ingested"
            items.append({"id": f"{doc.id}:{doc.status}", "kind": "document.processed" if ok else "document.failed",
                          "title": "Document processed" if ok else "Document processing failed",
                          "detail": doc.title, "actor": None, "link": "/knowledge-base",
                          "created_at": doc.updated_at})

    ticket_rows = (await db.execute(
        select(TicketEventORM, TicketORM.title)
        .join(TicketORM, TicketEventORM.ticket_id == TicketORM.id)
        .where(*_ticket_scope(org_id), TicketEventORM.event_type.in_(("ticket_created", "ticket_escalated")))
        .order_by(TicketEventORM.created_at.desc()).limit(ACTIVITY_LIMIT)
    )).all()
    for ev, title in ticket_rows:
        items.append({"id": ev.id, "kind": ev.event_type,
                      "title": "Ticket created" if ev.event_type == "ticket_created" else "Ticket escalated",
                      "detail": title, "actor": None, "link": f"/tickets/{ev.ticket_id}",
                      "created_at": ev.created_at})

    items.sort(key=lambda i: i["created_at"], reverse=True)
    return [{**i, "created_at": i["created_at"].isoformat()} for i in items[:ACTIVITY_LIMIT]]


async def get_overview(db: AsyncSession, org_id: str, *, days: int, include_api_health: bool) -> dict:
    now = utc_now()
    start = now - timedelta(days=days)
    prev_start = start - timedelta(days=days)
    tickets = await _tickets(db, org_id, start, prev_start, now)
    limits = await get_usage_vs_limits(db, org_id)
    items = {item["metric"]: item for item in limits["items"]}
    ai = await _ai(db, org_id, start, now, tickets["resolved"])
    knowledge = await _knowledge(db, org_id)
    month_used = int((items.get("api_requests") or {}).get("used") or 0)
    usage = await _api_usage(db, org_id, start, now, month_used)
    searches = next(f["requests"] for f in usage["features"] if f["key"] == "rag_search")
    return {
        "period": {"days": days, "start": start.isoformat(), "end": now.isoformat()},
        "company": await _company(db, org_id),
        "usage": usage,
        "knowledge": knowledge,
        "onboarding": await _onboarding(db, org_id, knowledge),
        "workflow": await _workflow(db, org_id, knowledge, ai, searches),
        "tickets": tickets,
        "ai": ai,
        "api": await _api_health(db, org_id, start) if include_api_health else None,
        "attention": await _attention(db, org_id, start, now),
        "plan": {
            "name": limits["plan"],
            "period": limits["period"],
            "meters": [
                {k: items[m][k] for k in ("metric", "used", "limit", "percent", "state")}
                for m in PLAN_METRICS if m in items
            ],
        },
        "team": await seat_usage(db, org_id),
        "recent_activity": await _activity(db, org_id),
    }
