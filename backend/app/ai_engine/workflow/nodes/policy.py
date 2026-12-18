"""``apply_policy`` and ``decide_approval`` (docs/recovery/langgraph-all.md §12.5, §12.11; doc 27).

Thin wrappers around ``core.ai_policy``: the nodes only assemble the inputs from state. Neither
uses the LLM or any external service.
"""
from __future__ import annotations

from app.ai_engine.workflow.journal import instrumented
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
