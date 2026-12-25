"""``apply_policy`` and ``decide_approval`` (docs/recovery/langgraph-all.md §12.5, §12.11; doc 27).

Thin wrappers around ``core.ai_policy``: the nodes only assemble the inputs from state. Neither
uses the LLM or any external service.
"""
from __future__ import annotations

from app.ai_engine.workflow.journal import instrumented
from app.ai_engine.workflow.state import ApprovalDecision, ProposalDraft, Validation
from app.ai_engine.workflow.validators import BODY_LIMITS
from app.core import ai_policy


def policy_inputs(state) -> ai_policy.PolicyInputs:
    return ai_policy.PolicyInputs(
        ticket=state["ticket"],
        customer=state.get("customer"),
        org=state["policy_config"],
        analysis=state.get("analysis"),
        evidence=state["evidence"],
        trigger=state["trigger"],
    )


def _plan_summary(update: dict) -> dict:
    plan = update["plan"]
    return {"proposal_type": plan.proposal_type, "risk_level": plan.risk_level, "reasons": list(plan.reasons),
            "policy_version": plan.policy_version}


@instrumented("apply_policy", summarize=_plan_summary)
async def apply_policy(state, runtime) -> dict:
    return {"plan": ai_policy.select_proposal(policy_inputs(state))}


def _approval_summary(update: dict) -> dict:
    approval = update["approval"]
    return {"approval_required": approval.approval_required, "confidence": approval.confidence,
            "reasons": list(approval.reasons)}


@instrumented("decide_approval", summarize=_approval_summary)
async def decide_approval(state, runtime) -> dict:
    return {"approval": ai_policy.decide_approval(
        policy_inputs(state), state["plan"], state.get("draft"), state.get("validation"), state.get("grounding"),
        grounding_check=runtime.context.settings.grounding_check,
    )}


# ── Handover (2026-12-25): in automatic mode the AI answers or a person does ──────────────────

# Why the AI did not answer, in words for the team. Codes not listed are shown as they are.
_REASON_TEXT = {
    "A4:low_confidence": None,                            # written with the numbers, see below
    "A1:not_automated": None,                             # only meaningful for answers, see below
    "A2:risk_medium": "the request looks risky",
    "A2:risk_high": "the request is high-risk",
    "validation_failed": "its draft did not pass RelayAI's checks",
    "A5:evidence_conflict": "your documents disagree with each other",
    "A6:grounding_unverified": "the answer could not be confirmed against your documents",
    "A7:template_escalation": "it could not prepare an answer",
    "S3:analysis_unavailable": "the ticket could not be analysed",
    "S4:knowledge_unavailable": "the knowledge search was unavailable",
    "S6:human_requested": "the customer asked for a person",
    "S6:angry": "the customer seems upset",
    "S6:repeat_issue": "the customer has had this problem before",
    "S6:sla_breached": "the ticket is past its response deadline",
    "S9:evidence_weak": "your documents only partly answer the question",
    "S10:no_evidence_missing_info": "your documents have no answer and details are missing",
    "S11:no_evidence_urgent": "the ticket is urgent and your documents have no answer",
}


def _reason_words(code: str) -> str | None:
    if code in _REASON_TEXT:
        return _REASON_TEXT[code]
    if code.startswith("S5:sensitive_action:"):
        return f"the customer asks about a {code.rsplit(':', 1)[1].replace('_', ' ')}, which a person handles"
    if code.startswith("S12:no_evidence"):
        return "your knowledge base has no answer to this"
    if code.startswith("R2:sensitive_action:") or code.startswith("R1:") or code.startswith("R3:"):
        return {"R1": "the message contains instructions aimed at the AI",
                "R3": "the customer's identity is not verified"}.get(code[:2])
    return None


def handover_wanted(state, settings) -> bool:
    """Automatic mode (platform and company) and the AI may not do what it planned by itself."""
    plan, approval, org = state.get("plan"), state.get("approval"), state.get("policy_config")
    return bool(settings.auto_execution and org is not None and org.auto_execute_enabled
                and plan is not None and plan.proposal_type != "no_action"
                and approval is not None and approval.approval_required)


def handover_body(state) -> str:
    """The note for the team. Like the template handoff it quotes nothing the customer wrote."""
    plan, approval, org = state["plan"], state["approval"], state["policy_config"]
    evidence, analysis = state.get("evidence"), state.get("analysis")
    codes = list(dict.fromkeys([*approval.reasons, *plan.reasons]))
    words = []
    if "A4:low_confidence" in codes:
        words.append(f"its confidence ({approval.confidence:.0%}) is below your {org.approval_threshold:.0%} threshold")
    if "A1:not_automated" in codes and plan.proposal_type in ("customer_reply", "clarifying_question"):
        words.append("automatic answers of this kind are turned off in Settings → AI")
    words += [w for w in (_reason_words(c) for c in codes) if w]
    lines = ["RelayAI did not reply to the customer and handed this ticket to your team. Please reply.",
             "Why: " + ("; ".join(dict.fromkeys(words)) if words else "it was not sure enough to answer") + "."]
    if analysis is not None:
        lines.append(f"Topic: {analysis.category} / {analysis.requested_action.replace('_', ' ')}"
                     f" (sentiment {analysis.sentiment}, urgency {analysis.urgency}).")
    if evidence is not None and evidence.items:
        lines.append("Possibly useful documents: " + "; ".join(dict.fromkeys(i.title for i in evidence.items)) + ".")
    lines.append("Codes: " + ", ".join(codes))
    return "\n".join(lines)


def _handover_summary(update: dict) -> dict:
    return {"proposal_type": update["draft"].proposal_type, "reasons": list(update["approval"].reasons)}


@instrumented("hand_over", summarize=_handover_summary)
async def hand_over(state, runtime) -> dict:
    """Replace what the AI may not do on its own with RelayAI's note handing the ticket to the team.
    Escalations stay escalations (the ticket's priority goes up); everything else is a note.
    The note runs on its own (``may_auto_execute`` handover rule), so nothing waits for approval."""
    kind = "escalation" if state["plan"].proposal_type == "escalation" else "internal_note"
    body = handover_body(state)[:BODY_LIMITS[kind]]
    previous = state["approval"]
    return {
        "draft": ProposalDraft(proposal_type=kind, body=body, self_confidence=1.0, generated_by="template"),
        "validation": Validation(passed=True),
        "approval": ApprovalDecision(approval_required=False, confidence=previous.confidence,
                                     reasons=("handover", *previous.reasons)),
        "handover": True,
    }
