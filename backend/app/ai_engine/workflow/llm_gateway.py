"""LLM gateway (docs/recovery/langgraph-all.md §16.2, §16.7, §16.9).

The only place the v2 workflow talks to the model. It owns structured output, usage capture,
the per-run token ceiling, error codes and logging (never content).

Retries (D16, one owner per dependency): transient provider errors are retried by the client
itself (``max_retries = LLM_MAX_ATTEMPTS``); the gateway adds exactly one
retry for an answer that does not match the schema, and nothing else.
"""
from __future__ import annotations

import logging
import time
from typing import Callable

from app.ai_engine.errors import run_error_code
from app.ai_engine.workflow.state import Usage
from app.core.metrics import ai_llm_calls_total, ai_llm_latency, ai_llm_tokens_total

logger = logging.getLogger(__name__)

# Attempts per call (the library's default is 6): with the request timeout, one call is bounded
# to about LLM_MAX_ATTEMPTS x LLM_REQUEST_TIMEOUT_SECONDS.
LLM_MAX_ATTEMPTS = 2

SCHEMA_RETRY_HINT = ("Your previous answer did not match the required JSON schema. "
                     "Reply again with JSON only, exactly matching the schema.")


class LLMCallFailed(RuntimeError):
    """A model call that produced no usable result. ``code`` is safe to store and show."""

    def __init__(self, code: str, *, retryable: bool, usage: Usage | None = None):
        super().__init__(code)
        self.code = code
        self.retryable = retryable
        self.usage = usage or Usage()


class TokenBudget:
    """Per-run ceiling on tokens (``AI_RUN_MAX_TOTAL_TOKENS``). Shared by every call of a run."""

    def __init__(self, limit: int):
        self.limit = limit
        self.used = Usage()

    @property
    def total(self) -> int:
        return self.used.input_tokens + self.used.output_tokens

    def check(self) -> None:
        if self.total >= self.limit:
            raise LLMCallFailed("token_budget_exceeded", retryable=False)

    def charge(self, usage: Usage) -> None:
        self.used = self.used + usage


def usage_from_message(message) -> Usage:
    """Usage of one response. langchain-google-genai 4.2.4 puts Gemini's thinking tokens inside
    ``output_tokens`` and repeats them in ``output_token_details.reasoning``."""
    meta = getattr(message, "usage_metadata", None) or {}
    details = meta.get("output_token_details") or {}
    return Usage(llm_calls=1, input_tokens=int(meta.get("input_tokens") or 0),
                 output_tokens=int(meta.get("output_tokens") or 0),
                 thought_tokens=int(details.get("reasoning") or 0))


def _default_client(model: str, temperature: float, max_output_tokens: int):
    from langchain_google_genai import ChatGoogleGenerativeAI

    from app.core.config import require_gemini_api_key, settings

    return ChatGoogleGenerativeAI(
        model=model,
        google_api_key=require_gemini_api_key(),
        temperature=temperature,
        max_output_tokens=max_output_tokens,
        timeout=float(settings.LLM_REQUEST_TIMEOUT_SECONDS),
        max_retries=LLM_MAX_ATTEMPTS,
    )


class GeminiGateway:
    def __init__(self, *, model: str, budget: TokenBudget,
                 client_factory: Callable[[str, float, int], object] | None = None):
        self.model = model
        self.budget = budget
        self._client_factory = client_factory or _default_client

    async def structured(self, *, prompt_id: str, messages: list, schema: type,
                         max_output_tokens: int, temperature: float) -> tuple[object, Usage]:
        """(parsed ``schema`` instance, usage of every call made). Raises ``LLMCallFailed``."""
        total = Usage()
        attempt_messages = list(messages)
        for attempt in (1, 2):
            self.budget.check()
            started = time.monotonic()
            outcome = "ok"
            try:
                client = self._client_factory(self.model, temperature, max_output_tokens)
                runnable = client.with_structured_output(schema, method="json_schema", include_raw=True)
                out = await runnable.ainvoke(attempt_messages)
            except LLMCallFailed:
                raise
            except Exception as exc:
                code, retryable = run_error_code(exc)
                outcome = code
                self._log(prompt_id, started, Usage(), outcome)
                raise LLMCallFailed(code, retryable=retryable, usage=total) from None
            usage = usage_from_message(out.get("raw"))
            total = total + usage
            self.budget.charge(usage)
            parsed = out.get("parsed")
            if out.get("parsing_error") is None and parsed is not None:
                self._log(prompt_id, started, usage, outcome)
                return parsed, total
            outcome = "schema_invalid"
            self._log(prompt_id, started, usage, outcome)
            if attempt == 1:
                from langchain_core.messages import HumanMessage

                attempt_messages = [*messages, HumanMessage(content=SCHEMA_RETRY_HINT)]
        raise LLMCallFailed("schema_invalid", retryable=False, usage=total)

    def _log(self, prompt_id: str, started: float, usage: Usage, outcome: str) -> None:
        elapsed = time.monotonic() - started
        ai_llm_calls_total.labels(prompt_id=prompt_id, outcome=outcome).inc()
        ai_llm_latency.labels(prompt_id=prompt_id).observe(elapsed)
        for kind, tokens in (("input", usage.input_tokens), ("output", usage.output_tokens),
                             ("thought", usage.thought_tokens)):
            ai_llm_tokens_total.labels(prompt_id=prompt_id, kind=kind).inc(tokens)
        logger.info("ai.llm.call", extra={
            "prompt_id": prompt_id, "model": self.model, "outcome": outcome, "latency_ms": int(elapsed * 1000),
            "input_tokens": usage.input_tokens, "output_tokens": usage.output_tokens,
            "thought_tokens": usage.thought_tokens,
        })
