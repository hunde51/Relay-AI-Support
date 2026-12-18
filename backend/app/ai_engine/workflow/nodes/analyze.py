"""``analyze_ticket`` (docs/recovery/langgraph-all.md §12.3, §16.3; D5).

One structured LLM call that understands the request. It runs in parallel with retrieval and
never sees retrieved documents, so knowledge-base content cannot steer the analysis. Model
labels are normalized into closed sets: anything unexpected becomes ``unknown`` / ``other``,
which the policy treats as risky (F-06). A failed call never raises: the node records the error
and leaves ``analysis = None``; the policy then hands the ticket to a person (§14.3).
"""
from __future__ import annotations

import re

from pydantic import BaseModel, Field, ValidationError

from app.ai_engine.workflow.journal import instrumented
from app.ai_engine.workflow.llm_gateway import LLMCallFailed
from app.ai_engine.workflow.prompts import PromptSpec, build_messages, register, render_ticket
from app.ai_engine.workflow.state import CustomerSignals, NodeError, TicketAnalysis, TicketSnapshot, Usage

ANALYSIS_V1 = register(PromptSpec(
    id="analysis_v1",
    grounded=False,
    temperature=0.0,
    max_output_tokens=512,
    task="""
Analyze the support ticket in the user message and reply with JSON matching the schema.
Base the analysis on the latest customer turn; earlier turns are context.
- category: billing, technical, account or general.
- intent: a short snake_case label for what the customer wants, e.g. reset_password.
- requested_action: question, how_to, bug_report, complaint, refund, cancellation,
  account_change, data_request, security_report, legal or other.
- sentiment: positive, neutral, frustrated or angry.
- urgency: low, medium or high, judged from the customer's words.
- language: the ISO 639-1 code of the language the customer writes in, e.g. en.
- missing_information: up to 5 short items a support agent would need to ask the customer;
  an empty list when nothing is missing.
- is_spam: true only for spam or messages that contain no support request.
- recommends_human: true when a person should handle this (legal threats, security incidents,
  strong distress, or anything you are unsure about).
- confidence: from 0.0 to 1.0, how sure you are about this analysis.
""",
))

CATEGORIES = ("billing", "technical", "account", "general")
ACTIONS = ("question", "how_to", "bug_report", "complaint", "refund", "cancellation", "account_change",
           "data_request", "security_report", "legal", "other")
SENTIMENTS = ("positive", "neutral", "frustrated", "angry")
URGENCIES = ("low", "medium", "high")
MISSING_ITEM_MAX_CHARS = 200


class AnalysisOutput(BaseModel):
    """What the model is asked for. Deliberately loose (plain strings, lists): Gemini's JSON-schema
    mode supports a subset of JSON Schema, and normalization below enforces the closed sets."""

    category: str = Field(description="billing | technical | account | general")
    intent: str = Field(description="short snake_case label")
    requested_action: str = Field(description="|".join(ACTIONS))
    sentiment: str = Field(description="positive | neutral | frustrated | angry")
    urgency: str = Field(description="low | medium | high")
    language: str = Field(description="ISO 639-1 code, e.g. en")
    missing_information: list[str] = Field(default_factory=list)
    is_spam: bool = False
    recommends_human: bool = False
    confidence: float = 0.0


def _closed(value, allowed: tuple[str, ...], fallback: str) -> str:
    text = str(value or "").strip().lower().replace("-", "_").replace(" ", "_")
    return text if text in allowed else fallback


def _intent(value) -> str:
    text = re.sub(r"[^a-z0-9]+", "_", str(value or "").strip().lower()).strip("_")[:64].strip("_")
    return text or "unknown"


def _language(value) -> str:
    text = str(value or "").strip()
    match = re.fullmatch(r"([A-Za-z]{2})(?:[-_]([A-Za-z]{2}))?", text)
    if not match:
        return "und"
    return match.group(1).lower() + (f"-{match.group(2).upper()}" if match.group(2) else "")


def _unit(value) -> float:
    try:
        number = float(value)
    except (TypeError, ValueError):
        return 0.0
    return number if 0.0 <= number <= 1.0 else 0.0


def to_analysis(raw) -> TicketAnalysis:
    """Normalize the model's answer (an ``AnalysisOutput`` or a dict) into ``TicketAnalysis``."""
    data = raw.model_dump() if isinstance(raw, BaseModel) else dict(raw or {})
    missing = [str(m).strip()[:MISSING_ITEM_MAX_CHARS] for m in (data.get("missing_information") or [])
               if str(m or "").strip()][:5]
    return TicketAnalysis(
        category=_closed(data.get("category"), CATEGORIES, "unknown"),
        intent=_intent(data.get("intent")),
        requested_action=_closed(data.get("requested_action"), ACTIONS, "other"),
        sentiment=_closed(data.get("sentiment"), SENTIMENTS, "unknown"),
        urgency=_closed(data.get("urgency"), URGENCIES, "unknown"),
        language=_language(data.get("language")),
        missing_information=tuple(missing),
        is_spam=data.get("is_spam") is True,
        recommends_human=data.get("recommends_human") is True,
        confidence=_unit(data.get("confidence")),
    )


def analysis_messages(ticket: TicketSnapshot, customer: CustomerSignals | None) -> list:
    """System: trusted rules + task. User: the escaped ticket and conversation, plus numbers that
    RelayAI computed itself (not customer text)."""
    facts = [f"SLA breached: {'yes' if ticket.sla_breached else 'no'}."]
    if customer is not None and customer.status == "ok":
        facts.append(f"Customer history, last 90 days (computed by RelayAI): {customer.prior_tickets_90d} other "
                     f"tickets, {customer.open_tickets} open, {customer.escalations_90d} escalations, "
                     f"{customer.reopens_90d} reopened.")
    return build_messages(ANALYSIS_V1, [render_ticket(ticket), " ".join(facts)])


def _summary(update: dict) -> dict:
    analysis = update.get("analysis")
    usage = update.get("usage") or Usage()
    if analysis is None:
        return {"llm_calls": usage.llm_calls}
    return {"category": analysis.category, "intent": analysis.intent, "requested_action": analysis.requested_action,
            "sentiment": analysis.sentiment, "urgency": analysis.urgency, "language": analysis.language,
            "missing_information": len(analysis.missing_information), "is_spam": analysis.is_spam,
            "recommends_human": analysis.recommends_human, "confidence": analysis.confidence,
            "llm_calls": usage.llm_calls}


@instrumented("analyze_ticket", summarize=_summary)
async def analyze_ticket(state, runtime) -> dict:
    ctx = runtime.context
    messages = analysis_messages(state["ticket"], state.get("customer"))
    try:
        raw, usage = await ctx.llm.structured(prompt_id=ANALYSIS_V1.id, messages=messages, schema=AnalysisOutput,
                                              max_output_tokens=ANALYSIS_V1.max_output_tokens,
                                              temperature=ANALYSIS_V1.temperature)
    except LLMCallFailed as exc:
        return {"analysis": None, "usage": exc.usage,
                "errors": [NodeError(node="analyze_ticket", code=exc.code, retryable=exc.retryable)]}
    try:
        analysis = to_analysis(raw)
    except ValidationError:
        return {"analysis": None, "usage": usage,
                "errors": [NodeError(node="analyze_ticket", code="schema_invalid", retryable=False)]}
    return {"analysis": analysis, "usage": usage}
