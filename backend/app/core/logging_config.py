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
  "request_id": "abc12345",           # present when set by middleware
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
import sys
import traceback
from datetime import datetime, timezone
from typing import Any


class _JsonFormatter(logging.Formatter):
    """Emit log records as single-line JSON."""

    # Fields the application may inject via logger.info(..., extra={...})
    _EXTRA_KEYS = ("request_id", "org", "user", "task_id", "run_id")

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
        for key in self._EXTRA_KEYS:
            val = getattr(record, key, None)
            if val and val != "-":
                entry[key] = val

        # Attach exception info when present
        if record.exc_info:
            entry["exc"] = "".join(traceback.format_exception(*record.exc_info)).strip()
        elif record.exc_text:
            entry["exc"] = record.exc_text

        return json.dumps(entry, default=str)


def configure_logging(level: str = "INFO") -> None:
    """Configure root and application loggers to emit JSON to stdout.

    Call this once, before any other logging happens.  Calling it multiple
    times is safe — subsequent calls are no-ops if the root logger already
    has our handler attached.
    """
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
