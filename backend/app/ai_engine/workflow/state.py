"""Workflow state (docs/recovery/langgraph-all.md §13).

The top level is a ``TypedDict`` (LangGraph channels, reducers for ``usage`` and ``errors``);
values are frozen Pydantic models validated when a node builds them and serializable with
``model_dump(mode="json")``. Nothing executable or secret lives here: sessions, clients, ports and
settings are in the runtime context (``context.WorkflowContext``).

Each key has exactly one writer per step (writer map, §13.3); nodes return only their own keys.
"""
from __future__ import annotations

import operator
from datetime import datetime
from typing import Annotated, Literal, TypedDict

from pydantic import BaseModel, ConfigDict, Field

Environment = Literal["test", "production"]
Trigger = Literal["manual", "widget_ticket", "widget_message", "api_ticket", "api_message", "email", "rerun"]
Category = Literal["billing", "technical", "account", "general", "unknown"]
Sentiment = Literal["positive", "neutral", "frustrated", "angry", "unknown"]
Urgency = Literal["low", "medium", "high", "unknown"]
RequestedAction = Literal["question", "how_to", "bug_report", "complaint", "refund", "cancellation",
                          "account_change", "data_request", "security_report", "legal", "other"]
EvidenceStatus = Literal["sufficient", "weak", "none", "failed", "skipped"]
ProposalType = Literal["customer_reply", "clarifying_question", "internal_note", "escalation", "no_action"]
RiskLevel = Literal["low", "medium", "high"]
TurnRole = Literal["customer", "agent", "ai", "system"]

# Size limits (§13.5). The ports clip text to them; the models refuse anything larger.
TURN_MAX_CHARS = 2_000
TITLE_MAX_CHARS = 200
DRAFT_MAX_CHARS = 4_000


class Frozen(BaseModel):
    model_config = ConfigDict(frozen=True, extra="forbid")


class Turn(Frozen):
    message_id: str
    role: TurnRole
    text: str = Field(max_length=TURN_MAX_CHARS)        # clipped and redacted by the port
    created_at: datetime


class TicketSnapshot(Frozen):
    ticket_id: str
    organization_id: str
    environment: Environment
    title: str = Field(max_length=TITLE_MAX_CHARS)
    status: Literal["open", "in_progress", "waiting_on_customer", "resolved", "closed"]
    priority: Literal["low", "medium", "high", "critical"]
    category: Literal["billing", "technical", "general", "account"]
    source: Literal["manual", "api", "widget", "email_gmail", "email_outlook"]
    customer_id: str | None
    created_at: datetime
    sla_due_at: datetime | None
    sla_breached: bool                                   # deterministic, never the LLM's guess
    turns: tuple[Turn, ...]                              # public messages only, oldest → newest
    omitted_turns: int = 0                               # older public messages left out by the budget
    latest_customer_text: str | None
    context_cursor: str | None                           # id of the newest public message read
    redactions: int = 0                                  # how many values were masked (never which)
    injection_markers: tuple[str, ...] = ()              # found in the customer's text (markers.py)


class CustomerSignals(Frozen):
    status: Literal["ok", "none", "unavailable"]
    prior_tickets_90d: int = 0
    open_tickets: int = 0
    escalations_90d: int = 0                             # ticket_escalated events
    reopens_90d: int = 0                                 # ticket_reopened events
    identity_verified: bool | None = None                # widget visitors: False (doc 15)


class OrgAIPolicy(Frozen):
    policy_version: str
    org_status: Literal["active", "suspended", "closing", "closed"]
    ai_enabled: bool
    auto_execute_enabled: bool                           # organization_settings.auto_resolve_enabled
    approval_threshold: float = Field(ge=0.70, le=1.00)
    auto_allowed_types: frozenset[ProposalType] = frozenset()
    auto_resolve_after_reply: bool = False
    proposal_ttl_hours: int = Field(default=72, ge=1, le=720)


class Eligibility(Frozen):
    eligible: bool
    reason: str | None = None                            # org_inactive | ai_disabled | ticket_closed | …


class TicketAnalysis(Frozen):
    category: Category
    intent: str = Field(pattern=r"^[a-z0-9_]{1,64}$")
    requested_action: RequestedAction
    sentiment: Sentiment
    urgency: Urgency
    language: str = Field(pattern=r"^(?:[a-z]{2}(?:-[A-Z]{2})?|und)$")   # "und" = undetermined
    missing_information: tuple[str, ...] = Field(default=(), max_length=5)
    is_spam: bool = False
    recommends_human: bool = False
    confidence: float = Field(ge=0.0, le=1.0)


class EvidenceItem(Frozen):
    index: int                                           # the [N] shown to the model (context_index)
    chunk_id: str
    document_id: str
    version_id: str
    title: str
    score: float
    citation: dict                                       # rag_service citation (doc/version/chunk/pages)


class Evidence(Frozen):
    status: EvidenceStatus
    reason: str | None = None                            # kb_empty | below_threshold | qdrant_unavailable | …
    top_score: float | None = None
    items: tuple[EvidenceItem, ...] = ()                 # build_context(...).used_results only
    context_text: str = ""                               # escaped <document> blocks
    injection_markers: tuple[str, ...] = ()


class PolicyPlan(Frozen):
    proposal_type: ProposalType
    risk_level: RiskLevel
    reasons: tuple[str, ...]                             # machine codes, e.g. "sensitive_action:refund"
    policy_version: str


class CitationRef(Frozen):
    index: int
    chunk_id: str


class ProposalDraft(Frozen):
    proposal_type: ProposalType
    body: str = Field(max_length=DRAFT_MAX_CHARS)
    citations: tuple[CitationRef, ...] = ()
    answerable: bool = True
    evidence_conflict: bool = False
    then_status: Literal["waiting_on_customer", "resolved"] | None = None
    escalation_team: Literal["billing", "technical", "account", "general"] | None = None
    self_confidence: float = Field(ge=0.0, le=1.0)
    generated_by: Literal["llm", "template"]


class ValidationIssue(Frozen):
    code: str                                            # citation_out_of_range, secret_pattern, …
    severity: Literal["block", "warn"]


class Validation(Frozen):
    passed: bool
    issues: tuple[ValidationIssue, ...] = ()


class Grounding(Frozen):
    supported: bool
    unsupported_claims: int = 0


class ApprovalDecision(Frozen):
    approval_required: bool
    confidence: float
    reasons: tuple[str, ...]


class NodeError(Frozen):
    node: str
    code: str                                            # ai_timeout | ai_rate_limited | schema_invalid | …
    retryable: bool


class Usage(Frozen):
    """LLM usage. ``output_tokens`` already includes ``thought_tokens`` (Gemini reports thinking
    tokens inside the output count; they are listed separately, never added twice)."""

    llm_calls: int = 0
    input_tokens: int = 0
    output_tokens: int = 0
    thought_tokens: int = 0

    def __add__(self, other: "Usage") -> "Usage":
        return Usage(llm_calls=self.llm_calls + other.llm_calls,
                     input_tokens=self.input_tokens + other.input_tokens,
                     output_tokens=self.output_tokens + other.output_tokens,
                     thought_tokens=self.thought_tokens + other.thought_tokens)


def add_usage(left: Usage | None, right: Usage | None) -> Usage:
    """Reducer: parallel LLM nodes add their usage up."""
    return (left or Usage()) + (right or Usage())


class RunOutcome(TypedDict):
    status: Literal["skipped", "no_action", "proposed", "handoff"]
    eligibility: Eligibility
    plan: PolicyPlan | None
    draft: ProposalDraft | None
    approval: ApprovalDecision | None
    evidence_refs: list[dict]                            # ids, versions, scores; never text
    context_cursor: str | None
    versions: dict[str, str]                             # graph, prompts, policy, model
    # For finalize (P7, doc 29): staleness and expiry of the proposal; codes only, never text.
    ticket_status: str | None
    proposal_ttl_hours: int
    validation_codes: list[str]
    auto_facts: dict                                     # for ai_policy.may_auto_execute (P10)


class RunInput(TypedDict):
    run_id: str
    organization_id: str
    environment: Environment
    ticket_id: str
    trigger: Trigger
    attempt: int


class WorkflowState(RunInput, total=False):
    ticket: TicketSnapshot
    customer: CustomerSignals
    policy_config: OrgAIPolicy
    eligibility: Eligibility
    analysis: TicketAnalysis | None
    evidence: Evidence
    plan: PolicyPlan
    draft: ProposalDraft | None
    validation: Validation | None
    grounding: Grounding | None
    repairs: int
    approval: ApprovalDecision
    handover: bool                                       # the run handed the ticket to the team
    outcome: RunOutcome
    usage: Annotated[Usage, add_usage]
    errors: Annotated[list[NodeError], operator.add]


class WorkflowOutput(TypedDict, total=False):
    outcome: RunOutcome
    usage: Usage
    errors: list[NodeError]


# Writer map (§13.3): the only node(s) allowed to write each key. Checked by tests and by
# ``assert_writes`` in the instrumentation decorator.
WRITERS: dict[str, tuple[str, ...]] = {
    "ticket": ("load_context",),
    "customer": ("load_context",),
    "policy_config": ("load_context",),
    "eligibility": ("check_eligibility",),
    "analysis": ("analyze_ticket",),
    "evidence": ("retrieve_evidence",),
    "plan": ("apply_policy",),
    "draft": ("generate_proposal", "repair_proposal", "downgrade_to_handoff", "hand_over"),
    "validation": ("validate_proposal", "downgrade_to_handoff", "hand_over"),
    "grounding": ("verify_grounding",),
    "repairs": ("repair_proposal",),
    "approval": ("decide_approval", "hand_over"),
    "handover": ("hand_over",),
    "outcome": ("build_outcome",),
    "usage": ("analyze_ticket", "generate_proposal", "repair_proposal", "verify_grounding"),
    "errors": ("*",),                                    # any node may append an error
}
