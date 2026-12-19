"""Run journal and node instrumentation (docs/recovery/langgraph-all.md §24.5, §13.3).

Each node execution becomes one ``ai_steps`` row with real timing, the attempt, a status, an
error code and a summary of counts and codes — never ticket, document or draft text. The step is
streamed to the portal's AI sockets only (never the widget, D11). Journal writes are best effort:
a failure is logged and never stops the run.

Published step-name contract for the portal (replaces the v1 node names): ``STEP_NAMES``.
"""
from __future__ import annotations

import functools
import logging
import re
import time
from datetime import datetime, timedelta

from app.ai_engine.workflow.context import assert_same_tenant
from app.ai_engine.workflow.state import WRITERS
from app.core.metrics import ai_node_duration

logger = logging.getLogger(__name__)

STEP_NAMES = (
    "load_context", "check_eligibility", "analyze_ticket", "retrieve_evidence", "apply_policy",
    "generate_proposal", "validate_proposal", "repair_proposal", "verify_grounding",
    "downgrade_to_handoff", "decide_approval", "build_outcome",
)
STEP_STATUSES = ("completed", "degraded", "failed")
_CODE = re.compile(r"^[A-Za-z0-9_:.\-]{1,64}$")   # codes only: no spaces, no sentences


class WriterViolation(RuntimeError):
    """A node returned a state key it does not own (writer map, §13.3). A programming error."""


def safe_summary(summary: dict | None) -> dict:
    """Keep only numbers, booleans, None and short machine codes. Text is dropped."""
    out: dict = {}
    for key, value in (summary or {}).items():
        if not isinstance(key, str) or not _CODE.match(key):
            continue
        if value is None or isinstance(value, (bool, int, float)):
            out[key] = value
        elif isinstance(value, str) and _CODE.match(value):
            out[key] = value
        elif isinstance(value, (list, tuple)) and all(isinstance(v, str) and _CODE.match(v) for v in value):
            out[key] = list(value)[:20]
    return out


def check_writes(node: str, update: dict) -> None:
    for key in update or {}:
        owners = WRITERS.get(key)
        if owners is None or not ("*" in owners or node in owners):
            raise WriterViolation(f"node {node!r} may not write state key {key!r}")


class DbRunJournal:
    def __init__(self, *, run_id: str, organization_id: str, ticket_id: str, attempt: int,
                 sessions=None, stream: bool = True):
        if sessions is None:
            from app.db.database import SessionLocal as sessions
        self._sessions = sessions
        self.run_id, self.organization_id, self.ticket_id, self.attempt = run_id, organization_id, ticket_id, attempt
        self.stream = stream

    async def step(self, *, node: str, status: str, started_at: datetime, duration_ms: int,
                   summary: dict, error_code: str | None = None) -> None:
        from app.models.ai import AIStepORM

        summary = safe_summary(summary)
        record = {"summary": summary, "attempt": self.attempt, "duration_ms": duration_ms, "error_code": error_code}
        try:
            async with self._sessions() as db:
                db.add(AIStepORM(
                    ai_run_id=self.run_id, organization_id=self.organization_id, step_name=node, status=status,
                    output=record, attempt=self.attempt, duration_ms=duration_ms,
                    started_at=started_at, completed_at=started_at + timedelta(milliseconds=duration_ms),
                    error=error_code,
                ))
                await db.commit()
        except Exception:
            logger.warning("ai.journal.write_failed", extra={"run_id": self.run_id, "node": node}, exc_info=True)
        if self.stream:
            try:
                from app.core.ws_manager import manager

                await manager.stream_ai_step(self.organization_id, self.ticket_id, {
                    "step": node, "status": status, "run_id": self.run_id, **record})
            except Exception:
                logger.warning("ai.journal.stream_failed", extra={"run_id": self.run_id, "node": node}, exc_info=True)


def _observe(node: str, status: str, clock: float, code: str | None) -> int:
    elapsed = time.monotonic() - clock
    ai_node_duration.labels(node=node, status=status).observe(elapsed)
    logger.info("ai.node.failed" if status == "failed" else "ai.node.completed", extra={
        "node": node, "status": status, "duration_ms": int(elapsed * 1000), "error_code": code})
    return int(elapsed * 1000)


def instrumented(node: str, summarize=None):
    """Wrap a node ``async (state, runtime) -> dict``: tenant check, writer-map check, timing and
    one journal step. A node that recorded an error of its own is ``degraded``; one that raised is
    ``failed`` (the exception propagates)."""
    if node not in STEP_NAMES:
        raise ValueError(f"unknown step name {node!r}")

    def decorator(fn):
        @functools.wraps(fn)
        async def wrapper(state, runtime):
            ctx = runtime.context
            assert_same_tenant(state, ctx)
            started, clock = ctx.now(), time.monotonic()
            try:
                update = await fn(state, runtime)
            except Exception as exc:
                code = getattr(exc, "code", None) or type(exc).__name__
                await ctx.journal.step(node=node, status="failed", started_at=started,
                                       duration_ms=_observe(node, "failed", clock, code), summary={}, error_code=code)
                raise
            update = update or {}
            check_writes(node, update)
            own_errors = [e for e in update.get("errors") or [] if getattr(e, "node", None) == node]
            status, code = ("degraded", own_errors[-1].code) if own_errors else ("completed", None)
            await ctx.journal.step(
                node=node, status=status, started_at=started, duration_ms=_observe(node, status, clock, code),
                summary=summarize(update) if summarize else {}, error_code=code,
            )
            return update
        return wrapper
    return decorator
