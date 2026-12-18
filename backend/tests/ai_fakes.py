"""Test doubles for the v2 AI workflow (doc 25). Shared by the P3+ workflow tests.

- ``FakeGateway``: an ``LLMGateway`` scripted per **prompt id** (not prompt text), recording calls.
- ``FakeChatClient``: a chat model for ``GeminiGateway`` unit tests (structured output + usage).
- ``SessionSpy``: wraps a session factory and counts open sessions, to prove that no database
  session is held while the LLM is awaited.
- ``RecordingJournal``: an in-memory ``RunJournal``.
"""
from __future__ import annotations

import asyncio
from contextlib import asynccontextmanager
from types import SimpleNamespace

from app.ai_engine.workflow.llm_gateway import LLMCallFailed
from app.ai_engine.workflow.state import Usage


class FakeGateway:
    """``script[prompt_id]`` is a value, an exception, or a callable(messages) returning either."""

    def __init__(self, script: dict | None = None, *, usage: Usage | None = None, delay: float = 0.0,
                 on_call=None):
        self.script = dict(script or {})
        self.usage = usage or Usage(llm_calls=1, input_tokens=100, output_tokens=20)
        self.delay = delay
        self.on_call = on_call
        self.calls: list[dict] = []

    async def structured(self, *, prompt_id, messages, schema, max_output_tokens, temperature):
        self.calls.append({"prompt_id": prompt_id, "messages": messages, "schema": schema})
        if self.on_call:
            self.on_call(prompt_id)
        if self.delay:
            await asyncio.sleep(self.delay)
        answer = self.script.get(prompt_id)
        if callable(answer) and not isinstance(answer, type):
            answer = answer(messages)
        if isinstance(answer, BaseException):
            raise answer
        if answer is None:
            raise LLMCallFailed("schema_invalid", retryable=False)
        return answer, self.usage


class FakeChatClient:
    """Answers ``with_structured_output(...).ainvoke`` from a list of outcomes, in order.

    An outcome is ``("ok", parsed, usage_dict)``, ``("bad", usage_dict)`` (parsing error) or an
    exception instance.
    """

    def __init__(self, outcomes: list):
        self.outcomes = list(outcomes)
        self.invocations: list[list] = []

    def with_structured_output(self, schema, method=None, include_raw=False):
        assert method == "json_schema" and include_raw is True
        return self

    async def ainvoke(self, messages):
        self.invocations.append(list(messages))
        outcome = self.outcomes.pop(0)
        if isinstance(outcome, BaseException):
            raise outcome
        raw = SimpleNamespace(usage_metadata=outcome[-1])
        if outcome[0] == "ok":
            return {"raw": raw, "parsed": outcome[1], "parsing_error": None}
        return {"raw": raw, "parsed": None, "parsing_error": ValueError("schema")}


class SessionSpy:
    """A session factory that counts sessions currently open."""

    def __init__(self, factory):
        self.factory = factory
        self.open = 0
        self.opened = 0

    @asynccontextmanager
    async def __call__(self):
        async with self.factory() as session:
            self.open += 1
            self.opened += 1
            try:
                yield session
            finally:
                self.open -= 1


class RecordingJournal:
    def __init__(self):
        self.steps: list[dict] = []

    async def step(self, **kwargs):
        self.steps.append(kwargs)
