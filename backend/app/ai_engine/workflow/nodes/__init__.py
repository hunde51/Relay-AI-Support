"""Workflow nodes (docs/recovery/langgraph-all.md §12).

P3 shipped the topology with placeholder nodes; each is replaced by the phase named below
(P4 done: load_context, check_eligibility, analyze_ticket, retrieve_evidence;
P5 done: apply_policy, decide_approval; P6 done: generate_proposal,
validate_proposal, repair_proposal, downgrade_to_handoff, build_outcome. verify_grounding is P10).
A placeholder raises if the graph is ever invoked before then — the v2 workflow is not used by
production until the P7 cut-over.
"""
from __future__ import annotations

from app.ai_engine.errors import run_error_code

PLANNED = {
    "load_context": "P4", "check_eligibility": "P4", "analyze_ticket": "P4", "retrieve_evidence": "P4",
    "apply_policy": "P5", "decide_approval": "P5",
    "generate_proposal": "P6", "validate_proposal": "P6", "repair_proposal": "P6",
    "downgrade_to_handoff": "P6", "build_outcome": "P6",
    "verify_grounding": "P10",
}


class NotYetImplemented(NotImplementedError):
    code = "not_implemented"


def is_transient_db_error(exc: BaseException) -> bool:
    """Retry policy predicate for database-reading nodes (§16.9)."""
    return run_error_code(exc)[0] == "db_unavailable"


def _placeholder(name: str):
    async def node(state, runtime):
        raise NotYetImplemented(f"workflow node {name!r} is implemented in {PLANNED[name]}")
    node.__name__ = name
    return node


# P4 (doc 26): evidence gathering.
from app.ai_engine.workflow.nodes.analyze import analyze_ticket  # noqa: E402
from app.ai_engine.workflow.nodes.context_nodes import check_eligibility, load_context  # noqa: E402
from app.ai_engine.workflow.nodes.retrieve import retrieve_evidence  # noqa: E402
# P5 (doc 27): deterministic policy.
from app.ai_engine.workflow.nodes.policy import apply_policy, decide_approval  # noqa: E402

# P6 (doc 28): proposal generation, validation, repair, template handoff and the outcome.
from app.ai_engine.workflow.nodes.proposal import (  # noqa: E402
    build_outcome, downgrade_to_handoff, generate_proposal, repair_proposal, validate_proposal,
)

# Placeholder until its phase.
verify_grounding = _placeholder("verify_grounding")
