"""External API — authenticated with X-API-Key, used by company backends.

Every request goes through ``_api_key_user`` (authentication, organization
status, two-level rate limit) and every route declares its scope with
``require_scope(...)`` — the single place scopes are checked. Every data
access is filtered by the key's organization **and** environment: a test key
never sees production tickets or knowledge and vice versa (doc 12).

The key is read from the ``X-API-Key`` header only; query parameters are
never consulted.
"""
from __future__ import annotations

import logging
import time
import uuid

from typing import Optional

from fastapi import APIRouter, Depends, Header, HTTPException, Request, Response
from pydantic import BaseModel, Field
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.api_key_rate_limit import get_api_key_rate_limiter
from app.core import knowledge_policy as kp
from app.core.api_scopes import APIKeyScope
from app.core.errors import api_error
from app.core import ticket_policy as tp
from app.core.identity import IdentityValidationError, validate_email
from app.core.ticket_policy import Actor, TicketRuleError
from app.db.database import get_db
from app.models.knowledge import KnowledgeDocumentORM, KnowledgeSourceORM
from app.models.org import OrganizationORM
from app.models.ticket import TicketCategory, TicketPriority
from app.schemas.ticket import TicketCreate, TicketResponse, TicketText, TicketTitle
from app.services import rag_service, ticket_service
from app.services.api_key_service import key_rate_limit, verify_api_key
from app.services.billing_service import get_org_rate_limit
from app.services.request_log_service import record_api_request
from app.services.widget_service import upsert_customer

logger = logging.getLogger(__name__)

router = APIRouter(prefix="/v1", tags=["external"])

INVALID_KEY_DETAIL = "Invalid, expired or revoked API key"


def _route_path(request: Request) -> str:
    route = request.scope.get("route")
    return getattr(route, "path", None) or request.url.path


async def _log_outcome(
    db: AsyncSession,
    request: Request,
    principal: dict,
    *,
    status_code: int,
    error_code: str | None = None,
    route_path: str | None = None,
) -> None:
    started = getattr(request.state, "v1_started_at", time.monotonic())
    latency_ms = int((time.monotonic() - started) * 1000)
    req_id = getattr(request.state, "request_id", None) or str(uuid.uuid4())[:8]
    await record_api_request(
        db,
        organization_id=principal["organization_id"],
        api_key_id=principal.get("key_id"),
        request_id=req_id,
        method=request.method,
        path=route_path or _route_path(request),
        status_code=status_code,
        latency_ms=latency_ms,
        error_code=error_code,
        environment=principal.get("environment"),
    )


async def _api_key_user(request: Request, db: AsyncSession = Depends(get_db)) -> dict:
    """Authenticate X-API-Key, check the organization, apply both rate limits."""
    request.state.v1_started_at = time.monotonic()
    if not getattr(request.state, "request_id", None):
        request.state.request_id = str(uuid.uuid4())[:8]

    raw_key = request.headers.get("x-api-key")
    if not raw_key:
        raise HTTPException(status_code=401, detail="X-API-Key required")
    key = await verify_api_key(db, raw_key.strip())
    if not key:
        raise HTTPException(status_code=401, detail=INVALID_KEY_DETAIL)

    org = await db.get(OrganizationORM, key.organization_id)
    if not org or getattr(org, "status", "active") != "active":
        raise HTTPException(status_code=403, detail="Account suspended. Contact support.")

    principal = {
        "auth_method": "api_key",
        "organization_id": key.organization_id,
        "scopes": list(key.scopes or []),
        "key_id": key.id,
        "environment": key.environment,
        "role": "api_key",
    }
    request.state.current_user = principal

    org_limit = await get_org_rate_limit(db, key.organization_id)
    decision = await get_api_key_rate_limiter().check(
        organization_id=key.organization_id, environment=key.environment, key_id=key.id,
        org_limit=org_limit, key_limit=key_rate_limit(key.environment),
    )
    request.state.rate_limit_limit = decision.limit
    request.state.rate_limit_remaining = decision.remaining
    if not decision.allowed:
        await _log_outcome(db, request, principal, status_code=429, error_code="rate_limit_exceeded")
        raise HTTPException(
            status_code=429,
            detail="rate_limit_exceeded",
            headers={
                "Retry-After": str(decision.retry_after),
                "X-RateLimit-Limit": str(decision.limit),
                "X-RateLimit-Remaining": "0",
                "X-RateLimit-Scope": decision.limited_by or "organization",
            },
        )
    return principal


def require_scope(scope: APIKeyScope):
    """Route dependency: authenticated key that holds ``scope`` (else 403)."""

    async def _dep(
        request: Request,
        db: AsyncSession = Depends(get_db),
        principal: dict = Depends(_api_key_user),
    ) -> dict:
        if scope.value not in principal["scopes"]:
            await _log_outcome(db, request, principal, status_code=403, error_code="missing_scope")
            raise HTTPException(status_code=403, detail=f"{scope.value} scope required")
        return principal

    _dep.required_scope = scope
    return _dep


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
    """Same limits as the portal (doc 14): enums validated → 422, never 500."""

    title: TicketTitle
    message: TicketText
    priority: TicketPriority = TicketPriority.medium
    category: TicketCategory = TicketCategory.general
    # Optional: link the ticket to a customer (created if new, email trimmed + lowercased).
    customer_email: Optional[str] = Field(default=None, max_length=320)
    customer_name: Optional[str] = Field(default=None, max_length=tp.NAME_MAX)


class ExternalKnowledgeSearchRequest(kp.KnowledgeSearchParams):
    """Shared search limits (doc 13): query 1–2000 chars after trimming, top_k 1–20 (default 5)."""


@router.post("/tickets", status_code=201, response_model=TicketResponse)
async def external_create_ticket(
    data: ExternalTicketCreate,
    request: Request,
    response: Response,
    idempotency_key: Optional[str] = Header(None, alias="Idempotency-Key"),
    db: AsyncSession = Depends(get_db),
    current_user: dict = Depends(require_scope(APIKeyScope.TICKETS_WRITE)),
):
    """Creates a ticket in the key's environment; Idempotency-Key replays for 24 h."""
    ticket_data = TicketCreate(
        title=data.title, message=data.message, priority=data.priority, category=data.category,
    )
    try:
        customer_id = None
        if data.customer_email:
            try:
                email = validate_email(data.customer_email)
            except IdentityValidationError as exc:
                raise TicketRuleError("invalid_customer", 422, message=exc.message)
            customer = await upsert_customer(
                db, current_user["organization_id"], (data.customer_name or "").strip() or email, email,
            )
            customer_id = customer.id
        ticket, replayed = await ticket_service.create_ticket_idempotent(
            db, ticket_data,
            organization_id=current_user["organization_id"],
            actor=Actor.from_principal(current_user),
            source="api",
            environment=current_user["environment"],
            customer_id=customer_id,
            idempotency_key=idempotency_key,
            hash_extra={"customer_email": (data.customer_email or "").strip().lower() or None,
                        "customer_name": data.customer_name},
        )
    except TicketRuleError as exc:
        await db.rollback()
        await _log_outcome(db, request, current_user, status_code=exc.status_code, error_code=exc.code)
        raise
    except HTTPException as exc:
        err_code = exc.detail.get("code") if isinstance(exc.detail, dict) else "http_error"
        await _log_outcome(db, request, current_user, status_code=exc.status_code, error_code=str(err_code))
        raise

    status_code = 200 if replayed else 201
    await _log_outcome(db, request, current_user, status_code=status_code)
    _set_rate_headers(response, request)
    if replayed:
        response.status_code = 200
        response.headers["Idempotent-Replay"] = "true"
    return ticket


@router.get("/tickets/{ticket_id}", response_model=TicketResponse)
async def external_get_ticket(
    ticket_id: str,
    request: Request,
    response: Response,
    db: AsyncSession = Depends(get_db),
    current_user: dict = Depends(require_scope(APIKeyScope.TICKETS_READ)),
):
    ticket = await ticket_service.get_ticket(
        db, ticket_id,
        organization_id=current_user["organization_id"],
        environment=current_user["environment"],
    )
    if not ticket:
        # Other organizations' and other environments' tickets look absent.
        await _log_outcome(db, request, current_user, status_code=404, error_code="not_found")
        raise HTTPException(status_code=404, detail="Ticket not found")

    await _log_outcome(db, request, current_user, status_code=200)
    _set_rate_headers(response, request)
    return ticket


@router.get("/knowledge/documents")
async def external_list_knowledge_documents(
    request: Request,
    response: Response,
    db: AsyncSession = Depends(get_db),
    current_user: dict = Depends(require_scope(APIKeyScope.KNOWLEDGE_READ)),
):
    rows = (
        await db.execute(
            select(KnowledgeDocumentORM)
            .where(
                KnowledgeDocumentORM.organization_id == current_user["organization_id"],
                KnowledgeDocumentORM.environment == current_user["environment"],
                KnowledgeDocumentORM.status.not_in(kp.DOC_GONE),
            )
            .order_by(KnowledgeDocumentORM.created_at.desc())
        )
    ).scalars().all()

    await _log_outcome(db, request, current_user, status_code=200)
    _set_rate_headers(response, request)
    return [
        {
            "id": d.id,
            "title": d.title,
            "content_type": d.content_type,
            "status": d.status,
            "searchable": d.status == kp.DOC_INGESTED,
            "active_version_id": d.active_version_id,
            "source_id": d.source_id,
            "environment": d.environment,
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
    current_user: dict = Depends(require_scope(APIKeyScope.KNOWLEDGE_READ)),
):
    org_id = current_user["organization_id"]
    if body.source_id:
        src = (
            await db.execute(select(KnowledgeSourceORM.id).where(
                KnowledgeSourceORM.id == body.source_id,
                KnowledgeSourceORM.organization_id == org_id,
                KnowledgeSourceORM.status != kp.SOURCE_DELETED,
            ))
        ).first()
        if not src:
            # Other organizations' sources look absent.
            await _log_outcome(db, request, current_user, status_code=404, error_code="not_found")
            raise HTTPException(status_code=404, detail="Source not found")
    try:
        results = await rag_service.search_knowledge(
            body.query,
            top_k=body.top_k,
            organization_id=org_id,
            environment=current_user["environment"],
            db=db,
            source_id=body.source_id,
        )
    except Exception:
        logger.exception("v1.knowledge_search.failed")
        await _log_outcome(db, request, current_user, status_code=503, error_code="search_unavailable")
        raise api_error(request, 503, "search_unavailable", "Search is temporarily unavailable. Please try again.")
    await _log_outcome(db, request, current_user, status_code=200)
    _set_rate_headers(response, request)
    return {"query": body.query, "results": results}
