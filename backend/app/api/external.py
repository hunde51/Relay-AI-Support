"""External API — authenticated with X-API-Key, used by company backends."""
from __future__ import annotations

import time
import uuid

from fastapi import APIRouter, Depends, HTTPException, Request, Response
from pydantic import BaseModel, Field
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.middleware import api_key_rate_limiter
from app.db.database import get_db
from app.models.knowledge import KnowledgeDocumentORM
from app.schemas.ticket import TicketCreate, TicketResponse
from app.services import rag_service, ticket_service
from app.services.api_key_service import verify_api_key
from app.services.billing_service import get_org_rate_limit
from app.services.request_log_service import record_api_request

router = APIRouter(prefix="/v1", tags=["external"])


async def _api_key_user(request: Request, db: AsyncSession = Depends(get_db)) -> dict:
    """Resolve X-API-Key header, enforce org rate limit, and attach request metadata."""
    request.state.v1_started_at = time.monotonic()
    if not getattr(request.state, "request_id", None):
        request.state.request_id = str(uuid.uuid4())[:8]

    raw_key = request.headers.get("x-api-key") or request.headers.get("X-API-Key")
    if not raw_key:
        raise HTTPException(status_code=401, detail="X-API-Key required")
    key = await verify_api_key(db, raw_key)
    if not key:
        raise HTTPException(status_code=401, detail="Invalid or revoked API key")

    # Check company suspension
    from sqlalchemy import select as _select
    from app.models.org import OrganizationORM as _OrgORM
    org_res = await db.execute(_select(_OrgORM).where(_OrgORM.id == key.organization_id))
    _org = org_res.scalar_one_or_none()
    if _org and getattr(_org, "status", "active") == "suspended":
        raise HTTPException(status_code=403, detail="Account suspended. Contact support.")

    principal = {
        "auth_method": "api_key",
        "organization_id": key.organization_id,
        "scopes": key.scopes,
        "key_id": key.id,
        "environment": getattr(key, "environment", "production"),
        "role": "api_key",
    }
    request.state.current_user = principal

    limit = await get_org_rate_limit(db, key.organization_id)
    allowed, remaining = api_key_rate_limiter.check(key.organization_id, limit)
    request.state.rate_limit_limit = limit
    request.state.rate_limit_remaining = remaining
    if not allowed:
        latency_ms = int((time.monotonic() - request.state.v1_started_at) * 1000)
        await record_api_request(
            db,
            organization_id=key.organization_id,
            api_key_id=key.id,
            request_id=request.state.request_id,
            method=request.method,
            path=request.url.path,
            status_code=429,
            latency_ms=latency_ms,
            error_code="rate_limit_exceeded",
            environment=principal["environment"],
        )
        raise HTTPException(
            status_code=429,
            detail="rate_limit_exceeded",
            headers={"Retry-After": "60", "X-RateLimit-Limit": str(limit)},
        )

    return principal


async def _log_outcome(
    db: AsyncSession,
    request: Request,
    principal: dict,
    *,
    route_path: str,
    status_code: int,
    error_code: str | None = None,
) -> None:
    started = getattr(request.state, "v1_started_at", time.monotonic())
    latency_ms = int((time.monotonic() - started) * 1000)
    req_id = getattr(request.state, "request_id", str(uuid.uuid4())[:8])
    await record_api_request(
        db,
        organization_id=principal["organization_id"],
        api_key_id=principal.get("key_id"),
        request_id=req_id,
        method=request.method,
        path=route_path,
        status_code=status_code,
        latency_ms=latency_ms,
        error_code=error_code,
        environment=principal.get("environment"),
    )


def _set_rate_headers(response: Response, request: Request) -> None:
    limit = getattr(request.state, "rate_limit_limit", None)
    remaining = getattr(request.state, "rate_limit_remaining", None)
    req_id = getattr(request.state, "request_id", None)
    if limit is not None:
        response.headers["X-RateLimit-Limit"] = str(limit)
    if remaining is not None:
        response.headers["X-RateLimit-Remaining"] = str(remaining)
    if req_id:
        response.headers["X-Request-Id"] = str(req_id)


class ExternalTicketCreate(BaseModel):
    title: str
    message: str
    priority: str = "medium"
    category: str = "general"


class ExternalKnowledgeSearchRequest(BaseModel):
    query: str = Field(..., min_length=1)
    top_k: int = Field(default=4, ge=1, le=20)


@router.post("/tickets", status_code=201, response_model=TicketResponse)
async def external_create_ticket(
    data: ExternalTicketCreate,
    request: Request,
    response: Response,
    db: AsyncSession = Depends(get_db),
    current_user: dict = Depends(_api_key_user),
):
    if "tickets:write" not in (current_user.get("scopes") or []):
        await _log_outcome(
            db, request, current_user,
            route_path="/v1/tickets", status_code=403, error_code="missing_scope",
        )
        raise HTTPException(status_code=403, detail="tickets:write scope required")

    current_user["source"] = "api"
    ticket_data = TicketCreate(
        title=data.title,
        message=data.message,
        priority=data.priority,  # type: ignore[arg-type]
        category=data.category,  # type: ignore[arg-type]
    )
    try:
        ticket = await ticket_service.create_ticket(db, ticket_data, current_user=current_user)
    except HTTPException as exc:
        err_code = exc.detail.get("code") if isinstance(exc.detail, dict) else "http_error"
        await _log_outcome(
            db, request, current_user,
            route_path="/v1/tickets", status_code=exc.status_code, error_code=str(err_code),
        )
        raise

    await _log_outcome(
        db, request, current_user,
        route_path="/v1/tickets", status_code=201,
    )
    _set_rate_headers(response, request)
    return ticket


@router.get("/tickets/{ticket_id}", response_model=TicketResponse)
async def external_get_ticket(
    ticket_id: str,
    request: Request,
    response: Response,
    db: AsyncSession = Depends(get_db),
    current_user: dict = Depends(_api_key_user),
):
    if "tickets:read" not in (current_user.get("scopes") or []):
        await _log_outcome(
            db, request, current_user,
            route_path="/v1/tickets/{ticket_id}", status_code=403, error_code="missing_scope",
        )
        raise HTTPException(status_code=403, detail="tickets:read scope required")

    ticket = await ticket_service.get_ticket(db, ticket_id, organization_id=current_user["organization_id"])
    if not ticket:
        await _log_outcome(
            db, request, current_user,
            route_path="/v1/tickets/{ticket_id}", status_code=404, error_code="not_found",
        )
        raise HTTPException(status_code=404, detail="Ticket not found")
    if ticket.organization_id != current_user["organization_id"]:
        await _log_outcome(
            db, request, current_user,
            route_path="/v1/tickets/{ticket_id}", status_code=403, error_code="forbidden",
        )
        raise HTTPException(status_code=403, detail="Forbidden")

    await _log_outcome(
        db, request, current_user,
        route_path="/v1/tickets/{ticket_id}", status_code=200,
    )
    _set_rate_headers(response, request)
    return ticket


@router.get("/knowledge/documents")
async def external_list_knowledge_documents(
    request: Request,
    response: Response,
    db: AsyncSession = Depends(get_db),
    current_user: dict = Depends(_api_key_user),
):
    if "knowledge:read" not in (current_user.get("scopes") or []):
        await _log_outcome(
            db, request, current_user,
            route_path="/v1/knowledge/documents", status_code=403, error_code="missing_scope",
        )
        raise HTTPException(status_code=403, detail="knowledge:read scope required")

    org_id = current_user["organization_id"]
    rows = (
        await db.execute(
            select(KnowledgeDocumentORM)
            .where(KnowledgeDocumentORM.organization_id == org_id)
            .order_by(KnowledgeDocumentORM.created_at.desc())
        )
    ).scalars().all()

    await _log_outcome(
        db, request, current_user,
        route_path="/v1/knowledge/documents", status_code=200,
    )
    _set_rate_headers(response, request)
    return [
        {
            "id": d.id,
            "title": d.title,
            "content_type": d.content_type,
            "status": d.status,
            "source_id": d.source_id,
            "created_at": d.created_at,
            "updated_at": d.updated_at,
        }
        for d in rows
    ]


@router.post("/knowledge/search")
async def external_search_knowledge(
    body: ExternalKnowledgeSearchRequest,
    request: Request,
    response: Response,
    db: AsyncSession = Depends(get_db),
    current_user: dict = Depends(_api_key_user),
):
    if "knowledge:read" not in (current_user.get("scopes") or []):
        await _log_outcome(
            db, request, current_user,
            route_path="/v1/knowledge/search", status_code=403, error_code="missing_scope",
        )
        raise HTTPException(status_code=403, detail="knowledge:read scope required")

    org_id = current_user["organization_id"]
    results = await rag_service.search_knowledge(
        body.query,
        top_k=body.top_k,
        organization_id=org_id,
    )
    await _log_outcome(
        db, request, current_user,
        route_path="/v1/knowledge/search", status_code=200,
    )
    _set_rate_headers(response, request)
    return {"query": body.query, "results": results}
