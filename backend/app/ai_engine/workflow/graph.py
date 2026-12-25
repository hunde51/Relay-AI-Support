"""The v2 workflow graph (docs/recovery/langgraph-all.md §11; LangGraph 1.2.2 APIs, §4.9).

No checkpointer (D2); the graph is
side-effect-free (D3) — persisting the outcome belongs to ``ai_run_service`` (P7).
"""
from __future__ import annotations

from langgraph.graph import END, START, StateGraph
from langgraph.types import RetryPolicy

from app.ai_engine.workflow import nodes as n
from app.ai_engine.workflow import routing as r
from app.ai_engine.workflow.context import WorkflowContext
from app.ai_engine.workflow.state import RunInput, WorkflowOutput, WorkflowState

GRAPH_VERSION = "2.2.0"     # 2.2: hand_over after decide_approval (automatic mode)
NODE_TIMEOUT_SECONDS = 150          # hard cap per node attempt; inner timeouts are shorter (§11.3)
RECURSION_LIMIT = 25

DB_READ_RETRY = RetryPolicy(max_attempts=3, initial_interval=0.5, backoff_factor=2.0,
                            max_interval=5.0, jitter=True, retry_on=n.is_transient_db_error)


def build_workflow():
    g = StateGraph(WorkflowState, context_schema=WorkflowContext,
                   input_schema=RunInput, output_schema=WorkflowOutput)
    g.set_node_defaults(timeout=NODE_TIMEOUT_SECONDS)
    g.add_node("load_context", n.load_context, retry_policy=DB_READ_RETRY)
    g.add_node("check_eligibility", n.check_eligibility)
    g.add_node("analyze_ticket", n.analyze_ticket)          # records failures, never raises (P4)
    g.add_node("retrieve_evidence", n.retrieve_evidence)    # records failures, never raises (P4)
    g.add_node("apply_policy", n.apply_policy)
    g.add_node("generate_proposal", n.generate_proposal)
    g.add_node("validate_proposal", n.validate_proposal)
    g.add_node("repair_proposal", n.repair_proposal)
    g.add_node("verify_grounding", n.verify_grounding)      # only when it could be automatic (P10)
    g.add_node("downgrade_to_handoff", n.downgrade_to_handoff)
    g.add_node("decide_approval", n.decide_approval)
    g.add_node("hand_over", n.hand_over)                    # automatic mode: answer, or a person does
    g.add_node("build_outcome", n.build_outcome)

    g.add_edge(START, "load_context")
    g.add_edge("load_context", "check_eligibility")
    g.add_conditional_edges("check_eligibility", r.after_eligibility,
                            ["analyze_ticket", "retrieve_evidence", "build_outcome"])
    g.add_edge(["analyze_ticket", "retrieve_evidence"], "apply_policy")      # fan-in (join)
    g.add_conditional_edges("apply_policy", r.after_policy,
                            ["generate_proposal", "downgrade_to_handoff", "decide_approval"])
    g.add_conditional_edges("generate_proposal", r.after_generation,
                            ["validate_proposal", "downgrade_to_handoff"])
    g.add_conditional_edges("validate_proposal", r.after_validation,
                            ["decide_approval", "verify_grounding", "repair_proposal", "downgrade_to_handoff"])
    g.add_edge("repair_proposal", "validate_proposal")
    g.add_edge("verify_grounding", "decide_approval")
    g.add_edge("downgrade_to_handoff", "decide_approval")
    g.add_conditional_edges("decide_approval", r.after_approval, ["hand_over", "build_outcome"])
    g.add_edge("hand_over", "build_outcome")
    g.add_edge("build_outcome", END)
    return g.compile()                                       # no checkpointer (D2)


def run_config(run_id: str) -> dict:
    """``config`` for ``workflow.ainvoke(input, config=..., context=...)``."""
    return {"recursion_limit": RECURSION_LIMIT, "run_name": "relayai.ai_run",
            "tags": [f"graph:{GRAPH_VERSION}"], "metadata": {"run_id": run_id}}
