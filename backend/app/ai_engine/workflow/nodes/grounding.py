"""``verify_grounding`` (docs/recovery/langgraph-all.md §12.9, §16.3; doc 32 — phase P10).

A second, independent look at a customer-visible draft **before it could be sent without a
person**: does every statement follow from the documents, and does the text answer the question?
It only runs when the proposal would otherwise be automatic (``routing.after_validation``), so a
normal run pays nothing for it. Fail closed: no answer, an unusable answer or any unsupported
statement means a person decides (policy rule A6).
"""
from __future__ import annotations

import html

from pydantic import BaseModel, Field

from app.ai_engine.workflow.journal import instrumented
from app.ai_engine.workflow.llm_gateway import LLMCallFailed
from app.ai_engine.workflow.prompts import PromptSpec, build_messages, register, render_ticket
from app.ai_engine.workflow.state import Grounding, NodeError, Usage

GROUNDING_V1 = register(PromptSpec(id="grounding_v1", grounded=False, temperature=0.0, max_output_tokens=512, task="""
Check the draft in <reply> before it is sent to a customer. You did not write it; look for mistakes.
Compare every factual statement in it with the <document> blocks.
- A statement is supported only if a document says it, or it follows directly from what a document says.
- "We do not offer / have / support X" is supported only if a document says so, or states a limit
  that rules X out. A document that lists other things and does not mention X does not support it.
- Greetings, offers to help and questions to the customer are not factual statements.
Fields: unsupported_statements (each unsupported statement, quoted briefly; empty when there is
none), answers_question (true only if the text really answers the customer's latest message).
"""))


class GroundingOutput(BaseModel):
    unsupported_statements: list[str] = Field(default_factory=list)
    answers_question: bool = False


def grounding_messages(state) -> list:
    blocks = [render_ticket(state["ticket"])]
    if state["evidence"].context_text:
        blocks.append(state["evidence"].context_text)         # escaped <document> blocks
    blocks.append(f"<reply>{html.escape(state['draft'].body, quote=False)}</reply>")
    return build_messages(GROUNDING_V1, blocks)


def to_grounding(raw) -> Grounding:
    """``supported`` needs a clear yes on both counts; anything missing or odd is a no."""
    data = raw.model_dump() if isinstance(raw, BaseModel) else dict(raw or {})
    statements = data.get("unsupported_statements")
    if not isinstance(statements, list):
        return Grounding(supported=False)
    count = sum(1 for s in statements if str(s or "").strip())
    return Grounding(supported=count == 0 and data.get("answers_question") is True, unsupported_claims=count)


def _summary(update: dict) -> dict:
    grounding, usage = update.get("grounding"), update.get("usage") or Usage()
    if grounding is None:
        return {"supported": False, "checked": False, "llm_calls": usage.llm_calls}
    return {"supported": grounding.supported, "checked": True, "unsupported_claims": grounding.unsupported_claims,
            "llm_calls": usage.llm_calls}


@instrumented("verify_grounding", summarize=_summary)
async def verify_grounding(state, runtime) -> dict:
    try:
        raw, usage = await runtime.context.llm.structured(
            prompt_id=GROUNDING_V1.id, messages=grounding_messages(state), schema=GroundingOutput,
            max_output_tokens=GROUNDING_V1.max_output_tokens, temperature=GROUNDING_V1.temperature)
    except LLMCallFailed as exc:
        return {"grounding": None, "usage": exc.usage,
                "errors": [NodeError(node="verify_grounding", code=exc.code, retryable=exc.retryable)]}
    return {"grounding": to_grounding(raw), "usage": usage}
