"""Routing functions (docs/recovery/langgraph-all.md §11.2, §11.5). Pure: state in, next node(s) out."""
from __future__ import annotations

from app.ai_engine.workflow.state import WorkflowState

# Issues the model may fix in one repair attempt (§12.8). Leaks are never repaired: the draft is
# dropped and the run downgrades to a template handoff.
REPAIRABLE = frozenset({"citation_out_of_range", "missing_citation", "too_long", "empty_body", "language_mismatch"})
MAX_REPAIRS = 1


def after_eligibility(s: WorkflowState) -> list[str] | str:
    """Fan-out: analysis and retrieval run in parallel (§14)."""
    return ["analyze_ticket", "retrieve_evidence"] if s["eligibility"].eligible else "build_outcome"


def after_policy(s: WorkflowState) -> str:
    if s["plan"].proposal_type == "no_action":
        return "decide_approval"
    return "generate_proposal" if s.get("analysis") is not None else "downgrade_to_handoff"


def after_generation(s: WorkflowState) -> str:
    return "validate_proposal" if s.get("draft") is not None else "downgrade_to_handoff"


def grounding_wanted(s: WorkflowState, settings) -> bool:
    """The extra LLM check (P10) is only worth its cost when nothing else asks for a person:
    automation is on for the platform and the organization, and every other rule passes."""
    from app.ai_engine.workflow.nodes.policy import policy_inputs
    from app.core import ai_policy

    if not (settings.grounding_check and settings.auto_execution and s.get("draft") is not None
            and s["draft"].proposal_type in ai_policy.CUSTOMER_VISIBLE):
        return False
    return not ai_policy.decide_approval(policy_inputs(s), s["plan"], s["draft"], s["validation"], None).approval_required


def after_approval(s: WorkflowState, runtime) -> str:
    """Automatic mode: what the AI may not do on its own is handed to the team (2026-12-25)."""
    from app.ai_engine.workflow.nodes.policy import handover_wanted

    return "hand_over" if handover_wanted(s, runtime.context.settings) else "build_outcome"


def after_validation(s: WorkflowState, runtime) -> str:
    validation = s["validation"]
    if validation.passed:
        return "verify_grounding" if grounding_wanted(s, runtime.context.settings) else "decide_approval"
    blocking = [i for i in validation.issues if i.severity == "block"]
    if s.get("repairs", 0) < MAX_REPAIRS and blocking and all(i.code in REPAIRABLE for i in blocking):
        return "repair_proposal"
    return "downgrade_to_handoff"
