"""Outgoing webhooks (doc 17).

- Events: ``build_ticket_event`` / ``build_test_event`` produce payload v1 (legacy top-level
  keys kept). One event id per event, shared by every endpoint and every retry.
- Staging (doc 14 design, kept): ``stage_deliveries`` adds delivery rows inside the caller's
  transaction; ``dispatch_deliveries`` queues them after commit.
- Delivery: ``deliver_webhook`` claims a due delivery with a conditional UPDATE, re-checks the
  URL (DNS included), sends to the validated IP with the original Host/SNI, records the
  attempt and schedules the next one. At-least-once; it never raises for HTTP outcomes.
- Maintenance (every minute): stale claims, inactive organizations, expired secrets,
  retention, and re-dispatch of due deliveries (a lost Celery message only delays delivery).
"""
from __future__ import annotations

import asyncio
import calendar
import hashlib
import hmac
import json
import logging
import secrets
import time
from dataclasses import dataclass
from datetime import datetime, timedelta
from urllib.parse import urlsplit, urlunsplit

import httpx
from sqlalchemy import delete, func, select, update
from sqlalchemy.ext.asyncio import AsyncSession

from app.core import webhook_policy as wp
from app.core.config import settings
from app.core.encrypt import decrypt_webhook_secret, encrypt_webhook_secret
from app.models.base import make_id, utc_now
from app.models.webhook import WebhookDeliveryAttemptORM, WebhookDeliveryORM, WebhookEndpointORM

logger = logging.getLogger(__name__)

D = WebhookDeliveryORM
E = WebhookEndpointORM
A = WebhookDeliveryAttemptORM


def _iso(value: datetime | None) -> str | None:
    return value.isoformat() + "Z" if value is not None else None


def _body(payload: dict) -> bytes:
    return json.dumps(payload).encode()


def _excerpt(text: str | None) -> str | None:
    return text[: wp.RESPONSE_STORE_MAX] if text else None


# ── Secrets ──────────────────────────────────────────────────────────────────

def new_secret() -> str:
    return wp.SECRET_PREFIX + secrets.token_urlsafe(32)


def set_status(ep: WebhookEndpointORM, status: str) -> None:
    ep.status = status
    ep.is_active = status == wp.EP_ACTIVE


def set_secret(ep: WebhookEndpointORM, plain: str) -> None:
    ep.secret_encrypted = encrypt_webhook_secret(plain)


def rotate_secret(ep: WebhookEndpointORM, now: datetime | None = None) -> str:
    """New secret; the current one stays valid for 24 h (an older previous one is dropped)."""
    now = now or utc_now()
    plain = new_secret()
    ep.previous_secret_encrypted = ep.secret_encrypted
    ep.previous_secret_expires_at = now + timedelta(hours=wp.SECRET_OVERLAP_HOURS) if ep.secret_encrypted else None
    ep.secret_encrypted = encrypt_webhook_secret(plain)
    ep.secret_rotated_at = now
    return plain


def signing_secrets(ep: WebhookEndpointORM, now: datetime | None = None) -> list[str]:
    """Current secret first, then the previous one while its overlap lasts."""
    now = now or utc_now()
    out: list[str] = []
    if ep.secret_encrypted:
        out.append(decrypt_webhook_secret(ep.secret_encrypted))
    if ep.previous_secret_encrypted and ep.previous_secret_expires_at and ep.previous_secret_expires_at > now:
        out.append(decrypt_webhook_secret(ep.previous_secret_encrypted))
    return out


# ── Signatures ───────────────────────────────────────────────────────────────

def _hmac(secret: str, data: bytes) -> str:
    return hmac.new(secret.encode(), data, hashlib.sha256).hexdigest()


def _sign_payload(secret: str, payload_bytes: bytes) -> str:
    """Legacy (deprecated) X-RelayAI-Signature: sha256=HMAC(body)."""
    return "sha256=" + _hmac(secret, payload_bytes)


def signature_v2(signing: list[str], timestamp: int, body: bytes) -> str:
    signed = f"{timestamp}.".encode() + body
    return ",".join([f"t={timestamp}"] + [f"v1={_hmac(s, signed)}" for s in signing])


def verify_signature_v2(secret: str, header: str, body: bytes, now: int | None = None,
                        tolerance: int = wp.SIGNATURE_TOLERANCE_SECONDS) -> bool:
    """Reference receiver check (the customer docs show the same steps)."""
    parts = [p.split("=", 1) for p in header.split(",") if "=" in p]
    ts = next((v for k, v in parts if k == "t"), None)
    if ts is None or not ts.isdigit():
        return False
    if abs((now if now is not None else int(time.time())) - int(ts)) > tolerance:
        return False
    expected = _hmac(secret, f"{ts}.".encode() + body)
    return any(k == "v1" and hmac.compare_digest(v, expected) for k, v in parts)


def delivery_headers(*, delivery: WebhookDeliveryORM, attempt: int, signing: list[str], body: bytes,
                     timestamp: int) -> dict[str, str]:
    return {
        "Content-Type": "application/json",
        "User-Agent": "RelayAI-Webhooks/1",
        "X-RelayAI-Event": delivery.event_type,
        "X-RelayAI-Event-Id": delivery.event_id,
        "X-RelayAI-Delivery-Id": delivery.id,
        "X-RelayAI-Attempt": str(attempt),
        "X-RelayAI-Timestamp": str(timestamp),
        "X-RelayAI-Signature-V2": signature_v2(signing, timestamp, body),
        "X-RelayAI-Signature": _sign_payload(signing[0], body),
    }


# ── Events (payload v1) ──────────────────────────────────────────────────────

def ticket_snapshot(ticket) -> dict:
    """Ticket fields only: no message bodies, no customer name or email (doc 17 §3)."""
    return {
        "id": ticket.id,
        "title": ticket.title,
        "status": ticket.status,
        "priority": ticket.priority,
        "category": ticket.category,
        "source": ticket.source,
        "environment": ticket.environment or wp.ENV_PRODUCTION,
        "customer_id": ticket.customer_id,
        "assignee_id": ticket.assignee_id,
        "sla_due_at": _iso(ticket.sla_due_at),
        "created_at": _iso(ticket.created_at),
        "updated_at": _iso(ticket.updated_at),
        "resolved_at": _iso(ticket.resolved_at),
        "closed_at": _iso(ticket.closed_at),
    }


def build_event(event_type: str, organization_id: str, environment: str, data: dict,
                legacy: dict | None = None, now: datetime | None = None) -> dict:
    event = dict(legacy or {})
    event.update({
        "id": make_id("EVT"),
        "type": event_type,
        "api_version": wp.API_VERSION,
        "created_at": _iso(now or utc_now()),
        "organization_id": organization_id,
        "environment": environment,
        "data": data,
        "event": event_type,
    })
    return event


def build_ticket_event(event_type: str, ticket, changes: dict | None = None, extra: dict | None = None) -> dict:
    environment = ticket.environment or wp.ENV_PRODUCTION
    legacy = {"event": event_type, "ticket_id": ticket.id, "environment": environment, **(extra or {})}
    legacy.setdefault("status", ticket.status)
    data = {"ticket": ticket_snapshot(ticket), "changes": changes or {}}
    return build_event(event_type, ticket.organization_id, environment, data, legacy)


def build_proposal_event(event_type: str, p, environment: str) -> dict:
    """``ai.proposal.*`` (doc 33): ids, types and states only. The text is never included; a message
    the customer can see is read through ``GET /v1/tickets/{id}/messages`` with ``message_id``."""
    result = p.execution_result or {}
    proposal = {
        "id": p.id,
        "ticket_id": p.ticket_id,
        "ai_run_id": p.ai_run_id,
        "type": p.proposal_type,
        "status": p.approval_status,
        # A proposal from before P13 may say False here but still waits for a person (no auto_facts).
        "requires_approval": bool(p.requires_approval) or "auto_facts" not in (p.payload or {}),
        "revision": p.revision or 1,
        "parent_id": p.parent_id,               # set when a person edited an earlier proposal
        "decision_mode": p.decision_mode,       # "human" | "auto" once executed
        "message_id": result.get("message_id") if result.get("is_internal") is False else None,
        "executed_at": _iso(p.executed_at),
    }
    return build_event(event_type, p.organization_id, environment, {"proposal": proposal},
                       {"ticket_id": p.ticket_id})


async def stage_proposal_event(db: AsyncSession, event_type: str, p) -> list[str]:
    """Stage an ``ai.proposal.*`` event in the caller's transaction. Returns the ids to dispatch."""
    from app.models.ticket import TicketORM

    # The ticket decides the environment, so a test ticket can never reach a production endpoint.
    environment = (await db.execute(select(TicketORM.environment).where(TicketORM.id == p.ticket_id))).scalar_one_or_none()
    payload = build_proposal_event(event_type, p, environment or wp.ENV_PRODUCTION)
    return await stage_deliveries(db, p.organization_id, event_type, payload)


def build_test_event(ep: WebhookEndpointORM) -> dict:
    environment = wp.ENV_TEST if ep.environment == wp.ENV_TEST else wp.ENV_PRODUCTION
    data = {"endpoint_id": ep.id, "message": "Test event from RelayAI."}
    return build_event(wp.TEST_EVENT, ep.organization_id, environment, data, {"organization_id": ep.organization_id})


# ── Staging (inside the caller's transaction) ────────────────────────────────

async def get_endpoints_for_event(
    db: AsyncSession, organization_id: str, event_type: str, environment: str | None = None
) -> list[WebhookEndpointORM]:
    result = await db.execute(
        select(E).where(E.organization_id == organization_id, E.status == wp.EP_ACTIVE)
    )
    return [
        e for e in result.scalars().all()
        if event_type in (e.events or []) and (environment is None or wp.endpoint_matches(e.environment, environment))
    ]


def _new_delivery(endpoint_id: str, event_type: str, payload: dict, now: datetime, too_large: bool) -> WebhookDeliveryORM:
    return D(
        endpoint_id=endpoint_id,
        event_type=event_type,
        event_id=str(payload.get("id") or make_id("EVT")),
        payload=payload,
        status=wp.D_FAILED if too_large else wp.D_PENDING,
        attempts=0,
        max_attempts=wp.MAX_ATTEMPTS,
        next_attempt_at=None if too_large else now,
        error_code="payload_too_large" if too_large else None,
        completed_at=now if too_large else None,
        created_at=now,
    )


async def stage_deliveries(
    db: AsyncSession, organization_id: str, event_type: str, payload: dict
) -> list[str]:
    """Add one delivery per matching endpoint; flush, never commit. Returns the ids to dispatch.

    Matching: endpoint active, subscribed to the event, environment equal to the event's or
    ``all``. An event over 256 KB is recorded as failed (payload_too_large) and not dispatched.
    """
    environment = payload.get("environment") or wp.ENV_PRODUCTION
    endpoints = await get_endpoints_for_event(db, organization_id, event_type, environment)
    if not endpoints:
        return []
    now = utc_now()
    too_large = len(_body(payload)) > wp.PAYLOAD_MAX_BYTES
    if too_large:
        logger.warning("webhook.payload_too_large", extra={"event_type": event_type, "event_id": payload.get("id")})
    rows = [_new_delivery(ep.id, event_type, payload, now, too_large) for ep in endpoints]
    db.add_all(rows)
    await db.flush()
    return [] if too_large else [r.id for r in rows]


async def stage_test_delivery(db: AsyncSession, ep: WebhookEndpointORM) -> WebhookDeliveryORM:
    payload = build_test_event(ep)
    row = _new_delivery(ep.id, wp.TEST_EVENT, payload, utc_now(), len(_body(payload)) > wp.PAYLOAD_MAX_BYTES)
    db.add(row)
    await db.flush()
    return row


# ── Dispatch ─────────────────────────────────────────────────────────────────

def _queue(delivery_id: str, countdown: int | None = None) -> bool:
    try:
        from app.background.tasks import deliver_webhook_task

        if countdown:
            deliver_webhook_task.apply_async(args=[delivery_id], countdown=countdown)
        else:
            deliver_webhook_task.delay(delivery_id)
        return True
    except Exception:
        return False


async def dispatch_deliveries(db: AsyncSession, delivery_ids: list[str]) -> None:
    """Queue committed deliveries; best effort, never raises.

    Without Celery the delivery is sent inline only in development; elsewhere it stays
    pending and the maintenance task sends it.
    """
    for delivery_id in delivery_ids:
        if _queue(delivery_id):
            continue
        if settings.ENVIRONMENT != "development":
            logger.warning("webhook.queue_unavailable", extra={"delivery_id": delivery_id})
            continue
        logger.info("Celery unavailable; delivering webhook %s inline", delivery_id)
        try:
            await deliver_webhook(db, delivery_id)
        except Exception:
            await db.rollback()
            logger.warning("Webhook delivery %s failed to dispatch", delivery_id, exc_info=True)


# ── Sending ──────────────────────────────────────────────────────────────────

def make_client() -> httpx.AsyncClient:
    """The only HTTP client used for webhooks (tests replace it with a MockTransport client).

    No redirects, no proxies from the environment (they would defeat IP pinning)."""
    return httpx.AsyncClient(
        timeout=httpx.Timeout(wp.TOTAL_TIMEOUT, connect=wp.CONNECT_TIMEOUT),
        follow_redirects=False,
        trust_env=False,
    )


def pinned_request(target: wp.Target) -> tuple[str, str, dict]:
    """URL with the validated IP as host, the Host header, and the TLS SNI extension."""
    parts = urlsplit(target.url)
    default_port = 443 if target.scheme == "https" else 80
    suffix = "" if target.port == default_port else f":{target.port}"
    ip_host = f"[{target.ip}]" if ":" in target.ip else target.ip
    host = f"[{target.host}]" if ":" in target.host else target.host
    url = urlunsplit((target.scheme, ip_host + suffix, parts.path or "/", parts.query, ""))
    ext = {"sni_hostname": target.host} if target.scheme == "https" else {}
    return url, host + suffix, ext


async def _post(target: wp.Target, body: bytes, headers: dict) -> tuple[int, str, str | None]:
    url, host_header, ext = pinned_request(target)
    async with make_client() as client:
        async with client.stream("POST", url, content=body, headers={**headers, "Host": host_header},
                                 extensions=ext) as resp:
            buf = bytearray()
            async for chunk in resp.aiter_bytes():
                buf.extend(chunk)
                if len(buf) >= wp.RESPONSE_READ_MAX:
                    break
            excerpt = bytes(buf[: wp.RESPONSE_STORE_MAX]).decode("utf-8", errors="replace")
            return resp.status_code, excerpt, resp.headers.get("retry-after")


@dataclass
class Outcome:
    delivered: bool = False
    retryable: bool = False
    error_code: str | None = None
    response_status: int | None = None
    excerpt: str | None = None
    retry_after: int | None = None
    endpoint_fault: bool = True


async def _attempt(delivery: WebhookDeliveryORM, ep: WebhookEndpointORM, attempt: int, now: datetime) -> Outcome:
    body = _body(delivery.payload)
    if len(body) > wp.PAYLOAD_MAX_BYTES:
        return Outcome(error_code="payload_too_large", endpoint_fault=False)
    try:
        target = await wp.check_url(ep.url)
    except wp.WebhookRuleError as exc:
        reason = exc.extra.get("reason")
        if reason == "unresolvable":
            return Outcome(retryable=True, error_code="dns_error", excerpt=reason)
        return Outcome(error_code="invalid_webhook_url", excerpt=reason)
    signing = signing_secrets(ep, now)
    if not signing:
        return Outcome(error_code="endpoint_deleted", endpoint_fault=False)
    timestamp = calendar.timegm(now.timetuple())
    headers = delivery_headers(delivery=delivery, attempt=attempt, signing=signing, body=body, timestamp=timestamp)
    try:
        status, excerpt, retry_after = await asyncio.wait_for(_post(target, body, headers), timeout=wp.TOTAL_TIMEOUT)
    except (asyncio.TimeoutError, httpx.TimeoutException):
        return Outcome(retryable=True, error_code="timeout")
    except (httpx.HTTPError, OSError) as exc:
        return Outcome(retryable=True, error_code="connection_error", excerpt=type(exc).__name__)
    except Exception as exc:  # never raise for a send problem
        logger.warning("webhook.send_error", exc_info=True)
        return Outcome(retryable=True, error_code="send_error", excerpt=type(exc).__name__)
    if 200 <= status < 300:
        return Outcome(delivered=True, response_status=status, excerpt=excerpt)
    if 300 <= status < 400:
        return Outcome(error_code="redirect_not_followed", response_status=status, excerpt=excerpt)
    if wp.is_retryable_status(status):
        after = wp.parse_retry_after(retry_after) if status in (429, 503) else None
        return Outcome(retryable=True, error_code="http_error", response_status=status, excerpt=excerpt, retry_after=after)
    return Outcome(error_code="http_error", response_status=status, excerpt=excerpt)


async def cancel_open(db: AsyncSession, code: str, *, endpoint_id: str | None = None,
                      delivery_ids: list[str] | None = None, now: datetime | None = None) -> int:
    """Cancel pending/retrying deliveries (caller commits)."""
    stmt = update(D).where(D.status.in_(wp.OPEN_STATUSES))
    if endpoint_id is not None:
        stmt = stmt.where(D.endpoint_id == endpoint_id)
    if delivery_ids is not None:
        if not delivery_ids:
            return 0
        stmt = stmt.where(D.id.in_(delivery_ids))
    result = await db.execute(
        stmt.values(status=wp.D_CANCELED, error_code=code, completed_at=now or utc_now(), next_attempt_at=None)
        .execution_options(synchronize_session=False)
    )
    return result.rowcount or 0


async def deliver_webhook(db: AsyncSession, delivery_id: str, now: datetime | None = None) -> str:
    """One attempt of a due delivery. Returns delivered | retrying | failed | canceled |
    waiting | skipped | missing | stale. Never raises for HTTP outcomes."""
    from app.models.org import OrganizationORM

    now = now or utc_now()
    row = (
        await db.execute(
            select(D, E, OrganizationORM.status)
            .join(E, E.id == D.endpoint_id)
            .join(OrganizationORM, OrganizationORM.id == E.organization_id)
            .where(D.id == delivery_id)
            .execution_options(populate_existing=True)
        )
    ).first()
    if row is None:
        return "missing"
    delivery, ep, org_status = row
    if delivery.status not in wp.OPEN_STATUSES:
        return "skipped"
    if ep.status != wp.EP_ACTIVE:
        await cancel_open(db, f"endpoint_{ep.status}", delivery_ids=[delivery.id], now=now)
        await db.commit()
        return "canceled"
    if org_status != "active":
        # Suspended organization: nothing is sent; canceled after 72 h.
        if delivery.created_at <= now - timedelta(hours=wp.ORG_INACTIVE_CANCEL_HOURS):
            await cancel_open(db, "organization_inactive", delivery_ids=[delivery.id], now=now)
            await db.commit()
            return "canceled"
        await db.execute(
            update(D).where(D.id == delivery.id, D.status.in_(wp.OPEN_STATUSES))
            .values(next_attempt_at=now + timedelta(seconds=wp.ORG_INACTIVE_RECHECK_SECONDS))
            .execution_options(synchronize_session=False)
        )
        await db.commit()
        return "waiting"

    # Claim: only one worker moves a due delivery to 'delivering'.
    claimed = (
        await db.execute(
            update(D)
            .where(
                D.id == delivery.id,
                D.status.in_(wp.OPEN_STATUSES),
                (D.next_attempt_at.is_(None)) | (D.next_attempt_at <= now),
            )
            .values(status=wp.D_DELIVERING, attempts=D.attempts + 1, last_attempt_at=now)
            .returning(D.attempts, D.max_attempts)
            .execution_options(synchronize_session=False)
        )
    ).first()
    await db.commit()
    if claimed is None:
        return "skipped"
    attempt, max_attempts = claimed

    started = time.monotonic()
    outcome = await _attempt(delivery, ep, attempt, now)
    duration_ms = int((time.monotonic() - started) * 1000)
    return await _record(db, delivery.id, ep.id, attempt, max_attempts, outcome, duration_ms, now)


async def _record(db: AsyncSession, delivery_id: str, endpoint_id: str, attempt: int, max_attempts: int,
                  outcome: Outcome, duration_ms: int, now: datetime) -> str:
    delay = None
    if outcome.delivered:
        status = wp.D_DELIVERED
    elif outcome.retryable:
        delay = wp.retry_delay(attempt, max_attempts, outcome.retry_after)
        status = wp.D_RETRYING if delay is not None else wp.D_FAILED
    else:
        status = wp.D_FAILED
    finished = status != wp.D_RETRYING
    result = await db.execute(
        update(D)
        .where(D.id == delivery_id, D.status == wp.D_DELIVERING, D.attempts == attempt)
        .values(
            status=status,
            response_status=outcome.response_status,
            response_body=_excerpt(outcome.excerpt),
            error_code=outcome.error_code,
            next_attempt_at=now + timedelta(seconds=delay) if delay is not None else None,
            completed_at=now if finished else None,
        )
        .execution_options(synchronize_session=False)
    )
    if (result.rowcount or 0) != 1:
        # Maintenance already gave this claim up (stale worker): drop the late result.
        await db.rollback()
        logger.warning("webhook.stale_result_dropped", extra={"delivery_id": delivery_id, "attempt": attempt})
        return "stale"
    db.add(A(
        delivery_id=delivery_id, attempt=attempt, started_at=now, duration_ms=duration_ms,
        response_status=outcome.response_status, error_code=outcome.error_code,
        response_excerpt=_excerpt(outcome.excerpt),
    ))
    if outcome.delivered:
        await db.execute(
            update(E).where(E.id == endpoint_id)
            .values(last_delivery_at=now, last_success_at=now, consecutive_failures=0, failing_since=None)
            .execution_options(synchronize_session=False)
        )
    elif outcome.endpoint_fault:
        await db.execute(
            update(E).where(E.id == endpoint_id)
            .values(last_delivery_at=now, consecutive_failures=E.consecutive_failures + 1,
                    failing_since=func.coalesce(E.failing_since, now))
            .execution_options(synchronize_session=False)
        )
    await db.commit()
    if not outcome.delivered and outcome.endpoint_fault:
        await maybe_auto_disable(db, endpoint_id, now)
    if status == wp.D_RETRYING and delay:
        _queue(delivery_id, countdown=delay)
    return status


# ── Lifecycle helpers ────────────────────────────────────────────────────────

async def disable_endpoint(db: AsyncSession, endpoint_id: str, now: datetime, reason: str = "consecutive_failures") -> bool:
    """active → disabled; cancels open deliveries, audits and notifies (commits)."""
    from app.models.audit import NotificationORM
    from app.services.audit_service import record_audit

    result = await db.execute(
        update(E).where(E.id == endpoint_id, E.status == wp.EP_ACTIVE)
        .values(status=wp.EP_DISABLED, is_active=False, disabled_at=now)
        .execution_options(synchronize_session=False)
    )
    if (result.rowcount or 0) != 1:
        await db.rollback()
        return False
    ep = (await db.execute(select(E).where(E.id == endpoint_id).execution_options(populate_existing=True))).scalar_one()
    canceled = await cancel_open(db, "endpoint_disabled", endpoint_id=endpoint_id, now=now)
    record_audit(
        db, organization_id=ep.organization_id, actor_user_id=None, action="webhook.endpoint_disabled",
        resource_type="webhook_endpoint", resource_id=ep.id,
        metadata={"reason": reason, "consecutive_failures": ep.consecutive_failures, "deliveries_canceled": canceled},
    )
    # The notifications table has no role targeting: one organization-wide notification.
    db.add(NotificationORM(
        organization_id=ep.organization_id, user_id=None, type="webhook_endpoint_disabled",
        title="A webhook endpoint was disabled",
        body=f"{ep.url} failed {ep.consecutive_failures} times in a row since "
             f"{_iso(ep.failing_since)}. Fix it and resume it in Settings → Webhooks.",
        link="/integrations",
    ))
    await db.commit()
    logger.warning("webhook.endpoint_disabled", extra={"endpoint_id": ep.id, "organization_id": ep.organization_id})
    return True


async def maybe_auto_disable(db: AsyncSession, endpoint_id: str, now: datetime) -> bool:
    ep = (await db.execute(select(E).where(E.id == endpoint_id).execution_options(populate_existing=True))).scalar_one_or_none()
    if (
        ep is None or ep.status != wp.EP_ACTIVE
        or ep.consecutive_failures < wp.AUTO_DISABLE_MIN_FAILURES
        or ep.failing_since is None
        or ep.failing_since > now - timedelta(days=wp.AUTO_DISABLE_DAYS)
    ):
        return False
    return await disable_endpoint(db, endpoint_id, now)


async def retry_delivery(db: AsyncSession, delivery: WebhookDeliveryORM, ep: WebhookEndpointORM,
                         now: datetime | None = None) -> None:
    """Manual retry: same delivery (Event-Id, Delivery-Id), counter continues, 3 more attempts."""
    now = now or utc_now()
    if delivery.status not in (wp.D_FAILED, wp.D_CANCELED):
        raise wp.WebhookRuleError("delivery_not_retryable", 409, reason="status", status=delivery.status)
    if ep.status != wp.EP_ACTIVE:
        raise wp.WebhookRuleError("delivery_not_retryable", 409, reason=f"endpoint_{ep.status}")
    if delivery.error_code == "payload_too_large":
        raise wp.WebhookRuleError("delivery_not_retryable", 409, reason="payload_too_large")
    result = await db.execute(
        update(D).where(D.id == delivery.id, D.status.in_((wp.D_FAILED, wp.D_CANCELED)))
        .values(status=wp.D_RETRYING, next_attempt_at=now, max_attempts=D.attempts + wp.MANUAL_RETRY_ATTEMPTS,
                error_code=None, completed_at=None)
        .execution_options(synchronize_session=False)
    )
    if (result.rowcount or 0) != 1:
        raise wp.WebhookRuleError("delivery_not_retryable", 409, reason="status")


# ── Maintenance ──────────────────────────────────────────────────────────────

async def reset_stale_claims(db: AsyncSession, now: datetime) -> int:
    """A worker that died mid-attempt: give the attempt up (recorded as worker_lost)."""
    cutoff = now - timedelta(seconds=wp.STALE_DELIVERING_SECONDS)
    rows = (await db.execute(
        select(D.id, D.attempts, D.max_attempts).where(D.status == wp.D_DELIVERING, D.last_attempt_at < cutoff)
    )).all()
    reset = 0
    for delivery_id, attempts, max_attempts in rows:
        exhausted = attempts >= max_attempts
        result = await db.execute(
            update(D).where(D.id == delivery_id, D.status == wp.D_DELIVERING, D.attempts == attempts)
            .values(status=wp.D_FAILED if exhausted else wp.D_RETRYING, error_code="worker_lost",
                    next_attempt_at=None if exhausted else now, completed_at=now if exhausted else None)
            .execution_options(synchronize_session=False)
        )
        if (result.rowcount or 0) == 1:
            db.add(A(delivery_id=delivery_id, attempt=attempts, started_at=now, error_code="worker_lost"))
            reset += 1
    await db.commit()
    return reset


async def cancel_inactive_organizations(db: AsyncSession, now: datetime) -> int:
    from app.models.org import OrganizationORM

    cutoff = now - timedelta(hours=wp.ORG_INACTIVE_CANCEL_HOURS)
    ids = (await db.execute(
        select(D.id).join(E, E.id == D.endpoint_id).join(OrganizationORM, OrganizationORM.id == E.organization_id)
        .where(D.status.in_(wp.OPEN_STATUSES), OrganizationORM.status != "active", D.created_at <= cutoff)
    )).scalars().all()
    count = await cancel_open(db, "organization_inactive", delivery_ids=list(ids), now=now)
    await db.commit()
    return count


async def expire_previous_secrets(db: AsyncSession, now: datetime) -> int:
    result = await db.execute(
        update(E).where(E.previous_secret_expires_at.is_not(None), E.previous_secret_expires_at <= now)
        .values(previous_secret_encrypted=None, previous_secret_expires_at=None)
        .execution_options(synchronize_session=False)
    )
    await db.commit()
    return result.rowcount or 0


async def _delete_deliveries(db: AsyncSession, ids: list[str]) -> int:
    if not ids:
        return 0
    await db.execute(delete(A).where(A.delivery_id.in_(ids)).execution_options(synchronize_session=False))
    result = await db.execute(delete(D).where(D.id.in_(ids)).execution_options(synchronize_session=False))
    return result.rowcount or 0


async def purge_history(db: AsyncSession, now: datetime) -> dict:
    """Finished deliveries (and their attempts) older than 30 days; deleted endpoints left empty."""
    cutoff = now - timedelta(days=wp.RETENTION_DAYS)
    deleted = 0
    while True:
        ids = list((await db.execute(
            select(D.id).where(D.created_at < cutoff, D.status.in_(wp.TERMINAL_STATUSES)).limit(1000)
        )).scalars().all())
        if not ids:
            break
        deleted += await _delete_deliveries(db, ids)
        await db.commit()
    has_deliveries = select(D.id).where(D.endpoint_id == E.id).exists()
    result = await db.execute(
        delete(E).where(E.status == wp.EP_DELETED, ~has_deliveries).execution_options(synchronize_session=False)
    )
    await db.commit()
    return {"deliveries_deleted": deleted, "endpoints_deleted": result.rowcount or 0}


async def purge_closed_organizations(db: AsyncSession, now: datetime | None = None,
        organization_ids: list[str] | None = None) -> dict:
    """Organization closure (doc 13 §2.9, 30 days): delete endpoints, deliveries, attempts."""
    from app.services.audit_service import record_audit
    from app.services.knowledge_service import closed_organization_ids

    summary = {"organizations": 0, "endpoints": 0, "deliveries": 0}
    for org_id in await closed_organization_ids(db, now, organization_ids):
        ep_ids = list((await db.execute(select(E.id).where(E.organization_id == org_id))).scalars().all())
        if not ep_ids:
            continue
        d_ids = list((await db.execute(select(D.id).where(D.endpoint_id.in_(ep_ids)))).scalars().all())
        summary["deliveries"] += await _delete_deliveries(db, d_ids)
        await db.execute(delete(E).where(E.id.in_(ep_ids)).execution_options(synchronize_session=False))
        summary["endpoints"] += len(ep_ids)
        summary["organizations"] += 1
        record_audit(
            db, organization_id=org_id, actor_user_id=None, action="webhooks.organization_purged",
            resource_type="organization", resource_id=org_id,
            metadata={"endpoints": len(ep_ids), "deliveries": len(d_ids)},
        )
        await db.commit()
    return summary


async def dispatch_due(db: AsyncSession, now: datetime) -> int:
    """Re-queue due deliveries whose Celery message was lost (the claim prevents doubles).

    Without a broker the maintenance worker sends them itself."""
    cutoff = now - timedelta(seconds=wp.MAINTENANCE_DISPATCH_GRACE_SECONDS)
    ids = list((await db.execute(
        select(D.id).where(D.status.in_(wp.OPEN_STATUSES), D.next_attempt_at <= cutoff)
        .order_by(D.next_attempt_at).limit(500)
    )).scalars().all())
    for delivery_id in ids:
        if _queue(delivery_id):
            continue
        try:
            await deliver_webhook(db, delivery_id, now)
        except Exception:
            await db.rollback()
            logger.warning("webhook.maintenance_delivery_failed", extra={"delivery_id": delivery_id}, exc_info=True)
    return len(ids)


async def run_maintenance(db: AsyncSession, now: datetime | None = None) -> dict:
    now = now or utc_now()
    results: dict = {}
    for name, step in (
        ("stale_claims", reset_stale_claims),
        ("inactive_organizations", cancel_inactive_organizations),
        ("expired_secrets", expire_previous_secrets),
        ("retention", purge_history),
        ("dispatched", dispatch_due),
    ):
        try:
            results[name] = await step(db, now)
        except Exception:
            await db.rollback()
            logger.exception("webhook.maintenance.step_failed", extra={"step": name})
            results[name] = "error"
    return results
