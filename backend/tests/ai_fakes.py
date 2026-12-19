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


def seed_proposal(session_factory, organization_id: str, ticket_id: str, **kw) -> str:
    """Insert a proposal the way ``finalize_run`` saves one (doc 29), fresh for the ticket's
    current state, plus the run it belongs to. Returns the proposal id."""
    return asyncio.run(seed_proposal_async(session_factory, organization_id, ticket_id, **kw))


async def seed_proposal_async(session_factory, organization_id: str, ticket_id: str, *, kind: str = "customer_reply",
                              body: str = "Open Settings → Data → Export.", status: str = "pending", **fields) -> str:
    from datetime import timedelta

    from sqlalchemy import select

    from app.models.ai import AIRunORM, AISuggestedActionORM
    from app.models.base import utc_now
    from app.models.ticket import TicketMessageORM, TicketORM
    from app.services.ai_workflow_runner import ACTION_TYPE

    async def _seed():
        async with session_factory() as db:
            ticket = await db.get(TicketORM, ticket_id)
            newest = (await db.execute(
                select(TicketMessageORM.id).where(TicketMessageORM.ticket_id == ticket_id,
                                                  TicketMessageORM.is_internal == False)  # noqa: E712
                .order_by(TicketMessageORM.created_at.desc(), TicketMessageORM.id.desc()).limit(1)
            )).scalar_one_or_none()
            run = AIRunORM(organization_id=organization_id, ticket_id=ticket_id, status="completed",
                           trigger="manual", final_decision=kind)
            db.add(run)
            await db.flush()
            payload = {"response": body, "citations": [], "references": [], "escalation_team": "",
                       "escalation_note": body if kind == "escalation" else "", "validation_issues": [],
                       "then_status": None, "generated_by": "llm", **fields.pop("payload", {})}
            values = dict(
                ai_run_id=run.id, organization_id=organization_id, environment=ticket.environment,
                ticket_id=ticket_id, action_type=ACTION_TYPE.get(kind, kind), payload=payload, risk_level="low",
                requires_approval=True, approval_status=status, proposal_type=kind,
                approval_reasons=["A1:not_automated"], context_cursor_message_id=newest,
                context_ticket_status=ticket.status, expires_at=utc_now() + timedelta(hours=72),
            )
            values.update(fields)
            proposal = AISuggestedActionORM(**values)
            db.add(proposal)
            await db.commit()
            return proposal.id

    return await _seed()


def seed_document(session_factory, organization_id: str, document_id: str, version_id: str) -> None:
    """A live knowledge document whose active version is ``version_id`` — what a proposal's
    citation must still point at to be executable (doc 30, ``evidence_changed``)."""
    from app.models.knowledge import KnowledgeDocumentORM, KnowledgeDocumentVersionORM, KnowledgeSourceORM

    async def _seed():
        async with session_factory() as db:
            source = KnowledgeSourceORM(organization_id=organization_id, name=f"src-{document_id}")
            db.add(source)
            await db.flush()
            db.add(KnowledgeDocumentORM(id=document_id, organization_id=organization_id, source_id=source.id,
                                        title="Export guide", content_type="text/plain", status="ingested",
                                        active_version_id=version_id))
            await db.flush()
            db.add(KnowledgeDocumentVersionORM(id=version_id, organization_id=organization_id,
                                               document_id=document_id, version_number=1, status="ingested",
                                               content_type="text/plain"))
            await db.commit()

    asyncio.run(_seed())


def install_workflow(monkeypatch, *, script: dict | None = None, results: list | None = None,
                     real_retrieval: bool = False) -> SimpleNamespace:
    """Runs use the real service, graph and finalize; only the model (and, unless
    ``real_retrieval``, the knowledge search) are fakes. By default the model drafts a cited reply.

    ``script`` may be changed between runs. ``gateways`` has one entry per run, ``queries`` one per
    fake search. To fail a run use ``script["reply_v1"] = <exception>``: that step runs alone.
    """
    from app.ai_engine.workflow.nodes import proposal as p
    from app.ai_engine.workflow.nodes.analyze import AnalysisOutput
    from app.services import ai_workflow_runner
    from app.services.rag_service import SearchOutcome

    found = [{"chunk_id": "c1", "document_id": "DOC-c1", "version_id": "VER-c1", "title": "Export guide",
              "source": "Export guide", "score": 0.9, "content": "Exports are under Settings → Data → Export.",
              "citation": {"document_id": "DOC-c1", "version_id": "VER-c1", "chunk_id": "c1"}}]
    fakes = SimpleNamespace(gateways=[], queries=[], script={
        "analysis_v1": AnalysisOutput(
            category="technical", intent="export_data", requested_action="how_to", sentiment="neutral", urgency="low",
            language="en", missing_information=[], is_spam=False, recommends_human=False, confidence=0.95),
        "reply_v1": p.ReplyOutput(body="Open Settings → Data → Export [1].", cited_indices=[1], confidence=0.9),
        **(script or {})})

    def gateway(model, budget):
        gw = FakeGateway(fakes.script, on_call=lambda _prompt_id: budget.charge(gw.usage))
        fakes.gateways.append(gw)
        return gw

    class Retrieval:
        async def search(self, **kw):
            fakes.queries.append(kw)
            hits = found if results is None else results
            return SearchOutcome(list(hits), len(hits))

    monkeypatch.setattr(ai_workflow_runner, "workflow_gateway", gateway)
    if not real_retrieval:
        monkeypatch.setattr(ai_workflow_runner, "workflow_retrieval", lambda sessions: Retrieval())
    return fakes


def prompt_texts(fakes) -> list[str]:
    """Every prompt sent to the fake model, system and user messages joined."""
    return ["\n".join(m.content for m in call["messages"]) for gw in fakes.gateways for call in gw.calls]
