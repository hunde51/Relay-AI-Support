"""Logs, ids and metrics of the Celery workers (doc 34 §2, §3). Imported by ``celery_app``.

- JSON logs: without ``setup_logging`` Celery installs its own format and drops every field.
- Ids: the ``request_id`` of the request that queued a task travels in the task's headers, and
  each log line of the task carries it with the ``task_id``.
- Metrics: the main process serves the numbers of all its task processes on ``WORKER_METRICS_PORT``.
"""
from __future__ import annotations

import logging
import os

from celery import signals

from app.core import log_context

logger = logging.getLogger("app.worker")
HEADER = "relayai_request_id"


@signals.setup_logging.connect
def _json_logs(loglevel=None, **_):
    from app.core.logging_config import configure_logging

    configure_logging(logging.getLevelName(loglevel) if isinstance(loglevel, int) else (loglevel or "INFO"))


@signals.before_task_publish.connect
def _send_request_id(headers=None, **_):
    request_id = log_context.current().get("request_id")
    if headers is not None and request_id:
        headers[HEADER] = request_id


@signals.task_prerun.connect
def _bind_task(task_id=None, task=None, **_):
    # A task process runs one task at a time; the block is closed in _unbind_task.
    request = getattr(task, "request", None)
    block = log_context.bound(task_id=task_id, task=getattr(task, "name", "").rsplit(".", 1)[-1],
                              request_id=getattr(request, HEADER, None))
    block.__enter__()
    if request is not None:
        request.relayai_log_block = block


@signals.task_postrun.connect
def _unbind_task(task=None, **_):
    block = getattr(getattr(task, "request", None), "relayai_log_block", None)
    if block is not None:
        block.__exit__(None, None, None)


@signals.worker_ready.connect
def _serve_metrics(**_):
    port = os.environ.get("WORKER_METRICS_PORT")
    if not port:
        return
    from prometheus_client import start_http_server

    from app.core.metrics import collecting_registry, multiprocess_dir

    if not multiprocess_dir():
        logger.warning("worker.metrics.not_served: PROMETHEUS_MULTIPROC_DIR is not set")
        return
    try:
        start_http_server(int(port), registry=collecting_registry())
        logger.info("worker.metrics.serving port=%s", port)
    except Exception:
        logger.warning("worker.metrics.not_served", exc_info=True)      # the worker itself must keep working


@signals.worker_process_shutdown.connect
def _forget_process(pid=None, **_):
    from app.core.metrics import multiprocess_dir

    if multiprocess_dir():
        from prometheus_client import multiprocess

        multiprocess.mark_process_dead(pid or os.getpid())
