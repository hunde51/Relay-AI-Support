"""AI policy (doc 27 — LangGraph rebuild phase P5; docs/recovery/langgraph-all.md §17; D4, D9).

The single place that decides, from structured facts, what an AI run may propose and what
needs a person:

- ``eligibility``         — should the run produce anything at all (§12.2)
- ``risk_level``          — floors R1–R7; the highest wins (§17.4)
- ``select_proposal``     — rules S2–S12 without S8, first match wins (§17.3, doc 31)
- ``composite_confidence``— the minimum of independent signals (§17.7)
- ``decide_approval``     — rules A1–A7: approval is required if any holds (§17.5)
- ``may_auto_execute``    — re-checked at execution time before any automatic action (§17.6)

Pure: no I/O, no clock, no randomness — identical inputs give identical outputs, and every
decision carries machine reason codes plus ``POLICY_VERSION``. The LLM's output reaches this
module only as normalized labels and flags; it can make an outcome *more* cautious (e.g.
``recommends_human``) but never less. Like the other ``core/*_policy.py`` modules, it imports
nothing from the database or services.
"""
from __future__ import annotations

from dataclasses import dataclass, field
from typing import Literal

from pydantic import BaseModel, ConfigDict, Field, ValidationError, field_validator

from app.ai_engine.workflow.state import (
    ApprovalDecision, CustomerSignals, Eligibility, Evidence, Grounding, OrgAIPolicy, PolicyPlan,
    ProposalDraft, TicketAnalysis, TicketSnapshot, Validation,
)

POLICY_VERSION = "2026-12.3"      # .3: answers on their own at ≥ 70 % confidence; otherwise a handover to the team      # .2: P9 evaluation (doc 31): S8 retired, sign-off covers clarifying questions

# Requests that always go to a person and are never automated (organizations cannot remove any).
SENSITIVE_ACTIONS = frozenset({"refund", "cancellation", "account_change", "data_request", "security_report", "legal"})
# Requests about the customer's account or personal data: risky when the identity is unverified.
ACCOUNT_DATA_ACTIONS = frozenset({"account_change", "data_request", "cancellation", "refund"})
RISKY_CATEGORIES = frozenset({"billing", "account", "unknown"})
RISKY_SENTIMENTS = frozenset({"angry", "frustrated", "unknown"})
CUSTOMER_VISIBLE = frozenset({"customer_reply", "clarifying_question"})
HANDOVER_TYPES = frozenset({"internal_note", "escalation"})
# Confidence the AI needs before it answers on its own (organization_settings.human_approval_threshold).
APPROVAL_THRESHOLD_DEFAULT = 0.70
APPROVAL_THRESHOLD_MIN = 0.70
AUTOMATABLE_TYPES = ("internal_note", "escalation", "clarifying_question", "customer_reply")
RESOLVABLE_ACTIONS = frozenset({"question", "how_to"})
EVIDENCE_CONFIDENCE = {"sufficient": 1.0, "weak": 0.6, "none": 0.0, "failed": 0.0, "skipped": 0.0}
SPAM_CONFIDENCE = 0.9
REPEAT_THRESHOLD = 2                      # reopens or escalations in 90 days → escalate
_RISK_ORDER = {"low": 0, "medium": 1, "high": 2}

MANUAL_TRIGGER = "manual"


# ── Organization settings (``organization_settings.settings["ai_policy"]``) ───────────────────

class OrgAIPolicySettings(BaseModel):
    """The validated JSON part of an organization's AI policy. The switches ``ai_enabled``,
    ``auto_resolve_enabled`` (= automatic execution) and ``human_approval_threshold`` stay in their
    existing columns."""

    model_config = ConfigDict(extra="forbid")

    # On by default (owner decision 2026-12-25): the AI answers from the knowledge base by itself
    # when every rule passes and its confidence reaches the threshold; anything else is handed over.
    auto_allowed_types: list[Literal["internal_note", "escalation", "clarifying_question", "customer_reply"]] = ["customer_reply"]
    auto_resolve_after_reply: bool = False
    # Channels whose tickets and customer messages start an AI run on their own (D12, doc 33).
    auto_trigger_channels: list[Literal["widget", "api", "email"]] = ["widget", "api"]
    proposal_ttl_hours: int = Field(default=72, ge=1, le=720)

    @field_validator("auto_allowed_types", "auto_trigger_channels")
    @classmethod
    def _unique(cls, values: list) -> list:
        return list(dict.fromkeys(values))


def stored_policy(org_settings: dict | None) -> OrgAIPolicySettings:
    """An organization's stored ``settings["ai_policy"]`` as valid values: anything invalid falls
    back to its default, field by field (never to something looser)."""
    stored = (org_settings or {}).get("ai_policy")
    stored = stored if isinstance(stored, dict) else {}
    values = {}
    if "auto_allowed_types" in stored:
        # What the company chose, minus what is not valid; never the (looser) default instead.
        raw = stored["auto_allowed_types"]
        values["auto_allowed_types"] = [t for t in dict.fromkeys(raw) if t in AUTOMATABLE_TYPES] \
            if isinstance(raw, list) else []
    for name in OrgAIPolicySettings.model_fields:
        if name in stored and name not in values:
            try:
                values[name] = getattr(OrgAIPolicySettings(**{name: stored[name]}), name)
            except ValidationError:
                pass
    return OrgAIPolicySettings(**values)


# ── Inputs ────────────────────────────────────────────────────────────────────────────────────

@dataclass(frozen=True)
class PolicyInputs:
    ticket: TicketSnapshot
    customer: CustomerSignals | None
    org: OrgAIPolicy
    analysis: TicketAnalysis | None
    evidence: Evidence
    trigger: str

    @property
    def markers(self) -> tuple[str, ...]:
        return tuple(self.ticket.injection_markers) + tuple(self.evidence.injection_markers)


# ── Eligibility (§12.2) ───────────────────────────────────────────────────────────────────────

def eligibility(ticket: TicketSnapshot, org: OrgAIPolicy, trigger: str) -> Eligibility:
    if org.org_status != "active":
        return Eligibility(eligible=False, reason="org_inactive")
    if not org.ai_enabled:
        return Eligibility(eligible=False, reason="ai_disabled")
    if ticket.status == "closed":
        return Eligibility(eligible=False, reason="ticket_closed")
    if trigger != MANUAL_TRIGGER and (not ticket.turns or ticket.turns[-1].role != "customer"):
        return Eligibility(eligible=False, reason="no_customer_message")
    return Eligibility(eligible=True)


# ── Risk (§17.4) ──────────────────────────────────────────────────────────────────────────────

def _max_risk(levels) -> str:
    return max(levels, key=_RISK_ORDER.__getitem__, default="low")


def risk_level(i: PolicyInputs, draft: ProposalDraft | None = None) -> tuple[str, tuple[str, ...]]:
    """(risk, reason codes). Every rule that applies is listed; the highest floor wins."""
    a = i.analysis
    category = a.category if a else "unknown"
    sentiment = a.sentiment if a else "unknown"
    action = a.requested_action if a else "other"
    found: list[tuple[str, str]] = []
    if i.markers:
        found.append(("high", "R1:injection_markers"))
    if action in SENSITIVE_ACTIONS:
        found.append(("high", f"R2:sensitive_action:{action}"))
    if (i.customer is not None and i.customer.identity_verified is False
            and (action in ACCOUNT_DATA_ACTIONS or category == "account")):
        found.append(("high", "R3:unverified_identity"))
    if category in RISKY_CATEGORIES:
        found.append(("medium", f"R4:category:{category}"))
    if sentiment in RISKY_SENTIMENTS:
        found.append(("medium", f"R5:sentiment:{sentiment}"))
    if i.evidence.status == "weak":
        found.append(("medium", "R6:weak_evidence"))
    if draft is not None and draft.evidence_conflict:
        found.append(("medium", "R6:evidence_conflict"))
    return _max_risk(level for level, _ in found), tuple(code for _, code in found)


# ── Proposal type (§17.3) ─────────────────────────────────────────────────────────────────────

def select_proposal(i: PolicyInputs) -> PolicyPlan:
    """First matching rule wins. S1 (not eligible) is handled before this by routing."""
    a, e = i.analysis, i.evidence
    risk, risk_reasons = risk_level(i)

    def plan(kind: str, *reasons: str) -> PolicyPlan:
        return PolicyPlan(proposal_type=kind, risk_level=risk, reasons=tuple(reasons) + risk_reasons,
                          policy_version=POLICY_VERSION)

    if a is not None and a.is_spam and a.confidence >= SPAM_CONFIDENCE:
        return plan("no_action", "S2:spam")
    if a is None:
        return plan("internal_note", "S3:analysis_unavailable")
    if e.status == "failed":
        return plan("internal_note", "S4:knowledge_unavailable")
    if a.requested_action in SENSITIVE_ACTIONS:
        return plan("escalation", f"S5:sensitive_action:{a.requested_action}")
    human = []
    if a.recommends_human:
        human.append("S6:human_requested")
    if a.sentiment == "angry":
        human.append("S6:angry")
    c = i.customer
    if c is not None and (c.reopens_90d >= REPEAT_THRESHOLD or c.escalations_90d >= REPEAT_THRESHOLD):
        human.append("S6:repeat_issue")
    if i.ticket.sla_breached:
        human.append("S6:sla_breached")
    if human:
        return plan("escalation", *human)
    if e.status == "sufficient":
        return plan("customer_reply", "S7:evidence_sufficient")
    if e.status == "weak":
        # S8 (weak + missing information → clarifying question) was retired after the P9 evaluation:
        # the analysis does not see the documents, so it asked for account details the answer did
        # not need. The reply is tried first; if the documents do not answer, a person gets a note.
        return plan("customer_reply", "S9:evidence_weak")
    if a.missing_information:
        return plan("clarifying_question", "S10:no_evidence_missing_info")
    if a.urgency == "high":
        return plan("escalation", "S11:no_evidence_urgent")
    return plan("internal_note", f"S12:no_evidence:{e.reason or 'none'}")


# ── Confidence and approval (§17.5, §17.7) ────────────────────────────────────────────────────

def composite_confidence(i: PolicyInputs, plan: PolicyPlan, draft: ProposalDraft | None) -> float:
    """The minimum of independent signals: any weak one blocks automation. The model's own
    confidence is one input, never the gate on its own."""
    if draft is None:
        return 0.0
    analysis_conf = i.analysis.confidence if i.analysis else 0.0
    signals = [analysis_conf, draft.self_confidence]
    if plan.proposal_type == "customer_reply":
        signals.append(EVIDENCE_CONFIDENCE.get(i.evidence.status, 0.0))
    return round(min(signals), 4)


def decide_approval(
    i: PolicyInputs,
    plan: PolicyPlan,
    draft: ProposalDraft | None,
    validation: Validation | None,
    grounding: Grounding | None,
    *,
    grounding_check: bool = False,
) -> ApprovalDecision:
    """Approval is required if any of A1–A7 holds (or validation did not pass).

    The rules judge the type that was actually drafted: when a draft was downgraded to a template
    handoff (doc 28), that is an internal note or escalation, not the planned reply."""
    if draft is not None and draft.proposal_type != plan.proposal_type:
        plan = plan.model_copy(update={"proposal_type": draft.proposal_type})
    if plan.proposal_type == "no_action":
        return ApprovalDecision(approval_required=False, confidence=i.analysis.confidence if i.analysis else 0.0,
                                reasons=("no_action",))
    confidence = composite_confidence(i, plan, draft)
    risk, _ = risk_level(i, draft)
    risk = _max_risk((risk, plan.risk_level))
    org = i.org
    reasons: list[str] = []
    if not org.auto_execute_enabled or plan.proposal_type not in org.auto_allowed_types:
        reasons.append("A1:not_automated")
    if _RISK_ORDER[risk] >= _RISK_ORDER["medium"]:
        reasons.append(f"A2:risk_{risk}")
    if validation is None or not validation.passed:
        reasons.append("validation_failed")
    else:
        reasons.extend(f"A3:warning:{issue.code}" for issue in validation.issues if issue.severity == "warn")
    if confidence < org.approval_threshold:
        reasons.append("A4:low_confidence")
    if draft is not None and draft.evidence_conflict:
        reasons.append("A5:evidence_conflict")
    if draft is not None and draft.generated_by == "template" and plan.proposal_type == "escalation":
        reasons.append("A7:template_escalation")
    # The check runs only when nothing else asks for a person, so "not checked" is a reason of its
    # own only then.
    if (grounding_check and plan.proposal_type in CUSTOMER_VISIBLE
            and (not grounding.supported if grounding is not None else not reasons)):
        reasons.append("A6:grounding_unverified")
    return ApprovalDecision(approval_required=bool(reasons), confidence=confidence, reasons=tuple(reasons))


# ── Automatic execution (§17.6), re-checked when the command runs ─────────────────────────────

@dataclass(frozen=True)
class ExecutionFacts:
    """What the command service knows about a proposal at execution time."""

    proposal_type: str
    proposal_status: str                  # must still be "pending"
    approval_required: bool
    risk_level: str
    evidence_status: str
    requested_action: str | None
    then_status: str | None = None
    grounded: bool = False                # the grounding check passed (customer-visible types only)
    confidence: float = 1.0               # composite, compared with the *current* org threshold
    auto_actions_on_ticket_today: int = 0
    reasons: tuple[str, ...] = field(default_factory=tuple)
    handover: bool = False                # RelayAI's template note handing the ticket to the team


def may_auto_resolve(facts: ExecutionFacts, org: OrgAIPolicy) -> bool:
    """Whether an automatic reply may also mark the ticket resolved."""
    return (facts.then_status == "resolved" and org.auto_resolve_after_reply
            and facts.requested_action in RESOLVABLE_ACTIONS)


def may_auto_execute(
    facts: ExecutionFacts,
    org: OrgAIPolicy,
    *,
    kill_switch_on: bool,
    customer_reply_signed_off: bool,
    max_auto_actions_per_ticket_per_day: int,
) -> tuple[bool, str | None]:
    """(allowed, reason it is not). ``kill_switch_on`` means automation is enabled platform-wide."""
    if not kill_switch_on:
        return False, "platform_disabled"
    if org.org_status != "active":
        return False, "org_inactive"
    if not org.ai_enabled:
        return False, "ai_disabled"
    if facts.handover:
        # The note that hands a ticket to the team is internal and written by RelayAI (it quotes
        # nothing the customer wrote), so risk and confidence do not hold it back: they are why it
        # exists. It still needs automatic mode, a pending proposal and the per-ticket cap.
        if not org.auto_execute_enabled:
            return False, "not_opted_in"
        if facts.proposal_type not in HANDOVER_TYPES:
            return False, "not_handover"
        if facts.proposal_status != "pending":
            return False, "not_pending"
        if facts.approval_required:
            return False, "approval_required"
        if facts.auto_actions_on_ticket_today >= max_auto_actions_per_ticket_per_day:
            return False, "ticket_auto_cap"
        return True, None
    if not org.auto_execute_enabled or facts.proposal_type not in org.auto_allowed_types:
        return False, "not_opted_in"
    if facts.proposal_type in CUSTOMER_VISIBLE and not customer_reply_signed_off:
        return False, f"{facts.proposal_type}_not_signed_off"
    if facts.proposal_status != "pending":
        return False, "not_pending"
    if facts.approval_required:
        return False, "approval_required"
    if facts.requested_action in SENSITIVE_ACTIONS:
        return False, "sensitive_action"
    if facts.risk_level != "low":
        return False, "risk_not_low"
    if facts.proposal_type == "customer_reply" and facts.evidence_status != "sufficient":
        return False, "evidence_not_sufficient"
    if facts.proposal_type in CUSTOMER_VISIBLE and not facts.grounded:
        return False, "grounding_unverified"
    if facts.confidence < org.approval_threshold:
        return False, "low_confidence"
    # A reply that would also resolve the ticket still goes out; the resolve is applied only when
    # ``may_auto_resolve`` allows it (2026-12-25: a good answer is never held back by the status).
    if facts.auto_actions_on_ticket_today >= max_auto_actions_per_ticket_per_day:
        return False, "ticket_auto_cap"
    return True, None
