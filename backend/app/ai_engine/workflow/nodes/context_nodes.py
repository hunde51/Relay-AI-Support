"""``load_context`` and ``check_eligibility`` (docs/recovery/langgraph-all.md §12.1–12.2)."""
from __future__ import annotations

from app.ai_engine.workflow.context import TenantMismatch
from app.ai_engine.workflow.journal import instrumented
from app.ai_engine.workflow.state import Eligibility, OrgAIPolicy, TicketSnapshot

MANUAL_TRIGGER = "manual"


def _load_summary(update: dict) -> dict:
    ticket, customer = update["ticket"], update["customer"]
    return {"turns": len(ticket.turns), "omitted_turns": ticket.omitted_turns, "redactions": ticket.redactions,
            "ticket_markers": len(ticket.injection_markers), "sla_breached": ticket.sla_breached,
            "customer": customer.status, "policy_version": update["policy_config"].policy_version}


@instrumented("load_context", summarize=_load_summary)
async def load_context(state, runtime) -> dict:
    """Ticket snapshot, customer signals and the organization's AI policy, through the read ports
    (one short session each). ``TicketUnavailable`` is permanent and fails the run; transient
    database errors are retried by the node's ``RetryPolicy``."""
    ctx = runtime.context
    ticket, customer = await ctx.tickets.load(organization_id=ctx.organization_id, environment=ctx.environment,
                                              ticket_id=state["ticket_id"], budget=ctx.settings.budget)
    policy = await ctx.policies.load(organization_id=ctx.organization_id)
    return {"ticket": ticket, "customer": customer, "policy_config": policy}


def decide_eligibility(ticket: TicketSnapshot, policy: OrgAIPolicy, trigger: str) -> Eligibility:
    """Pure (§12.2); the rules live in ``core.ai_policy.eligibility`` (doc 27)."""
    from app.core.ai_policy import eligibility

    return eligibility(ticket, policy, trigger)


@instrumented("check_eligibility", summarize=lambda u: {"eligible": u["eligibility"].eligible,
                                                        "reason": u["eligibility"].reason})
async def check_eligibility(state, runtime) -> dict:
    ticket = state["ticket"]
    if (ticket.organization_id, ticket.environment) != (state["organization_id"], state["environment"]):
        raise TenantMismatch("the loaded ticket belongs to another tenant")
    return {"eligibility": decide_eligibility(ticket, state["policy_config"], state["trigger"])}
