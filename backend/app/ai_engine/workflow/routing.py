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


def grounding_wanted(s: WorkflowState) -> bool:
    """Optional LLM grounding check before automatic execution (P10). Off until then."""
    return False


def after_validation(s: WorkflowState) -> str:
    validation = s["validation"]
    if validation.passed:
        return "verify_grounding" if grounding_wanted(s) else "decide_approval"
    blocking = [i for i in validation.issues if i.severity == "block"]
    if s.get("repairs", 0) < MAX_REPAIRS and blocking and all(i.code in REPAIRABLE for i in blocking):
        return "repair_proposal"
    return "downgrade_to_handoff"
