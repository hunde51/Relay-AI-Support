"""Ids that every log line of a request, task or AI run carries (doc 34 §2).

``with bound(run_id=...)`` adds them for everything logged inside, in this module or any other,
including coroutines started there. ``configure_logging`` copies them onto each log record.
"""
from __future__ import annotations

from contextlib import contextmanager
from contextvars import ContextVar

_fields: ContextVar[dict] = ContextVar("relayai_log_context", default={})


def current() -> dict:
    return _fields.get()


@contextmanager
def bound(**fields):
    token = _fields.set({**_fields.get(), **{k: v for k, v in fields.items() if v is not None}})
    try:
        yield
    finally:
        _fields.reset(token)


def add(**fields) -> None:
    """Add ids that became known later; they end with the surrounding ``bound`` block."""
    _fields.set({**_fields.get(), **{k: v for k, v in fields.items() if v is not None}})
