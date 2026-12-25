"""Workflow nodes (docs/recovery/langgraph-all.md §12). One module per concern; P10 added the last
one, ``verify_grounding``."""
from __future__ import annotations

from app.ai_engine.errors import run_error_code


def is_transient_db_error(exc: BaseException) -> bool:
    """Retry policy predicate for database-reading nodes (§16.9)."""
    return run_error_code(exc)[0] == "db_unavailable"


# P4 (doc 26): evidence gathering.
from app.ai_engine.workflow.nodes.analyze import analyze_ticket  # noqa: E402
from app.ai_engine.workflow.nodes.context_nodes import check_eligibility, load_context  # noqa: E402
from app.ai_engine.workflow.nodes.retrieve import retrieve_evidence  # noqa: E402
# P5 (doc 27): deterministic policy.
from app.ai_engine.workflow.nodes.policy import apply_policy, decide_approval, hand_over  # noqa: E402

# P6 (doc 28): proposal generation, validation, repair, template handoff and the outcome.
from app.ai_engine.workflow.nodes.proposal import (  # noqa: E402
    build_outcome, downgrade_to_handoff, generate_proposal, repair_proposal, validate_proposal,
)

# P10 (doc 32): the check before a customer-visible proposal may be automatic.
from app.ai_engine.workflow.nodes.grounding import verify_grounding  # noqa: E402
