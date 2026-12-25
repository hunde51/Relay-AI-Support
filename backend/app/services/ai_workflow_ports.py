"""Database-backed read ports for the v2 AI workflow (docs/recovery/langgraph-all.md §13.7, doc 25).

Rules for every port:
- ``organization_id`` (and ``environment``) are required and filter every query; returned rows are
  re-checked (invariant I2).
- Each call opens its own short session and closes it before returning: no session is ever held
  across an LLM call (fixes F-18).
- Ticket text is clipped to the budget and redacted before it leaves the port; internal notes are
  never read.
"""
from __future__ import annotations

import asyncio
import logging
from datetime import datetime, timedelta

from sqlalchemy import func, select

from app.ai_engine.workflow.context import ContextBudget, RetrievalUnavailable, TicketUnavailable
from app.ai_engine.workflow.markers import find_markers
from app.ai_engine.workflow.redaction import redact
from app.ai_engine.workflow.state import (
    CustomerSignals, OrgAIPolicy, TicketSnapshot, TITLE_MAX_CHARS, Turn,
)
from app.models.base import utc_now
from app.models.ticket import TicketEventORM, TicketMessageORM, TicketORM

logger = logging.getLogger(__name__)

ACTIVE_STATUSES = ("open", "in_progress", "waiting_on_customer")
HISTORY_DAYS = 90
PROPOSAL_TYPES = ("customer_reply", "clarifying_question", "internal_note", "escalation", "no_action")
RETRIEVAL_RETRY_DELAY_SECONDS = 0.5


def _default_sessions():
    from app.db.database import SessionLocal

    return SessionLocal


def _clip(text: str | None, limit: int) -> str:
    text = (text or "").strip()
    return text if len(text) <= limit else text[: limit - 1].rstrip() + "…"


def build_snapshot(ticket: TicketORM, newest_first: list[TicketMessageORM], public_total: int,
                   budget: ContextBudget, now: datetime) -> TicketSnapshot:
    """Pure: the bounded, redacted public conversation of ``ticket``.

    ``newest_first`` holds at most ``budget.max_turns`` public messages, newest first. Messages
    are kept newest first until ``budget.max_total_chars`` is used, then returned oldest → newest.
    Without any message, the ticket's own text is the single customer turn.
    """
    redactions = 0
    kept: list[Turn] = []
    used = 0
    latest_customer = None
    for m in newest_first:
        text, n = redact(_clip(m.body, budget.max_turn_chars))
        if not text:
            continue
        if kept and used + len(text) > budget.max_total_chars:
            break
        redactions += n
        role = m.sender_type if m.sender_type in ("customer", "agent", "ai", "system") else "system"
        turn = Turn(message_id=m.id, role=role, text=text, created_at=m.created_at)
        if latest_customer is None and role == "customer":
            latest_customer = text
        kept.append(turn)
        used += len(text)
    fallback, n = redact(_clip(ticket.message, budget.max_turn_chars))
    redactions += n
    if not kept and fallback:
        kept.append(Turn(message_id=f"ticket:{ticket.id}", role="customer", text=fallback, created_at=ticket.created_at))
    title, n = redact(_clip(ticket.title, TITLE_MAX_CHARS))
    redactions += n
    sla_breached = bool(ticket.sla_due_at and ticket.sla_due_at < now and ticket.status in ACTIVE_STATUSES)
    return TicketSnapshot(
        ticket_id=ticket.id, organization_id=ticket.organization_id, environment=ticket.environment,
        title=title, status=ticket.status, priority=ticket.priority, category=ticket.category,
        source=ticket.source, customer_id=ticket.customer_id, created_at=ticket.created_at,
        sla_due_at=ticket.sla_due_at, sla_breached=sla_breached,
        turns=tuple(reversed(kept)), omitted_turns=max(0, public_total - len([t for t in kept if not t.message_id.startswith("ticket:")])),
        latest_customer_text=latest_customer or fallback or None,
        context_cursor=newest_first[0].id if newest_first else None,
        redactions=redactions,
        # Only the customer's own words: agent and AI replies are not untrusted input.
        injection_markers=find_markers([title] + [t.text for t in kept if t.role == "customer"]),
    )


class DbTicketContextPort:
    def __init__(self, sessions=None):
        self._sessions = sessions or _default_sessions()

    async def load(self, *, organization_id: str, environment: str, ticket_id: str,
                   budget: ContextBudget) -> tuple[TicketSnapshot, CustomerSignals]:
        from app.repositories import ticket_repository

        if not organization_id or not environment:
            raise TicketUnavailable()
        now = utc_now()
        async with self._sessions() as db:
            ticket = await ticket_repository.get_by_id_scoped(db, ticket_id, organization_id, environment)
            if ticket is None or ticket.organization_id != organization_id or ticket.environment != environment:
                raise TicketUnavailable()
            public = (TicketMessageORM.ticket_id == ticket.id, TicketMessageORM.is_internal == False)  # noqa: E712
            newest_first = (await db.execute(
                select(TicketMessageORM).where(*public)
                .order_by(TicketMessageORM.created_at.desc(), TicketMessageORM.id.desc())
                .limit(budget.max_turns)
            )).scalars().all()
            public_total = (await db.execute(select(func.count()).select_from(TicketMessageORM).where(*public))).scalar_one()
            signals = await self._signals(db, ticket, now)
        return build_snapshot(ticket, list(newest_first), public_total, budget, now), signals

    @staticmethod
    async def _signals(db, ticket: TicketORM, now: datetime) -> CustomerSignals:
        identity = False if ticket.source == "widget" else None
        if not ticket.customer_id:
            return CustomerSignals(status="none", identity_verified=identity)
        since = now - timedelta(days=HISTORY_DAYS)
        same_customer = (TicketORM.organization_id == ticket.organization_id,
                         TicketORM.environment == ticket.environment,
                         TicketORM.customer_id == ticket.customer_id)
        prior = (await db.execute(select(func.count()).select_from(TicketORM).where(
            *same_customer, TicketORM.id != ticket.id, TicketORM.created_at >= since))).scalar_one()
        open_tickets = (await db.execute(select(func.count()).select_from(TicketORM).where(
            *same_customer, TicketORM.id != ticket.id, TicketORM.status.in_(ACTIVE_STATUSES)))).scalar_one()

        async def events(kind: str) -> int:
            return (await db.execute(
                select(func.count()).select_from(TicketEventORM)
                .join(TicketORM, TicketORM.id == TicketEventORM.ticket_id)
                .where(*same_customer, TicketEventORM.event_type == kind, TicketEventORM.created_at >= since)
            )).scalar_one()

        return CustomerSignals(status="ok", prior_tickets_90d=prior, open_tickets=open_tickets,
                               escalations_90d=await events("ticket_escalated"),
                               reopens_90d=await events("ticket_reopened"), identity_verified=identity)


def parse_threshold(value) -> float:
    """The stored threshold as a number in [0.70, 1.00]. Unreadable legacy text means 1.00
    ("never skip approval"): a broken setting must not loosen anything."""
    try:
        number = float(str(value).strip())
    except (TypeError, ValueError):
        return 1.0
    from app.core.ai_policy import APPROVAL_THRESHOLD_MIN

    return min(1.0, max(APPROVAL_THRESHOLD_MIN, number))


class DbPolicyConfigPort:
    def __init__(self, sessions=None):
        self._sessions = sessions or _default_sessions()

    async def load(self, *, organization_id: str) -> OrgAIPolicy:
        async with self._sessions() as db:
            return await self.read(db, organization_id)

    @staticmethod
    async def read(db, organization_id: str) -> OrgAIPolicy:
        """The organization's current policy, read in the caller's session."""
        from app.models.org import OrganizationORM, OrganizationSettingsORM

        org_status = (await db.execute(
            select(OrganizationORM.status).where(OrganizationORM.id == organization_id))).scalar_one_or_none()
        row = (await db.execute(select(OrganizationSettingsORM).where(
            OrganizationSettingsORM.organization_id == organization_id)
            .execution_options(populate_existing=True))).scalar_one_or_none()
        from app.core.ai_policy import APPROVAL_THRESHOLD_DEFAULT, stored_policy

        extra = ((row.settings or {}).get("ai_policy") if row else None) or {}
        # Missing values take the defaults (stored_policy), so a company that never saved its AI
        # settings gets automatic answers like a new one.
        allowed = frozenset(t for t in stored_policy(row.settings if row else None).auto_allowed_types
                            if t in PROPOSAL_TYPES)
        try:
            ttl = min(720, max(1, int(extra.get("proposal_ttl_hours", 72))))
        except (TypeError, ValueError):
            ttl = 72
        from app.core.ai_policy import POLICY_VERSION

        return OrgAIPolicy(
            policy_version=POLICY_VERSION,
            org_status=org_status or "closed",                 # unknown organization: treat as closed
            ai_enabled=bool(row.ai_enabled) if row else True,
            auto_execute_enabled=bool(row.auto_resolve_enabled) if row else True,
            approval_threshold=parse_threshold(row.human_approval_threshold if row else APPROVAL_THRESHOLD_DEFAULT),
            auto_allowed_types=allowed,
            auto_resolve_after_reply=extra.get("auto_resolve_after_reply") is True,
            proposal_ttl_hours=ttl,
        )


def classify_retrieval_error(exc: BaseException) -> tuple[str, bool]:
    """(code, retryable) for a failed knowledge search."""
    from app.services.rag_service import classify_embedding_error

    if isinstance(exc, ValueError):
        return "invalid_query", False
    code, _ = classify_embedding_error(exc)
    if code == "embedding_rejected":
        return code, False
    names = {type(e).__name__ for e in (exc, exc.__cause__, exc.__context__) if e is not None}
    if any("Qdrant" in n or "Unexpected" in n or "ResponseHandling" in n for n in names):
        return "qdrant_unavailable", True
    return code if code == "embedding_unavailable" else "search_unavailable", True


class RagRetrievalPort:
    """Org/env-scoped knowledge search through ``rag_service.search_knowledge`` (unchanged), with
    one retry for transient failures (§21.1)."""

    def __init__(self, sessions=None, retry_delay: float = RETRIEVAL_RETRY_DELAY_SECONDS):
        self._sessions = sessions or _default_sessions()
        self._retry_delay = retry_delay

    async def search(self, *, organization_id: str, environment: str, query: str, top_k: int):
        """``rag_service.SearchOutcome`` (results + number of live indexes)."""
        from app.services import rag_service

        if not organization_id:
            raise RetrievalUnavailable("invalid_query", retryable=False)
        for attempt in (1, 2):
            try:
                async with self._sessions() as db:
                    outcome = await rag_service.search_knowledge_detailed(
                        query, top_k=top_k, organization_id=organization_id, environment=environment, db=db)
            except Exception as exc:
                code, retryable = classify_retrieval_error(exc)
                logger.warning("ai.retrieval.failed", extra={"code": code, "attempt": attempt,
                                                              "error_class": type(exc).__name__})
                if not retryable or attempt == 2:
                    raise RetrievalUnavailable(code, retryable=retryable) from None
                await asyncio.sleep(self._retry_delay)
                continue
            # rag_service.search_knowledge filters by organization and environment in Qdrant and
            # re-checks every hit (organization, environment, live index) itself.
            return outcome
        raise RetrievalUnavailable("search_unavailable", retryable=True)
