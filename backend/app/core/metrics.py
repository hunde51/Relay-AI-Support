"""Prometheus metrics for RelayAI (doc 34 §3).

Registered at import time. ``exposition()`` is what ``GET /metrics`` and the worker exporter return.

Several processes: the API runs several uvicorn workers and a Celery worker forks its task
processes, so one process only knows its own numbers. With ``PROMETHEUS_MULTIPROC_DIR`` set
(docker-compose does), every process writes to that folder and ``exposition()`` adds them up. The
folder must be empty when the container starts (a tmpfs). Without the variable: this process only.

No organization, ticket or customer label, ever: labels are codes from this repository.
"""
from __future__ import annotations

import os

from prometheus_client import CONTENT_TYPE_LATEST, REGISTRY, CollectorRegistry, Counter, Gauge, Histogram, generate_latest

# ── AI runs ──────────────────────────────────────────────────────────────────
ai_runs_total = Counter("relayai_ai_runs_total", "AI run attempts by result", ["status", "trigger"])
ai_runs_active = Gauge("relayai_ai_runs_active", "AI runs currently in progress", multiprocess_mode="livesum")
ai_run_duration = Histogram(
    "relayai_ai_run_duration_seconds", "One attempt of an AI run; outcome is the run's status, or retry", ["outcome"],
    buckets=[1, 2, 3, 5, 8, 13, 20, 30, 60, 120, 300],
)
ai_queue_age = Histogram(
    "relayai_ai_queue_age_seconds", "Time a run waited before a worker claimed it",
    buckets=[0.5, 1, 2, 5, 10, 30, 60, 120, 300, 900],
)
ai_node_duration = Histogram(
    "relayai_ai_node_duration_seconds", "One step of the v2 workflow", ["node", "status"],
    buckets=[0.005, 0.02, 0.1, 0.5, 1, 2, 4, 8, 15, 30, 60, 120],
)
ai_runs_reaped_total = Counter("relayai_ai_runs_reaped_total", "Runs recovered after their worker died", ["result"])
ai_duplicate_deliveries_total = Counter("relayai_ai_duplicate_deliveries_total", "Broker messages for a run already taken")

# ── Model and knowledge search ───────────────────────────────────────────────
ai_llm_calls_total = Counter("relayai_ai_llm_calls_total", "Model calls (v2)", ["prompt_id", "outcome"])
ai_llm_latency = Histogram(
    "relayai_ai_llm_latency_seconds", "One model call, including the client's own retries", ["prompt_id"],
    buckets=[0.5, 1, 1.5, 2, 3, 5, 8, 13, 20, 30, 60],
)
ai_llm_tokens_total = Counter("relayai_ai_llm_tokens_total", "Tokens (thought is part of output)", ["prompt_id", "kind"])
ai_retrieval_total = Counter("relayai_ai_retrieval_total", "Knowledge searches by evidence grade", ["grade", "reason"])
ai_retrieval_top_score = Histogram(
    "relayai_ai_retrieval_top_score", "Best score of a search that found something",
    buckets=[0.60, 0.63, 0.66, 0.69, 0.72, 0.75, 0.80, 0.85, 0.90],
)

# ── Decisions ────────────────────────────────────────────────────────────────
ai_policy_decisions_total = Counter(
    "relayai_ai_policy_decisions_total", "Policy reasons of finished runs (a run has several)", ["proposal_type", "reason"])
ai_validation_issues_total = Counter("relayai_ai_validation_issues_total", "Draft validation issues", ["code"])
ai_proposals_total = Counter(
    "relayai_ai_proposals_total", "AI proposals entering a status", ["status", "decision_mode"])
ai_approval_latency = Histogram(
    "relayai_ai_approval_latency_seconds", "From a proposal to a person's decision", ["outcome"],
    buckets=[60, 300, 900, 3600, 4 * 3600, 12 * 3600, 24 * 3600, 72 * 3600],
)

# ── Backlog, read from the database by the maintenance task every minute ─────
ai_queued_runs = Gauge("relayai_ai_queued_runs", "Runs waiting for a worker", multiprocess_mode="mostrecent")
ai_oldest_queued_seconds = Gauge(
    "relayai_ai_oldest_queued_run_seconds", "Age of the oldest waiting run (0 = none)", multiprocess_mode="mostrecent")
ai_pending_proposals = Gauge(
    "relayai_ai_pending_proposals", "Proposals waiting for a person", multiprocess_mode="mostrecent")
ai_oldest_pending_seconds = Gauge(
    "relayai_ai_oldest_pending_proposal_seconds", "Age of the oldest waiting proposal (0 = none)",
    multiprocess_mode="mostrecent")
ai_maintenance_last_run = Gauge(
    "relayai_ai_maintenance_last_run_timestamp_seconds", "When the AI maintenance task last finished",
    multiprocess_mode="mostrecent")

# ── The rest of the application ──────────────────────────────────────────────
tickets_active = Gauge(
    "relayai_tickets_active", "Tickets with status != resolved/closed", multiprocess_mode="mostrecent")
# Doc 19: Redis-backed limiters running on the in-process fallback.
rate_limiter_fallback_total = Counter(
    "relayai_rate_limiter_fallback_total", "Times a limiter switched to the in-process fallback", ["limiter"]
)
rate_limiter_fallback_active = Gauge(
    "relayai_rate_limiter_fallback_active", "1 while a limiter runs on the in-process fallback", ["limiter"],
    multiprocess_mode="livemax",
)
request_duration = Histogram(
    "relayai_http_request_duration_seconds",
    "HTTP request duration in seconds",
    buckets=[0.01, 0.05, 0.1, 0.5, 1.0, 2.0, 5.0, 10.0],
)


def multiprocess_dir() -> str | None:
    return os.environ.get("PROMETHEUS_MULTIPROC_DIR") or None


def collecting_registry() -> CollectorRegistry:
    """The registry to expose: all processes of this container when they share a folder."""
    if not multiprocess_dir():
        return REGISTRY
    from prometheus_client import multiprocess

    registry = CollectorRegistry()
    multiprocess.MultiProcessCollector(registry)
    return registry


def exposition() -> tuple[bytes, str]:
    return generate_latest(collecting_registry()), CONTENT_TYPE_LATEST
