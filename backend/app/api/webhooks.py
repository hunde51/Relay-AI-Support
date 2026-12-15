"""Outgoing webhook endpoints and delivery history (doc 17).

Portal only (WEBHOOKS_MANAGE = admin, developer). Organization-scoped: another
organization's endpoint or delivery answers 404. Errors use {"code", "message"}.
"""
from __future__ import annotations

import math
from datetime import datetime
from typing import Literal, Optional

from fastapi import APIRouter, Depends, Query, Response
from pydantic import BaseModel
from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import AsyncSession

from app.api.auth import require_permission
from app.core import webhook_policy as wp
from app.core.rbac import Permission
from app.db.database import get_db
from app.models.base import utc_now
from app.models.org import OrganizationORM
from app.models.webhook import WebhookDeliveryAttemptORM, WebhookDeliveryORM, WebhookEndpointORM
from app.services import webhook_service as ws
from app.services.audit_service import record_audit

router = APIRouter(prefix="/webhooks", tags=["webhooks"])

Manage = Depends(require_permission(Permission.WEBHOOKS_MANAGE))


class EndpointCreate(BaseModel):
    url: str
    events: list[str]
    description: Optional[str] = None
    environment: Literal["production", "test", "all"] = "production"


class EndpointPatch(BaseModel):
    url: Optional[str] = None
    events: Optional[list[str]] = None
    description: Optional[str] = None
    environment: Optional[Literal["production", "test", "all"]] = None


def _iso(value: datetime | None) -> str | None:
    return value.isoformat() if value is not None else None


def _ep_out(ep: WebhookEndpointORM) -> dict:
    return {
        "id": ep.id,
        "url": ep.url,
        "events": ep.events,
        "is_active": ep.status == wp.EP_ACTIVE,
        "created_at": ep.created_at.isoformat(),
        "status": ep.status,
        "environment": ep.environment,
        "description": ep.description,
        "consecutive_failures": ep.consecutive_failures,
        "last_delivery_at": _iso(ep.last_delivery_at),
        "last_success_at": _iso(ep.last_success_at),
        "disabled_at": _iso(ep.disabled_at),
        "secret_rotated_at": _iso(ep.secret_rotated_at),
        "previous_secret_expires_at": _iso(ep.previous_secret_expires_at),
        "updated_at": _iso(ep.updated_at),
    }


def _delivery_out(d: WebhookDeliveryORM) -> dict:
    return {
        "id": d.id,
        "endpoint_id": d.endpoint_id,
        "event_type": d.event_type,
        "status": d.status,
        "attempts": d.attempts,
        "response_status": d.response_status,
        "created_at": d.created_at.isoformat(),
        "event_id": d.event_id,
        "max_attempts": d.max_attempts,
        "error_code": d.error_code,
        "next_attempt_at": _iso(d.next_attempt_at),
        "last_attempt_at": _iso(d.last_attempt_at),
        "completed_at": _iso(d.completed_at),
    }


async def _endpoint(db: AsyncSession, org_id: str, endpoint_id: str, *, lock: bool = False,
                    include_deleted: bool = False) -> WebhookEndpointORM:
    stmt = select(WebhookEndpointORM).where(
        WebhookEndpointORM.id == endpoint_id, WebhookEndpointORM.organization_id == org_id
    ).execution_options(populate_existing=True)
    if lock:
        stmt = stmt.with_for_update()
    ep = (await db.execute(stmt)).scalar_one_or_none()
    if ep is None or (ep.status == wp.EP_DELETED and not include_deleted):
        raise wp.WebhookRuleError("webhook_endpoint_not_found", 404)
    return ep


async def _delivery(db: AsyncSession, org_id: str, delivery_id: str) -> tuple[WebhookDeliveryORM, WebhookEndpointORM]:
    row = (await db.execute(
        select(WebhookDeliveryORM, WebhookEndpointORM)
        .join(WebhookEndpointORM, WebhookEndpointORM.id == WebhookDeliveryORM.endpoint_id)
        .where(WebhookDeliveryORM.id == delivery_id, WebhookEndpointORM.organization_id == org_id)
        .execution_options(populate_existing=True)
    )).first()
    if row is None:
        raise wp.WebhookRuleError("webhook_delivery_not_found", 404)
    return row[0], row[1]


def _audit(db, user: dict, action: str, ep: WebhookEndpointORM, **metadata) -> None:
    record_audit(
        db, organization_id=ep.organization_id, actor_user_id=user.get("user_id"), action=action,
        resource_type="webhook_endpoint", resource_id=ep.id, metadata=metadata or None,
    )


# ── Endpoints ────────────────────────────────────────────────────────────────

@router.get("/events")
async def list_event_catalog(current_user: dict = Manage):
    """The subscribable events (webhook.test is internal and not listed)."""
    return {"events": list(wp.EVENT_CATALOG), "api_version": wp.API_VERSION}


@router.get("/endpoints")
async def list_endpoints(db: AsyncSession = Depends(get_db), current_user: dict = Manage):
    result = await db.execute(
        select(WebhookEndpointORM)
        .where(
            WebhookEndpointORM.organization_id == current_user["organization_id"],
            WebhookEndpointORM.status != wp.EP_DELETED,
        )
        .order_by(WebhookEndpointORM.created_at.desc())
    )
    return [_ep_out(e) for e in result.scalars().all()]


@router.post("/endpoints", status_code=201)
async def create_endpoint(data: EndpointCreate, db: AsyncSession = Depends(get_db), current_user: dict = Manage):
    org_id = current_user["organization_id"]
    events = wp.validate_events(data.events)
    description = wp.validate_description(data.description)
    target = await wp.check_url(data.url)
    # Lock the organization row so parallel creates can't pass the limit together.
    await db.execute(select(OrganizationORM.id).where(OrganizationORM.id == org_id).with_for_update())
    count = (await db.execute(
        select(func.count()).select_from(WebhookEndpointORM).where(
            WebhookEndpointORM.organization_id == org_id, WebhookEndpointORM.status != wp.EP_DELETED,
        )
    )).scalar_one()
    if count >= wp.MAX_ENDPOINTS:
        await db.rollback()
        raise wp.WebhookRuleError("webhook_endpoint_limit_reached", 409, limit=wp.MAX_ENDPOINTS)
    secret = ws.new_secret()
    ep = WebhookEndpointORM(
        organization_id=org_id, url=target.url, events=events, description=description,
        environment=data.environment,
    )
    ws.set_status(ep, wp.EP_ACTIVE)
    ws.set_secret(ep, secret)
    db.add(ep)
    await db.flush()
    _audit(db, current_user, "webhook.endpoint_created", ep, events=events, environment=ep.environment)
    await db.commit()
    out = _ep_out(ep)
    out["secret"] = secret  # shown once
    return out


@router.get("/endpoints/{endpoint_id}")
async def get_endpoint(endpoint_id: str, db: AsyncSession = Depends(get_db), current_user: dict = Manage):
    return _ep_out(await _endpoint(db, current_user["organization_id"], endpoint_id))


@router.patch("/endpoints/{endpoint_id}")
async def update_endpoint(endpoint_id: str, data: EndpointPatch, db: AsyncSession = Depends(get_db),
                          current_user: dict = Manage):
    fields = data.model_fields_set
    changes: dict = {}
    events = wp.validate_events(data.events) if "events" in fields else None
    description = wp.validate_description(data.description) if "description" in fields else None
    target = await wp.check_url(data.url) if "url" in fields and data.url is not None else None
    if "url" in fields and data.url is None:
        raise wp.url_error("invalid")
    if "environment" in fields and data.environment is None:
        raise wp.WebhookRuleError("invalid_webhook_environment", message="environment must be production, test or all.")
    ep = await _endpoint(db, current_user["organization_id"], endpoint_id, lock=True)
    if target is not None and target.url != ep.url:
        changes["url"] = True  # the URL itself is not written to the audit log
        ep.url = target.url
    if events is not None and events != ep.events:
        changes["events"] = {"from": ep.events, "to": events}
        ep.events = events
    if "description" in fields and description != ep.description:
        changes["description"] = True
        ep.description = description
    if data.environment is not None and data.environment != ep.environment:
        changes["environment"] = {"from": ep.environment, "to": data.environment}
        ep.environment = data.environment
    if changes:
        ep.updated_at = utc_now()
        _audit(db, current_user, "webhook.endpoint_updated", ep, **changes)
    await db.commit()
    return _ep_out(ep)


@router.post("/endpoints/{endpoint_id}/pause")
async def pause_endpoint(endpoint_id: str, db: AsyncSession = Depends(get_db), current_user: dict = Manage):
    ep = await _endpoint(db, current_user["organization_id"], endpoint_id, lock=True)
    if ep.status == wp.EP_DISABLED:
        raise wp.WebhookRuleError("webhook_endpoint_not_active", 409, status=ep.status,
                                  message="A disabled endpoint can only be resumed.")
    if ep.status == wp.EP_ACTIVE:
        ws.set_status(ep, wp.EP_PAUSED)
        canceled = await ws.cancel_open(db, "endpoint_paused", endpoint_id=ep.id)
        _audit(db, current_user, "webhook.endpoint_paused", ep, deliveries_canceled=canceled)
    await db.commit()
    return _ep_out(ep)


@router.post("/endpoints/{endpoint_id}/resume")
async def resume_endpoint(endpoint_id: str, db: AsyncSession = Depends(get_db), current_user: dict = Manage):
    """paused or disabled → active; the URL is validated again."""
    ep = await _endpoint(db, current_user["organization_id"], endpoint_id, lock=True)
    if ep.status != wp.EP_ACTIVE:
        await wp.check_url(ep.url)
        before = ep.status
        ws.set_status(ep, wp.EP_ACTIVE)
        ep.consecutive_failures = 0
        ep.failing_since = None
        ep.disabled_at = None
        _audit(db, current_user, "webhook.endpoint_resumed", ep, **{"from": before})
    await db.commit()
    return _ep_out(ep)


@router.post("/endpoints/{endpoint_id}/rotate-secret")
async def rotate_endpoint_secret(endpoint_id: str, db: AsyncSession = Depends(get_db), current_user: dict = Manage):
    """New secret (returned once). The old one keeps signing for 24 h, as a second v1= value."""
    ep = await _endpoint(db, current_user["organization_id"], endpoint_id, lock=True)
    secret = ws.rotate_secret(ep)
    _audit(db, current_user, "webhook.secret_rotated", ep,
           previous_valid_until=_iso(ep.previous_secret_expires_at))
    await db.commit()
    out = _ep_out(ep)
    out["secret"] = secret
    return out


@router.delete("/endpoints/{endpoint_id}", status_code=204)
async def delete_endpoint(endpoint_id: str, db: AsyncSession = Depends(get_db), current_user: dict = Manage):
    """Soft delete: hidden, secret cleared, open deliveries canceled, history kept (retention)."""
    ep = await _endpoint(db, current_user["organization_id"], endpoint_id, lock=True, include_deleted=True)
    if ep.status != wp.EP_DELETED:
        ws.set_status(ep, wp.EP_DELETED)
        ep.deleted_at = utc_now()
        ep.secret_encrypted = None
        ep.previous_secret_encrypted = None
        ep.previous_secret_expires_at = None
        canceled = await ws.cancel_open(db, "endpoint_deleted", endpoint_id=ep.id)
        _audit(db, current_user, "webhook.endpoint_deleted", ep, deliveries_canceled=canceled)
    await db.commit()
    return Response(status_code=204)


@router.post("/endpoints/{endpoint_id}/test", status_code=202)
async def test_endpoint(endpoint_id: str, db: AsyncSession = Depends(get_db), current_user: dict = Manage):
    """Stage a webhook.test delivery and dispatch it like any other (no send in the request)."""
    ep = await _endpoint(db, current_user["organization_id"], endpoint_id)
    if ep.status != wp.EP_ACTIVE:
        raise wp.WebhookRuleError("webhook_endpoint_not_active", 409, status=ep.status)
    await wp.check_url(ep.url)
    delivery = await ws.stage_test_delivery(db, ep)
    delivery_id = delivery.id
    await db.commit()
    await ws.dispatch_deliveries(db, [delivery_id])
    status = (await db.execute(
        select(WebhookDeliveryORM.status).where(WebhookDeliveryORM.id == delivery_id)
    )).scalar_one()
    return {"delivery_id": delivery_id, "status": status}


# ── Deliveries ───────────────────────────────────────────────────────────────

@router.get("/deliveries")
async def list_deliveries(
    page: int = Query(1, ge=1),
    page_size: int = Query(25, ge=1, le=100),
    endpoint_id: Optional[str] = Query(None, max_length=64),
    status: Optional[Literal["pending", "delivering", "retrying", "delivered", "failed", "canceled"]] = None,
    event_type: Optional[str] = Query(None, max_length=64),
    created_from: Optional[datetime] = None,
    created_to: Optional[datetime] = None,
    db: AsyncSession = Depends(get_db),
    current_user: dict = Manage,
):
    """Newest first, ``{items, total, page, page_size, pages}`` (doc 17: was a plain array)."""
    conds = [WebhookEndpointORM.organization_id == current_user["organization_id"]]
    if endpoint_id:
        conds.append(WebhookDeliveryORM.endpoint_id == endpoint_id)
    if status:
        conds.append(WebhookDeliveryORM.status == status)
    if event_type:
        conds.append(WebhookDeliveryORM.event_type == event_type)
    if created_from is not None:
        conds.append(WebhookDeliveryORM.created_at >= created_from.replace(tzinfo=None))
    if created_to is not None:
        conds.append(WebhookDeliveryORM.created_at <= created_to.replace(tzinfo=None))
    base = (
        select(WebhookDeliveryORM)
        .join(WebhookEndpointORM, WebhookEndpointORM.id == WebhookDeliveryORM.endpoint_id)
        .where(*conds)
    )
    total = (await db.execute(select(func.count()).select_from(base.subquery()))).scalar_one()
    rows = (await db.execute(
        base.order_by(WebhookDeliveryORM.created_at.desc(), WebhookDeliveryORM.id.desc())
        .offset((page - 1) * page_size).limit(page_size)
    )).scalars().all()
    return {
        "items": [_delivery_out(d) for d in rows],
        "total": total,
        "page": page,
        "page_size": page_size,
        "pages": math.ceil(total / page_size) if total else 0,
    }


@router.get("/deliveries/{delivery_id}")
async def get_delivery(delivery_id: str, db: AsyncSession = Depends(get_db), current_user: dict = Manage):
    delivery, ep = await _delivery(db, current_user["organization_id"], delivery_id)
    attempts = (await db.execute(
        select(WebhookDeliveryAttemptORM)
        .where(WebhookDeliveryAttemptORM.delivery_id == delivery.id)
        .order_by(WebhookDeliveryAttemptORM.attempt)
    )).scalars().all()
    out = _delivery_out(delivery)
    out.update({
        "payload": delivery.payload,
        "response_body": delivery.response_body,
        "endpoint_status": ep.status,
        "attempt_history": [
            {
                "attempt": a.attempt,
                "started_at": _iso(a.started_at),
                "duration_ms": a.duration_ms,
                "response_status": a.response_status,
                "error_code": a.error_code,
                "response_excerpt": a.response_excerpt,
            }
            for a in attempts
        ],
    })
    return out


@router.post("/deliveries/{delivery_id}/retry", status_code=202)
async def retry_delivery(delivery_id: str, db: AsyncSession = Depends(get_db), current_user: dict = Manage):
    """Failed or canceled delivery of an active endpoint: same ids, 3 more attempts."""
    delivery, ep = await _delivery(db, current_user["organization_id"], delivery_id)
    await ws.retry_delivery(db, delivery, ep)
    record_audit(
        db, organization_id=ep.organization_id, actor_user_id=current_user.get("user_id"),
        action="webhook.delivery_retried", resource_type="webhook_delivery", resource_id=delivery.id,
        metadata={"endpoint_id": ep.id},
    )
    await db.commit()
    await ws.dispatch_deliveries(db, [delivery.id])
    delivery, _ = await _delivery(db, current_user["organization_id"], delivery_id)
    return _delivery_out(delivery)
