"""
Phase 5 — 14-node LangGraph agent implementation.

Node order:
  load_ticket_context
  -> classify_ticket
  -> detect_sentiment_and_urgency
  -> retrieve_knowledge
  -> check_customer_history
  -> decide_next_action
  -> route_by_decision  (conditional edge)
       resolve / draft_only  -> draft_response -> validate_response -> create_suggested_action
       ask_customer          -> draft_clarifying_question -> validate_response -> create_suggested_action
       escalate              -> prepare_escalation -> create_suggested_action
       add_internal_note     -> draft_response -> validate_response -> create_suggested_action
       no_action             -> persist_ai_run
  create_suggested_action -> determine_approval_required -> persist_ai_run -> notify_frontend
"""

import json
import re
from datetime import UTC, datetime

from sqlalchemy import select

from app.ai_engine.llm import get_llm, llm_text
from app.ai_engine.state import AgentState
from app.core.ws_manager import manager
from app.db.models import AIStepORM, TicketORM, TicketMessageORM, CustomerORM, AIRunORM, AISuggestedActionORM, AIResponseORM, NotificationORM
from app.services.rag_service import build_context, search_knowledge
from app.services.tool_service import TOOL_REGISTRY, invoke_tool


def _utc_now():
    return datetime.now(UTC).replace(tzinfo=None)


def _parse_json(text: str, fallback: dict) -> dict:
    match = re.search(r"\{.*\}", text, re.DOTALL)
    if match:
        try:
            return json.loads(match.group())
        except json.JSONDecodeError:
            pass
    return fallback


_RISK_ORDER = {"low": 0, "medium": 1, "high": 2}


def knowledge_injection_markers(state: AgentState) -> list[str]:
    """Injection markers found in the retrieved knowledge (doc 21, stage 7)."""
    from app.ai_engine.prompts import injection_markers

    texts = [f"{r.get('title') or ''}\n{r.get('content') or ''}" for r in state.get("knowledge_results") or []]
    return injection_markers(texts, tool_names=list(TOOL_REGISTRY))


def deterministic_risk_floor(state: AgentState) -> str:
    """The lowest risk the run may have, from rules the model cannot influence: injection
    markers in retrieved knowledge → high; billing/account or an upset customer → medium."""
    if knowledge_injection_markers(state):
        return "high"
    if state.get("classified_category") in ("billing", "account") or state.get("sentiment") in ("angry", "frustrated"):
        return "medium"
    return "low"


def apply_risk_floor(llm_risk: str | None, floor: str) -> str:
    """Model-reported risk can raise the floor, never lower it; unknown values count as high."""
    risk = llm_risk if llm_risk in _RISK_ORDER else "high"
    return risk if _RISK_ORDER[risk] >= _RISK_ORDER[floor] else floor


def _build_input_summary(state: AgentState, step_name: str) -> dict:
    """Capture the minimum context needed to audit a node."""
    summary = {
        "ticket_id": state.get("ticket_id"),
        "organization_id": state.get("organization_id"),
        "title": state.get("title"),
        "category": state.get("category"),
        "priority": state.get("priority"),
        "customer_id": state.get("customer_id"),
        "assignee_id": state.get("assignee_id"),
        "decision": state.get("decision"),
        "decision_confidence": state.get("decision_confidence"),
        "risk_level": state.get("risk_level"),
        "sentiment": state.get("sentiment"),
        "urgency": state.get("urgency"),
    }

    if step_name == "retrieve_knowledge":
        summary["query"] = f"{state.get('title', '')}\n{state.get('message', '')}".strip()
    elif step_name in {"draft_response", "draft_clarifying_question"}:
        summary["knowledge_results_count"] = len(state.get("knowledge_results", []))
        summary["citations"] = list(state.get("citations", []))
    elif step_name in {"create_suggested_action", "determine_approval_required"}:
        summary["suggested_action_id"] = state.get("suggested_action_id")
        summary["requires_approval"] = state.get("requires_approval")

    return {k: v for k, v in summary.items() if v not in (None, "", [], {})}


async def _emit(
    state: AgentState,
    step_name: str,
    message: str,
    extra: dict | None = None,
    *,
    input_summary: dict | None = None,
    status: str = "completed",
    error: str | None = None,
) -> dict:
    """Persist step to DB and stream to frontend."""
    step = {"step": step_name, "message": message, **(extra or {})}

    db = state["db"]
    orm = AIStepORM(
        ai_run_id=state["ai_run_id"],
        step_name=step_name,
        status=status,
        input_summary=json.dumps(input_summary or _build_input_summary(state, step_name)),
        output=step,
        confidence=str((extra or {}).get("confidence")) if (extra or {}).get("confidence") is not None else None,
        started_at=_utc_now(),
        completed_at=_utc_now(),
        error=error,
    )
    db.add(orm)
    await db.flush()

    await manager.stream_ai_step(state.get("organization_id", ""), state["ticket_id"], step)
    return step


# ── Node 1 ────────────────────────────────────────────────────────────────────

async def load_ticket_context(state: AgentState) -> AgentState:
    db = state["db"]

    result = await db.execute(select(TicketORM).where(TicketORM.id == state["ticket_id"]))
    ticket = result.scalar_one_or_none()

    msgs_result = await db.execute(
        select(TicketMessageORM)
        .where(TicketMessageORM.ticket_id == state["ticket_id"])
        .order_by(TicketMessageORM.created_at)
        .limit(10)
    )
    messages = msgs_result.scalars().all()
    message_text = "\n".join(f"[{m.sender_type}] {m.body}" for m in messages) if messages else state["message"]

    step = await _emit(state, "load_ticket_context", "Ticket context loaded")

    return {
        **state,
        "title": ticket.title if ticket else state["title"],
        "message": message_text or state["message"],
        "category": ticket.category if ticket else state["category"],
        "priority": ticket.priority if ticket else state["priority"],
        "customer_id": ticket.customer_id if ticket else None,
        "assignee_id": ticket.assignee_id if ticket else None,
        "ticket_context_loaded": True,
        "steps": state.get("steps", []) + [step],
    }


# ── Node 2 ────────────────────────────────────────────────────────────────────

async def classify_ticket(state: AgentState) -> AgentState:
    prompt = f"""Classify this support ticket. Reply with JSON only.

Title: {state['title']}
Message: {state['message']}

Output schema:
{{"category": "billing|technical|account|general", "intent": "short_snake_case_intent", "confidence": 0.0-1.0}}"""

    from app.ai_engine.prompts import ClassifyOutput, render_and_validate

    parsed = await render_and_validate(prompt, ClassifyOutput, {"category": state["category"], "intent": "unknown", "confidence": 0.5})

    # Handle potential LLM-requested tool calls (function-calling like behavior)
    try:
        from app.ai_engine.tool_integration import handle_llm_tool_requests
        # `parsed` contains the validated LLM output; if tool integration expects raw content,
        # pass the serialized JSON string. Prefer passing `parsed` for safety.
        tool_results = await handle_llm_tool_requests(state, parsed)
        if tool_results:
            # Attach to state
            state_tool_calls = state.get("tool_calls", [])
            state_tool_calls.append(tool_results)
            state["tool_calls"] = state_tool_calls
    except Exception:
        pass

    step = await _emit(state, "classify_ticket",
        f"Category: {parsed['category']}, intent: {parsed['intent']}",
        {"confidence": parsed["confidence"]})

    return {
        **state,
        "classified_category": parsed["category"],
        "intent": parsed["intent"],
        "confidence": float(parsed["confidence"]),
        "steps": state["steps"] + [step],
    }


# ── Node 3 ────────────────────────────────────────────────────────────────────

async def detect_sentiment_and_urgency(state: AgentState) -> AgentState:
    llm = get_llm()
    prompt = f"""Analyze the sentiment and urgency of this support ticket. Reply with JSON only.

Title: {state['title']}
Message: {state['message']}
Priority: {state['priority']}

Output schema:
{{"sentiment": "neutral|frustrated|angry|satisfied", "urgency": "low|medium|high", "sla_risk": true|false, "confidence": 0.0-1.0}}"""

    from app.ai_engine.prompts import SentimentOutput, render_and_validate

    parsed = await render_and_validate(prompt, SentimentOutput, {"sentiment": "neutral", "urgency": "medium", "sla_risk": False, "confidence": 0.5})

    step = await _emit(state, "detect_sentiment_and_urgency",
        f"Sentiment: {parsed['sentiment']}, urgency: {parsed['urgency']}",
        {"confidence": parsed["confidence"]})

    return {
        **state,
        "sentiment": parsed["sentiment"],
        "urgency": parsed["urgency"],
        "sla_risk": bool(parsed["sla_risk"]),
        "steps": state["steps"] + [step],
    }


# ── Node 4 ────────────────────────────────────────────────────────────────────

async def retrieve_knowledge(state: AgentState) -> AgentState:
    query = f"{state['title']} {state['message']}"
    org_id = state.get("organization_id") or ""
    if not org_id:
        # Never search unscoped — tenant isolation guard
        results = []
    else:
        # Use the tool service to perform a knowledge search so the call is persisted and streamed
        try:
            res = await invoke_tool(state["db"], state.get("ai_run_id", ""), state.get("ticket_id"), "search_knowledge", {"query": query[:2000], "top_k": 4, "organization_id": org_id})
            results = res.get("results", [])
        except Exception:
            # Fallback to direct search if tool invocation fails (org-scoped)
            try:
                results = await search_knowledge(
                    query[:2000], top_k=4, organization_id=org_id,
                    environment=state.get("environment") or "production", db=state["db"],
                )
            except Exception:
                results = []

    step = await _emit(state, "retrieve_knowledge",
        f"Retrieved {len(results)} chunks, has_relevant_knowledge={bool(results)}")

    return {
        **state,
        "knowledge_results": results,
        "has_relevant_knowledge": bool(results),
        "steps": state["steps"] + [step],
    }


# ── Node 5 ────────────────────────────────────────────────────────────────────

async def check_customer_history(state: AgentState) -> AgentState:
    db = state["db"]
    repeat_issue = False
    recent_escalations = 0

    if state.get("customer_id"):
        # Count recent tickets for this customer
        from sqlalchemy import func
        count_result = await db.execute(
            select(func.count()).select_from(TicketORM).where(
                TicketORM.customer_id == state["customer_id"],
                TicketORM.id != state["ticket_id"],
            )
        )
        past_count = count_result.scalar_one()
        repeat_issue = past_count > 0

        # Count escalated tickets
        esc_result = await db.execute(
            select(func.count()).select_from(TicketORM).where(
                TicketORM.customer_id == state["customer_id"],
                TicketORM.status == "closed",
                TicketORM.priority.in_(["high", "critical"]),
            )
        )
        recent_escalations = esc_result.scalar_one()

    step = await _emit(state, "check_customer_history",
        f"Repeat issue: {repeat_issue}, recent escalations: {recent_escalations}")

    return {
        **state,
        "repeat_issue": repeat_issue,
        "recent_escalations": recent_escalations,
        "steps": state["steps"] + [step],
    }


# ── Node 6 ────────────────────────────────────────────────────────────────────

async def decide_next_action(state: AgentState) -> AgentState:
    from app.ai_engine.prompts import (
        render_and_validate_decision, render_ticket, trust_messages, trusted_system_prompt,
    )

    bundle = build_context(state["knowledge_results"])
    task = """Decide the next action for this support ticket.

Choose one decision: resolve | ask_customer | escalate | draft_only | add_internal_note | no_action

Rules:
- resolve: the documents clearly answer the issue and risk is low
- draft_only: the documents apply but the action needs human approval (billing, account, security)
- ask_customer: information is missing to resolve
- escalate: complex, angry customer, repeated issue, or high risk
- add_internal_note: no customer action needed but an agent should be informed
- no_action: spam or already resolved

Reply with JSON only:
{"decision": "...", "confidence": 0.0-1.0, "risk_level": "low|medium|high", "reason": "short reason"}"""
    user = f"""{render_ticket(state['title'], state['message'])}
Category: {state['classified_category']} | Intent: {state['intent']}
Sentiment: {state['sentiment']} | Urgency: {state['urgency']} | SLA risk: {state['sla_risk']}
Repeat issue: {state['repeat_issue']} | Recent escalations: {state['recent_escalations']}
Knowledge available: {bool(bundle.used_results)}
{bundle.text or "No relevant documents were found."}"""

    parsed = await render_and_validate_decision(
        trust_messages(trusted_system_prompt(task), user),
        {"decision": "escalate", "confidence": 0.5, "risk_level": "medium", "reason": "parse error"},
    )
    # Model output never chooses tools or approval (doc 21): drop those fields.
    parsed.pop("required_tools", None)
    parsed.pop("requires_human_approval", None)
    allowed = ("resolve", "ask_customer", "escalate", "draft_only", "add_internal_note", "no_action")
    if parsed.get("decision") not in allowed:
        parsed["decision"] = "escalate"

    # Risk: the model may raise it, never lower it below the deterministic floor.
    parsed["risk_level"] = apply_risk_floor(parsed.get("risk_level"), deterministic_risk_floor(state))

    step = await _emit(state, "decide_next_action",
        parsed["reason"],
        {"confidence": parsed["confidence"], "decision": parsed["decision"], "risk_level": parsed["risk_level"]})

    return {
        **state,
        "decision": parsed["decision"],
        "decision_confidence": float(parsed["confidence"]),
        "risk_level": parsed["risk_level"],
        "decision_reason": parsed["reason"],
        "steps": state["steps"] + [step],
    }


# ── Conditional router (not a node — used as edge function) ───────────────────

def route_by_decision(state: AgentState) -> str:
    d = state["decision"]
    if d in ("resolve", "draft_only", "add_internal_note"):
        return "draft_response"
    if d == "ask_customer":
        return "draft_clarifying_question"
    if d == "escalate":
        return "prepare_escalation"
    return "persist_ai_run"  # no_action


# ── Node 7 ────────────────────────────────────────────────────────────────────

async def draft_response(state: AgentState) -> AgentState:
    from app.ai_engine.prompts import render_ticket, trust_messages, trusted_system_prompt

    llm = get_llm()
    # Citations come only from the results actually placed in the prompt, in [N] order.
    bundle = build_context(state["knowledge_results"])
    citations = [r["chunk_id"] for r in bundle.used_results if r.get("chunk_id")]
    # Full references (document, version, chunk, pages) so the conversation keeps
    # pointing at the exact version used even after it is replaced.
    references = [
        {**r["citation"], "index": r["context_index"]} for r in bundle.used_results if r.get("citation")
    ]

    task = """Write a helpful, concise customer-facing support reply to the ticket.
Use only the <document> blocks. Do not invent facts. Cite the documents you use as [N].
If the documents do not answer the question, say that you will check and get back to the
customer instead of guessing. Reply with the message text only."""
    user = f"""{render_ticket(state['title'], state['message'])}
{bundle.text or "No relevant documents were found."}"""

    result = await llm.ainvoke(trust_messages(trusted_system_prompt(task), user))
    text = llm_text(result).strip()

    db = state["db"]
    response = AIResponseORM(
        ai_run_id=state["ai_run_id"],
        ticket_id=state["ticket_id"],
        body=text,
        citations={"chunk_ids": citations, "references": references},
        confidence=str(state.get("decision_confidence", state.get("confidence", 0.5))),
    )
    db.add(response)
    await db.flush()

    step = await _emit(state, "draft_response", "Response drafted",
        {"response_preview": text[:120]})

    return {
        **state,
        "response": text,
        "citations": citations,
        "steps": state["steps"] + [step],
    }


# ── Node 8 ────────────────────────────────────────────────────────────────────

async def draft_clarifying_question(state: AgentState) -> AgentState:
    llm = get_llm()
    prompt = f"""Write a concise, polite question asking the customer for the missing information needed to resolve their issue.

Ticket: {state['title']} — {state['message']}
Intent: {state['intent']}"""

    result = await llm.ainvoke(prompt)
    text = llm_text(result).strip()

    db = state["db"]
    response = AIResponseORM(
        ai_run_id=state["ai_run_id"],
        ticket_id=state["ticket_id"],
        body=text,
        citations=[],
        confidence=str(state.get("decision_confidence", state.get("confidence", 0.5))),
    )
    db.add(response)
    await db.flush()

    step = await _emit(state, "draft_clarifying_question", "Clarifying question drafted")

    return {
        **state,
        "response": text,
        "citations": [],
        "steps": state["steps"] + [step],
    }


# ── Node 9 ────────────────────────────────────────────────────────────────────

async def prepare_escalation(state: AgentState) -> AgentState:
    llm = get_llm()
    prompt = f"""Write a brief internal escalation note for the support team.

Ticket: {state['title']} — {state['message']}
Category: {state['classified_category']} | Sentiment: {state['sentiment']}
Reason for escalation: {state['decision_reason']}

Reply with JSON only:
{{"team": "billing|technical|account|general", "reason": "one sentence", "internal_note": "2-3 sentence note for the agent"}}"""

    from app.ai_engine.prompts import EscalationOutput, render_and_validate

    parsed = await render_and_validate(prompt, EscalationOutput, {"team": state["classified_category"], "reason": state["decision_reason"], "internal_note": "Escalated for manual review."})

    db = state["db"]
    response = AIResponseORM(
        ai_run_id=state["ai_run_id"],
        ticket_id=state["ticket_id"],
        body=parsed["internal_note"],
        citations=[],
        confidence=str(state.get("decision_confidence", state.get("confidence", 0.5))),
    )
    db.add(response)
    await db.flush()

    step = await _emit(state, "prepare_escalation",
        f"Escalating to {parsed['team']} team: {parsed['reason']}")

    return {
        **state,
        "escalation_team": parsed["team"],
        "escalation_note": parsed["internal_note"],
        "response": parsed["internal_note"],
        "citations": [],
        "steps": state["steps"] + [step],
    }


# ── Node 10 ───────────────────────────────────────────────────────────────────

async def validate_response(state: AgentState) -> AgentState:
    llm = get_llm()
    prompt = f"""Validate this AI-generated support reply. Reply with JSON only.

Reply to validate:
{state['response']}

Check:
1. No invented policy, pricing, or technical facts
2. Tone is polite and professional
3. No unsafe promises (e.g. "we will refund immediately")
4. No internal reasoning or system details exposed

Output schema:
{{"valid": true|false, "issues": ["issue1", "issue2"]}}"""

    from app.ai_engine.prompts import ValidateOutput, render_and_validate

    parsed = await render_and_validate(prompt, ValidateOutput, {"valid": True, "issues": []})

    step = await _emit(state, "validate_response",
        f"Valid: {parsed['valid']}" + (f", issues: {parsed['issues']}" if parsed.get("issues") else ""))

    return {
        **state,
        "validation_valid": bool(parsed["valid"]),
        "validation_issues": parsed.get("issues", []),
        "steps": state["steps"] + [step],
    }


# ── Node 11 ───────────────────────────────────────────────────────────────────

async def create_suggested_action(state: AgentState) -> AgentState:
    db = state["db"]

    action = AISuggestedActionORM(
        ai_run_id=state["ai_run_id"],
        ticket_id=state["ticket_id"],
        action_type=state["decision"],
        payload={
            "response": state.get("response", ""),
            "citations": state.get("citations", []),
            "escalation_team": state.get("escalation_team", ""),
            "escalation_note": state.get("escalation_note", ""),
            "validation_issues": state.get("validation_issues", []),
        },
        risk_level=state["risk_level"],
        requires_approval=False,  # set by determine_approval_required
    )
    db.add(action)
    await db.flush()

    step = await _emit(state, "create_suggested_action",
        f"Suggested action created: {state['decision']}")

    return {
        **state,
        "suggested_action_id": action.id,
        "steps": state["steps"] + [step],
    }


# ── Node 12 ───────────────────────────────────────────────────────────────────

async def determine_approval_required(state: AgentState) -> AgentState:
    """Deterministic: nothing the model or a retrieved document says can lower it."""
    db = state["db"]

    markers = knowledge_injection_markers(state)
    risk_level = apply_risk_floor(state.get("risk_level"), deterministic_risk_floor(state))
    requires = (
        bool(markers)
        or risk_level in ("medium", "high")
        or state["decision_confidence"] < 0.85
        or state["classified_category"] in ("billing", "account")
        or state["sentiment"] in ("angry", "frustrated")
        or not state.get("validation_valid", True)
    )

    # Update the suggested action record
    if state.get("suggested_action_id"):
        result = await db.execute(
            select(AISuggestedActionORM).where(AISuggestedActionORM.id == state["suggested_action_id"])
        )
        action = result.scalar_one_or_none()
        if action:
            action.requires_approval = requires
            action.risk_level = risk_level

    extra = {"risk_level": risk_level}
    message = f"Requires human approval: {requires}"
    if markers:
        message += " (retrieved knowledge contains instruction-like text)"
        extra["reason"] = "knowledge_injection_markers"
        extra["injection_marker_count"] = len(markers)
    step = await _emit(state, "determine_approval_required", message, extra)

    return {**state, "requires_approval": requires, "risk_level": risk_level, "steps": state["steps"] + [step]}


# ── Node 13 ───────────────────────────────────────────────────────────────────

async def persist_ai_run(state: AgentState) -> AgentState:
    db = state["db"]

    result = await db.execute(select(AIRunORM).where(AIRunORM.id == state["ai_run_id"]))
    ai_run = result.scalar_one_or_none()
    if ai_run:
        ai_run.status = "completed"
        ai_run.final_decision = state["decision"]
        ai_run.confidence = str(state.get("decision_confidence", ""))
        ai_run.risk_level = state.get("risk_level", "")
        ai_run.completed_at = _utc_now()

    await db.commit()

    step = await _emit(state, "persist_ai_run", "AI run persisted")
    return {**state, "steps": state["steps"] + [step]}


# ── Node 14 ───────────────────────────────────────────────────────────────────

async def notify_frontend(state: AgentState) -> AgentState:
    db = state["db"]
    if state.get("organization_id"):
        notification = NotificationORM(
            organization_id=state["organization_id"],
            user_id=None,
            type="ai_run_completed",
            title=f"AI run completed for ticket {state['ticket_id']}",
            body=f"Decision: {state.get('decision', 'no_action')} | Approval required: {state.get('requires_approval', False)}",
        )
        db.add(notification)
        await db.commit()

    await manager.broadcast_ticket(state.get("organization_id", ""), {
        "event": "ai_run_completed",
        "ticket_id": state["ticket_id"],
        "run_id": state["ai_run_id"],
        "decision": state["decision"],
        "requires_approval": state.get("requires_approval", False),
        "suggested_action_id": state.get("suggested_action_id", ""),
        "status": "completed",
    })

    step = await _emit(state, "notify_frontend", "Frontend notified")
    return {**state, "steps": state["steps"] + [step]}
