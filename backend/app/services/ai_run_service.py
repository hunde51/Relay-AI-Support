"""AI run lifecycle (doc 24 — LangGraph rebuild phase P2; docs/recovery/langgraph-all.md §10.3, §20).

A run moves ``queued → running → completed | failed | skipped | canceled``:

- ``enqueue``: one transaction. A trigger from a channel the organization did not turn on does
  nothing (D12, doc 33). Other automatic triggers are skipped (with an ``ai_skipped`` ticket
  event) when the organization is inactive, AI is disabled, the ticket is closed or the ticket hit
  its hourly cap. A ticket has at most one active run: a new trigger while a run is ``queued`` does
  nothing (the run will read the newest message), while ``running`` it sets ``rerun_requested``.
  Otherwise one unit of the monthly AI-run limit is reserved and a ``queued`` run is inserted.
- ``claim``: compare-and-set ``queued → running`` with ``attempt + 1`` and a lease. A duplicate
  broker delivery finds the run no longer ``queued`` and stops.
- ``run_maintenance`` (every minute): expired leases are re-queued or failed, stale queued runs are
  re-sent to the broker, old automatic runs are skipped, runs of inactive organizations stop, and
  automatic proposals that were never picked up are re-sent (P10).

The graph itself is run by ``ai_service.process_ai_run``.
"""
from __future__ import annotations

import logging
from dataclasses import dataclass
from datetime import timedelta

from sqlalchemy import delete, func, select, update
from sqlalchemy.exc import IntegrityError
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from app.core import metrics
from app.core.config import settings
from app.core.ticket_policy import Actor
from app.models.ai import AIRunORM
from app.models.base import utc_now
from app.models.ticket import TicketORM
from app.repositories import ticket_repository

logger = logging.getLogger(__name__)

MANUAL = "manual"
AUTOMATIC_TRIGGERS = ("widget_ticket", "widget_message", "api_ticket", "api_message", "email", "rerun")
TRIGGERS = (MANUAL, *AUTOMATIC_TRIGGERS)
# Trigger → ``auto_trigger_channels`` value. "rerun" continues a run that was allowed to start.
CHANNEL_OF = {"widget_ticket": "widget", "widget_message": "widget", "api_ticket": "api", "api_message": "api",
              "email": "email"}
CHANNEL_OFF = "channel_off"
# Not a trigger: ``ai_runs`` rows that only group portal tool calls (tool_service) use "tool_api"
# and start as ``skipped``.
ACTIVE_STATUSES = ("queued", "running")
IDEMPOTENCY_KEY_MAX = 255
# Seconds before a retry of a failed attempt (attempt 1 → 30 s, 2 → 60 s, …).
RETRY_BASE_SECONDS = 30
ORG_BUSY_RETRY_SECONDS = 20
MAINTENANCE_BATCH = 100


def run_payload(run: AIRunORM, **extra) -> dict:
    """The response shape of ``POST /ai/tickets/{id}/run`` (unchanged keys + extras)."""
    return {
        "run_id": run.id,
        "status": run.status,
        "final_decision": run.final_decision,
        "confidence": run.confidence,
        "risk_level": run.risk_level,
        "error": run.error,
        **extra,
    }


def retry_delay(attempt: int) -> int:
    return RETRY_BASE_SECONDS * (2 ** max(0, attempt - 1))


def dispatch(run_id: str, *, countdown: int | None = None) -> bool:
    """Hand a run to the broker (queue ``ai``). False when the broker is unreachable: the run
    stays ``queued`` and the dispatcher sends it again later."""
    from app.background.tasks import process_ai_run_task

    try:
        process_ai_run_task.apply_async(args=[run_id], countdown=countdown)
        return True
    except Exception:
        logger.warning("ai.run.dispatch_failed", extra={"run_id": run_id}, exc_info=True)
        return False


def dispatch_execution(proposal_id: str) -> bool:
    """Queue the automatic execution of a proposal (P10). False when the broker is unreachable:
    ``run_maintenance`` sends it again."""
    from app.background.tasks import execute_proposal_task

    try:
        execute_proposal_task.apply_async(args=[proposal_id])
        return True
    except Exception:
        logger.warning("ai.proposal.dispatch_failed", extra={"proposal_id": proposal_id}, exc_info=True)
        return False


async def _active_run(db: AsyncSession, ticket_id: str) -> AIRunORM | None:
    return (await db.execute(
        select(AIRunORM)
        .where(AIRunORM.ticket_id == ticket_id, AIRunORM.status.in_(ACTIVE_STATUSES))
        .order_by(AIRunORM.created_at.desc())
        .limit(1)
        .with_for_update()
    )).scalar_one_or_none()


async def _automatic_skip_reason(db: AsyncSession, ticket, trigger: str) -> str | None:
    from app.core.ai_policy import stored_policy
    from app.models.org import OrganizationORM, OrganizationSettingsORM

    org_settings = (await db.execute(
        select(OrganizationSettingsORM.ai_enabled, OrganizationSettingsORM.settings)
        .where(OrganizationSettingsORM.organization_id == ticket.organization_id)
    )).first()
    channel = CHANNEL_OF.get(trigger)
    if channel and channel not in stored_policy(org_settings.settings if org_settings else None).auto_trigger_channels:
        return CHANNEL_OFF
    org_status = (await db.execute(
        select(OrganizationORM.status).where(OrganizationORM.id == ticket.organization_id)
    )).scalar_one_or_none()
    if org_status != "active":
        return "org_inactive"
    if org_settings is not None and org_settings.ai_enabled is False:
        return "ai_disabled"
    if ticket.status == "closed":
        return "ticket_closed"
    since = utc_now() - timedelta(hours=1)
    recent = (await db.execute(
        select(func.count()).select_from(AIRunORM).where(
            AIRunORM.ticket_id == ticket.id, AIRunORM.trigger.in_(AUTOMATIC_TRIGGERS), AIRunORM.created_at >= since,
        )
    )).scalar_one()
    if recent >= settings.AI_MAX_AUTO_RUNS_PER_TICKET_PER_HOUR:
        return "ticket_rate_limited"
    if (ticket.environment or "production") != "production":
        today = (await db.execute(
            select(func.count()).select_from(AIRunORM).join(TicketORM, TicketORM.id == AIRunORM.ticket_id).where(
                AIRunORM.organization_id == ticket.organization_id, TicketORM.environment == ticket.environment,
                AIRunORM.trigger.in_(AUTOMATIC_TRIGGERS), AIRunORM.created_at >= utc_now() - timedelta(days=1),
            )
        )).scalar_one()
        if today >= settings.AI_MAX_TEST_AUTO_RUNS_PER_ORG_PER_DAY:
            return "test_runs_limited"
    return None


# Why the AI did not start on a customer's ticket or message, when the team must answer instead.
_TEAM_MUST_ANSWER = {
    CHANNEL_OFF: "AI is off for {channel} tickets",
    "ai_disabled": "AI is turned off for your company",
    "ticket_rate_limited": "the AI already answered this ticket several times this hour",
    "test_runs_limited": "today's automatic AI runs for test tickets are used up",
    "ai_run_limit_exceeded": "your company's monthly AI runs are used up",
}
_CHANNEL_NAMES = {"widget": "chat widget", "api": "API", "email": "email"}


def _snapshot(ticket) -> dict:
    """What the notice needs, read while the ticket is loaded (a rollback expires it)."""
    return {"id": ticket.id, "title": ticket.title, "organization_id": ticket.organization_id,
            "environment": ticket.environment or "production"}


async def _notify_team_must_answer(db: AsyncSession, ticket: dict, trigger: str, reason: str) -> bool:
    """Tell the team a customer waits when the AI will not answer (caller commits). False when
    the reason needs no notice (a closed ticket, a suspended company, a rerun)."""
    from app.models.ticket import TicketMessageORM
    from app.services import notification_service

    channel = CHANNEL_OF.get(trigger)
    why = _TEAM_MUST_ANSWER.get(reason)
    if channel is None or why is None:
        return False
    if trigger.endswith("_message"):
        reply = True
    elif trigger.endswith("_ticket"):
        reply = False
    else:                                                 # email: a reply has customer messages
        reply = bool((await db.execute(select(func.count()).select_from(TicketMessageORM).where(
            TicketMessageORM.ticket_id == ticket["id"], TicketMessageORM.sender_type == "customer",
        ))).scalar_one())
    why = why.format(channel=_CHANNEL_NAMES[channel])
    test = " (test)" if ticket["environment"] != "production" else ""
    notification_service.add(
        db, ticket["organization_id"], "ticket_customer_reply" if reply else "ticket_new",
        f"{'Customer replied' if reply else 'New ticket'}: {ticket['title']}",
        f"{why[0].upper()}{why[1:]}, so your team needs to answer ticket {ticket['id']}{test}.",
        link=notification_service.ticket_link(ticket["id"]),
    )
    return True


async def _record_skip(db: AsyncSession, ticket, reason: str, extra: dict | None = None,
                       trigger: str | None = None) -> dict:
    ticket_repository.add_event(db, ticket, Actor.system(), "ai_skipped", None, None, {"reason": reason, **(extra or {})})
    if trigger:
        await _notify_team_must_answer(db, _snapshot(ticket), trigger, reason)
    await db.commit()
    logger.info("ai.run.skipped", extra={"ticket_id": ticket.id, "org": ticket.organization_id, "reason": reason})
    return {"skipped": True, "reason": reason, "ticket_id": ticket.id}


async def enqueue(
    db: AsyncSession,
    ticket_id: str,
    *,
    trigger: str = MANUAL,
    requested_by_user_id: str | None = None,
    idempotency_key: str | None = None,
) -> dict:
    """Start (or join) the ticket's AI run. Callers have already checked the ticket's tenant.

    Over the AI-run limit a manual run raises 402 ``ai_run_limit_exceeded``; an automatic one is
    skipped with an ``ai_skipped`` event (doc 19, unchanged).
    """
    from app.core.billing_policy import BillingRuleError
    from app.services.usage_service import reserve_ai_run

    if trigger not in TRIGGERS:
        raise ValueError(f"unknown AI run trigger: {trigger}")
    automatic = trigger != MANUAL
    ticket = await ticket_repository.get_by_id(db, ticket_id)
    if not ticket:
        return {"error": "Ticket not found"}
    organization_id = ticket.organization_id

    if idempotency_key:
        replay = (await db.execute(select(AIRunORM).where(
            AIRunORM.organization_id == organization_id, AIRunORM.idempotency_key == idempotency_key,
        ))).scalar_one_or_none()
        if replay is not None:
            return run_payload(replay, idempotent_replay=True)

    if automatic:
        reason = await _automatic_skip_reason(db, ticket, trigger)
        if reason == CHANNEL_OFF:                             # the normal state of a channel: no ticket event
            snapshot = _snapshot(ticket)
            await db.rollback()
            if await _notify_team_must_answer(db, snapshot, trigger, reason):
                await db.commit()
            return {"skipped": True, "reason": reason, "ticket_id": ticket_id}
        if reason:
            return await _record_skip(db, ticket, reason, trigger=trigger)

    active = await _active_run(db, ticket_id)
    if active is not None:
        if active.status == "running" and not active.rerun_requested:
            active.rerun_requested = True
        await db.commit()
        logger.info("ai.run.coalesced", extra={"run_id": active.id, "org": organization_id, "ticket_id": ticket_id,
                                               "trigger": trigger})
        return run_payload(active, coalesced=True)

    try:
        quota_period = await reserve_ai_run(db, organization_id, getattr(ticket, "environment", None))
    except BillingRuleError as exc:
        if not automatic:
            raise
        ticket = await ticket_repository.get_by_id(db, ticket_id)   # reserve_ai_run rolled back
        return await _record_skip(db, ticket, exc.code, {"limit": exc.extra.get("limit")}, trigger=trigger)

    now = utc_now()
    run = AIRunORM(
        ticket_id=ticket_id,
        organization_id=organization_id,
        status="queued",
        trigger=trigger,
        requested_by_user_id=requested_by_user_id,
        idempotency_key=idempotency_key,
        model_name=settings.LLM_MODEL,          # the model actually configured (F-34)
        quota_period=quota_period,
        max_attempts=settings.AI_RUN_MAX_ATTEMPTS,
        available_at=now,
    )
    db.add(run)
    try:
        await db.commit()
    except IntegrityError:
        # A concurrent trigger created the ticket's active run first (unique index): join it.
        await db.rollback()
        active = await _active_run(db, ticket_id)
        if active is None:
            raise
        await db.commit()
        return run_payload(active, coalesced=True)
    await db.refresh(run)
    # Joins the request (request_id, from the log context) to the run.
    logger.info("ai.run.enqueued", extra={"run_id": run.id, "org": organization_id, "ticket_id": ticket_id,
                                          "trigger": trigger})

    if settings.REDIS_URL:
        # Never run inline when a broker exists: if it is down, the run stays queued and the
        # dispatcher sends it later (F-28).
        return run_payload(run, task_queued=dispatch(run.id))

    # No broker (development and tests only: production refuses to start without REDIS_URL).
    from app.services.ai_service import process_ai_run

    return await process_ai_run(db, run.id)


async def start_automatic(db: AsyncSession, ticket_id: str, trigger: str) -> dict | None:
    """``enqueue`` for a channel that already committed its ticket or message (P11). It uses its own
    session and never raises: an AI problem must not fail an API request or re-read an email."""
    try:
        async with async_sessionmaker(db.bind, expire_on_commit=False)() as own:
            return await enqueue(own, ticket_id, trigger=trigger)
    except Exception:
        logger.warning("ai.run.trigger_failed", extra={"ticket_id": ticket_id, "trigger": trigger}, exc_info=True)
        return None


@dataclass
class Claim:
    run: AIRunORM | None
    reason: str | None = None      # not_found | not_queued | org_busy


async def claim(db: AsyncSession, run_id: str, *, respect_org_cap: bool) -> Claim:
    """``queued → running`` exactly once (compare-and-set), with ``attempt + 1`` and a lease."""
    run = await db.get(AIRunORM, run_id, populate_existing=True)
    if run is None:
        return Claim(None, "not_found")
    if run.status != "queued":
        await db.rollback()
        return Claim(None, "not_queued")
    if respect_org_cap:
        busy = (await db.execute(select(func.count()).select_from(AIRunORM).where(
            AIRunORM.organization_id == run.organization_id, AIRunORM.status == "running",
        ))).scalar_one()
        if busy >= settings.AI_MAX_CONCURRENT_RUNS_PER_ORG:
            await db.rollback()
            return Claim(None, "org_busy")
    now = utc_now()
    result = await db.execute(
        update(AIRunORM)
        .where(AIRunORM.id == run_id, AIRunORM.status == "queued")
        .values(status="running", attempt=AIRunORM.attempt + 1,
                started_at=func.coalesce(AIRunORM.started_at, now),
                lease_expires_at=now + timedelta(seconds=settings.AI_RUN_LEASE_SECONDS),
                error=None, error_code=None)
        .execution_options(synchronize_session=False)
    )
    if result.rowcount != 1:
        await db.rollback()
        return Claim(None, "not_queued")
    await db.commit()
    return Claim(await db.get(AIRunORM, run_id, populate_existing=True))


async def enqueue_rerun(db: AsyncSession, run: AIRunORM) -> None:
    """A trigger arrived while ``run`` was running: start a fresh run for the ticket."""
    try:
        await enqueue(db, run.ticket_id, trigger="rerun")
    except Exception:
        logger.warning("ai.run.rerun_failed", extra={"run_id": run.id}, exc_info=True)


async def cancel(db: AsyncSession, run_id: str, *, organization_id: str, user_id: str | None) -> AIRunORM:
    """``POST /ai/runs/{id}/cancel`` (doc 30, §19.9). A queued run is canceled; a running one too,
    and its worker's finalize then finds the run no longer its own and keeps nothing. The quota
    reservation is given back (D17)."""
    from app.core.ticket_policy import TicketRuleError
    from app.services.audit_service import record_audit

    run = (await db.execute(select(AIRunORM).where(AIRunORM.id == run_id, AIRunORM.organization_id == organization_id)
                            .with_for_update())).scalar_one_or_none()
    if run is None:
        await db.rollback()
        raise TicketRuleError("ai_run_not_found", 404, message="The AI run does not exist.")
    if run.status not in ACTIVE_STATUSES:
        status = run.status
        await db.rollback()
        raise TicketRuleError("ai_run_not_active", 409, message="Only queued or running AI runs can be canceled.",
                              status=status)
    previous, now = run.status, utc_now()
    run.status, run.canceled_at, run.completed_at, run.lease_expires_at = "canceled", now, now, None
    run.error_code, run.rerun_requested = "canceled", False
    await _release(db, run.id)
    record_audit(db, organization_id=organization_id, actor_user_id=user_id, action="ai_run_cancel",
                 resource_type="ai_run", resource_id=run.id, metadata={"ticket_id": run.ticket_id, "from": previous})
    await db.commit()
    return await db.get(AIRunORM, run_id, populate_existing=True)


# ── Maintenance (every minute) ────────────────────────────────────────────────

async def _release(db: AsyncSession, run_id: str) -> None:
    from app.services.usage_service import release_ai_run

    await release_ai_run(db, run_id)


async def run_maintenance(db: AsyncSession) -> dict:
    """Recover runs that no worker will finish. Each step commits on its own."""
    from app.models.org import OrganizationORM

    now = utc_now()
    out = {"canceled_inactive": 0, "skipped_backlog": 0, "reaped_requeued": 0, "reaped_failed": 0,
           "dispatched": 0}
    to_dispatch: list[str] = []

    # 1. Organizations that are no longer active: stop their runs (doc 20).
    rows = (await db.execute(
        select(AIRunORM.id).join(OrganizationORM, OrganizationORM.id == AIRunORM.organization_id)
        .where(AIRunORM.status.in_(ACTIVE_STATUSES), OrganizationORM.status != "active")
        .limit(MAINTENANCE_BATCH)
    )).scalars().all()
    for run_id in rows:
        await _release(db, run_id)
        await db.execute(update(AIRunORM).where(AIRunORM.id == run_id, AIRunORM.status.in_(ACTIVE_STATUSES))
                         .values(status="failed", error="organization_inactive", error_code="org_inactive",
                                 completed_at=now, lease_expires_at=None)
                         .execution_options(synchronize_session=False))
        out["canceled_inactive"] += 1
    await db.commit()

    # 2. Automatic runs queued for too long: the answer would be stale (§23.3).
    cutoff = now - timedelta(seconds=settings.AI_MAX_QUEUE_AGE_SECONDS)
    stale = (await db.execute(
        select(AIRunORM).where(AIRunORM.status == "queued", AIRunORM.trigger.in_(AUTOMATIC_TRIGGERS),
                               AIRunORM.created_at < cutoff).limit(MAINTENANCE_BATCH)
    )).scalars().all()
    for run in stale:
        ticket = await ticket_repository.get_by_id(db, run.ticket_id)
        await _release(db, run.id)
        run.status, run.error_code, run.completed_at = "skipped", "queue_backlog", now
        run.error = "ai_skipped: the run waited too long in the queue."
        if ticket is not None:
            ticket_repository.add_event(db, ticket, Actor.system(), "ai_skipped", None, None,
                                        {"reason": "queue_backlog", "ai_run_id": run.id})
        out["skipped_backlog"] += 1
    await db.commit()

    # 3. Expired leases: the worker died. Re-queue while attempts remain, else fail.
    # Running runs are few (bounded by worker concurrency), so the lease is checked in Python;
    # a run without a lease (started before P2) gets one counted from started_at.
    lease = timedelta(seconds=settings.AI_RUN_LEASE_SECONDS)
    running = (await db.execute(
        select(AIRunORM).where(AIRunORM.status == "running").order_by(AIRunORM.started_at).limit(MAINTENANCE_BATCH * 5)
    )).scalars().all()
    expired = [run for run in running
               if (run.lease_expires_at or ((run.started_at or now) + lease)) < now][:MAINTENANCE_BATCH]
    for run in expired:
        if run.attempt < run.max_attempts:
            run.status, run.error_code, run.lease_expires_at, run.available_at = "queued", "lease_expired", None, now
            to_dispatch.append(run.id)
            out["reaped_requeued"] += 1
        else:
            await _release(db, run.id)
            run.status, run.error_code, run.completed_at, run.lease_expires_at = "failed", "lease_expired", now, None
            run.error = "ai_run_failed: the worker stopped and no attempts are left."
            out["reaped_failed"] += 1
    await db.commit()

    # 4. Queued runs nobody picked up (lost broker message, broker was down): send again.
    resend_before = now - timedelta(seconds=settings.AI_DISPATCH_AFTER_SECONDS)
    lost = (await db.execute(
        select(AIRunORM).where(AIRunORM.status == "queued",
                               func.coalesce(AIRunORM.available_at, AIRunORM.created_at) < resend_before)
        .limit(MAINTENANCE_BATCH)
    )).scalars().all()
    for run in lost:
        run.available_at = now
        to_dispatch.append(run.id)
    await db.commit()

    # 5. Proposals (doc 30, §19.6, §19.9): expire those past their lifetime; cancel those of
    # closed tickets and of inactive organizations. Approval and execution check the same
    # conditions themselves, so this only keeps the lists tidy.
    from app.models.ai import AISuggestedActionORM
    from app.models.ticket import TicketORM

    undecided = AISuggestedActionORM.approval_status.in_(("pending", "approved"))
    for reason, status, condition in (
        ("expired", "expired", AISuggestedActionORM.expires_at <= now),
        ("ticket_closed", "canceled", AISuggestedActionORM.ticket_id.in_(
            select(TicketORM.id).where(TicketORM.status == "closed"))),
        ("org_inactive", "canceled", AISuggestedActionORM.organization_id.in_(
            select(OrganizationORM.id).where(OrganizationORM.status != "active"))),
    ):
        ids = (await db.execute(select(AISuggestedActionORM.id).where(undecided, condition)
                                .limit(MAINTENANCE_BATCH))).scalars().all()
        if ids:
            await db.execute(update(AISuggestedActionORM).where(AISuggestedActionORM.id.in_(ids), undecided)
                             .values(approval_status=status, error_code=reason)
                             .execution_options(synchronize_session=False))
        out[f"proposals_{reason}"] = len(ids)
    await db.commit()

    # 6. Automatic proposals whose message was lost (P10). A duplicate is harmless: the first one wins.
    waiting = (await db.execute(
        select(AISuggestedActionORM.id).where(
            AISuggestedActionORM.approval_status == "pending", AISuggestedActionORM.requires_approval.is_(False),
            AISuggestedActionORM.created_at < resend_before,
        ).order_by(AISuggestedActionORM.created_at).limit(MAINTENANCE_BATCH))).scalars().all()
    out["auto_resent"] = sum(int(dispatch_execution(pid)) for pid in waiting)
    await db.commit()

    for run_id in dict.fromkeys(to_dispatch):
        out["dispatched"] += int(dispatch(run_id))
    for result in ("requeued", "failed"):
        metrics.ai_runs_reaped_total.labels(result=result).inc(out[f"reaped_{result}"])
    for reason, status in (("expired", "expired"), ("ticket_closed", "canceled"), ("org_inactive", "canceled")):
        metrics.ai_proposals_total.labels(status=status, decision_mode="none").inc(out[f"proposals_{reason}"])
    if any(out.values()):
        logger.info("ai.run.maintenance", extra={"counts": dict(out)})
    try:
        await measure_backlog(db)
    except Exception:
        await db.rollback()
        logger.warning("ai.backlog.not_measured", exc_info=True)
    return out


async def measure_backlog(db: AsyncSession) -> None:
    """What is waiting now, for the alerts (doc 34 §4). Platform-wide: never per organization."""
    from app.models.ai import AISuggestedActionORM

    now = utc_now()
    for model, where, count, oldest in (
        (AIRunORM, (AIRunORM.status == "queued",), metrics.ai_queued_runs, metrics.ai_oldest_queued_seconds),
        (AISuggestedActionORM,
         (AISuggestedActionORM.approval_status == "pending", AISuggestedActionORM.requires_approval.is_(True)),
         metrics.ai_pending_proposals, metrics.ai_oldest_pending_seconds),
    ):
        n, first = (await db.execute(select(func.count(), func.min(model.created_at)).where(*where))).one()
        count.set(n)
        oldest.set(max(0.0, (now - first).total_seconds()) if first else 0)
    await db.commit()
    metrics.ai_maintenance_last_run.set_to_current_time()


async def purge_old_steps(db: AsyncSession, *, batch: int = 1000) -> int:
    """Delete the step journal older than ``AI_STEP_RETENTION_DAYS`` (§20.7). Runs, proposals and
    usage stay; steps of unfinished runs and steps a tool call refers to are kept."""
    from app.models.ai import AIStepORM, AIToolCallORM

    if settings.AI_STEP_RETENTION_DAYS <= 0:
        return 0
    cutoff, deleted = utc_now() - timedelta(days=settings.AI_STEP_RETENTION_DAYS), 0
    while True:
        ids = (await db.execute(
            select(AIStepORM.id).join(AIRunORM, AIRunORM.id == AIStepORM.ai_run_id)
            .where(AIStepORM.created_at < cutoff, AIRunORM.status.not_in(ACTIVE_STATUSES),
                   ~select(AIToolCallORM.id).where(AIToolCallORM.step_id == AIStepORM.id).exists())
            .limit(batch))).scalars().all()
        if not ids:
            break
        await db.execute(delete(AIStepORM).where(AIStepORM.id.in_(ids)).execution_options(synchronize_session=False))
        await db.commit()
        deleted += len(ids)
    if deleted:
        logger.info("ai.steps.purged", extra={"counts": {"deleted": deleted}})
    return deleted
