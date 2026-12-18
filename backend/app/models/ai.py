from datetime import datetime

from sqlalchemy import Boolean, CheckConstraint, DateTime, ForeignKey, Index, Integer, JSON, String, Text, false, text
from sqlalchemy.orm import Mapped, mapped_column, relationship

from app.models.base import Base, make_id, utc_now

# Proposal statuses (§19.2). pending / approved / executing / executed / rejected existed before
# doc 29 and keep their meaning (D6); the others are new.
PROPOSAL_STATUSES = ("pending", "approved", "executing", "executed", "rejected", "expired", "superseded", "stale",
                     "canceled", "failed")
PROPOSAL_STATUSES_SQL = ", ".join(f"'{s}'" for s in PROPOSAL_STATUSES)
# The typed proposal (doc 29) of each legacy ``action_type``. Migration B backfilled existing rows
# with the same table; the v1 graph uses it for new rows, so the command service (doc 30), which
# executes by ``proposal_type``, can act on v1 proposals too.
PROPOSAL_TYPE_OF = {
    "draft_only": "customer_reply", "resolve": "customer_reply", "send_customer_reply": "customer_reply",
    "ask_customer": "clarifying_question",
    "escalate": "escalation",
    "add_internal_note": "internal_note", "create_internal_note": "internal_note",
    "no_action": "no_action",
}


class AIRunORM(Base):
    __tablename__ = "ai_runs"

    id: Mapped[str] = mapped_column(String, primary_key=True, default=lambda: make_id("AIR"))
    organization_id: Mapped[str] = mapped_column(ForeignKey("organizations.id"), nullable=False)
    ticket_id: Mapped[str] = mapped_column(ForeignKey("tickets.id"), nullable=False)
    status: Mapped[str] = mapped_column(String, default="queued", nullable=False)
    final_decision: Mapped[str | None] = mapped_column(String)
    confidence: Mapped[str | None] = mapped_column(String)
    risk_level: Mapped[str | None] = mapped_column(String)
    started_at: Mapped[datetime | None] = mapped_column(DateTime)
    completed_at: Mapped[datetime | None] = mapped_column(DateTime)
    error: Mapped[str | None] = mapped_column(Text)
    model_name: Mapped[str | None] = mapped_column(String)
    prompt_tokens: Mapped[int | None] = mapped_column(Integer)
    completion_tokens: Mapped[int | None] = mapped_column(Integer)
    # Doc 19: the usage period whose monthly_ai_run_limit seat this run reserved at start
    # (NULL = no reservation: unlimited, test, or already released after a failure).
    quota_period: Mapped[str | None] = mapped_column(String(7), nullable=True)
    created_at: Mapped[datetime] = mapped_column(DateTime, default=utc_now, nullable=False)
    # Run lifecycle (doc 24, LangGraph P2). A worker claims a queued run (queued → running,
    # attempt + 1) and holds it until lease_expires_at; the reaper recovers expired leases.
    attempt: Mapped[int] = mapped_column(Integer, default=0, server_default="0", nullable=False)
    max_attempts: Mapped[int] = mapped_column(Integer, default=3, server_default="3", nullable=False)
    lease_expires_at: Mapped[datetime | None] = mapped_column(DateTime)
    # When a queued run was last handed to the broker; the dispatcher re-sends stale ones.
    available_at: Mapped[datetime | None] = mapped_column(DateTime)
    trigger: Mapped[str] = mapped_column(String(32), default="manual", server_default="manual", nullable=False)
    requested_by_user_id: Mapped[str | None] = mapped_column(ForeignKey("users.id"))
    idempotency_key: Mapped[str | None] = mapped_column(String(255))
    # A trigger arrived while this run was running: run again when it finishes.
    rerun_requested: Mapped[bool] = mapped_column(Boolean, default=False, server_default=false(), nullable=False)
    error_code: Mapped[str | None] = mapped_column(String(64))
    canceled_at: Mapped[datetime | None] = mapped_column(DateTime)
    # v2 workflow (doc 29, migration B): versions used, the newest message the run saw, and a
    # text-free outcome record (reason codes, evidence ids and scores, validation / error codes).
    graph_version: Mapped[str | None] = mapped_column(String(32))
    prompt_version: Mapped[str | None] = mapped_column(String(255))
    policy_version: Mapped[str | None] = mapped_column(String(32))
    context_cursor_message_id: Mapped[str | None] = mapped_column(String)
    thought_tokens: Mapped[int | None] = mapped_column(Integer)
    duration_ms: Mapped[int | None] = mapped_column(Integer)
    outcome: Mapped[dict | None] = mapped_column(JSON)

    ticket: Mapped["TicketORM"] = relationship(back_populates="ai_runs")
    steps: Mapped[list["AIStepORM"]] = relationship(back_populates="ai_run")
    tool_calls: Mapped[list["AIToolCallORM"]] = relationship(back_populates="ai_run")
    suggested_actions: Mapped[list["AISuggestedActionORM"]] = relationship(back_populates="ai_run")

    __table_args__ = (
        Index("ix_ai_runs_ticket_id_created_at", "ticket_id", "created_at"),
        Index("ix_ai_runs_organization_id", "organization_id"),
        Index("ix_ai_runs_status_lease", "status", "lease_expires_at"),
        # One active run per ticket (doc 24): concurrent triggers coalesce instead of stacking.
        Index("uq_ai_runs_one_active_per_ticket", "ticket_id", unique=True,
              postgresql_where=text("status IN ('queued', 'running')"),
              sqlite_where=text("status IN ('queued', 'running')")),
        Index("uq_ai_runs_org_idempotency_key", "organization_id", "idempotency_key", unique=True,
              postgresql_where=text("idempotency_key IS NOT NULL"),
              sqlite_where=text("idempotency_key IS NOT NULL")),
        CheckConstraint(
            "status IN ('queued', 'running', 'completed', 'needs_review', 'no_action', 'skipped', "
            "'failed', 'canceled')",
            name="ck_ai_runs_status",
        ),
    )


class AIStepORM(Base):
    __tablename__ = "ai_steps"

    id: Mapped[str] = mapped_column(String, primary_key=True, default=lambda: make_id("AIS"))
    ai_run_id: Mapped[str] = mapped_column(ForeignKey("ai_runs.id"), nullable=False)
    organization_id: Mapped[str] = mapped_column(ForeignKey("organizations.id"), nullable=False, index=True)
    step_name: Mapped[str] = mapped_column(String, nullable=False)
    status: Mapped[str] = mapped_column(String, default="completed", nullable=False)
    input_summary: Mapped[str | None] = mapped_column(Text)
    output: Mapped[dict | None] = mapped_column(JSON)
    confidence: Mapped[str | None] = mapped_column(String)
    started_at: Mapped[datetime | None] = mapped_column(DateTime)
    completed_at: Mapped[datetime | None] = mapped_column(DateTime)
    error: Mapped[str | None] = mapped_column(Text)
    attempt: Mapped[int | None] = mapped_column(Integer)
    duration_ms: Mapped[int | None] = mapped_column(Integer)
    created_at: Mapped[datetime] = mapped_column(DateTime, default=utc_now, nullable=False)

    ai_run: Mapped["AIRunORM"] = relationship(back_populates="steps")

    __table_args__ = (Index("ix_ai_steps_ai_run_id_created_at", "ai_run_id", "created_at"),)


class AIToolCallORM(Base):
    __tablename__ = "ai_tool_calls"

    id: Mapped[str] = mapped_column(String, primary_key=True, default=lambda: make_id("AIT"))
    ai_run_id: Mapped[str] = mapped_column(ForeignKey("ai_runs.id"), nullable=False)
    organization_id: Mapped[str] = mapped_column(ForeignKey("organizations.id"), nullable=False, index=True)
    step_id: Mapped[str | None] = mapped_column(ForeignKey("ai_steps.id"))
    tool_name: Mapped[str] = mapped_column(String, nullable=False)
    arguments: Mapped[dict | None] = mapped_column(JSON)
    result: Mapped[dict | None] = mapped_column(JSON)
    status: Mapped[str] = mapped_column(String, default="completed", nullable=False)
    error: Mapped[str | None] = mapped_column(Text)
    created_at: Mapped[datetime] = mapped_column(DateTime, default=utc_now, nullable=False)

    ai_run: Mapped["AIRunORM"] = relationship(back_populates="tool_calls")
    step: Mapped["AIStepORM | None"] = relationship()

    __table_args__ = (Index("ix_ai_tool_calls_ai_run_id", "ai_run_id"),)


class AISuggestedActionORM(Base):
    __tablename__ = "ai_suggested_actions"

    id: Mapped[str] = mapped_column(String, primary_key=True, default=lambda: make_id("ACT"))
    ai_run_id: Mapped[str] = mapped_column(ForeignKey("ai_runs.id"), nullable=False)
    organization_id: Mapped[str] = mapped_column(ForeignKey("organizations.id"), nullable=False, index=True)
    environment: Mapped[str] = mapped_column(String(16), default="production", server_default="production",
                                             nullable=False)
    ticket_id: Mapped[str] = mapped_column(ForeignKey("tickets.id"), nullable=False)
    action_type: Mapped[str] = mapped_column(String, nullable=False)
    payload: Mapped[dict | None] = mapped_column(JSON)
    risk_level: Mapped[str] = mapped_column(String, default="low", nullable=False)
    requires_approval: Mapped[bool] = mapped_column(Boolean, default=True, nullable=False)
    approval_status: Mapped[str] = mapped_column(String, default="pending", nullable=False)
    approved_by_user_id: Mapped[str | None] = mapped_column(ForeignKey("users.id"))
    approved_at: Mapped[datetime | None] = mapped_column(DateTime)
    rejected_by_user_id: Mapped[str | None] = mapped_column(ForeignKey("users.id"))
    rejected_at: Mapped[datetime | None] = mapped_column(DateTime)
    created_at: Mapped[datetime] = mapped_column(DateTime, default=utc_now, nullable=False)
    # Proposal lifecycle (doc 29, migration B; D6). ``action_type`` keeps the v1 names so the
    # existing approve / execute flow works until the P8 command layer.
    proposal_type: Mapped[str | None] = mapped_column(String(32))
    approval_reasons: Mapped[list | None] = mapped_column(JSON)
    context_cursor_message_id: Mapped[str | None] = mapped_column(String)
    context_ticket_status: Mapped[str | None] = mapped_column(String(32))
    expires_at: Mapped[datetime | None] = mapped_column(DateTime)
    revision: Mapped[int] = mapped_column(Integer, default=1, server_default="1", nullable=False)
    parent_id: Mapped[str | None] = mapped_column(ForeignKey("ai_suggested_actions.id"))
    superseded_by_id: Mapped[str | None] = mapped_column(ForeignKey("ai_suggested_actions.id"))
    decision_mode: Mapped[str | None] = mapped_column(String(16))           # human | auto
    executed_by_user_id: Mapped[str | None] = mapped_column(ForeignKey("users.id"))
    executed_at: Mapped[datetime | None] = mapped_column(DateTime)
    execution_result: Mapped[dict | None] = mapped_column(JSON)
    error_code: Mapped[str | None] = mapped_column(String(64))
    policy_version: Mapped[str | None] = mapped_column(String(32))
    prompt_version: Mapped[str | None] = mapped_column(String(64))
    model_name: Mapped[str | None] = mapped_column(String)

    ai_run: Mapped["AIRunORM"] = relationship(back_populates="suggested_actions")

    __table_args__ = (
        Index("ix_ai_suggested_actions_ticket_id", "ticket_id"),
        Index("ix_ai_suggested_actions_org_status_created", "organization_id", "approval_status", "created_at"),
        CheckConstraint(f"approval_status IN ({PROPOSAL_STATUSES_SQL})", name="ck_ai_suggested_actions_status"),
    )


class AIResponseORM(Base):
    __tablename__ = "ai_responses"

    id: Mapped[str] = mapped_column(String, primary_key=True, default=lambda: make_id("RSP"))
    ai_run_id: Mapped[str] = mapped_column(ForeignKey("ai_runs.id"), nullable=False)
    organization_id: Mapped[str] = mapped_column(ForeignKey("organizations.id"), nullable=False, index=True)
    ticket_id: Mapped[str] = mapped_column(ForeignKey("tickets.id"), nullable=False)
    body: Mapped[str] = mapped_column(Text, nullable=False)
    citations: Mapped[dict | None] = mapped_column(JSON)
    confidence: Mapped[str | None] = mapped_column(String)
    created_at: Mapped[datetime] = mapped_column(DateTime, default=utc_now, nullable=False)


class AIToolDefinitionORM(Base):
    __tablename__ = "ai_tool_definitions"

    id: Mapped[str] = mapped_column(String, primary_key=True, default=lambda: make_id("TDL"))
    name: Mapped[str] = mapped_column(String, nullable=False, unique=True)
    description: Mapped[str | None] = mapped_column(String)
    signature: Mapped[dict | None] = mapped_column(JSON)
    tool_type: Mapped[str] = mapped_column(String, default="read", nullable=False)
    is_active: Mapped[bool] = mapped_column(Boolean, default=True, nullable=False)

    __table_args__ = (Index("ix_ai_tool_definitions_name", "name"),)


# resolve forward references
from app.models.ticket import TicketORM  # noqa: E402
