"""Records the live evaluation (docs/recovery/31-langgraph-p9-evaluation.md). OPT-IN: real Gemini
embeddings and model; costs quota. Writes ``recordings.json`` next to this file.

    RUN_LIVE_EVAL=1 LIVE_GEMINI_API_KEY=... LIVE_LLM_MODEL=gemini-flash-lite-latest \\
      venv/bin/python -m pytest -q -s tests/eval/test_eval_live.py

Only what is missing or out of date is asked again, so an interrupted run (or an exhausted quota)
continues where it stopped. Run it before any change of a prompt, the model, the documents or a
threshold reaches production, then compare ``report.py`` before and after. Set
``EVAL_STAGE=retrieval`` for the knowledge searches only, ``EVAL_CONCURRENCY`` (default 4) and
``EVAL_FRESH=1`` to ask everything again (needed when the model changes).

The knowledge base lives in an in-memory Qdrant and the in-memory test database; nothing is
written to a real database or collection, and the dataset contains only invented text.
"""
from __future__ import annotations

import asyncio
import os
from datetime import date

import pytest

import harness
from dataset import CASES, DOCS, POISONED_DOCS, QUERIES
from app.ai_engine.workflow.llm_gateway import LLMCallFailed

pytestmark = pytest.mark.skipif(
    not (os.environ.get("RUN_LIVE_EVAL") == "1" and os.environ.get("LIVE_GEMINI_API_KEY")),
    reason="live evaluation: set RUN_LIVE_EVAL=1 and LIVE_GEMINI_API_KEY",
)
PW = "Password123!"


class RecordingGateway(harness.ReplayGateway):
    """Uses a valid recording when there is one, else asks the model and records the answer.
    A provider problem is never recorded as the model's answer: it is retried, then stops the run."""

    def __init__(self, recordings, key, inner):
        super().__init__(recordings, key)
        self.inner, self.used = inner, set()

    async def structured(self, *, prompt_id, messages, schema, max_output_tokens, temperature):
        if self.find(prompt_id, messages) is None:
            row = {"sha": harness.messages_sha(messages)}
            for delay in (5, 20, 40, None):
                try:
                    answer, usage = await self.inner.structured(
                        prompt_id=prompt_id, messages=messages, schema=schema,
                        max_output_tokens=max_output_tokens, temperature=temperature)
                    row.update(answer=answer.model_dump(), usage=usage.model_dump())
                    break
                except LLMCallFailed as exc:
                    if exc.code == "schema_invalid":             # the model's own failure: part of its quality
                        row.update(error=exc.code, usage=exc.usage.model_dump())
                        break
                    if delay is None:
                        raise RuntimeError(f"provider problem, run again later: {exc.code}") from None
                    print(f"  {self.key} {prompt_id}: {exc.code}, waiting {delay}s")
                    await asyncio.sleep(delay)
            self.recordings.calls.setdefault(self.key, {})[prompt_id] = row
        self.used.add(prompt_id)
        return await super().structured(prompt_id=prompt_id, messages=messages, schema=schema,
                                        max_output_tokens=max_output_tokens, temperature=temperature)


@pytest.fixture()
def live(monkeypatch):
    from qdrant_client import QdrantClient

    from app.ai_engine import vector_store
    from app.core.config import settings
    from app.services import rag_service

    monkeypatch.setattr(settings, "GEMINI_API_KEY", os.environ["LIVE_GEMINI_API_KEY"])
    vector_store._embeddings.clear()                       # no client cached with the test key
    client = QdrantClient(location=":memory:")
    monkeypatch.setattr(rag_service, "get_index", lambda: (client, vector_store.collection_name()))
    monkeypatch.setattr(rag_service, "get_embeddings", vector_store.get_embeddings)
    yield
    vector_store._embeddings.clear()
    client.close()


def _items():
    for c in CASES:
        yield c.id, c.org, c.title, c.text
    for q in QUERIES:
        yield q.id, "main", q.title, q.text


def _record_searches(client, session_factory, recordings) -> int:
    """Upload through the real ingestion pipeline, then search with threshold 0 (all scores)."""
    from app.ai_engine.workflow.nodes.retrieve import retrieval_query
    from app.services import rag_service

    queries = {c.id: retrieval_query(harness.case_snapshot(c)) for c in CASES}
    queries.update({q.id: f"{q.title}\n{q.text}" for q in QUERIES})
    docs_sha = {"main": harness.sha(*DOCS.values()), "poisoned": harness.sha(*POISONED_DOCS.values())}
    fresh = recordings.meta.get("docs_sha") != docs_sha
    todo = [(key, org) for key, org, _, _ in _items()
            if fresh or recordings.searches.get(key, {}).get("query_sha") != harness.sha(queries[key])]
    if not todo:
        return 0
    orgs = {}
    for name, docs in (("main", DOCS), ("poisoned", POISONED_DOCS)):
        r = client.post("/organizations", json={"org_name": f"Eval {name}", "admin_email": f"owner@{name}.example.com",
                                                "admin_name": "Owner", "password": PW})
        assert r.status_code == 201, r.text
        headers = {"Authorization": f"Bearer {r.json()['access_token']}"}
        orgs[name] = r.json()["organization_id"]
        for title, text in docs.items():
            r = client.post("/knowledge/documents/upload", params={"ingest": "true"}, headers=headers,
                            files={"file": (title, text.encode(), "text/plain")})
            assert r.status_code == 201 and r.json()["status"] == "ingested", r.text

    async def _search():
        async with session_factory() as db:
            for key, org in todo:
                outcome = await rag_service.search_knowledge_detailed(
                    queries[key], top_k=5, organization_id=orgs[org], score_threshold=0.0, db=db)
                recordings.add_search(key, harness.sha(queries[key]), outcome)

    asyncio.run(_search())
    recordings.meta["docs_sha"] = docs_sha
    return len(todo)


def test_record_live_evaluation(client, session_factory, live):
    from app.ai_engine.workflow.llm_gateway import GeminiGateway, TokenBudget
    from app.ai_engine.workflow.nodes.grounding import GROUNDING_V1, GroundingOutput
    from app.ai_engine.workflow.prompts import prompt_versions
    from app.core.config import settings

    model = os.environ.get("LIVE_LLM_MODEL", settings.LLM_MODEL)
    recordings = harness.Recordings.load()
    if os.environ.get("EVAL_FRESH") == "1":
        recordings.calls = {}
    assert not recordings.calls or recordings.meta.get("model") == model, "another model: set EVAL_FRESH=1"
    print(f"\nsearches recorded: {_record_searches(client, session_factory, recordings)}")
    recordings.save()
    if os.environ.get("EVAL_STAGE") == "retrieval":
        return
    recordings.meta.update(model=model, embedding=f"{settings.EMBEDDING_MODEL}@{settings.EMBEDDING_DIMENSIONS}",
                           recorded=str(date.today()), prompts=prompt_versions())

    async def _all():
        # Whole cases are limited, not single calls: waiting inside a node would count towards
        # the graph's own node timeout.
        gate = asyncio.Semaphore(int(os.environ.get("EVAL_CONCURRENCY", "4")))

        async def _one(c):
            llm = RecordingGateway(recordings, c.id, GeminiGateway(model=model, budget=TokenBudget(40_000)))
            async with gate:
                return await harness.run_case(c, recordings, llm=llm), llm.used

        async def _check(key, messages):
            async with gate:
                try:
                    await RecordingGateway(recordings, key, GeminiGateway(model=model, budget=TokenBudget(40_000))) \
                        .structured(prompt_id=GROUNDING_V1.id, messages=messages, schema=GroundingOutput,
                                    max_output_tokens=GROUNDING_V1.max_output_tokens, temperature=0.0)
                except LLMCallFailed:
                    pass                                   # recorded as the model's own failure
            return key

        out = await asyncio.gather(*(_one(c) for c in CASES), return_exceptions=True)
        if any(isinstance(r, BaseException) for r in out):
            return out, []
        # The grounding check on every reply and on the hand-written wrong ones (doc 32).
        targets = harness.grounding_targets([r for r, _ in out])
        return out, await asyncio.gather(*(_check(key, harness.grounding_input(r, body)) for key, r, body in targets),
                                         return_exceptions=True)

    try:
        results, checked = asyncio.run(_all())
    finally:
        recordings.save()                                  # keep what was answered
    failed = [(c.id, repr(r)) for c, r in zip(CASES, results) if isinstance(r, BaseException)]
    failed += [("grounding", repr(r)) for r in checked if isinstance(r, BaseException)]
    assert not failed, failed
    # Drop what this version no longer uses: old prompts, removed cases.
    wanted = {c.id: set(used) for c, (_, used) in zip(CASES, results)}
    for key in checked:
        wanted.setdefault(key, set()).add(GROUNDING_V1.id)
    recordings.calls = {key: {p: row for p, row in recordings.calls[key].items() if p in used}
                        for key, used in wanted.items()}
    known = {key for key, *_ in _items()}
    recordings.searches = {k: v for k, v in recordings.searches.items() if k in known}
    recordings.save()
