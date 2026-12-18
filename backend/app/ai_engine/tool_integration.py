import json
import logging
import re
from typing import Any
from app.services.tool_service import ToolNotAvailable, ToolTargetNotFound, invoke_tool

logger = logging.getLogger(__name__)


def _extract_json(text: str) -> Any | None:
    match = re.search(r"\{.*\}", text, re.DOTALL)
    if not match:
        return None
    try:
        return json.loads(match.group())
    except Exception:
        return None


async def handle_llm_tool_requests(state, llm_text: str) -> dict:
    """Parse LLM output for tool call requests and invoke tools.

    Looks for JSON in the LLM text with either {"tool": {"name":..., "arguments": {...}}}
    or {"tool_call": {...}}.
    Returns a dict with tool results keyed by tool name.
    """
    results = {}
    # Doc 21: retrieved documents can never authorize tools. Tool requests are only honoured in
    # nodes that run before retrieve_knowledge; once knowledge is in the state, refuse.
    if (state or {}).get("knowledge_results"):
        logger.warning("ai.tools.refused_after_retrieval", extra={"ai_run_id": (state or {}).get("ai_run_id")})
        return results
    if not isinstance(llm_text, str):
        llm_text = json.dumps(llm_text, default=str) if isinstance(llm_text, dict) else str(llm_text or "")
    parsed = _extract_json(llm_text)
    if not parsed:
        return results

    call = None
    if isinstance(parsed, dict) and ("tool" in parsed or "tool_call" in parsed):
        call = parsed.get("tool") or parsed.get("tool_call")

    if call and isinstance(call, dict):
        name = call.get("name")
        args = call.get("arguments") or call.get("args") or {}
        if name:
            # invoke tool (state must include db and ai_run_id and ticket_id)
            db = state.get("db")
            ai_run_id = state.get("ai_run_id")
            ticket_id = state.get("ticket_id")
            try:
                res = await invoke_tool(db, ai_run_id, ticket_id, name, arguments=args)
            except ToolNotAvailable:
                # Doc 30 (C1): the model may read, never change the ticket.
                res = {"error": "tool_not_available"}
            except ToolTargetNotFound as exc:
                # Model-chosen arguments named a record outside this tenant
                # (e.g. prompt injection): refuse the call, keep the run alive.
                res = {"error": str(exc)}
            results[name] = res
    return results
