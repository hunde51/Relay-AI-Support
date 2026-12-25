"""Proposal nodes (docs/recovery/langgraph-all.md §12.6–12.11, §16.3–16.6; doc 28):
``generate_proposal``, ``validate_proposal``, ``repair_proposal``, ``downgrade_to_handoff`` and
``build_outcome``.

Each proposal type has its own prompt and output schema; internal notes never use a customer-
facing prompt (fixes F-12). The graph only proposes: nothing here writes data or sends anything.
"""
from __future__ import annotations

import html

from pydantic import BaseModel, Field

from app.ai_engine.workflow.journal import instrumented
from app.ai_engine.workflow.llm_gateway import LLMCallFailed
from app.ai_engine.workflow.prompts import PromptSpec, build_messages, register, render_ticket, system_message
from app.ai_engine.workflow.state import (
    DRAFT_MAX_CHARS, CitationRef, Evidence, NodeError, ProposalDraft, TicketAnalysis, Usage, Validation,
)
from app.ai_engine.workflow.validators import BODY_LIMITS, validate

# ── Prompts ──────────────────────────────────────────────────────────────────────────────────

# Known weakness (doc 31 §6): about 1 in 6 questions the documents do not answer still get an answer
# such as "we do not offer that". A wording against it was measured and did not help.
REPLY_V1 = register(PromptSpec(id="reply_v1", grounded=True, temperature=0.2, max_output_tokens=1024, task="""
Write the reply a support agent would send to the customer, answering the customer's latest
message in the conversation.
- Use only facts from the <document> blocks and cite each one as [N].
- If the documents do not answer the question, set answerable to false and write one short
  sentence saying a colleague will follow up.
- If documents disagree, say so without choosing and set evidence_conflict to true.
- Write in the customer's language (the code is given). Be concise, polite and specific.
- Never promise refunds, credits, compensation, guarantees or legal outcomes.
Fields: body, cited_indices (the [N] numbers you used), answerable, evidence_conflict,
suggests_resolution (true only if the reply fully resolves the request), confidence (0.0-1.0).
"""))

CLARIFY_V1 = register(PromptSpec(id="clarify_v1", grounded=False, temperature=0.2, max_output_tokens=512, task="""
Write a short, polite message asking the customer for the missing information listed in
<analysis>. Ask only for that information: do not state facts, policies, prices or promises.
Write in the customer's language (the code is given).
Fields: body, asks_for (the items you ask for), confidence (0.0-1.0).
"""))

# v2 (doc 31): v1 notes called the customer's company "RelayAI" (the name in the system prompt).
HANDOFF_V2 = register(PromptSpec(id="handoff_v2", grounded=False, temperature=0.0, max_output_tokens=768, task="""
Write an internal note for the company's support team. The customer never sees it.
Summarize what the customer wants, what the knowledge base offers (by document title), what is
missing or risky, and suggest next steps and the team that should handle it. Do not address
the customer and do not draft a customer reply.
RelayAI is only the name of this software. The customer wrote to the company that uses it: call
that company "the company", never "RelayAI".
Fields: summary, suggested_next_steps (up to 5), suggested_team (billing, technical, account or
general), confidence (0.0-1.0).
"""))

REPAIR_V1 = register(PromptSpec(id="repair_v1", grounded=True, temperature=0.0, max_output_tokens=1024, task="""
The draft in <reply> was rejected by automatic checks. Rewrite it so that it fixes every problem
listed in <problems>, keeping everything else the same. The same rules and output fields apply
as for the original draft; cite documents as [N] only with indices of the given <document> blocks.
"""))


class ReplyOutput(BaseModel):
    body: str = ""
    cited_indices: list[int] = Field(default_factory=list)
    answerable: bool = True
    evidence_conflict: bool = False
    suggests_resolution: bool = False
    confidence: float = 0.0


class ClarifyOutput(BaseModel):
    body: str = ""
    asks_for: list[str] = Field(default_factory=list)
    confidence: float = 0.0


class HandoffOutput(BaseModel):
    summary: str = ""
    suggested_next_steps: list[str] = Field(default_factory=list)
    suggested_team: str = Field(default="general", description="billing | technical | account | general")
    confidence: float = 0.0


SPECS = {"customer_reply": (REPLY_V1, ReplyOutput), "clarifying_question": (CLARIFY_V1, ClarifyOutput),
         "internal_note": (HANDOFF_V2, HandoffOutput), "escalation": (HANDOFF_V2, HandoffOutput)}
TEAMS = ("billing", "technical", "account", "general")
RESOLVABLE = ("question", "how_to")
PROBLEM_TEXT = {
    "citation_out_of_range": "It cites [N] numbers that are not among the given documents.",
    "missing_citation": "It states facts without citing the documents they come from.",
    "too_long": "It is too long; shorten it.",
    "empty_body": "It is empty.",
    "language_mismatch": "It is not written in the customer's language.",
}


def _unit(value) -> float:
    try:
        number = float(value)
    except (TypeError, ValueError):
        return 0.0
    return number if 0.0 <= number <= 1.0 else 0.0


def _esc(text) -> str:
    return html.escape(str(text or ""), quote=False)


def analysis_block(analysis: TicketAnalysis | None) -> str:
    if analysis is None:
        return "<analysis unavailable=\"true\"></analysis>"
    missing = "".join(f"<missing>{_esc(m)}</missing>" for m in analysis.missing_information)
    return (f'<analysis intent="{_esc(analysis.intent)}" requested_action="{analysis.requested_action}" '
            f'language="{analysis.language}" sentiment="{analysis.sentiment}">{missing}</analysis>')


def evidence_titles(evidence: Evidence) -> str:
    rows = "".join(f'<source index="{i.index}" score="{i.score:.2f}">{_esc(i.title)}</source>' for i in evidence.items)
    return f'<knowledge status="{evidence.status}" reason="{_esc(evidence.reason)}">{rows}</knowledge>'


def generation_messages(kind: str, state: dict) -> list:
    ticket, analysis, evidence = state["ticket"], state.get("analysis"), state["evidence"]
    blocks = [render_ticket(ticket), analysis_block(analysis)]
    if kind in ("customer_reply", "clarifying_question") and evidence.context_text:
        blocks.append(evidence.context_text)                 # escaped <document> blocks (build_context)
    if kind in ("internal_note", "escalation"):
        blocks.append(evidence_titles(evidence))             # titles and scores only, never content
        blocks.append("Policy reasons: " + ", ".join(state["plan"].reasons))
    spec, _ = SPECS[kind]
    return build_messages(spec, blocks)


def to_draft(kind: str, raw, state: dict, *, generated_by: str = "llm") -> ProposalDraft:
    """Normalize the model's answer for ``kind`` into a ``ProposalDraft``."""
    data = raw.model_dump() if isinstance(raw, BaseModel) else dict(raw or {})
    # Over-long bodies are kept up to the state limit so that ``too_long`` can be detected and repaired.
    confidence = _unit(data.get("confidence"))
    if kind == "customer_reply":
        by_index = {item.index: item.chunk_id for item in state["evidence"].items}
        cited = []
        for value in data.get("cited_indices") or []:
            try:
                index = int(value)
            except (TypeError, ValueError):
                continue
            cited.append(CitationRef(index=index, chunk_id=by_index.get(index, "")))
        analysis = state.get("analysis")
        resolves = (data.get("suggests_resolution") is True and analysis is not None
                    and analysis.requested_action in RESOLVABLE)
        return ProposalDraft(proposal_type=kind, body=str(data.get("body") or "")[:DRAFT_MAX_CHARS],
                             citations=tuple(dict.fromkeys(cited)), answerable=data.get("answerable") is not False,
                             evidence_conflict=data.get("evidence_conflict") is True,
                             then_status="resolved" if resolves else None, self_confidence=confidence,
                             generated_by=generated_by)
    if kind == "clarifying_question":
        return ProposalDraft(proposal_type=kind, body=str(data.get("body") or "")[:DRAFT_MAX_CHARS],
                             then_status="waiting_on_customer", self_confidence=confidence, generated_by=generated_by)
    steps = [str(s).strip() for s in (data.get("suggested_next_steps") or []) if str(s or "").strip()][:5]
    body = str(data.get("summary") or "").strip()
    if steps:
        body += "\n\nSuggested next steps:\n" + "\n".join(f"- {s}" for s in steps)
    team = str(data.get("suggested_team") or "").strip().lower()
    return ProposalDraft(proposal_type=kind, body=body[:DRAFT_MAX_CHARS],
                         escalation_team=team if team in TEAMS and kind == "escalation" else None,
                         self_confidence=confidence, generated_by=generated_by)


def _draft_summary(update: dict) -> dict:
    draft = update.get("draft")
    usage = update.get("usage") or Usage()
    if draft is None:
        return {"draft": False, "llm_calls": usage.llm_calls}
    return {"draft": True, "proposal_type": draft.proposal_type, "chars": len(draft.body),
            "citations": len(draft.citations), "answerable": draft.answerable,
            "evidence_conflict": draft.evidence_conflict, "generated_by": draft.generated_by,
            "llm_calls": usage.llm_calls}


# ── Nodes ────────────────────────────────────────────────────────────────────────────────────

@instrumented("generate_proposal", summarize=_draft_summary)
async def generate_proposal(state, runtime) -> dict:
    kind = state["plan"].proposal_type
    spec, schema = SPECS[kind]
    try:
        raw, usage = await runtime.context.llm.structured(
            prompt_id=spec.id, messages=generation_messages(kind, state), schema=schema,
            max_output_tokens=spec.max_output_tokens, temperature=spec.temperature)
    except LLMCallFailed as exc:
        return {"draft": None, "usage": exc.usage,
                "errors": [NodeError(node="generate_proposal", code=exc.code, retryable=exc.retryable)]}
    return _normalized("generate_proposal", kind, raw, state, usage)


def _normalized(node: str, kind: str, raw, state: dict, usage: Usage, **extra) -> dict:
    try:
        draft = to_draft(kind, raw, state)
    except Exception:                       # an answer that cannot be a draft is a schema failure
        return {"draft": None, "usage": usage, **extra,
                "errors": [NodeError(node=node, code="schema_invalid", retryable=False)]}
    return {"draft": draft, "usage": usage, **extra}


def _validation_summary(update: dict) -> dict:
    v = update["validation"]
    return {"passed": v.passed, "issues": [f"{i.severity}:{i.code}" for i in v.issues]}


@instrumented("validate_proposal", summarize=_validation_summary)
async def validate_proposal(state, runtime) -> dict:
    return {"validation": validate(state.get("draft"), state["evidence"], state["ticket"])}


@instrumented("repair_proposal", summarize=_draft_summary)
async def repair_proposal(state, runtime) -> dict:
    draft, validation = state["draft"], state["validation"]
    kind = draft.proposal_type
    _, schema = SPECS[kind]
    problems = "".join(f"<problem code=\"{i.code}\">{PROBLEM_TEXT.get(i.code, i.code)}</problem>"
                       for i in validation.issues if i.severity == "block")
    from langchain_core.messages import HumanMessage, SystemMessage

    spec, _ = SPECS[kind]
    original = generation_messages(kind, state)[1].content          # the same data blocks as the first try
    messages = [SystemMessage(content=system_message(REPAIR_V1) + "\nThe original task was:\n" + spec.task.strip() + "\n"),
                HumanMessage(content="\n".join([original, f"<reply>{_esc(draft.body)}</reply>",
                                                f"<problems>{problems}</problems>"]))]
    repairs = state.get("repairs", 0) + 1
    try:
        raw, usage = await runtime.context.llm.structured(
            prompt_id=REPAIR_V1.id, messages=messages, schema=schema,
            max_output_tokens=REPAIR_V1.max_output_tokens, temperature=REPAIR_V1.temperature)
    except LLMCallFailed as exc:
        return {"draft": None, "repairs": repairs, "usage": exc.usage,
                "errors": [NodeError(node="repair_proposal", code=exc.code, retryable=exc.retryable)]}
    return _normalized("repair_proposal", kind, raw, state, usage, repairs=repairs)


def handoff_body(state: dict) -> str:
    """A template internal note. It quotes nothing the customer wrote."""
    plan, evidence, analysis = state["plan"], state["evidence"], state.get("analysis")
    reasons = list(plan.reasons)
    validation = state.get("validation")
    if validation is not None:
        reasons += [f"validation:{i.code}" for i in validation.issues if i.severity == "block"]
    reasons += [f"{e.node}:{e.code}" for e in state.get("errors") or []]
    lines = ["RelayAI could not prepare a safe proposal for this ticket. Please handle it.",
             "Reasons: " + (", ".join(dict.fromkeys(reasons)) or "none recorded")]
    if analysis is not None:
        lines.append(f"Analysis: {analysis.category} / {analysis.intent} / {analysis.requested_action}"
                     f" (sentiment {analysis.sentiment}, urgency {analysis.urgency}).")
    if evidence.items:
        lines.append("Knowledge found: " + "; ".join(f"{i.title} ({i.score:.2f})" for i in evidence.items))
    else:
        lines.append(f"Knowledge: {evidence.status} ({evidence.reason or 'no reason'}).")
    return "\n".join(lines)


@instrumented("downgrade_to_handoff", summarize=_draft_summary)
async def downgrade_to_handoff(state, runtime) -> dict:
    kind = "escalation" if state["plan"].proposal_type == "escalation" else "internal_note"
    draft = ProposalDraft(proposal_type=kind, body=handoff_body(state)[:BODY_LIMITS[kind]],
                          self_confidence=1.0, generated_by="template")
    # The template is internal and built by RelayAI: validation passes by construction.
    return {"draft": draft, "validation": Validation(passed=True)}


def _outcome_status(state: dict) -> str:
    if not state["eligibility"].eligible:
        return "skipped"
    if state["plan"].proposal_type == "no_action":
        return "no_action"
    draft = state.get("draft")
    return "handoff" if draft is None or draft.generated_by == "template" else "proposed"


def _auto_facts(state: dict) -> dict:
    """What ``ai_policy.may_auto_execute`` needs when the proposal is about to run on its own (P10).
    Saved with the proposal, so the decision can be made again at that moment."""
    analysis, evidence = state.get("analysis"), state.get("evidence")
    grounding, approval = state.get("grounding"), state.get("approval")
    return {"requested_action": analysis.requested_action if analysis else None,
            "evidence_status": evidence.status if evidence else None,
            "grounded": bool(grounding and grounding.supported),
            "confidence": approval.confidence if approval else 0.0,
            "handover": state.get("handover") is True}


@instrumented("build_outcome", summarize=lambda u: {"status": u["outcome"]["status"]})
async def build_outcome(state, runtime) -> dict:
    ctx = runtime.context
    evidence = state.get("evidence")
    draft = state.get("draft")
    cited = {c.index for c in draft.citations} if draft is not None else set()
    refs = [{"index": i.index, "chunk_id": i.chunk_id, "document_id": i.document_id, "version_id": i.version_id,
             "score": i.score, "cited": i.index in cited} for i in (evidence.items if evidence else ())]
    policy = state.get("policy_config")
    versions = {"graph": ctx.settings.graph_version, "model": ctx.settings.model,
                "policy": policy.policy_version if policy else "",
                **{f"prompt:{name}": pid for name, pid in ctx.settings.prompt_versions.items()}}
    status = _outcome_status(state)
    return {"outcome": {
        "status": status,
        "eligibility": state["eligibility"],
        "plan": state.get("plan"),
        "draft": draft if status in ("proposed", "handoff") else None,
        "approval": state.get("approval"),
        "evidence_refs": refs,
        "context_cursor": state["ticket"].context_cursor,
        "versions": versions,
        "ticket_status": state["ticket"].status,
        "auto_facts": _auto_facts(state),
        "proposal_ttl_hours": policy.proposal_ttl_hours if policy else 72,
        "validation_codes": [f"{i.severity}:{i.code}" for i in (state.get("validation") or Validation(passed=True)).issues],
    }}
