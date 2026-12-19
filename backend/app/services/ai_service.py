from datetime import UTC, datetime, timedelta
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy import select

from app.db.models import AIRunORM, AIStepORM, AISuggestedActionORM, TicketORM
from app.ai_engine.graph import agent_graph
from app.ai_engine.state import AgentState
from app.repositories import ticket_repository
from app.db.models import OrganizationSettingsORM
from app.core import log_context
from app.core.config import settings
from app.core.metrics import ai_duplicate_deliveries_total, ai_queue_age, ai_runs_active, ai_runs_total

import logging
import time

logger = logging.getLogger(__name__)


def _utc_now():
    return datetime.now(UTC).replace(tzinfo=None)


from app.ai_engine.errors import run_error_code, safe_run_error  # noqa: E402,F401 (re-exported)


def _build_initial_state(ticket, ai_run) -> AgentState:
    return {
        # Required inputs
        "ticket_id": ticket.id,
        # The run is authoritative for the tenant (doc langgraph-all I1); the ticket was
        # loaded scoped by it in process_ai_run.
        "organization_id": ai_run.organization_id or "",
        "environment": getattr(ticket, "environment", None) or "production",
        "ai_run_id": ai_run.id,
        "run_attempt": ai_run.attempt,  # persist_ai_run completes only this attempt (doc 24)
        "db": None,  # injected per execution path
        # Ticket fields (refreshed by load_ticket_context node)
        "title": ticket.title,
        "message": ticket.message,
        "latest_customer_message": "",
        "category": ticket.category,
        "priority": ticket.priority,
        "customer_id": ticket.customer_id,
        "assignee_id": ticket.assignee_id,
        "ticket_context_loaded": False,
        # Defaults — filled by nodes
        "classified_category": ticket.category,
        "intent": "",
        "confidence": 0.5,
        "sentiment": "neutral",
        "urgency": "medium",
        "sla_risk": False,
        "knowledge_results": [],
        "has_relevant_knowledge": False,
        "repeat_issue": False,
        "recent_escalations": 0,
        "decision": "escalate",
        "decision_confidence": 0.5,
        "risk_level": "medium",
        "decision_reason": "",
        "response": "",
        "citations": [],
        "validation_valid": True,
        "validation_issues": [],
        "escalation_team": "",
        "escalation_note": "",
        "suggested_action_id": "",
        "requires_approval": True,
        "steps": [],
    }


class RunNoLongerActive(RuntimeError):
    """The run was canceled, reaped or finished by another attempt while this attempt ran."""


async def _end_run(db: AsyncSession, ai_run: AIRunORM, error: str, code: str) -> dict:
    """Fail a claimed run before the graph started and give back its reservation."""
    ai_run.status, ai_run.error, ai_run.error_code = "failed", error, code
    ai_run.completed_at, ai_run.lease_expires_at = _utc_now(), None
    await _release_reservation(db, ai_run.id)
    await db.commit()
    return {"error": error}


async def process_ai_run(db: AsyncSession, ai_run_id: str, *, allow_retry: bool = False) -> dict:
    """One attempt of a run, with its ids on every log line and its duration measured (doc 34)."""
    from app.core.metrics import ai_run_duration

    started = time.monotonic()
    with log_context.bound(run_id=ai_run_id):
        out = await _process_ai_run(db, ai_run_id, allow_retry=allow_retry)
        # Not an attempt: unknown run, duplicate message, or the organization is at its limit.
        if "attempt" in log_context.current():
            # A run that could not start returns only {"error": ...}; it is saved as failed.
            outcome = "retry" if out.get("retry_in") else out.get("status", "failed")
            ai_run_duration.labels(outcome=outcome).observe(time.monotonic() - started)
            logger.info("ai.run.finalized", extra={"status": outcome,
                                                   "duration_ms": int((time.monotonic() - started) * 1000)})
        return out


async def _process_ai_run(db: AsyncSession, ai_run_id: str, *, allow_retry: bool) -> dict:
    """Run one attempt of a queued AI run (doc 24).

    The run is claimed first (``queued → running``, compare-and-set): a duplicate broker delivery
    or a re-sent message for a run that is already running or finished does nothing.
    ``allow_retry`` (the Celery task only) puts a run that failed for a retryable reason back to
    ``queued`` while attempts remain and returns ``retry_in``; the task re-sends it.
    """
    from app.services import ai_run_service

    claimed = await ai_run_service.claim(db, ai_run_id, respect_org_cap=allow_retry)
    if claimed.run is None:
        if claimed.reason == "not_found":
            return {"error": "AI run not found"}
        current = await db.get(AIRunORM, ai_run_id, populate_existing=True)
        if claimed.reason == "org_busy":
            return ai_run_service.run_payload(current, requeue_in=ai_run_service.ORG_BUSY_RETRY_SECONDS)
        ai_duplicate_deliveries_total.inc()
        logger.info("ai.run.duplicate_delivery", extra={"status": current.status})
        return ai_run_service.run_payload(current, duplicate_delivery=True)
    ai_run = claimed.run
    attempt, trigger = ai_run.attempt, ai_run.trigger
    log_context.add(attempt=attempt, org=ai_run.organization_id, ticket_id=ai_run.ticket_id)
    waited = max(0.0, (_utc_now() - (ai_run.created_at if attempt == 1 else ai_run.available_at or ai_run.created_at))
                 .total_seconds())
    ai_queue_age.observe(waited)
    logger.info("ai.run.claimed", extra={"trigger": trigger, "queue_age_ms": int(waited * 1000)})

    # Scoped by the run's organization: a run can never load another tenant's ticket (F-03).
    ticket = await ticket_repository.get_by_id_scoped(db, ai_run.ticket_id, ai_run.organization_id or "")
    if not ticket:
        return await _end_run(db, ai_run, "Ticket not found", "ticket_unavailable")

    # Doc 20: no AI for a suspended, closing or closed company (queued runs are canceled).
    from app.models.org import OrganizationORM as _Org

    org_status = (await db.execute(select(_Org.status).where(_Org.id == ai_run.organization_id))).scalar_one_or_none()
    if org_status != "active":
        return await _end_run(db, ai_run, "organization_inactive", "org_inactive")

    # Respect organization-level AI enablement (feature flag)
    res = await db.execute(select(OrganizationSettingsORM).where(OrganizationSettingsORM.organization_id == ai_run.organization_id))
    org_settings = res.scalar_one_or_none()
    if org_settings and not org_settings.ai_enabled:
        return await _end_run(db, ai_run, "AI disabled for organization", "ai_disabled")

    from app.services.usage_service import record_ai_run as _record_ai_run
    ai_runs_active.inc()

    usage_org_id = ai_run.organization_id
    usage_environment = getattr(ticket, "environment", None) or "production"
    extra: dict = {}
    try:
        if settings.AI_WORKFLOW_VERSION == "v2":
            # Doc 29 (D15): the rebuilt workflow; it saves its outcome in one transaction.
            from app.services.ai_workflow_runner import BILLABLE, run_v2

            ai_run = await run_v2(db, ai_run, ticket)
            ai_runs_total.labels(status="success", trigger=trigger).inc()
            if ai_run.rerun_requested and ai_run.status in BILLABLE:
                await ai_run_service.enqueue_rerun(db, ai_run)
                await db.refresh(ai_run)
            return ai_run_service.run_payload(ai_run, **extra)

        initial_state = _build_initial_state(ticket, ai_run)
        initial_state["db"] = db
        await agent_graph.ainvoke(initial_state)
        # persist_ai_run node already committed; refresh to get final state
        await db.refresh(ai_run)
        ai_runs_total.labels(status="success", trigger=trigger).inc()
        # Doc 16: one ledger row per run (``ai_run:<id>``), committed here; a repeat is not counted.
        # Doc 19: a run that reserved its AI-run unit at start isn't counted again; a run that
        # didn't complete gives the unit back.
        reserved = ai_run.quota_period is not None
        if reserved and ai_run.status != "completed":
            await _release_reservation(db, ai_run.id)
            reserved = False
        if usage_org_id:
            await _record_ai_run(
                db,
                organization_id=usage_org_id,
                ai_run_id=ai_run.id,
                model=ai_run.model_name,
                prompt_tokens=ai_run.prompt_tokens or 0,
                completion_tokens=ai_run.completion_tokens or 0,
                environment=usage_environment,
                succeeded=ai_run.status == "completed",
                attempt=str(attempt),
                quota_reserved=reserved,
            )
            await db.commit()
        if ai_run.rerun_requested and ai_run.status == "completed":
            await ai_run_service.enqueue_rerun(db, ai_run)
            await db.refresh(ai_run)
    except RunNoLongerActive:
        # Canceled or reaped while running: its new state stands, nothing of this attempt is kept.
        await db.rollback()
        await db.refresh(ai_run)
        logger.info("ai.run.finalize_conflict", extra={"status": ai_run.status})
    except Exception as e:
        # Nothing this attempt flushed but did not commit is kept (doc langgraph-all F-20).
        await db.rollback()
        ai_run = await db.get(AIRunORM, ai_run_id, populate_existing=True)
        code, retryable = run_error_code(e)
        logger.warning("ai.run.failed", extra={"error_class": type(e).__name__,
                                               "error_code": code, "attempt": attempt})
        if ai_run.status != "running" or ai_run.attempt != attempt:
            return ai_run_service.run_payload(ai_run)       # canceled or reaped meanwhile
        failed_tokens = (max(0, ai_run.prompt_tokens or 0), max(0, ai_run.completion_tokens or 0))
        spent = getattr(e, "ai_usage", None)                # v2: tokens of the failed attempt
        if spent is not None:
            failed_tokens = (spent.input_tokens, spent.output_tokens)
        if allow_retry and retryable and attempt < ai_run.max_attempts:
            delay = ai_run_service.retry_delay(attempt)
            ai_run.status, ai_run.error, ai_run.error_code = "queued", safe_run_error(e), code
            ai_run.lease_expires_at, ai_run.available_at = None, _utc_now() + timedelta(seconds=delay)
            extra["retry_in"] = delay
        else:
            ai_run.status, ai_run.error, ai_run.error_code = "failed", safe_run_error(e), code
            ai_run.completed_at, ai_run.lease_expires_at = _utc_now(), None
            try:
                await _release_reservation(db, ai_run.id)
            except Exception:
                logger.exception("usage: could not release the AI-run reservation of %s", ai_run.id)
        if usage_org_id:
            try:
                # Tokens spent by a failed attempt are recorded, never billed.
                await _record_ai_run(
                    db,
                    organization_id=usage_org_id,
                    ai_run_id=ai_run.id,
                    model=ai_run.model_name or (settings.LLM_MODEL if spent is not None else None),
                    prompt_tokens=failed_tokens[0],
                    completion_tokens=failed_tokens[1],
                    environment=usage_environment,
                    succeeded=False,
                    attempt=str(attempt),
                )
            except Exception:
                logger.exception("usage: could not record failed AI run %s", ai_run.id)
        await db.commit()
        await db.refresh(ai_run)
        ai_runs_total.labels(status="failed", trigger=trigger).inc()
    finally:
        ai_runs_active.dec()

    return ai_run_service.run_payload(ai_run, **extra)


async def _release_reservation(db: AsyncSession, ai_run_id: str) -> None:
    from app.services.usage_service import release_ai_run

    await release_ai_run(db, ai_run_id)


async def run_ai_on_ticket(
    db: AsyncSession,
    ticket_id: str,
    *,
    automatic: bool = False,
    trigger: str | None = None,
    requested_by_user_id: str | None = None,
    idempotency_key: str | None = None,
) -> dict:
    """Start or join the ticket's AI run (doc 24: ``ai_run_service.enqueue``).

    Over the limit: a manual run → 402 ``ai_run_limit_exceeded``; an automatic run (widget
    tickets and follow-ups) is skipped and recorded as an ``ai_skipped`` event on the ticket —
    the ticket itself is unaffected.
    """
    from app.services import ai_run_service

    trigger = trigger or ("widget_message" if automatic else ai_run_service.MANUAL)
    return await ai_run_service.enqueue(db, ticket_id, trigger=trigger, requested_by_user_id=requested_by_user_id,
                                        idempotency_key=idempotency_key)


async def get_runs_for_ticket(db: AsyncSession, ticket_id: str, organization_id: str | None = None) -> list:
    # Doc 29: every AI query is scoped by organization when the caller knows it.
    scope = (AIRunORM.organization_id == organization_id,) if organization_id else ()
    result = await db.execute(
        select(AIRunORM)
        .where(AIRunORM.ticket_id == ticket_id, *scope)
        .order_by(AIRunORM.created_at.desc())
    )
    return result.scalars().all()


async def get_run_steps(db: AsyncSession, run_id: str, organization_id: str | None = None) -> list:
    scope = (AIStepORM.organization_id == organization_id,) if organization_id else ()
    result = await db.execute(
        select(AIStepORM)
        .where(AIStepORM.ai_run_id == run_id, *scope)
        .order_by(AIStepORM.created_at)
    )
    return result.scalars().all()


async def get_suggested_actions(db: AsyncSession, ticket_id: str, organization_id: str | None = None) -> list:
    scope = (AISuggestedActionORM.organization_id == organization_id,) if organization_id else ()
    result = await db.execute(
        select(AISuggestedActionORM)
        .where(AISuggestedActionORM.ticket_id == ticket_id, *scope)
        .order_by(AISuggestedActionORM.created_at.desc())
    )
    return result.scalars().all()


async def get_suggested_actions_for_run(db: AsyncSession, run_id: str, organization_id: str | None = None) -> list:
    scope = (AISuggestedActionORM.organization_id == organization_id,) if organization_id else ()
    result = await db.execute(
        select(AISuggestedActionORM)
        .where(AISuggestedActionORM.ai_run_id == run_id, *scope)
        .order_by(AISuggestedActionORM.created_at.desc())
    )
    return result.scalars().all()


async def _get_action_org_id(db: AsyncSession, action: AISuggestedActionORM) -> str | None:
    """The action's organization (doc 29: stored on the row; the run and ticket are fallbacks)."""
    if getattr(action, "organization_id", None):
        return action.organization_id
    if action.ai_run_id:
        r = await db.execute(select(AIRunORM).where(AIRunORM.id == action.ai_run_id))
        run = r.scalar_one_or_none()
        if run and run.organization_id:
            return run.organization_id
    t = await db.get(TicketORM, action.ticket_id)
    return t.organization_id if t else None


# Doc 30 (P8): approving, rejecting, editing and executing AI proposals moved to
# ``app.services.ai_command_service`` — the only code that applies a proposal to a ticket.
