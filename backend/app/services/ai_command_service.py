"""AI command service (doc 30 — LangGraph rebuild phase P8; docs/recovery/langgraph-all.md §18, §19;
D8, D10).

The **only** code that turns an AI proposal (``ai_suggested_actions``) into ticket changes.

- **approve / reject / edit / execute** each run in one transaction that locks the proposal and
  then the ticket (``SELECT … FOR UPDATE``), re-checks the person (an active member of the
  proposal's organization whose role has ``ai:approve``), the proposal's status and its freshness
  (§18.5), and writes one audit row per attempt — accepted, refused or failed.
- **execute** applies the typed command with the non-committing ticket primitives
  (``add_message_tx``, ``escalate_tx``, ``apply_status``): a reply and a resolve commit together
  or not at all (D8). The proposal becomes ``executed`` in the same commit, so concurrent clicks
  resolve to one execution and the others get 409. Email, WebSocket and webhook dispatch run
  after the commit through the existing doc-14 / doc-17 mechanisms.
- **edit** creates a new, approved revision and supersedes the original. An edited reply is sent
  as the editing agent, marked ``ai_assisted`` (D10).

- **execute_auto** (P10, doc 32) applies a proposal without a person. It takes the same locks and the
  same freshness check, then asks ``ai_policy.may_auto_execute`` again with the organization's
  *current* settings. Any "no" hands the proposal to a person; it is never retried on its own.

Errors are ``CommandRefused`` (a ``TicketRuleError``), rendered as
``{"detail": {"code", "message", …}}`` with the status code below.
"""
from __future__ import annotations

import logging
from dataclasses import dataclass
from datetime import timedelta

from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import AsyncSession

from app.core import ai_policy, metrics, ticket_policy as tp
from app.core.config import settings
from app.core.rbac import Permission, has_permission
from app.core.ticket_policy import Actor, TicketRuleError
from app.models.ai import AISuggestedActionORM
from app.models.base import utc_now
from app.schemas.ticket import MessageCreate

logger = logging.getLogger(__name__)

CUSTOMER_VISIBLE = ("customer_reply", "clarifying_question")
REJECT_REASONS = ("incorrect", "incomplete", "tone", "policy", "not_needed", "other")
COMMENT_MAX = 500
RESOURCE = "ai_suggested_action"
# Terminal statuses written by the freshness check (§18.5).
REFUSAL_CODE = {"expired": "proposal_expired", "stale": "proposal_stale", "canceled": "proposal_canceled"}

MESSAGES = {
    "proposal_not_found": "The AI proposal does not exist.",
    "not_authorized": "You are not allowed to decide on AI proposals.",
    "proposal_already_decided": "The AI proposal has already been decided.",
    "proposal_not_approved": "The AI proposal must be approved before it is executed.",
    "proposal_already_executed": "The AI proposal has already been executed.",
    "proposal_not_executable": "The AI proposal cannot be executed in its current state.",
    "proposal_expired": "The AI proposal has expired.",
    "proposal_stale": "The ticket changed after the AI proposal was made.",
    "proposal_canceled": "The AI proposal was canceled.",
    "proposal_failed": "The AI proposal could not be applied to the ticket.",
    "unsupported_proposal": "This kind of AI proposal can no longer be executed.",
    "edit_rejected": "The edited text did not pass the checks.",
    "invalid_reject_reason": "Unknown rejection reason.",
}


class CommandRefused(TicketRuleError):
    def __init__(self, code: str, status_code: int = 409, **extra):
        super().__init__(code, status_code, message=MESSAGES.get(code, code), **extra)


@dataclass
class Outcome:
    proposal: AISuggestedActionORM
    result: dict | None = None
    warnings: tuple[str, ...] = ()


# ── Shared checks ────────────────────────────────────────────────────────────────────────────

async def _lock(db: AsyncSession, proposal_id: str, organization_id: str) -> AISuggestedActionORM:
    p = (await db.execute(
        select(AISuggestedActionORM)
        .where(AISuggestedActionORM.id == proposal_id, AISuggestedActionORM.organization_id == organization_id)
        .with_for_update().execution_options(populate_existing=True)
    )).scalar_one_or_none()
    if p is None:                                             # also for other organizations: no oracle
        await db.rollback()
        raise CommandRefused("proposal_not_found", 404)
    return p


async def _authorize(db: AsyncSession, user_id: str | None, organization_id: str) -> None:
    """Re-checked here, not only by the route (F-08): the role may have changed since login."""
    from app.models.org import UserORM

    # populate_existing: the login check already loaded this user into the session.
    user = await db.get(UserORM, user_id, populate_existing=True) if user_id else None
    if (user is None or user.organization_id != organization_id or not user.is_active
            or getattr(user, "removed_at", None) is not None
            or not has_permission(user.role, Permission.AI_ACTIONS_APPROVE)):
        await db.rollback()
        raise CommandRefused("not_authorized", 403)


def _audit(db: AsyncSession, p: AISuggestedActionORM, user_id: str | None, action: str, extra: dict | None = None):
    from app.services.audit_service import record_audit

    record_audit(db, organization_id=p.organization_id, actor_user_id=user_id, action=action,
                 resource_type=RESOURCE, resource_id=p.id,
                 metadata={"action_type": p.action_type, "proposal_type": p.proposal_type, "ticket_id": p.ticket_id,
                           "ai_run_id": p.ai_run_id, "revision": p.revision, **(extra or {})})


async def _broadcast(p: AISuggestedActionORM, event: str, **extra) -> None:
    try:
        from app.core.ws_manager import manager

        await manager.broadcast_ticket(p.organization_id, {"event": event, "ticket_id": p.ticket_id,
                                                           "action_id": p.id, "approval_status": p.approval_status,
                                                           **extra})
    except Exception:
        logger.warning("ai.command.broadcast_failed", extra={"proposal_id": p.id}, exc_info=True)


def _observe(p: AISuggestedActionORM, event: str, *, mode: str = "human", status: str | None = None,
             user_id: str | None = None, code: str | None = None, decided: str | None = None) -> None:
    """One log line and the metrics of a saved change. ``decided`` also records how long the
    proposal waited for a person."""
    metrics.ai_proposals_total.labels(status=status or p.approval_status, decision_mode=mode).inc()
    if decided:
        metrics.ai_approval_latency.labels(outcome=decided).observe(
            max(0.0, (utc_now() - p.created_at).total_seconds()))
    logger.info(f"ai.proposal.{event}", extra={
        "proposal_id": p.id, "run_id": p.ai_run_id, "org": p.organization_id, "ticket_id": p.ticket_id,
        "proposal_type": p.proposal_type, "status": status or p.approval_status, "decision_mode": mode,
        "user": user_id, "code": code})


async def staleness(db: AsyncSession, p: AISuggestedActionORM, ticket) -> tuple[str, str] | None:
    """§18.5: ``(new status, reason)`` when the proposal may no longer be acted on, else None."""
    from app.models.knowledge import KnowledgeDocumentORM
    from app.models.org import OrganizationORM, OrganizationSettingsORM
    from app.models.ticket import TicketMessageORM

    if p.expires_at is not None and utc_now() >= p.expires_at:
        return "expired", "expired"
    if ticket is None:
        return "canceled", "ticket_unavailable"
    if ticket.status == tp.CLOSED:
        return "canceled", "ticket_closed"
    org_status = (await db.execute(select(OrganizationORM.status).where(
        OrganizationORM.id == p.organization_id))).scalar_one_or_none()
    if org_status != "active":
        return "canceled", "org_inactive"
    ai_enabled = (await db.execute(select(OrganizationSettingsORM.ai_enabled).where(
        OrganizationSettingsORM.organization_id == p.organization_id))).scalar_one_or_none()
    if ai_enabled is False:
        return "canceled", "ai_disabled"
    if (p.proposal_type in CUSTOMER_VISIBLE and ticket.status == tp.RESOLVED
            and p.context_ticket_status not in (None, tp.RESOLVED)):
        return "stale", "ticket_resolved"
    if p.context_ticket_status is not None:                   # v2 proposals record what the run saw
        newest = (await db.execute(
            select(TicketMessageORM.id).where(TicketMessageORM.ticket_id == ticket.id,
                                              TicketMessageORM.is_internal == False)  # noqa: E712
            .order_by(TicketMessageORM.created_at.desc(), TicketMessageORM.id.desc()).limit(1)
        )).scalar_one_or_none()
        if newest != p.context_cursor_message_id:
            return "stale", "conversation_changed"
    for ref in (p.payload or {}).get("references") or []:
        doc = await db.get(KnowledgeDocumentORM, ref.get("document_id")) if ref.get("document_id") else None
        if (doc is None or doc.deleted_at is not None or doc.status == "deleted"
                or doc.organization_id != p.organization_id or doc.active_version_id != ref.get("version_id")):
            return "stale", "evidence_changed"
    return None


async def _load_ticket(db: AsyncSession, p: AISuggestedActionORM):
    from app.services.ticket_service.core import load_locked

    try:
        return await load_locked(db, p.ticket_id, p.organization_id)
    except TicketRuleError:
        return None


async def _ensure_fresh(db: AsyncSession, p: AISuggestedActionORM, ticket, user_id: str | None, op: str) -> None:
    """Refuse — durably — a proposal that may no longer be acted on."""
    found = await staleness(db, p, ticket)
    if found is None:
        return
    status, reason = found
    p.approval_status, p.error_code = status, reason
    _audit(db, p, user_id, f"{op}_refused", {"reason": reason})
    await db.commit()
    _observe(p, "refused", mode="auto" if op == "auto_execute" else "human", user_id=user_id, code=reason)
    await _broadcast(p, "ai_action_updated", reason=reason)
    raise CommandRefused(REFUSAL_CODE[status], 409, reason=reason, status=status)


# ── Commands (non-committing) ────────────────────────────────────────────────────────────────

def _actor(p: AISuggestedActionORM, user_id: str | None, mode: str = "human") -> tuple[Actor, bool]:
    """D10: an edited proposal is sent as the editing agent, marked as AI-assisted."""
    if mode == "auto":
        return Actor.ai(action_id=p.id, automatic=True), False
    editor = (p.payload or {}).get("edited_by")
    if editor:
        return Actor(tp.SENDER_AGENT, user_id=editor, metadata={"ai_assisted": True, "proposal_id": p.id}), True
    return Actor.ai(action_id=p.id, approved_by=user_id), False


def _text(p: AISuggestedActionORM) -> str:
    payload = p.payload or {}
    legacy = (payload.get("arguments") or {}).get("body")      # rows from the P1 tool API
    if p.proposal_type == "escalation":
        return str(payload.get("escalation_note") or payload.get("response") or legacy or "")
    return str(payload.get("response") or legacy or payload.get("escalation_note") or "")


async def _apply(db: AsyncSession, fx, ticket, p: AISuggestedActionORM, actor: Actor,
                 allow_resolve: bool = True) -> tuple[dict, list]:
    """Apply ``p`` to the locked ``ticket``. Returns (result, messages to email after commit)."""
    from app.services.ticket_service.core import apply_status
    from app.services.ticket_service.message import add_message_tx
    from app.services.ticket_service.status import escalate_tx

    kind, body, emails = p.proposal_type, _text(p), []
    result: dict = {"proposal_id": p.id, "ticket_id": ticket.id, "proposal_type": kind}
    resolve = allow_resolve and kind == "customer_reply" and (
        (p.payload or {}).get("then_status") == tp.RESOLVED or p.action_type == "resolve")
    if not body.strip():
        # A v1 "resolve" or "escalate" may come without text: the status change still applies.
        if p.action_type == "resolve" and resolve:
            await apply_status(db, fx, ticket, tp.RESOLVED, actor)
        elif kind == "escalation":
            result.update(escalated=await escalate_tx(db, fx, ticket, actor), priority=ticket.priority)
        else:
            raise TicketRuleError("empty_proposal", 409, message="The proposal has no text.")
    elif kind in CUSTOMER_VISIBLE:
        msg, send = await add_message_tx(db, fx, ticket, MessageCreate(body=body, is_internal=False), actor)
        result.update(message_id=msg.id, is_internal=False)
        if send:
            emails.append(msg)
        if resolve:
            await apply_status(db, fx, ticket, tp.RESOLVED, actor)
    elif kind == "internal_note":
        msg, _ = await add_message_tx(db, fx, ticket, MessageCreate(body=body, is_internal=True), actor)
        result.update(message_id=msg.id, is_internal=True)
    elif kind == "escalation":
        result["escalated"] = await escalate_tx(db, fx, ticket, actor)
        team = (p.payload or {}).get("escalation_team")
        note = f"{body}\n\nSuggested team: {team}" if team else body
        msg, _ = await add_message_tx(db, fx, ticket, MessageCreate(body=note, is_internal=True), actor)
        result.update(message_id=msg.id, is_internal=True, priority=ticket.priority)
    else:                                                     # guarded by the caller
        raise CommandRefused("unsupported_proposal")
    result.update(status=ticket.status, ticket_status=ticket.status)
    return result, emails


EXECUTABLE_TYPES = ("customer_reply", "clarifying_question", "internal_note", "escalation")


async def _record_failure(db: AsyncSession, proposal_id: str, organization_id: str, user_id: str | None,
                          code: str, *, final: bool) -> None:
    """A separate, short transaction: a rule violation fails the proposal for good; anything else
    (e.g. the database) leaves it as it was, so the person can retry."""
    try:
        p = (await db.execute(select(AISuggestedActionORM).where(
            AISuggestedActionORM.id == proposal_id, AISuggestedActionORM.organization_id == organization_id,
        ).with_for_update())).scalar_one_or_none()
        if p is None:
            return
        if final and p.approval_status in ("pending", "approved"):
            p.approval_status, p.error_code = "failed", code
        _audit(db, p, user_id, "execute_failed", {"error_code": code, "final": final})
        await db.commit()
        _observe(p, "failed", mode="auto" if user_id is None else "human", status="failed" if final else "error",
                 user_id=user_id, code=code)
        if final:
            await _broadcast(p, "ai_action_updated", reason=code)
    except Exception:
        await db.rollback()
        logger.exception("ai.command.failure_not_recorded", extra={"proposal_id": proposal_id})


async def _execute_locked(db: AsyncSession, p: AISuggestedActionORM, ticket, user_id: str | None,
                          idempotency_key: str | None, *, mode: str = "human", allow_resolve: bool = True) -> dict:
    """Execute a fresh, locked proposal that was approved (or cleared for automatic execution) and
    commit. The caller holds both row locks."""
    from app.services.ticket_service.core import Effects
    from app.services.ticket_service.message import deliver_email
    from app.services.webhook_service import stage_proposal_event

    proposal_id, organization_id = p.id, p.organization_id
    actor, ai_assisted = _actor(p, user_id, mode)
    fx = Effects(organization_id)
    try:
        result, emails = await _apply(db, fx, ticket, p, actor, allow_resolve)
        p.approval_status = "executed"
        p.executed_by_user_id, p.executed_at, p.decision_mode = user_id, utc_now(), mode
        p.error_code = None
        p.execution_result = {**result, **({"idempotency_key": idempotency_key} if idempotency_key else {})}
        _audit(db, p, user_id, "execute", {"approved_by": p.approved_by_user_id, "decision_mode": mode,
                                          "ai_assisted": ai_assisted, "message_id": result.get("message_id"), "ticket_status": result["status"]})
        fx.deliveries.extend(await stage_proposal_event(db, "ai.proposal.executed", p))
        await db.commit()
    except TicketRuleError as exc:
        await db.rollback()
        if isinstance(exc, CommandRefused):
            raise
        await _record_failure(db, proposal_id, organization_id, user_id, exc.code, final=True)
        raise CommandRefused("proposal_failed", 409, reason=exc.code) from exc
    except Exception as exc:
        await db.rollback()
        await _record_failure(db, proposal_id, organization_id, user_id, "execution_error", final=False)
        logger.warning("ai.command.execute_error", extra={"proposal_id": proposal_id,
                                                          "error_class": type(exc).__name__})
        raise
    _observe(p, "executed", mode=mode, user_id=user_id)
    await fx.run(db)
    for msg in emails:                                        # existing doc-14 delivery, after commit
        await deliver_email(db, ticket, msg)
    await _broadcast(p, "ai_action_executed")
    return result


def _replay(p: AISuggestedActionORM, idempotency_key: str | None) -> Outcome | None:
    """The stored result, when this request already executed the proposal."""
    stored = p.execution_result or {}
    if p.approval_status == "executed" and idempotency_key and stored.get("idempotency_key") == idempotency_key:
        return Outcome(p, {**stored, "idempotent_replay": True})
    return None


# ── Public commands ──────────────────────────────────────────────────────────────────────────

async def approve(db: AsyncSession, proposal_id: str, *, organization_id: str, user_id: str | None,
                  execute: bool = False, idempotency_key: str | None = None) -> Outcome:
    p = await _lock(db, proposal_id, organization_id)
    await _authorize(db, user_id, organization_id)
    if p.approval_status != "pending":
        status, replay = p.approval_status, _replay(p, idempotency_key) if execute else None
        await db.rollback()
        if replay:
            await db.refresh(p)                               # the rollback expired it
            return replay
        raise CommandRefused("proposal_already_decided", 409, status=status)
    if execute and p.proposal_type not in EXECUTABLE_TYPES:
        await db.rollback()
        raise CommandRefused("unsupported_proposal")
    ticket = await _load_ticket(db, p)
    await _ensure_fresh(db, p, ticket, user_id, "approve")
    p.approval_status, p.approved_by_user_id, p.approved_at = "approved", user_id, utc_now()
    _audit(db, p, user_id, "approve", {"approval_reasons": list(p.approval_reasons or []), "execute": execute})
    if not execute:
        await db.commit()
        _observe(p, "decided", user_id=user_id, decided="approved")
        await _broadcast(p, "ai_action_approved")
        return Outcome(p)
    result = await _execute_locked(db, p, ticket, user_id, idempotency_key)
    _observe(p, "decided", status="approved", user_id=user_id, decided="approved")
    return Outcome(p, result)


async def execute(db: AsyncSession, proposal_id: str, *, organization_id: str, user_id: str | None,
                  idempotency_key: str | None = None) -> Outcome:
    p = await _lock(db, proposal_id, organization_id)
    await _authorize(db, user_id, organization_id)
    status = p.approval_status
    if status == "executed":
        replay = _replay(p, idempotency_key)
        await db.rollback()
        if replay:
            await db.refresh(p)                               # the rollback expired it
            return replay
        raise CommandRefused("proposal_already_executed", 409, status=status)
    if status != "approved":
        await db.rollback()
        code = "proposal_not_approved" if status == "pending" else "proposal_not_executable"
        raise CommandRefused(code, 409, status=status)
    if p.proposal_type not in EXECUTABLE_TYPES:
        await db.rollback()
        raise CommandRefused("unsupported_proposal")
    ticket = await _load_ticket(db, p)
    await _ensure_fresh(db, p, ticket, user_id, "execute")
    return Outcome(p, await _execute_locked(db, p, ticket, user_id, idempotency_key))


async def auto_refusal(db: AsyncSession, p: AISuggestedActionORM) -> str | None:
    """Why ``p`` may not run without a person, judged now with the current settings; None if it may.
    A proposal without the facts saved by P10 (older, v1, or edited) is refused."""
    from app.services.ai_workflow_ports import DbPolicyConfigPort

    facts = (p.payload or {}).get("auto_facts")
    if not isinstance(facts, dict) or p.parent_id is not None:
        return "not_automatable"
    if p.policy_version != ai_policy.POLICY_VERSION:
        return "policy_changed"
    org = await DbPolicyConfigPort.read(db, p.organization_id)
    recent = (await db.execute(select(func.count()).select_from(AISuggestedActionORM).where(
        AISuggestedActionORM.ticket_id == p.ticket_id, AISuggestedActionORM.decision_mode == "auto",
        AISuggestedActionORM.executed_at > utc_now() - timedelta(hours=24)))).scalar_one()
    _, reason = ai_policy.may_auto_execute(
        ai_policy.ExecutionFacts(
            proposal_type=p.proposal_type or "", proposal_status=p.approval_status,
            approval_required=bool(p.requires_approval), risk_level=p.risk_level,
            evidence_status=facts.get("evidence_status") or "none", requested_action=facts.get("requested_action"),
            then_status=(p.payload or {}).get("then_status"), grounded=facts.get("grounded") is True,
            confidence=float(facts.get("confidence") or 0.0), auto_actions_on_ticket_today=recent,
            handover=facts.get("handover") is True),
        org, kill_switch_on=bool(settings.AI_AUTO_EXECUTION_ENABLED),
        customer_reply_signed_off=bool(settings.AI_CUSTOMER_REPLY_AUTOMATION_SIGNED_OFF),
        max_auto_actions_per_ticket_per_day=int(settings.AI_MAX_AUTO_ACTIONS_PER_TICKET_PER_DAY))
    return reason


async def _auto_resolve_allowed(db: AsyncSession, p: AISuggestedActionORM) -> bool:
    """An automatic reply resolves the ticket only when the company allows it for this kind of request."""
    from app.services.ai_workflow_ports import DbPolicyConfigPort

    facts = (p.payload or {}).get("auto_facts") or {}
    org = await DbPolicyConfigPort.read(db, p.organization_id)
    return ai_policy.may_auto_resolve(ai_policy.ExecutionFacts(
        proposal_type=p.proposal_type or "", proposal_status=p.approval_status, approval_required=False,
        risk_level=p.risk_level or "low", evidence_status=facts.get("evidence_status") or "none",
        requested_action=facts.get("requested_action"), then_status=(p.payload or {}).get("then_status")), org)


def require_person(db: AsyncSession, p: AISuggestedActionORM, reason: str | None = None) -> None:
    """Leave ``p`` pending for a person and tell the organization (not committed here)."""
    from app.models.audit import NotificationORM

    if reason is not None:
        p.requires_approval = True
        p.approval_reasons = [*(p.approval_reasons or []), f"auto:{reason}"]
    db.add(NotificationORM(
        organization_id=p.organization_id, user_id=None, type="ai_review_needed",
        title="An AI proposal needs review",
        body=f"{(p.proposal_type or 'proposal').replace('_', ' ')} for ticket {p.ticket_id}",
        link=f"/tickets/{p.ticket_id}"))


async def _hand_over(db: AsyncSession, proposal_id: str, organization_id: str, reason: str) -> None:
    p = await _lock(db, proposal_id, organization_id)
    if p.approval_status != "pending":
        await db.rollback()
        return
    require_person(db, p, reason)
    await db.commit()
    _observe(p, "refused", mode="auto", status="needs_review", code=reason)
    await _broadcast(p, "ai_action_updated", reason=reason)


async def execute_auto(db: AsyncSession, proposal_id: str) -> dict:
    """Run a proposal without a person, at most once. Never raises for an expected "no": returns
    ``{"status": "executed" | "needs_review" | "failed" | "skipped", …}``."""
    organization_id = (await db.execute(select(AISuggestedActionORM.organization_id).where(
        AISuggestedActionORM.id == proposal_id))).scalar_one_or_none()
    if organization_id is None:
        return {"status": "skipped", "reason": "proposal_not_found"}
    p = await _lock(db, proposal_id, organization_id)
    if p.approval_status != "pending" or p.requires_approval:
        status = p.approval_status                            # a person, or another delivery, was first
        await db.rollback()
        return {"status": "skipped", "reason": "not_pending" if status != "pending" else "approval_required"}
    ticket = await _load_ticket(db, p)                        # locks the ticket: the cap below is exact
    try:
        await _ensure_fresh(db, p, ticket, None, "auto_execute")
    except CommandRefused as exc:
        return {"status": "skipped", "reason": exc.code}
    reason = await auto_refusal(db, p)
    handover = ((p.payload or {}).get("auto_facts") or {}).get("handover") is True
    ticket_id = p.ticket_id
    if reason is not None:
        require_person(db, p, reason)
        _audit(db, p, None, "auto_execute_refused", {"reason": reason})
        await db.commit()
        _observe(p, "refused", mode="auto", status="needs_review", code=reason)
        await _broadcast(p, "ai_action_updated", reason=reason)
        return {"status": "needs_review", "reason": reason}
    allow_resolve = await _auto_resolve_allowed(db, p)
    try:
        result = await _execute_locked(db, p, ticket, None, None, mode="auto", allow_resolve=allow_resolve)
    except CommandRefused as exc:                             # recorded as failed by _execute_locked
        p = await _lock(db, proposal_id, organization_id)
        require_person(db, p)                                 # nobody clicked, so somebody must be told
        await db.commit()
        return {"status": "failed", "reason": exc.code}
    except Exception:
        # Not retried: the cause is unknown, so a person looks at it. Nothing to do if it committed.
        await db.rollback()
        logger.exception("ai.command.auto_failed", extra={"proposal_id": proposal_id})
        await _hand_over(db, proposal_id, organization_id, "execution_error")
        return {"status": "needs_review", "reason": "execution_error"}
    if handover:
        await _notify_handover(db, proposal_id, organization_id, ticket_id)
    return {"status": "executed", "proposal_id": proposal_id, "ticket_id": result["ticket_id"]}


async def _notify_handover(db: AsyncSession, proposal_id: str, organization_id: str, ticket_id: str) -> None:
    """The team is told that a customer waits for a person (the AI did not answer)."""
    from app.models.audit import NotificationORM

    try:
        db.add(NotificationORM(
            organization_id=organization_id, user_id=None, type="ai_handover",
            title="A customer is waiting for your team",
            body=f"RelayAI did not answer ticket {ticket_id}: please reply to the customer.",
            link=f"/tickets/{ticket_id}"))
        await db.commit()
    except Exception:                                         # the note is posted; a lost notice is logged
        await db.rollback()
        logger.warning("ai.command.handover_notice_failed", extra={"proposal_id": proposal_id}, exc_info=True)


async def reject(db: AsyncSession, proposal_id: str, *, organization_id: str, user_id: str | None,
                 reason_code: str | None = None, comment: str | None = None) -> Outcome:
    reason_code = reason_code or "other"
    if reason_code not in REJECT_REASONS:
        raise CommandRefused("invalid_reject_reason", 422, allowed=list(REJECT_REASONS))
    comment = (comment or "").strip()[:COMMENT_MAX] or None
    p = await _lock(db, proposal_id, organization_id)
    await _authorize(db, user_id, organization_id)
    if p.approval_status not in ("pending", "approved"):
        status = p.approval_status
        await db.rollback()
        raise CommandRefused("proposal_already_decided", 409, status=status)
    p.approval_status, p.rejected_by_user_id, p.rejected_at = "rejected", user_id, utc_now()
    # Rejections feed the evaluation dataset (P9).
    p.execution_result = {"rejection": {"reason_code": reason_code, "comment": comment}}
    _audit(db, p, user_id, "reject", {"reason_code": reason_code, "has_comment": comment is not None})
    await db.commit()
    _observe(p, "decided", user_id=user_id, code=reason_code, decided="rejected")
    await _broadcast(p, "ai_action_rejected")
    return Outcome(p)


async def edit(db: AsyncSession, proposal_id: str, *, organization_id: str, user_id: str | None,
               body: str) -> Outcome:
    """A person's revision (§19.4): approved by its editor, the original superseded."""
    from app.ai_engine.workflow.validators import validate_edit
    from app.models.ticket import TicketMessageORM
    from app.services.webhook_service import dispatch_deliveries, stage_proposal_event

    p = await _lock(db, proposal_id, organization_id)
    await _authorize(db, user_id, organization_id)
    if p.approval_status not in ("pending", "approved"):
        status = p.approval_status
        await db.rollback()
        raise CommandRefused("proposal_already_decided", 409, status=status)
    if p.proposal_type not in EXECUTABLE_TYPES:
        await db.rollback()
        raise CommandRefused("unsupported_proposal")
    ticket = await _load_ticket(db, p)
    await _ensure_fresh(db, p, ticket, user_id, "edit")
    public = (await db.execute(select(TicketMessageORM.body).where(
        TicketMessageORM.ticket_id == ticket.id, TicketMessageORM.is_internal == False))).scalars().all()  # noqa: E712
    known = "\n".join([ticket.title or "", ticket.message or "", *public])
    cited = {int(r["index"]) for r in (p.payload or {}).get("references") or [] if "index" in r}
    check = validate_edit(body, p.proposal_type, cited, known)
    if not check.passed:
        await db.rollback()
        raise CommandRefused("edit_rejected", 422,
                             issues=[f"{i.severity}:{i.code}" for i in check.issues])
    warnings = tuple(f"warn:{i.code}" for i in check.issues if i.severity == "warn")
    now = utc_now()
    payload = {**(p.payload or {}), "response": body, "edited_by": user_id, "validation_issues": list(warnings)}
    if p.proposal_type == "escalation":
        payload["escalation_note"] = body
    revision = AISuggestedActionORM(
        ai_run_id=p.ai_run_id, organization_id=p.organization_id, environment=p.environment, ticket_id=p.ticket_id,
        action_type=p.action_type, payload=payload, risk_level=p.risk_level, requires_approval=True,
        approval_status="approved", approved_by_user_id=user_id, approved_at=now,
        proposal_type=p.proposal_type, approval_reasons=p.approval_reasons,
        context_cursor_message_id=p.context_cursor_message_id, context_ticket_status=p.context_ticket_status,
        expires_at=p.expires_at, revision=(p.revision or 1) + 1, parent_id=p.id,
        policy_version=p.policy_version, prompt_version=p.prompt_version, model_name=p.model_name,
    )
    db.add(revision)
    await db.flush()
    p.approval_status, p.superseded_by_id = "superseded", revision.id
    _audit(db, revision, user_id, "edit", {"parent_id": p.id, "warnings": list(warnings)})
    # A revision has its own id, so receivers are told about it before it is executed (doc 33).
    deliveries = await stage_proposal_event(db, "ai.proposal.created", revision)
    await db.commit()
    _observe(p, "decided", user_id=user_id, decided="edited")
    await dispatch_deliveries(db, deliveries)
    await _broadcast(p, "ai_action_updated", superseded_by_id=revision.id)
    await _broadcast(revision, "ai_action_approved", parent_id=p.id)
    return Outcome(revision, warnings=warnings)
