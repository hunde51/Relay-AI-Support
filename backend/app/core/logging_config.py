"""Structured logging configuration.

Call ``configure_logging()`` once at startup.  After that, every ``logging``
call in the application emits a single-line JSON object compatible with
log aggregators (Loki, CloudWatch, Datadog, etc.).

Format
------
{
  "ts": "2026-12-04T18:00:00.000Z",   # ISO-8601 UTC timestamp
  "level": "INFO",
  "logger": "app.http",
  "msg": "...",
  "request_id": "<32 hex characters>", # ids come from app.core.log_context or ``extra``
  "org": "ORG-abc123",                # present when set by middleware
  "user": "USR-xyz789"                # present when set by middleware
}

Usage
-----
In any module::

    import logging
    logger = logging.getLogger(__name__)
    logger.info("something happened", extra={"request_id": "...", "org": "..."})
"""

import json
import logging
import re
import sys
import traceback
from datetime import datetime, timezone
from typing import Any

from app.core import log_context


# PostgreSQL's "DETAIL:  Failing row contains (…)" repeats the row: message texts, emails.
_DB_DETAIL = re.compile(r"DETAIL:.*?(?=\n\[SQL|\n\nThe above exception|\n\nDuring handling|\Z)", re.DOTALL)


def _without_row_values(text: str) -> str:
    return _DB_DETAIL.sub("DETAIL: [hidden]", text)


class _JsonFormatter(logging.Formatter):
    """Emit log records as single-line JSON."""

    # Fields taken from ``extra={...}`` or the log context. An allow-list on purpose: ids, codes and
    # numbers only, never text written by a customer, an agent or the model (doc 34 §2).
    _EXTRA_KEYS = (
        "request_id", "org", "user", "task_id", "task", "run_id", "ticket_id", "proposal_id",
        "attempt", "trigger", "status", "outcome", "reason", "reasons", "code", "error_code", "error_class",
        "node", "duration_ms", "latency_ms", "queue_age_ms", "prompt_id", "model", "input_tokens",
        "output_tokens", "thought_tokens", "results", "top_score", "grade", "proposal_type", "risk_level",
        "approval_required", "policy_version", "decision_mode", "counts",
        "job_id", "document_id", "delivery_id", "endpoint_id", "event_type", "event_id",
    )
    _VALUE_MAX = 200

    def format(self, record: logging.LogRecord) -> str:  # noqa: A003
        entry: dict[str, Any] = {
            "ts": datetime.fromtimestamp(record.created, tz=timezone.utc).strftime(
                "%Y-%m-%dT%H:%M:%S.%f"
            )[:-3]
            + "Z",
            "level": record.levelname,
            "logger": record.name,
            "msg": record.getMessage(),
        }

        # Attach optional context fields when present
        context = getattr(record, "log_context", None) or {}
        for key in self._EXTRA_KEYS:
            val = getattr(record, key, None)
            if val is None:
                val = context.get(key)
            if val is None or val in ("", "-"):
                continue
            entry[key] = val[: self._VALUE_MAX] if isinstance(val, str) else val

        # Attach exception info when present
        if record.exc_info:
            entry["exc"] = _without_row_values("".join(traceback.format_exception(*record.exc_info)).strip())
        elif record.exc_text:
            entry["exc"] = _without_row_values(record.exc_text)

        return json.dumps(entry, default=str)


def _attach_log_context() -> None:
    """Every record remembers the ids bound when it was made (``record.log_context``)."""
    make = logging.getLogRecordFactory()
    if getattr(make, "with_log_context", False):
        return

    def factory(*args, **kwargs):
        record = make(*args, **kwargs)
        record.log_context = log_context.current()
        return record

    factory.with_log_context = True
    logging.setLogRecordFactory(factory)


def configure_logging(level: str = "INFO") -> None:
    """Configure root and application loggers to emit JSON to stdout.

    Call this once, before any other logging happens.  Calling it multiple
    times is safe — subsequent calls are no-ops if the root logger already
    has our handler attached.
    """
    _attach_log_context()
    root = logging.getLogger()

    # Avoid duplicate handlers on repeated calls (e.g. during tests)
    if any(isinstance(h, logging.StreamHandler) and isinstance(getattr(h, "formatter", None), _JsonFormatter) for h in root.handlers):
        return

    handler = logging.StreamHandler(sys.stdout)
    handler.setFormatter(_JsonFormatter())
    root.setLevel(getattr(logging, level.upper(), logging.INFO))
    root.addHandler(handler)

    # Silence noisy third-party loggers
    for noisy in ("sqlalchemy.engine", "sqlalchemy.pool", "uvicorn.access", "httpx", "httpcore"):
        logging.getLogger(noisy).setLevel(logging.WARNING)
