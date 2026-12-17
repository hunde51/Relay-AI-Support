"""Celery tasks must not reuse DB connections across event loops.

Every task call runs its coroutine in a new ``asyncio.run`` loop inside a long-lived
worker process. asyncpg connections belong to the loop that opened them, so a pooled
connection left over from an earlier task fails the next task with "cannot perform
operation: another operation is in progress" (seen live: the first AI run per worker
process worked, later ones stayed queued forever).
"""
import asyncio
import inspect
import re

import pytest

from app.background import tasks


class LoopBoundEngine:
    """Stands in for the app engine: its pooled connection is tied to one event loop."""

    def __init__(self):
        self.pooled_loop = None
        self.disposals: list[tuple[bool, bool]] = []  # (close, called inside a running loop)

    async def dispose(self, close: bool = True):
        self.disposals.append((close, asyncio.get_running_loop().is_running()))
        self.pooled_loop = None

    async def query(self) -> str:
        loop = asyncio.get_running_loop()
        if self.pooled_loop is not None and self.pooled_loop is not loop:
            raise RuntimeError("cannot perform operation: another operation is in progress")
        self.pooled_loop = loop  # the connection goes back to the pool, bound to this loop
        return "ok"


def test_fake_engine_reproduces_the_cross_loop_failure():
    engine = LoopBoundEngine()
    assert asyncio.run(engine.query()) == "ok"
    with pytest.raises(RuntimeError, match="another operation is in progress"):
        asyncio.run(engine.query())


def test_consecutive_tasks_in_one_process_each_get_a_fresh_pool(monkeypatch):
    engine = LoopBoundEngine()
    monkeypatch.setattr(tasks, "engine", engine)

    assert tasks._run_async(engine.query()) == "ok"
    assert tasks._run_async(engine.query()) == "ok"
    assert tasks._run_async(engine.query()) == "ok"

    # Per task: drop any left-over pool first, then close this task's connections
    # while its own loop is still running.
    assert engine.disposals == [(False, True), (True, True)] * 3


def test_pool_is_closed_even_when_the_task_fails(monkeypatch):
    engine = LoopBoundEngine()
    monkeypatch.setattr(tasks, "engine", engine)

    async def failing():
        await engine.query()
        raise ValueError("boom")

    with pytest.raises(ValueError, match="boom"):
        tasks._run_async(failing())
    assert engine.disposals[-1] == (True, True)
    assert tasks._run_async(engine.query()) == "ok"


def test_every_task_runs_through_the_helper():
    source = inspect.getsource(tasks)
    helper = inspect.getsource(tasks._run_async)
    outside_helper = source.replace(helper, "")
    assert re.findall(r"\basyncio\.run\(", outside_helper) == []
    assert source.count("_run_async(") >= 12
