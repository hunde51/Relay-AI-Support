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
from datetime import datetime

from typing import Optional

from typing import Literal

from fastapi import APIRouter, Depends, Header, HTTPException, Query, Request, Response
from pydantic import BaseModel, Field
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.api_key_rate_limit import get_api_key_rate_limiter
from app.core import knowledge_policy as kp
from app.core.api_scopes import APIKeyScope
from app.core.errors import api_error
from app.core import ticket_policy as tp
from app.core import customer_policy as cp
from app.core.customer_policy import CustomerRuleError
from app.core.ticket_policy import Actor, TicketRuleError
from app.db.database import get_db
from app.models.knowledge import KnowledgeDocumentORM, KnowledgeSourceORM
from app.models.org import OrganizationORM
from app.models.ticket import TicketCategory, TicketPriority
from app.schemas.customer import CustomerRef, CustomerUpdate, ExternalCustomerCreate
from app.schemas.ticket import MessageCreate, TicketCreate, TicketResponse, TicketText, TicketTitle
from app.services import customer_service, rag_service, ticket_service
from app.services.ai_run_service import start_automatic
from app.services.api_key_service import key_rate_limit, verify_api_key
from app.services.billing_service import get_org_rate_limit
from app.services.request_log_service import record_api_request
from app.services import usage_service
from app.core.usage_policy import UsageRuleError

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
    req_id = getattr(request.state, "request_id", None) or uuid.uuid4().hex
    # Doc 16: one log row per request; the middleware logs only requests not marked here.
    request.state.v1_logged = True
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
        quota_period=getattr(request.state, "v1_quota_period", None),
        admitted_at=getattr(request.state, "v1_admitted_at", None),
    )


async def _api_key_user(request: Request, db: AsyncSession = Depends(get_db)) -> dict:
    """Authenticate X-API-Key, check the organization, apply both rate limits."""
    request.state.v1_started_at = time.monotonic()
    if not getattr(request.state, "request_id", None):
        request.state.request_id = uuid.uuid4().hex

    raw_key = request.headers.get("x-api-key")
    if not raw_key:
        raise HTTPException(status_code=401, detail="X-API-Key required")
    key = await verify_api_key(db, raw_key.strip())
    if not key:
        raise HTTPException(status_code=401, detail=INVALID_KEY_DETAIL)

    org = await db.get(OrganizationORM, key.organization_id)
    if not org or getattr(org, "status", "active") != "active":
        # Doc 20: suspended, closing and closed companies; keys are kept (not revoked).
        raise HTTPException(status_code=403, detail={
            "code": "organization_suspended", "message": "Account suspended. Contact support.",
            "request_id": getattr(request.state, "request_id", None),
        })

    principal = {
        "auth_method": "api_key",
        "organization_id": key.organization_id,
        "scopes": list(key.scopes or []),
        "key_id": key.id,
        "environment": key.environment,
        "role": "api_key",
    }
    request.state.current_user = principal
    request.state.v1_principal = principal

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
    # Doc 19: the monthly quota of billable requests (production keys only) is reserved here,
    # atomically; the request log releases it if the request ends non-billable (5xx, 429).
    try:
        request.state.v1_admitted_at = usage_service.up.utc_now()
        request.state.v1_quota_period = await usage_service.reserve_api_request(
            db, key.organization_id, key.environment, now=request.state.v1_admitted_at,
        )
    except UsageRuleError as exc:
        await _log_outcome(db, request, principal, status_code=429, error_code=exc.code)
        raise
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
    # Optional link to a customer (doc 15): an existing ``customer_id`` OR a ``customer``
    # object resolved/created in the key's environment. ``customer_email`` /
    # ``customer_name`` (doc 14) remain as a deprecated shorthand for ``customer``.
    customer_id: Optional[str] = Field(default=None, max_length=64)
    customer: Optional[CustomerRef] = None
    customer_email: Optional[str] = Field(default=None, max_length=320)
    customer_name: Optional[str] = Field(default=None, max_length=tp.NAME_MAX)


class ExternalMessage(BaseModel):
    """A message the customer can see. Internal notes and staff identities are never returned."""

    id: str
    ticket_id: str
    sender_type: Literal["customer", "agent", "ai", "system"]
    body: str
    created_at: datetime

    model_config = {"from_attributes": True}


class ExternalMessageCreate(BaseModel):
    """A customer's follow-up, sent by the organization's backend (doc 33 §4)."""

    body: TicketText


class ExternalMessagePage(BaseModel):
    items: list[ExternalMessage]
    total: int
    page: int
    page_size: int
    pages: int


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
        ref = data.customer
        if ref is None and data.customer_email:
            ref = CustomerRef(email=data.customer_email, name=data.customer_name or None)
        if ref is not None and data.customer_id:
            raise TicketRuleError("invalid_customer", 422,
                                  message="Give either customer_id or customer, not both.")
        customer_id = data.customer_id
        if ref is not None:
            try:
                customer, _ = await customer_service.resolve_or_create(
                    db, organization_id=current_user["organization_id"],
                    environment=current_user["environment"], email=ref.email, name=ref.name,
                    external_id=ref.external_id, source="api", fill_empty=True,
                )
            except CustomerRuleError as exc:
                if exc.code == "invalid_email":
                    raise TicketRuleError("invalid_customer", 422, message=exc.message)
                raise
            customer_id = customer.id
        ticket, replayed = await ticket_service.create_ticket_idempotent(
            db, ticket_data,
            organization_id=current_user["organization_id"],
            actor=Actor.from_principal(current_user),
            source="api",
            environment=current_user["environment"],
            customer_id=customer_id,
            idempotency_key=idempotency_key,
            hash_extra={"customer_id": data.customer_id,
                        "customer": ref.model_dump() if ref is not None else None},
        )
    except TicketRuleError as exc:
        await db.rollback()
        await _log_outcome(db, request, current_user, status_code=exc.status_code, error_code=exc.code)
        raise
    except HTTPException as exc:
        err_code = exc.detail.get("code") if isinstance(exc.detail, dict) else "http_error"
        await _log_outcome(db, request, current_user, status_code=exc.status_code, error_code=str(err_code))
        raise

    result = TicketResponse.model_validate(ticket)
    if not replayed:
        # Only if the organization turned the API channel on (doc 33); never fails the request.
        await start_automatic(db, result.id, "api_ticket")
    status_code = 200 if replayed else 201
    await _log_outcome(db, request, current_user, status_code=status_code)
    _set_rate_headers(response, request)
    if replayed:
        response.status_code = 200
        response.headers["Idempotent-Replay"] = "true"
    return result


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


@router.get("/tickets/{ticket_id}/messages", response_model=ExternalMessagePage)
async def external_list_ticket_messages(
    ticket_id: str,
    request: Request,
    response: Response,
    page: int = Query(1, ge=1),
    page_size: int = Query(cp.PAGE_SIZE_DEFAULT, ge=1, le=cp.PAGE_SIZE_MAX),
    db: AsyncSession = Depends(get_db),
    current_user: dict = Depends(require_scope(APIKeyScope.TICKETS_READ)),
):
    """The conversation as the customer sees it, oldest first: replies from people and from the AI,
    without internal notes (doc 33). The ticket's opening text is ``message`` on the ticket."""
    ticket = await ticket_service.get_ticket(
        db, ticket_id,
        organization_id=current_user["organization_id"],
        environment=current_user["environment"],
    )
    if not ticket:
        await _log_outcome(db, request, current_user, status_code=404, error_code="not_found")
        raise HTTPException(status_code=404, detail="Ticket not found")
    result = ExternalMessagePage.model_validate(
        await ticket_service.get_public_messages(db, ticket.id, page=page, page_size=page_size), from_attributes=True)
    await _log_outcome(db, request, current_user, status_code=200)
    _set_rate_headers(response, request)
    return result


@router.post("/tickets/{ticket_id}/messages", status_code=201, response_model=ExternalMessage)
async def external_add_ticket_message(
    ticket_id: str,
    data: ExternalMessageCreate,
    request: Request,
    response: Response,
    idempotency_key: Optional[str] = Header(None, alias="Idempotency-Key"),
    db: AsyncSession = Depends(get_db),
    current_user: dict = Depends(require_scope(APIKeyScope.TICKETS_WRITE)),
):
    """Adds the customer's next message to the conversation. It reopens a resolved ticket and moves a
    waiting one back to in progress (the same rules as the widget and email); a closed ticket answers
    409 ``ticket_closed``. Starts an AI run when the organization turned the API channel on.
    ``Idempotency-Key`` (24 h): a retry returns the first message (200, ``Idempotent-Replay: true``)."""
    ticket = await ticket_service.get_ticket(
        db, ticket_id,
        organization_id=current_user["organization_id"],
        environment=current_user["environment"],
    )
    if not ticket:
        await _log_outcome(db, request, current_user, status_code=404, error_code="not_found")
        raise HTTPException(status_code=404, detail="Ticket not found")
    try:
        msg, replayed = await ticket_service.add_message_idempotent(
            db, ticket.id, MessageCreate(body=data.body, is_internal=False),
            organization_id=current_user["organization_id"],
            environment=current_user["environment"],
            actor=Actor.customer(ticket.customer_id),
            idempotency_key=idempotency_key,
            api_key_id=current_user["key_id"],
        )
    except TicketRuleError as exc:
        await _log_outcome(db, request, current_user, status_code=exc.status_code, error_code=exc.code)
        raise
    result = ExternalMessage.model_validate(msg)
    if not replayed:
        await start_automatic(db, ticket.id, "api_message")
    await _log_outcome(db, request, current_user, status_code=200 if replayed else 201)
    _set_rate_headers(response, request)
    if replayed:
        response.status_code = 200
        response.headers["Idempotent-Replay"] = "true"
    return result


# ── Customers (doc 15): customers:read / customers:write, key's organization + environment ──

async def _customer_call(db: AsyncSession, request: Request, principal: dict, coro):
    """Run a customer_service call; rule errors are logged with their code, then re-raised."""
    try:
        return await coro
    except TicketRuleError as exc:  # CustomerRuleError included
        await db.rollback()
        await _log_outcome(db, request, principal, status_code=exc.status_code, error_code=exc.code)
        raise


def _v1_customer(customer_dict: dict) -> dict:
    data = dict(customer_dict)
    data.pop("organization_id", None)
    return data


@router.get("/customers")
async def external_list_customers(
    request: Request,
    response: Response,
    search: Optional[str] = Query(None, max_length=cp.SEARCH_MAX),
    external_id: Optional[str] = Query(None, max_length=cp.EXTERNAL_ID_MAX),
    status: Literal["active", "archived", "merged", "erased", "all"] = Query("active"),
    sort: Literal["created_at_desc", "created_at_asc", "name_asc"] = Query("created_at_desc"),
    page: int = Query(1, ge=1),
    page_size: int = Query(cp.PAGE_SIZE_DEFAULT, ge=1, le=cp.PAGE_SIZE_MAX),
    db: AsyncSession = Depends(get_db),
    current_user: dict = Depends(require_scope(APIKeyScope.CUSTOMERS_READ)),
):
    result = await customer_service.list_customers(
        db, current_user["organization_id"], environment=current_user["environment"], status=status,
        search=search, external_id=external_id, sort=sort, page=page, page_size=page_size,
    )
    await _log_outcome(db, request, current_user, status_code=200)
    _set_rate_headers(response, request)
    return {**result, "items": [_v1_customer(c) for c in result["items"]]}


@router.get("/customers/{customer_id}")
async def external_get_customer(
    customer_id: str,
    request: Request,
    response: Response,
    db: AsyncSession = Depends(get_db),
    current_user: dict = Depends(require_scope(APIKeyScope.CUSTOMERS_READ)),
):
    customer = await _customer_call(db, request, current_user, customer_service.get_customer(
        db, current_user["organization_id"], customer_id, environment=current_user["environment"],
    ))
    await _log_outcome(db, request, current_user, status_code=200)
    _set_rate_headers(response, request)
    return _v1_customer(await customer_service.customer_dict(db, customer))


@router.post("/customers", status_code=201)
async def external_create_customer(
    data: ExternalCustomerCreate,
    request: Request,
    response: Response,
    db: AsyncSession = Depends(get_db),
    current_user: dict = Depends(require_scope(APIKeyScope.CUSTOMERS_WRITE)),
):
    """Resolve or create: 201 when created, 200 with the existing customer otherwise.

    Existing data is not overwritten; only empty fields are filled in.
    """
    customer, created = await _customer_call(db, request, current_user, customer_service.resolve_or_create(
        db, organization_id=current_user["organization_id"], environment=current_user["environment"],
        email=data.email, name=data.name, external_id=data.external_id, company=data.company,
        metadata=data.metadata, source="api", fill_empty=True,
    ))
    await db.commit()
    status_code = 201 if created else 200
    await _log_outcome(db, request, current_user, status_code=status_code)
    _set_rate_headers(response, request)
    response.status_code = status_code
    return _v1_customer(await customer_service.customer_dict(db, customer))


@router.patch("/customers/{customer_id}")
async def external_update_customer(
    customer_id: str,
    data: CustomerUpdate,
    request: Request,
    response: Response,
    db: AsyncSession = Depends(get_db),
    current_user: dict = Depends(require_scope(APIKeyScope.CUSTOMERS_WRITE)),
):
    customer = await _customer_call(db, request, current_user, customer_service.update_customer(
        db, current_user["organization_id"], customer_id, data.changes(),
        environment=current_user["environment"],
    ))
    await _log_outcome(db, request, current_user, status_code=200)
    _set_rate_headers(response, request)
    return _v1_customer(await customer_service.customer_dict(db, customer))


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
