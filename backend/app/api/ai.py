from fastapi import APIRouter, Depends, Header, HTTPException
from pydantic import BaseModel
from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import AsyncSession

from app.api.auth import require_permission, require_portal_user
from app.core.rbac import Permission
from app.db.database import get_db
from app.db.models import (
    AIResponseORM,
    AIRunORM,
    AISuggestedActionORM,
    AIToolCallORM,
    AuditLogORM,
    TicketORM,
)
from app.services import ai_service

router = APIRouter(prefix="/ai", tags=["ai"])



async def _assert_ticket_org(db: AsyncSession, ticket_id: str, org_id: str) -> TicketORM:
    result = await db.execute(
        select(TicketORM).where(
            TicketORM.id == ticket_id,
            TicketORM.organization_id == org_id,
        )
    )
    ticket = result.scalar_one_or_none()
    if not ticket:
        raise HTTPException(status_code=404, detail="Ticket not found")
    return ticket


async def _assert_run_access(db: AsyncSession, run_id: str, current_user: dict) -> AIRunORM:
    org_id = current_user["organization_id"]
    result = await db.execute(select(AIRunORM).where(AIRunORM.id == run_id))
    run = result.scalar_one_or_none()
    if not run:
        raise HTTPException(status_code=404, detail="AI run not found")
    ticket = await db.get(TicketORM, run.ticket_id) if run.ticket_id else None
    # Fail closed: the run's tenant must be known and equal the caller's; a
    # run with neither an organization nor a ticket is nobody's.
    run_org = run.organization_id or (ticket.organization_id if ticket else None)
    if run_org != org_id or (ticket and ticket.organization_id != org_id):
        raise HTTPException(status_code=404, detail="AI run not found")
    return run


@router.get("/tools")
async def list_tools(current_user: dict = Depends(require_portal_user)):
    from app.services.tool_service import TOOL_REGISTRY

    from app.services.tool_service import AVAILABLE_TOOLS

    return [
        {"name": k, "type": v.get("type", "read"), "description": v.get("description", "")}
        for k, v in TOOL_REGISTRY.items() if k in AVAILABLE_TOOLS
    ]


@router.post("/tools/{tool_name}/invoke")
async def invoke_tool_api(
    tool_name: str,
    payload: dict,
    db: AsyncSession = Depends(get_db),
    current_user: dict = Depends(require_permission(Permission.AI_RUN)),
):
    from app.services.tool_service import AVAILABLE_TOOLS, invoke_tool

    # Doc 30 (D18): over HTTP the tool API only reads. People change tickets through the ticket
    # endpoints (attributed to them); the AI changes them only through approved proposals.
    if tool_name not in AVAILABLE_TOOLS:
        raise HTTPException(status_code=404, detail={"code": "tool_not_available",
                                                     "message": "This tool is not available over the API."})
    org_id = current_user["organization_id"]
    ai_run_id = payload.get("ai_run_id")
    ticket_id = payload.get("ticket_id")
    arguments = dict(payload.get("arguments") or {})

    if ticket_id:
        await _assert_ticket_org(db, ticket_id, org_id)
        arguments.setdefault("ticket_id", ticket_id)
    if ai_run_id:
        await _assert_run_access(db, ai_run_id, current_user)
    arguments["organization_id"] = org_id

    # A client-supplied "confidence" is ignored: it can never authorize a controlled tool
    # (doc langgraph-all F-01). Controlled tools only create pending actions.
    from app.services.tool_service import ToolTargetNotFound
    try:
        return await invoke_tool(
            db,
            ai_run_id,
            ticket_id,
            tool_name,
            arguments=arguments,
            requester_user_id=current_user["user_id"],
        )
    except ToolTargetNotFound as exc:
        # Same answer as a missing record: no cross-tenant existence oracle.
        raise HTTPException(status_code=404, detail=str(exc))


@router.post("/tickets/{ticket_id}/run")
async def run_ai(
    ticket_id: str,
    idempotency_key: str | None = Header(None, alias="Idempotency-Key"),
    db: AsyncSession = Depends(get_db),
    current_user: dict = Depends(require_permission(Permission.AI_RUN)),
):
    """Start (or join) the ticket's AI run. A ticket has one active run: while it is queued or
    running, the response is that run with ``coalesced: true`` (doc 24). A repeated
    ``Idempotency-Key`` returns the run it created."""
    from app.services.ai_run_service import IDEMPOTENCY_KEY_MAX

    await _assert_ticket_org(db, ticket_id, current_user["organization_id"])
    key = (idempotency_key or "").strip() or None
    if key is not None and (len(key) > IDEMPOTENCY_KEY_MAX or not key.isprintable()):
        raise HTTPException(status_code=422, detail=f"Idempotency-Key must be 1-{IDEMPOTENCY_KEY_MAX} visible characters.")
    return await ai_service.run_ai_on_ticket(db, ticket_id, requested_by_user_id=current_user["user_id"],
                                             idempotency_key=key)


def _run_v2_fields(run: AIRunORM) -> dict:
    """Doc 29: additive run fields (null for v1 runs). The outcome record holds codes only."""
    return {"trigger": run.trigger, "attempt": run.attempt, "error_code": run.error_code,
            "graph_version": run.graph_version, "policy_version": run.policy_version,
            "model_name": run.model_name, "outcome": run.outcome}


def _proposal_fields(a: AISuggestedActionORM) -> dict:
    """Doc 29: additive proposal fields (null or defaults for v1 proposals)."""
    return {"proposal_type": a.proposal_type, "approval_reasons": a.approval_reasons, "expires_at": a.expires_at,
            "revision": a.revision, "parent_id": a.parent_id, "superseded_by_id": a.superseded_by_id,
            "decision_mode": a.decision_mode, "error_code": a.error_code}


@router.get("/tickets/{ticket_id}/runs")
async def list_runs(
    ticket_id: str,
    db: AsyncSession = Depends(get_db),
    current_user: dict = Depends(require_portal_user),
):
    await _assert_ticket_org(db, ticket_id, current_user["organization_id"])
    runs = await ai_service.get_runs_for_ticket(db, ticket_id, current_user["organization_id"])
    result_list = []
    for r in runs:
        resp_result = await db.execute(
            select(AIResponseORM).where(AIResponseORM.ai_run_id == r.id).limit(1)
        )
        response = resp_result.scalar_one_or_none()
        result_list.append({
            "id": r.id,
            "status": r.status,
            "final_decision": r.final_decision,
            "confidence": r.confidence,
            "risk_level": r.risk_level,
            "started_at": r.started_at,
            "completed_at": r.completed_at,
            "error": r.error,
            "created_at": r.created_at,
            "response_body": response.body if response else None,
            "citations": response.citations if response else None,
            **_run_v2_fields(r),
        })
    return result_list


@router.get("/runs/{run_id}")
async def get_run(
    run_id: str,
    db: AsyncSession = Depends(get_db),
    current_user: dict = Depends(require_portal_user),
):
    run = await _assert_run_access(db, run_id, current_user)
    resp_result = await db.execute(
        select(AIResponseORM).where(AIResponseORM.ai_run_id == run_id).limit(1)
    )
    response = resp_result.scalar_one_or_none()
    return {
        "id": run.id,
        "ticket_id": run.ticket_id,
        "status": run.status,
        "final_decision": run.final_decision,
        "confidence": run.confidence,
        "risk_level": run.risk_level,
        "started_at": run.started_at,
        "completed_at": run.completed_at,
        "error": run.error,
        "created_at": run.created_at,
        "response_body": response.body if response else None,
        "citations": response.citations if response else None,
        **_run_v2_fields(run),
    }


@router.get("/runs/{run_id}/tool-calls")
async def get_tool_calls(
    run_id: str,
    db: AsyncSession = Depends(get_db),
    current_user: dict = Depends(require_portal_user),
):
    await _assert_run_access(db, run_id, current_user)
    result = await db.execute(
        select(AIToolCallORM)
        .where(AIToolCallORM.ai_run_id == run_id)
        .order_by(AIToolCallORM.created_at)
    )
    calls = result.scalars().all()
    return [
        {
            "id": c.id,
            "tool_name": c.tool_name,
            "arguments": c.arguments,
            "result": c.result,
            "status": c.status,
            "error": c.error,
            "created_at": c.created_at,
        }
        for c in calls
    ]


@router.get("/runs/{run_id}/response")
async def get_run_response(
    run_id: str,
    db: AsyncSession = Depends(get_db),
    current_user: dict = Depends(require_portal_user),
):
    await _assert_run_access(db, run_id, current_user)
    resp_result = await db.execute(
        select(AIResponseORM).where(AIResponseORM.ai_run_id == run_id).limit(1)
    )
    response = resp_result.scalar_one_or_none()
    if not response:
        raise HTTPException(status_code=404, detail="No response for this run")
    return {
        "id": response.id,
        "ai_run_id": response.ai_run_id,
        "ticket_id": response.ticket_id,
        "body": response.body,
        "citations": response.citations,
        "confidence": response.confidence,
        "created_at": response.created_at,
    }


@router.get("/runs/{run_id}/steps")
async def get_steps(
    run_id: str,
    db: AsyncSession = Depends(get_db),
    current_user: dict = Depends(require_portal_user),
):
    await _assert_run_access(db, run_id, current_user)
    steps = await ai_service.get_run_steps(db, run_id, current_user["organization_id"])
    return [
        {
            "id": s.id,
            "step_name": s.step_name,
            "status": s.status,
            "output": s.output,
            "confidence": s.confidence,
            "created_at": s.created_at,
        }
        for s in steps
    ]


@router.get("/tickets/{ticket_id}/suggested-actions")
async def get_suggested_actions(
    ticket_id: str,
    db: AsyncSession = Depends(get_db),
    current_user: dict = Depends(require_portal_user),
):
    await _assert_ticket_org(db, ticket_id, current_user["organization_id"])
    actions = await ai_service.get_suggested_actions(db, ticket_id, current_user["organization_id"])
    return [
        {
            "id": a.id,
            "ai_run_id": a.ai_run_id,
            "action_type": a.action_type,
            "payload": a.payload,
            "risk_level": a.risk_level,
            "requires_approval": a.requires_approval,
            "approval_status": a.approval_status,
            "approved_at": a.approved_at,
            "rejected_at": a.rejected_at,
            "created_at": a.created_at,
            **_proposal_fields(a),
        }
        for a in actions
    ]


@router.get("/runs/{run_id}/suggested-actions")
async def get_run_suggested_actions(
    run_id: str,
    db: AsyncSession = Depends(get_db),
    current_user: dict = Depends(require_portal_user),
):
    await _assert_run_access(db, run_id, current_user)
    actions = await ai_service.get_suggested_actions_for_run(db, run_id, current_user["organization_id"])
    return [
        {
            "id": a.id,
            "ai_run_id": a.ai_run_id,
            "ticket_id": a.ticket_id,
            "action_type": a.action_type,
            "payload": a.payload,
            "risk_level": a.risk_level,
            "requires_approval": a.requires_approval,
            "approval_status": a.approval_status,
            "approved_by_user_id": a.approved_by_user_id,
            "approved_at": a.approved_at,
            "rejected_by_user_id": a.rejected_by_user_id,
            "rejected_at": a.rejected_at,
            "created_at": a.created_at,
            **_proposal_fields(a),
        }
        for a in actions
    ]


class ApproveBody(BaseModel):
    execute: bool = False            # approve and execute in one transaction (doc 30)


class RejectBody(BaseModel):
    reason_code: str | None = None   # incorrect | incomplete | tone | policy | not_needed | other
    comment: str | None = None


class EditBody(BaseModel):
    body: str


def _idempotency_key(value: str | None) -> str | None:
    value = (value or "").strip()
    return value[:255] or None


@router.post("/actions/{action_id}/approve")
async def approve_action(
    action_id: str,
    payload: ApproveBody | None = None,
    idempotency_key: str | None = Header(default=None, alias="Idempotency-Key"),
    db: AsyncSession = Depends(get_db),
    current_user: dict = Depends(require_permission(Permission.AI_ACTIONS_APPROVE)),
):
    from app.services import ai_command_service as commands

    out = await commands.approve(db, action_id, organization_id=current_user["organization_id"],
                                 user_id=current_user["user_id"], execute=bool(payload and payload.execute),
                                 idempotency_key=_idempotency_key(idempotency_key))
    body = {"id": out.proposal.id, "approval_status": out.proposal.approval_status}
    if out.result is not None:
        body["result"] = out.result
    return body


@router.post("/actions/{action_id}/reject")
async def reject_action(
    action_id: str,
    payload: RejectBody | None = None,
    db: AsyncSession = Depends(get_db),
    current_user: dict = Depends(require_permission(Permission.AI_ACTIONS_APPROVE)),
):
    from app.services import ai_command_service as commands

    out = await commands.reject(db, action_id, organization_id=current_user["organization_id"],
                                user_id=current_user["user_id"], reason_code=payload.reason_code if payload else None,
                                comment=payload.comment if payload else None)
    return {"id": out.proposal.id, "approval_status": out.proposal.approval_status}


@router.post("/actions/{action_id}/edit")
async def edit_action(
    action_id: str,
    payload: EditBody,
    db: AsyncSession = Depends(get_db),
    current_user: dict = Depends(require_permission(Permission.AI_ACTIONS_APPROVE)),
):
    from app.services import ai_command_service as commands

    out = await commands.edit(db, action_id, organization_id=current_user["organization_id"],
                              user_id=current_user["user_id"], body=payload.body)
    p = out.proposal
    return {"id": p.id, "parent_id": p.parent_id, "revision": p.revision, "approval_status": p.approval_status,
            "warnings": list(out.warnings)}


@router.post("/actions/{action_id}/execute")
async def execute_action(
    action_id: str,
    payload: dict | None = None,
    idempotency_key: str | None = Header(default=None, alias="Idempotency-Key"),
    db: AsyncSession = Depends(get_db),
    current_user: dict = Depends(require_permission(Permission.AI_ACTIONS_APPROVE)),
):
    from app.services import ai_command_service as commands

    out = await commands.execute(db, action_id, organization_id=current_user["organization_id"],
                                 user_id=current_user["user_id"], idempotency_key=_idempotency_key(idempotency_key))
    return out.result


@router.post("/runs/{run_id}/cancel")
async def cancel_run(
    run_id: str,
    db: AsyncSession = Depends(get_db),
    current_user: dict = Depends(require_permission(Permission.AI_RUN)),
):
    from app.services import ai_run_service

    run = await ai_run_service.cancel(db, run_id, organization_id=current_user["organization_id"],
                                      user_id=current_user["user_id"])
    return ai_run_service.run_payload(run)


@router.get("/tickets/{ticket_id}/audits")
async def get_audit_logs(
    ticket_id: str,
    db: AsyncSession = Depends(get_db),
    current_user: dict = Depends(require_portal_user),
):
    org_id = current_user["organization_id"]
    await _assert_ticket_org(db, ticket_id, org_id)
    q = (
        select(AuditLogORM)
        .where(AuditLogORM.organization_id == org_id)
        .order_by(AuditLogORM.created_at.desc())
        .limit(200)
    )
    result = await db.execute(q)
    logs = [
        l for l in result.scalars().all()
        if isinstance(l.metadata_json, dict) and l.metadata_json.get("ticket_id") == ticket_id
    ]
    return [
        {
            "id": l.id,
            "actor_type": l.actor_type,
            "actor_user_id": l.actor_user_id,
            "action": l.action,
            "resource_type": l.resource_type,
            "resource_id": l.resource_id,
            "metadata": l.metadata_json,
            "created_at": l.created_at,
        }
        for l in logs
    ]


@router.get("/metrics")
async def get_metrics(
    db: AsyncSession = Depends(get_db),
    current_user: dict = Depends(require_portal_user),
):
    org_id = current_user["organization_id"]
    q = (
        select(AuditLogORM.action, func.count(AuditLogORM.id))
        .where(AuditLogORM.organization_id == org_id)
        .group_by(AuditLogORM.action)
    )
    result = await db.execute(q)
    return {r[0]: r[1] for r in result.all()}
