from datetime import UTC, datetime
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy import select

from app.core.rbac import Permission, has_permission
from app.db.models import AIRunORM, AIStepORM, AISuggestedActionORM, AuditLogORM, UserORM, TicketORM
from app.ai_engine.graph import agent_graph
from app.ai_engine.state import AgentState
from app.repositories import ticket_repository
from app.repositories import ticket_repository as ticket_service_repo
from app.db.models import OrganizationSettingsORM
from app.core.config import settings
from app.core.ws_manager import manager
from app.schemas.ticket import MessageCreate
from app.services import ticket_service
from app.core.ticket_policy import Actor

import logging

logger = logging.getLogger(__name__)


def _utc_now():
    return datetime.now(UTC).replace(tzinfo=None)


_RUN_ERROR_MAX_CHARS = 500
_PROVIDER_MODULES = ("google", "langchain_google_genai")


def safe_run_error(exc: BaseException) -> str:
    """A non-empty, customer-safe ``ai_runs.error`` for a failed run (doc 21).

    Provider, timeout and connection failures get a fixed message, so raw provider text
    (quota details, request ids) is never stored. Other errors keep their own message;
    one with an empty message (``str(TimeoutError())`` is ``""``) gets its class name.
    """
    seen: set[int] = set()
    e: BaseException | None = exc
    provider_error = False
    while e is not None and id(e) not in seen:
        seen.add(id(e))
        name = type(e).__name__
        if isinstance(e, TimeoutError) or "Timeout" in name:
            return "ai_timeout: The AI provider did not respond in time."
        if isinstance(e, ConnectionError) or name in ("ConnectError", "NetworkError", "RemoteProtocolError"):
            return "ai_unavailable: The AI provider could not be reached."
        if type(e).__module__.split(".")[0] in _PROVIDER_MODULES:
            provider_error = True
            if getattr(e, "code", None) == 429:
                return "ai_rate_limited: The AI provider's quota or rate limit was reached."
        e = e.__cause__ or e.__context__
    if provider_error:
        return "ai_provider_error: The AI provider returned an error."
    message = str(exc).strip()
    if message:
        return message[:_RUN_ERROR_MAX_CHARS]
    return f"ai_run_failed: {type(exc).__name__}"


def _build_initial_state(ticket, ai_run) -> AgentState:
    return {
        # Required inputs
        "ticket_id": ticket.id,
        # The run is authoritative for the tenant (doc langgraph-all I1); the ticket was
        # loaded scoped by it in process_ai_run.
        "organization_id": ai_run.organization_id or "",
        "environment": getattr(ticket, "environment", None) or "production",
        "ai_run_id": ai_run.id,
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


async def process_ai_run(db: AsyncSession, ai_run_id: str) -> dict:
    result = await db.execute(select(AIRunORM).where(AIRunORM.id == ai_run_id))
    ai_run = result.scalar_one_or_none()
    if not ai_run:
        return {"error": "AI run not found"}

    # Scoped by the run's organization: a run can never load another tenant's ticket (F-03).
    ticket = await ticket_repository.get_by_id_scoped(db, ai_run.ticket_id, ai_run.organization_id or "")
    if not ticket:
        ai_run.status = "failed"
        ai_run.error = "Ticket not found"
        ai_run.completed_at = _utc_now()
        await _release_reservation(db, ai_run.id)
        await db.commit()
        return {"error": "Ticket not found"}

    # Doc 20: no AI for a suspended, closing or closed company (queued runs are canceled).
    if ticket.organization_id:
        from app.models.org import OrganizationORM as _Org

        org_status = (await db.execute(select(_Org.status).where(_Org.id == ticket.organization_id))).scalar_one_or_none()
        if org_status != "active":
            ai_run.status = "failed"
            ai_run.error = "organization_inactive"
            ai_run.completed_at = _utc_now()
            await _release_reservation(db, ai_run.id)
            await db.commit()
            return {"error": "organization_inactive"}

    # Respect organization-level AI enablement (feature flag)
    if ticket.organization_id:
        res = await db.execute(select(OrganizationSettingsORM).where(OrganizationSettingsORM.organization_id == ticket.organization_id))
        org_settings = res.scalar_one_or_none()
        if org_settings and not org_settings.ai_enabled:
            ai_run.status = "failed"
            ai_run.error = "AI disabled for organization"
            ai_run.completed_at = _utc_now()
            await _release_reservation(db, ai_run.id)
            await db.commit()
            return {"error": "AI disabled for organization"}

    ai_run.status = "running"
    if not ai_run.started_at:
        ai_run.started_at = _utc_now()
    await db.commit()

    from app.core.metrics import ai_runs_total, ai_runs_active
    from app.services.usage_service import record_ai_run as _record_ai_run
    ai_runs_active.inc()

    initial_state = _build_initial_state(ticket, ai_run)
    initial_state["db"] = db

    usage_org_id = ai_run.organization_id or ticket.organization_id
    usage_environment = getattr(ticket, "environment", None) or "production"
    try:
        await agent_graph.ainvoke(initial_state)
        # persist_ai_run node already committed; refresh to get final state
        await db.refresh(ai_run)
        ai_runs_total.labels(status="success").inc()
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
                attempt=ai_run.started_at.isoformat() if ai_run.started_at else None,
                quota_reserved=reserved,
            )
            await db.commit()
    except Exception as e:
        if not db.is_active:
            await db.rollback()
            await db.refresh(ai_run)
        ai_run.status = "failed"
        ai_run.error = safe_run_error(e)
        ai_run.completed_at = _utc_now()
        logger.warning("ai.run.failed", extra={"ai_run_id": ai_run.id, "error_class": type(e).__name__})
        try:
            await _release_reservation(db, ai_run.id)
        except Exception:
            logger.exception("usage: could not release the AI-run reservation of %s", ai_run.id)
        if usage_org_id:
            try:
                # Tokens spent by a failed run are recorded, never billed.
                await _record_ai_run(
                    db,
                    organization_id=usage_org_id,
                    ai_run_id=ai_run.id,
                    model=ai_run.model_name,
                    prompt_tokens=max(0, ai_run.prompt_tokens or 0),
                    completion_tokens=max(0, ai_run.completion_tokens or 0),
                    environment=usage_environment,
                    succeeded=False,
                    attempt=ai_run.started_at.isoformat() if ai_run.started_at else None,
                )
            except Exception:
                logger.exception("usage: could not record failed AI run %s", ai_run.id)
        await db.commit()
        await db.refresh(ai_run)
        ai_runs_total.labels(status="failed").inc()
    finally:
        ai_runs_active.dec()

    return {
        "run_id": ai_run.id,
        "status": ai_run.status,
        "final_decision": ai_run.final_decision,
        "confidence": ai_run.confidence,
        "risk_level": ai_run.risk_level,
        "error": ai_run.error,
    }


async def _release_reservation(db: AsyncSession, ai_run_id: str) -> None:
    from app.services.usage_service import release_ai_run

    await release_ai_run(db, ai_run_id)


async def run_ai_on_ticket(db: AsyncSession, ticket_id: str, *, automatic: bool = False) -> dict:
    """Start an AI run (doc 19: reserves one unit of ``monthly_ai_run_limit`` first).

    Over the limit: a manual run → 402 ``ai_run_limit_exceeded``; an automatic run (widget
    tickets and follow-ups) is skipped and recorded as an ``ai_skipped`` event on the ticket —
    the ticket itself is unaffected.
    """
    from app.core.billing_policy import BillingRuleError
    from app.services.usage_service import reserve_ai_run

    ticket = await ticket_repository.get_by_id(db, ticket_id)
    if not ticket:
        return {"error": "Ticket not found"}
    organization_id = ticket.organization_id
    try:
        quota_period = await reserve_ai_run(db, organization_id, getattr(ticket, "environment", None))
    except BillingRuleError as exc:
        if not automatic:
            raise
        ticket = await ticket_repository.get_by_id(db, ticket_id)
        ticket_service_repo.add_event(db, ticket, Actor.system(), "ai_skipped", None, None,
                                      {"reason": exc.code, "limit": exc.extra.get("limit")})
        await db.commit()
        logger.info("AI run skipped ticket=%s org=%s: %s", ticket_id, organization_id, exc.code)
        return {"skipped": True, "reason": exc.code, "ticket_id": ticket_id}

    ai_run = AIRunORM(
        ticket_id=ticket_id,
        organization_id=organization_id,
        status="queued" if settings.REDIS_URL else "running",
        started_at=_utc_now() if not settings.REDIS_URL else None,
        model_name="gemini-1.5-flash",
        quota_period=quota_period,
    )
    db.add(ai_run)
    await db.commit()
    await db.refresh(ai_run)

    if settings.REDIS_URL:
        from app.background.tasks import process_ai_run_task

        try:
            process_ai_run_task.delay(ai_run.id)
            return {
                "run_id": ai_run.id,
                "status": ai_run.status,
                "final_decision": ai_run.final_decision,
                "confidence": ai_run.confidence,
                "risk_level": ai_run.risk_level,
                "error": ai_run.error,
                "task_queued": True,
            }
        except Exception:
            ai_run.status = "running"
            if not ai_run.started_at:
                ai_run.started_at = _utc_now()
            await db.commit()
            return await process_ai_run(db, ai_run.id)

    return await process_ai_run(db, ai_run.id)


async def get_runs_for_ticket(db: AsyncSession, ticket_id: str) -> list:
    result = await db.execute(
        select(AIRunORM)
        .where(AIRunORM.ticket_id == ticket_id)
        .order_by(AIRunORM.created_at.desc())
    )
    return result.scalars().all()


async def get_run_steps(db: AsyncSession, run_id: str) -> list:
    result = await db.execute(
        select(AIStepORM)
        .where(AIStepORM.ai_run_id == run_id)
        .order_by(AIStepORM.created_at)
    )
    return result.scalars().all()


async def get_suggested_actions(db: AsyncSession, ticket_id: str) -> list:
    result = await db.execute(
        select(AISuggestedActionORM)
        .where(AISuggestedActionORM.ticket_id == ticket_id)
        .order_by(AISuggestedActionORM.created_at.desc())
    )
    return result.scalars().all()


async def get_suggested_actions_for_run(db: AsyncSession, run_id: str) -> list:
    result = await db.execute(
        select(AISuggestedActionORM)
        .where(AISuggestedActionORM.ai_run_id == run_id)
        .order_by(AISuggestedActionORM.created_at.desc())
    )
    return result.scalars().all()


async def _get_action_org_id(db: AsyncSession, action: AISuggestedActionORM) -> str | None:
    """Load organisation_id from the action's ai_run or ticket."""
    if action.ai_run_id:
        r = await db.execute(select(AIRunORM).where(AIRunORM.id == action.ai_run_id))
        run = r.scalar_one_or_none()
        if run and run.organization_id:
            return run.organization_id
    t = await db.get(TicketORM, action.ticket_id)
    return t.organization_id if t else None


async def approve_action(db: AsyncSession, action_id: str, actor_user_id: str | None = None) -> AISuggestedActionORM | None:
    result = await db.execute(
        select(AISuggestedActionORM).where(AISuggestedActionORM.id == action_id).with_for_update()
    )
    action = result.scalar_one_or_none()
    if not action:
        return None
    if action.approval_status != "pending":
        return None  # can only approve pending actions

    if actor_user_id:
        u = await db.execute(select(UserORM).where(UserORM.id == actor_user_id))
        user = u.scalar_one_or_none()
        if not user or not has_permission(user.role, Permission.AI_ACTIONS_APPROVE):
            return None

    action.approval_status = "approved"
    action.approved_by_user_id = actor_user_id
    action.approved_at = _utc_now()
    await db.flush()

    org_id = await _get_action_org_id(db, action)
    audit = AuditLogORM(
        organization_id=org_id,
        actor_type="user",
        actor_user_id=actor_user_id,
        action="approve",
        resource_type="ai_suggested_action",
        resource_id=action.id,
        metadata_json={
            "action_type": action.action_type,
            "ticket_id": action.ticket_id,
            "ai_run_id": action.ai_run_id,
        },
    )
    db.add(audit)
    await db.commit()
    await db.refresh(action)

    await manager.broadcast_ticket(org_id or "", {
        "event": "ai_action_approved",
        "ticket_id": action.ticket_id,
        "action_id": action.id,
        "approval_status": action.approval_status,
    })
    return action


async def reject_action(db: AsyncSession, action_id: str, actor_user_id: str | None = None) -> AISuggestedActionORM | None:
    result = await db.execute(
        select(AISuggestedActionORM).where(AISuggestedActionORM.id == action_id).with_for_update()
    )
    action = result.scalar_one_or_none()
    if not action:
        return None
    if action.approval_status != "pending":
        return None  # can only reject pending actions

    if actor_user_id:
        u = await db.execute(select(UserORM).where(UserORM.id == actor_user_id))
        user = u.scalar_one_or_none()
        if not user or not has_permission(user.role, Permission.AI_ACTIONS_APPROVE):
            return None

    action.approval_status = "rejected"
    action.rejected_by_user_id = actor_user_id
    action.rejected_at = _utc_now()
    await db.flush()

    org_id = await _get_action_org_id(db, action)
    audit = AuditLogORM(
        organization_id=org_id,
        actor_type="user",
        actor_user_id=actor_user_id,
        action="reject",
        resource_type="ai_suggested_action",
        resource_id=action.id,
        metadata_json={
            "action_type": action.action_type,
            "ticket_id": action.ticket_id,
            "ai_run_id": action.ai_run_id,
        },
    )
    db.add(audit)
    await db.commit()
    await db.refresh(action)

    await manager.broadcast_ticket(org_id or "", {
        "event": "ai_action_rejected",
        "ticket_id": action.ticket_id,
        "action_id": action.id,
        "approval_status": action.approval_status,
    })
    return action


async def _refuse(db: AsyncSession, error: str) -> dict:
    """Release the action's row lock and return the error."""
    await db.rollback()
    return {"error": error}


async def execute_suggested_action(db: AsyncSession, action_id: str, executor_user_id: str | None = None) -> dict:
    """Execute an AI suggested action at most once (doc langgraph-all F-26, interim until P8).

    The action row is locked and moved to ``executing`` in its own commit *before* any ticket
    change, so a concurrent request sees ``executing`` and stops. On failure the previous status
    is restored. ``approved_by_user_id`` / ``approved_at`` keep the approver; the executor is
    recorded in the audit rows (F-33).
    """
    result = await db.execute(
        select(AISuggestedActionORM).where(AISuggestedActionORM.id == action_id).with_for_update()
    )
    action = result.scalar_one_or_none()
    if not action:
        return await _refuse(db, "Action not found")

    if action.approval_status == "rejected":
        return await _refuse(db, "Action was rejected and cannot be executed")
    if action.approval_status == "executed":
        return await _refuse(db, "Action has already been executed")
    if action.approval_status == "executing":
        return await _refuse(db, "Action is already being executed")
    if action.requires_approval and action.approval_status != "approved":
        return await _refuse(db, "Action not approved")
    if action.approval_status not in ("pending", "approved"):
        return await _refuse(db, f"Action in state '{action.approval_status}' cannot be executed")

    if executor_user_id:
        u = await db.execute(select(UserORM).where(UserORM.id == executor_user_id))
        user = u.scalar_one_or_none()
        if not user or not has_permission(user.role, Permission.AI_ACTIONS_APPROVE):
            return await _refuse(db, "unauthorized")

    org_id = await _get_action_org_id(db, action)
    ticket_id = action.ticket_id
    action_type, ai_run_id, prior_status = action.action_type, action.ai_run_id, action.approval_status

    # Re-verify ticket ownership at execution time — prevents stale/corrupt
    # action records from mutating a ticket that belongs to a different org.
    if ticket_id and org_id:
        t_check = await db.get(TicketORM, ticket_id)
        if not t_check or t_check.organization_id != org_id:
            return await _refuse(db, "Ticket ownership mismatch — action cannot be executed")

    audit_meta = {"action_type": action_type, "ticket_id": ticket_id, "ai_run_id": ai_run_id}
    db.add(AuditLogORM(
        organization_id=org_id, actor_type="user", actor_user_id=executor_user_id,
        action="execute_attempt", resource_type="ai_suggested_action", resource_id=action_id,
        metadata_json=dict(audit_meta),
    ))
    # Claim: committed before any side effect, releases the row lock.
    action.approval_status = "executing"
    await db.commit()

    try:
        res = await _perform_action(db, action, executor_user_id)

        action = await db.get(AISuggestedActionORM, action_id, populate_existing=True)
        action.approval_status = "executed"
        db.add(AuditLogORM(
            organization_id=org_id, actor_type="user", actor_user_id=executor_user_id,
            action="execute", resource_type="ai_suggested_action", resource_id=action_id,
            metadata_json={**audit_meta, "result": res},
        ))
        await db.commit()

        await manager.broadcast_ticket(org_id or "", {
            "event": "ai_action_executed",
            "ticket_id": ticket_id,
            "action_id": action_id,
            "approval_status": "executed",
        })
        return res
    except Exception as e:
        await db.rollback()
        # Give the action back its previous status so it can be retried or rejected.
        action = await db.get(AISuggestedActionORM, action_id, populate_existing=True)
        if action is not None and action.approval_status == "executing":
            action.approval_status = prior_status
        db.add(AuditLogORM(
            organization_id=org_id, actor_type="user", actor_user_id=executor_user_id,
            action="execute_failed", resource_type="ai_suggested_action", resource_id=action_id,
            metadata_json={**audit_meta, "error": str(e)},
        ))
        await db.commit()
        return {"error": str(e)}


AGENT_ACTION_TO_TOOL = {
    "resolve": "resolve_ticket",
    "draft_only": "send_customer_reply",
    "ask_customer": "send_customer_reply",
}


async def _perform_action(db: AsyncSession, action: AISuggestedActionORM, executor_user_id: str | None = None) -> dict:
    """Execute the real action, then return a result dict."""
    action_type = action.action_type
    payload = action.payload or {}
    ticket_id = action.ticket_id
    # Graph-created actions keep the text in payload["response"]; actions created through the
    # tool API (doc langgraph-all F-01: now always pending) keep it in payload["arguments"].
    arguments = payload.get("arguments") or {}
    response_text = payload.get("response") or arguments.get("body") or arguments.get("draft") or ""
    citations = payload.get("citations", [])

    # Map agent decision names to tool names
    tool_name = AGENT_ACTION_TO_TOOL.get(action_type, action_type)
    # doc 14: AI-originated changes are recorded with actor "ai" and go through
    # the same ticket rules as the portal (state machine, closed tickets, …).
    actor = Actor.ai(action_id=action.id, approved_by=executor_user_id)

    # ── Resolve ticket ─────────────────────────────────────────────────────
    if tool_name == "resolve_ticket":
        ticket = await ticket_service.resolve_ticket(db, ticket_id, actor=actor)
        if not ticket:
            raise ValueError("Ticket not found")
        if response_text:
            await ticket_service.add_message(
                db, ticket_id,
                MessageCreate(body=response_text, is_internal=False),
                actor=actor,
            )
        return {"ticket_id": ticket_id, "status": "resolved", "action": "resolve"}

    # ── Send customer reply (draft_only / ask_customer) ────────────────────
    if tool_name == "send_customer_reply":
        msg = await ticket_service.add_message(
            db, ticket_id,
            MessageCreate(body=response_text, is_internal=False),
            actor=actor,
        )
        result = {"ticket_id": ticket_id, "message_id": msg.id, "is_internal": False, "action": action_type}
        if citations:
            result["citations"] = citations
        return result

    # ── Escalate ───────────────────────────────────────────────────────────
    if tool_name == "escalate":
        ticket = await ticket_service.escalate_ticket(db, ticket_id, actor=actor)
        if not ticket:
            raise ValueError("Ticket not found")
        escalation_note = payload.get("escalation_note", "")
        if escalation_note:
            await ticket_service.add_message(
                db, ticket_id,
                MessageCreate(body=escalation_note, is_internal=True),
                actor=actor,
            )
        return {"ticket_id": ticket_id, "status": "in_progress", "action": "escalate"}

    # ── add_internal_note (direct, no tool mapping) ────────────────────────
    if action_type == "add_internal_note":
        msg = await ticket_service.add_message(
            db, ticket_id,
            MessageCreate(body=response_text, is_internal=True),
            actor=actor,
        )
        return {"ticket_id": ticket_id, "message_id": msg.id, "is_internal": True, "action": "add_internal_note"}

    # ── no_action / noop ───────────────────────────────────────────────────
    if action_type in ("no_action", "noop"):
        return {"action": "no_action", "skipped": True}

    # ── Fallback: delegate to tool_service ─────────────────────────────────
    from app.services.tool_service import invoke_tool

    arguments = payload.get("arguments") or {}
    res = await invoke_tool(
        db, action.ai_run_id, ticket_id, tool_name,
        arguments=arguments,
        requester_user_id=executor_user_id,
        force_execute=True,
    )
    return {"action": action_type, "result": res}
