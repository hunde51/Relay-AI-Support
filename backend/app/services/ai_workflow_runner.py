"""Running the v2 workflow for a claimed run, and saving its outcome (doc 29 — LangGraph rebuild
phase P7; docs/recovery/langgraph-all.md §10, §20.4 T4; D2, D3, D6, D7, D15, D17).

``run_v2`` is called by ``ai_service.process_ai_run`` when ``AI_WORKFLOW_VERSION`` is ``v2``,
after the run was claimed and the ticket, organization and AI switch were checked. The graph is
side-effect-free and holds no database session while the model is called (its ports open short
sessions of their own). ``finalize_run`` then saves everything in **one transaction**:

1. compare-and-set ``running(attempt) → completed | needs_review | no_action | skipped``: a run
   canceled, reaped or taken over meanwhile is left alone (``RunNoLongerActive``);
2. versions, tokens and a text-free outcome record on the run;
3. the proposal (``ai_suggested_actions``, D6: the v1 ``action_type`` names are kept so the
   existing approve / execute flow works until the P8 command layer) and its ``ai_responses`` row;
4. older pending proposals of the ticket become ``superseded``;
5. a proposal whose ticket changed while the run worked is saved as ``stale`` and a new run is
   requested (D7);
6. the usage ledger (D17: completed, needs_review and no_action are billable; skipped gives the
   quota reservation back);
7. one "needs review" notification for the organization, or — only when every automation rule
   passes (P10, doc 32) — nothing: the proposal is handed to ``execute_proposal_task``;
8. the ``ai.proposal.created`` webhook deliveries (P11, doc 33), unless the proposal is stale.

After the commit: that hand-over, and the portal event ``ai_run_completed`` (same shape as v1).
"""
from __future__ import annotations

import logging
import time
from datetime import timedelta

from sqlalchemy import select, update
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from app.core import metrics
from app.core.config import settings
from app.models.ai import AIResponseORM, AIRunORM, AISuggestedActionORM
from app.models.base import utc_now
from app.models.ticket import TicketMessageORM, TicketORM

logger = logging.getLogger(__name__)

# Outcome status → run status (§20.5).
RUN_STATUS = {"proposed": "completed", "handoff": "needs_review", "no_action": "no_action", "skipped": "skipped"}
BILLABLE = ("completed", "needs_review", "no_action")
# v2 proposal type → v1 action_type (kept for the portal; doc 30 executes by proposal_type).
ACTION_TYPE = {"customer_reply": "draft_only", "clarifying_question": "ask_customer",
               "internal_note": "add_internal_note", "escalation": "escalate"}
WORKFLOW_ACTION_TYPES = ("draft_only", "resolve", "ask_customer", "add_internal_note", "escalate", "no_action")
PROMPT_OF = {"customer_reply": "reply", "clarifying_question": "clarify", "internal_note": "handoff",
             "escalation": "handoff"}


def workflow_gateway(model: str, budget):
    """The model gateway of a run. Tests replace this function with a fake."""
    from app.ai_engine.workflow.llm_gateway import GeminiGateway

    return GeminiGateway(model=model, budget=budget)


def workflow_retrieval(sessions):
    """The knowledge search port of a run. Tests may replace it."""
    from app.services.ai_workflow_ports import RagRetrievalPort

    return RagRetrievalPort(sessions)


async def run_v2(db: AsyncSession, run: AIRunORM, ticket: TicketORM) -> AIRunORM:
    """Run the v2 graph for a claimed ``run`` and finalize it. Raises on failure (the caller
    retries or fails the run) with the tokens spent attached as ``exc.ai_usage``."""
    from app.ai_engine.workflow.context import WorkflowContext, default_settings
    from app.ai_engine.workflow.graph import build_workflow, run_config
    from app.ai_engine.workflow.journal import DbRunJournal
    from app.ai_engine.workflow.llm_gateway import TokenBudget
    from app.services.ai_workflow_ports import DbPolicyConfigPort, DbTicketContextPort

    run_id, org_id, ticket_id, attempt = run.id, run.organization_id, run.ticket_id, run.attempt
    environment = ticket.environment or "production"
    trigger = run.trigger if run.trigger != "tool_api" else "manual"
    # No session is held while the workflow runs: the ports open their own, short ones.
    await db.commit()
    sessions = async_sessionmaker(db.bind, expire_on_commit=False)
    wf_settings = default_settings(model=settings.LLM_MODEL)
    budget = TokenBudget(wf_settings.run_max_total_tokens)
    ctx = WorkflowContext(
        run_id=run_id, organization_id=org_id, environment=environment, attempt=attempt,
        tickets=DbTicketContextPort(sessions), policies=DbPolicyConfigPort(sessions),
        retrieval=workflow_retrieval(sessions), llm=workflow_gateway(wf_settings.model, budget),
        journal=DbRunJournal(run_id=run_id, organization_id=org_id, ticket_id=ticket_id, attempt=attempt,
                             sessions=sessions),
        settings=wf_settings, now=utc_now,
    )
    started = time.monotonic()
    try:
        out = await build_workflow().ainvoke(
            {"run_id": run_id, "organization_id": org_id, "environment": environment, "ticket_id": ticket_id,
             "trigger": trigger, "attempt": attempt},
            config=run_config(run_id), context=ctx)
    except Exception as exc:
        exc.ai_usage = budget.used                                   # recorded by the caller, never billed
        raise
    return await finalize_run(db, run_id=run_id, attempt=attempt, out=out, model=wf_settings.model,
                              duration_ms=int((time.monotonic() - started) * 1000))


def _outcome_record(outcome: dict, out: dict) -> dict:
    """The run's ``outcome`` column: codes, ids and scores only — never customer or model text."""
    plan, approval, eligibility = outcome.get("plan"), outcome.get("approval"), outcome["eligibility"]
    draft = outcome.get("draft")
    return {
        "status": outcome["status"],
        "eligibility": eligibility.reason,
        "proposal_type": plan.proposal_type if plan else None,
        "drafted_type": draft.proposal_type if draft else None,
        "generated_by": draft.generated_by if draft else None,
        "risk_level": plan.risk_level if plan else None,
        "policy_reasons": list(plan.reasons) if plan else [],
        "approval_required": approval.approval_required if approval else None,
        "approval_reasons": list(approval.reasons) if approval else [],
        "validation": list(outcome.get("validation_codes") or []),
        "evidence": outcome.get("evidence_refs") or [],
        "errors": [f"{e.node}:{e.code}" for e in out.get("errors") or []],
    }


async def _is_stale(db: AsyncSession, ticket_id: str, org_id: str, cursor: str | None,
                    seen_status: str | None) -> tuple[bool, TicketORM | None]:
    """D7 at finalize: a newer public message, or a status change, since the run read the ticket."""
    ticket = (await db.execute(select(TicketORM).where(TicketORM.id == ticket_id,
                                                       TicketORM.organization_id == org_id))).scalar_one_or_none()
    if ticket is None:
        return True, None
    newest = (await db.execute(
        select(TicketMessageORM.id).where(TicketMessageORM.ticket_id == ticket_id,
                                          TicketMessageORM.is_internal == False)  # noqa: E712
        .order_by(TicketMessageORM.created_at.desc(), TicketMessageORM.id.desc()).limit(1)
    )).scalar_one_or_none()
    return (newest != cursor) or (seen_status is not None and ticket.status != seen_status), ticket


def _payload(draft, outcome: dict) -> dict:
    refs = outcome.get("evidence_refs") or []
    cited = [r for r in refs if r.get("cited")]
    escalation = draft.proposal_type == "escalation"
    return {
        "response": draft.body,
        "citations": [r["chunk_id"] for r in cited],
        "references": [{k: r[k] for k in ("index", "chunk_id", "document_id", "version_id", "score")} for r in cited],
        "escalation_team": draft.escalation_team or "",
        "escalation_note": draft.body if escalation else "",
        "validation_issues": list(outcome.get("validation_codes") or []),
        "then_status": draft.then_status,
        "auto_facts": outcome.get("auto_facts"),
        "generated_by": draft.generated_by,
    }


def _observe_outcome(outcome: dict, proposal: AISuggestedActionORM | None) -> None:
    """Metrics and one log line for a saved outcome: codes only."""
    plan, approval = outcome.get("plan"), outcome.get("approval")
    reasons = [*(plan.reasons if plan else ()), *(approval.reasons if approval else ())]
    kind = plan.proposal_type if plan else "none"
    for reason in reasons:
        metrics.ai_policy_decisions_total.labels(proposal_type=kind, reason=reason).inc()
    for code in outcome.get("validation_codes") or []:
        metrics.ai_validation_issues_total.labels(code=code).inc()
    if proposal is not None:
        metrics.ai_proposals_total.labels(status=proposal.approval_status, decision_mode="none").inc()
    logger.info("ai.policy.decision", extra={
        "proposal_type": kind, "risk_level": plan.risk_level if plan else None, "reasons": reasons,
        "approval_required": proposal.requires_approval if proposal is not None else None,
        "policy_version": (outcome.get("versions") or {}).get("policy"),
        "proposal_id": proposal.id if proposal is not None else None})


async def finalize_run(db: AsyncSession, *, run_id: str, attempt: int, out: dict, model: str,
                       duration_ms: int) -> AIRunORM:
    from app.ai_engine.workflow.state import Usage
    from app.services.ai_command_service import auto_refusal, require_person
    from app.services.ai_run_service import dispatch_execution
    from app.services.ai_service import RunNoLongerActive
    from app.services.usage_service import record_ai_run, release_ai_run
    from app.services.webhook_service import dispatch_deliveries, stage_proposal_event

    outcome = out["outcome"]
    usage: Usage = out.get("usage") or Usage()
    status = RUN_STATUS[outcome["status"]]
    plan, approval, draft = outcome.get("plan"), outcome.get("approval"), outcome.get("draft")
    versions = outcome.get("versions") or {}
    now = utc_now()
    try:
        run = (await db.execute(select(AIRunORM).where(AIRunORM.id == run_id))).scalar_one()
        org_id, ticket_id = run.organization_id, run.ticket_id
        prompt_ids = sorted({v for k, v in versions.items() if k.startswith("prompt:")})
        claimed = await db.execute(
            update(AIRunORM)
            .where(AIRunORM.id == run_id, AIRunORM.status == "running", AIRunORM.attempt == attempt)
            .values(status=status,
                    final_decision=(plan.proposal_type if plan else "skipped"),
                    confidence=(f"{approval.confidence:.4f}" if approval else None),
                    risk_level=(plan.risk_level if plan else None),
                    completed_at=now, lease_expires_at=None, error=None, error_code=None,
                    model_name=model, prompt_tokens=usage.input_tokens, completion_tokens=usage.output_tokens,
                    thought_tokens=usage.thought_tokens, duration_ms=duration_ms,
                    graph_version=versions.get("graph"), policy_version=versions.get("policy") or None,
                    prompt_version=",".join(prompt_ids)[:255] or None,
                    context_cursor_message_id=outcome.get("context_cursor"),
                    outcome=_outcome_record(outcome, out))
            .execution_options(synchronize_session=False)
        )
        if claimed.rowcount != 1:
            raise RunNoLongerActive(run_id)

        proposal, deliveries = None, []
        if draft is not None and outcome["status"] in ("proposed", "handoff"):
            stale, ticket = await _is_stale(db, ticket_id, org_id, outcome.get("context_cursor"),
                                            outcome.get("ticket_status"))
            environment = ticket.environment if ticket is not None else "production"
            proposal = AISuggestedActionORM(
                ai_run_id=run_id, organization_id=org_id, environment=environment, ticket_id=ticket_id,
                action_type=ACTION_TYPE[draft.proposal_type], payload=_payload(draft, outcome),
                risk_level=plan.risk_level, requires_approval=approval.approval_required,
                approval_status="stale" if stale else "pending", error_code="stale_at_finalize" if stale else None,
                proposal_type=draft.proposal_type, approval_reasons=list(approval.reasons),
                context_cursor_message_id=outcome.get("context_cursor"),
                context_ticket_status=outcome.get("ticket_status"),
                expires_at=now + timedelta(hours=int(outcome.get("proposal_ttl_hours") or 72)),
                policy_version=versions.get("policy") or None,
                prompt_version=versions.get(f"prompt:{PROMPT_OF[draft.proposal_type]}")
                if draft.generated_by == "llm" else "template",
                model_name=model if draft.generated_by == "llm" else None,
            )
            db.add(proposal)
            await db.flush()
            db.add(AIResponseORM(
                ai_run_id=run_id, organization_id=org_id, ticket_id=ticket_id, body=draft.body,
                citations={"chunk_ids": proposal.payload["citations"], "references": proposal.payload["references"]},
                confidence=f"{approval.confidence:.4f}",
            ))
            await db.execute(
                update(AISuggestedActionORM)
                .where(AISuggestedActionORM.organization_id == org_id, AISuggestedActionORM.ticket_id == ticket_id,
                       AISuggestedActionORM.approval_status == "pending", AISuggestedActionORM.id != proposal.id,
                       AISuggestedActionORM.action_type.in_(WORKFLOW_ACTION_TYPES))
                .values(approval_status="superseded", superseded_by_id=proposal.id)
                .execution_options(synchronize_session=False)
            )
            if stale:
                # D7: the ticket moved on while the run worked; a fresh run reads the newest state.
                await db.execute(update(AIRunORM).where(AIRunORM.id == run_id).values(rerun_requested=True)
                                 .execution_options(synchronize_session=False))
            elif approval.approval_required:
                # One notification for the organization's reviewers (replaces v1's note on every run).
                require_person(db, proposal)
            else:
                # P10: ``requires_approval = False`` means exactly "will run on its own". Asked here
                # too, so that a later change of a switch never releases an old proposal.
                refusal = await auto_refusal(db, proposal)
                if refusal is not None:
                    require_person(db, proposal, refusal)
            if not stale:                                     # a stale proposal can never be used
                deliveries = await stage_proposal_event(db, "ai.proposal.created", proposal)

        # Usage (D17). The run reserved one unit of the monthly limit when it was queued.
        reserved = run.quota_period is not None
        environment = (proposal.environment if proposal is not None
                       else (await db.execute(select(TicketORM.environment).where(TicketORM.id == ticket_id)))
                       .scalar_one_or_none() or "production")
        if status in BILLABLE:
            await record_ai_run(db, organization_id=org_id, ai_run_id=run_id, model=model,
                                prompt_tokens=usage.input_tokens, completion_tokens=usage.output_tokens,
                                environment=environment, succeeded=True, attempt=str(attempt),
                                quota_reserved=reserved)
        else:
            if reserved:
                await release_ai_run(db, run_id)
            if usage.input_tokens or usage.output_tokens:
                await record_ai_run(db, organization_id=org_id, ai_run_id=run_id, model=model,
                                    prompt_tokens=usage.input_tokens, completion_tokens=usage.output_tokens,
                                    environment=environment, succeeded=False, attempt=str(attempt))
        await db.commit()
    except Exception:
        await db.rollback()
        raise

    _observe_outcome(outcome, proposal)
    await dispatch_deliveries(db, deliveries)
    run = await db.get(AIRunORM, run_id, populate_existing=True)
    if proposal is not None:
        await db.refresh(proposal)
        if proposal.approval_status == "pending" and not proposal.requires_approval:
            dispatch_execution(proposal.id)                   # lost if the broker is down: re-sent every minute
    try:
        from app.core.ws_manager import manager

        await manager.broadcast_ticket(org_id, {
            "event": "ai_run_completed", "ticket_id": ticket_id, "run_id": run_id, "decision": run.final_decision,
            "requires_approval": bool(proposal is not None and proposal.requires_approval),
            "suggested_action_id": proposal.id if proposal is not None else "", "status": run.status,
        })
    except Exception:
        logger.warning("ai.run.broadcast_failed", extra={"run_id": run_id}, exc_info=True)
    return run
