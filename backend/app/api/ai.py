from fastapi import APIRouter, Depends, Header, HTTPException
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

    return [
        {"name": k, "type": v.get("type", "read"), "description": v.get("description", "")}
        for k, v in TOOL_REGISTRY.items()
    ]


@router.post("/tools/{tool_name}/invoke")
async def invoke_tool_api(
    tool_name: str,
    payload: dict,
    db: AsyncSession = Depends(get_db),
    current_user: dict = Depends(require_permission(Permission.AI_RUN)),
):
    from app.services.tool_service import invoke_tool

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


@router.get("/tickets/{ticket_id}/runs")
async def list_runs(
    ticket_id: str,
    db: AsyncSession = Depends(get_db),
    current_user: dict = Depends(require_portal_user),
):
    await _assert_ticket_org(db, ticket_id, current_user["organization_id"])
    runs = await ai_service.get_runs_for_ticket(db, ticket_id)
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
    steps = await ai_service.get_run_steps(db, run_id)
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
    actions = await ai_service.get_suggested_actions(db, ticket_id)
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
    actions = await ai_service.get_suggested_actions_for_run(db, run_id)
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
        }
        for a in actions
    ]


async def _assert_action_org(db: AsyncSession, action_id: str, org_id: str) -> AISuggestedActionORM:
    res = await db.execute(select(AISuggestedActionORM).where(AISuggestedActionORM.id == action_id))
    act = res.scalar_one_or_none()
    if not act:
        raise HTTPException(status_code=404, detail="Action not found")
    # Fail closed: the action's tenant (via its AI run, else its ticket) must be
    # known AND equal the caller's. Ticket-less actions used to pass unchecked.
    if await ai_service._get_action_org_id(db, act) != org_id:
        raise HTTPException(status_code=404, detail="Action not found")
    return act


@router.post("/actions/{action_id}/approve")
async def approve_action(
    action_id: str,
    payload: dict | None = None,
    db: AsyncSession = Depends(get_db),
    current_user: dict = Depends(require_permission(Permission.AI_ACTIONS_APPROVE)),
):
    await _assert_action_org(db, action_id, current_user["organization_id"])
    action = await ai_service.approve_action(db, action_id, current_user["user_id"])
    if not action:
        raise HTTPException(status_code=404, detail="Action not found or unauthorized")
    return {"id": action.id, "approval_status": action.approval_status}


@router.post("/actions/{action_id}/reject")
async def reject_action(
    action_id: str,
    payload: dict | None = None,
    db: AsyncSession = Depends(get_db),
    current_user: dict = Depends(require_permission(Permission.AI_ACTIONS_APPROVE)),
):
    await _assert_action_org(db, action_id, current_user["organization_id"])
    action = await ai_service.reject_action(db, action_id, current_user["user_id"])
    if not action:
        raise HTTPException(status_code=404, detail="Action not found or unauthorized")
    return {"id": action.id, "approval_status": action.approval_status}


@router.post("/actions/{action_id}/execute")
async def execute_action(
    action_id: str,
    payload: dict | None = None,
    db: AsyncSession = Depends(get_db),
    current_user: dict = Depends(require_permission(Permission.AI_ACTIONS_APPROVE)),
):
    await _assert_action_org(db, action_id, current_user["organization_id"])
    result = await ai_service.execute_suggested_action(db, action_id, current_user["user_id"])
    if result.get("error"):
        raise HTTPException(status_code=400, detail=result["error"])
    return result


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
