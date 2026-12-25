"""Knowledge search never waits a minute on one slow embedding call: bounded attempts + a cache."""
import asyncio
import time

import pytest

from app.core.config import settings
from app.services import rag_service


class Provider:
    """Stands in for ``embed_query``: each call takes ``delays[i]`` seconds (or raises)."""

    def __init__(self, *delays):
        self.delays = list(delays)
        self.calls = 0

    def __call__(self, query):
        delay = self.delays[min(self.calls, len(self.delays) - 1)]
        self.calls += 1
        if isinstance(delay, Exception):
            raise delay
        time.sleep(delay)
        return [float(len(query))] * 3


@pytest.fixture()
def fast(monkeypatch):
    monkeypatch.setattr(settings, "QUERY_EMBEDDING_TIMEOUT_SECONDS", 0.5)
    monkeypatch.setattr(settings, "QUERY_EMBEDDING_ATTEMPTS", 2)
    monkeypatch.setattr(rag_service, "embedding_signature", lambda: "sig-a")


def run(coro):
    return asyncio.run(coro)


def timed(coro):
    """(result or exception, seconds the caller waited). Measured inside the loop: asyncio.run()
    itself waits for abandoned threads at shutdown, which a long-running server never does."""
    async def go():
        started = time.monotonic()
        try:
            return await coro, time.monotonic() - started
        except Exception as exc:
            return exc, time.monotonic() - started
    return asyncio.run(go())


def test_a_slow_call_is_abandoned_and_retried(monkeypatch, fast):
    p = Provider(3.0, 0.0)
    monkeypatch.setattr(rag_service, "embed_query", p)
    out, waited = timed(rag_service.embed_query_bounded("refund"))
    assert out == [6.0] * 3
    assert p.calls == 2 and waited < 1.5                              # not the 3 s of the slow call


def test_a_transient_error_is_retried_once(monkeypatch, fast):
    p = Provider(ConnectionError("reset"), 0.0)
    monkeypatch.setattr(rag_service, "embed_query", p)
    assert run(rag_service.embed_query_bounded("refund")) and p.calls == 2


def test_persistent_trouble_raises_after_the_attempts(monkeypatch, fast):
    p = Provider(3.0)
    monkeypatch.setattr(rag_service, "embed_query", p)
    out, waited = timed(rag_service.embed_query_bounded("refund"))
    assert isinstance(out, asyncio.TimeoutError)
    assert p.calls == 2 and waited < 1.6

    p = Provider(RuntimeError("quota"))
    monkeypatch.setattr(rag_service, "embed_query", p)
    with pytest.raises(RuntimeError):
        run(rag_service.embed_query_bounded("other"))
    assert p.calls == 2


def test_repeated_queries_use_the_cache(monkeypatch, fast):
    p = Provider(0.0)
    monkeypatch.setattr(rag_service, "embed_query", p)
    for _ in range(3):
        run(rag_service.embed_query_bounded("refund"))
    assert p.calls == 1
    run(rag_service.embed_query_bounded("refunds"))                    # other text: a new call
    assert p.calls == 2
    monkeypatch.setattr(rag_service, "embedding_signature", lambda: "sig-b")
    run(rag_service.embed_query_bounded("refund"))                     # other model: never reused
    assert p.calls == 3


def test_failures_are_not_cached(monkeypatch, fast):
    monkeypatch.setattr(settings, "QUERY_EMBEDDING_ATTEMPTS", 1)
    p = Provider(RuntimeError("down"), 0.0)
    monkeypatch.setattr(rag_service, "embed_query", p)
    with pytest.raises(RuntimeError):
        run(rag_service.embed_query_bounded("refund"))
    assert run(rag_service.embed_query_bounded("refund")) and p.calls == 2


def test_the_cache_is_bounded(monkeypatch, fast):
    monkeypatch.setattr(settings, "QUERY_EMBEDDING_CACHE_SIZE", 2)
    p = Provider(0.0)
    monkeypatch.setattr(rag_service, "embed_query", p)
    for q in ("a", "b", "c", "a"):
        run(rag_service.embed_query_bounded(q))
    assert p.calls == 4 and len(rag_service._query_cache) == 2         # "a" was evicted by "c"
