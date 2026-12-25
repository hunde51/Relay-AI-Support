from celery import Celery

from app.background import observability  # noqa: F401 — connects the worker signals
from app.core.config import assert_no_external_tracing, settings


assert_no_external_tracing(settings)     # a worker does not run the API's startup checks
broker_url = settings.REDIS_URL or "redis://redis:6379/0"

celery_app = Celery(
    "relayai",
    broker=broker_url,
    backend=broker_url,
    include=["app.background.tasks"],
)

celery_app.conf.update(
    task_serializer="json",
    result_serializer="json",
    accept_content=["json"],
    timezone="UTC",
    enable_utc=True,
    broker_connection_retry_on_startup=True,
    task_track_started=True,
    worker_prefetch_multiplier=1,
    # Doc 24 (D13): AI runs have their own queue and worker, so they never wait behind
    # ingestion, webhooks or maintenance (and vice versa). Everything else stays on "celery".
    task_routes={"app.background.tasks.process_ai_run_task": {"queue": "ai"},
                 "app.background.tasks.execute_proposal_task": {"queue": "ai"}},
    beat_schedule={
        "ai-maintenance-every-1m": {
            "task": "app.background.tasks.ai_maintenance_task",
            "schedule": 60.0,  # reaper, dispatcher, stale and inactive runs (doc 24)
        },
        "ai-retention-every-day": {
            "task": "app.background.tasks.ai_retention_task",
            "schedule": 86400.0,  # step journal older than AI_STEP_RETENTION_DAYS (doc 34)
        },
        "purge-pending-signups-every-hour": {
            "task": "app.background.tasks.purge_pending_signups_task",
            "schedule": 3600.0,  # unfinished self-signups past their expiry (password hashes)
        },
        "poll-gmail-every-60s": {
            "task": "app.background.tasks.poll_gmail",
            "schedule": 60.0,
        },
        "poll-outlook-every-60s": {
            "task": "app.background.tasks.poll_outlook",
            "schedule": 60.0,
        },
        "knowledge-maintenance-every-5m": {
            "task": "app.background.tasks.knowledge_maintenance_task",
            "schedule": 300.0,
        },
        "archive-old-usage-every-day": {
            "task": "app.background.tasks.archive_old_usage_records",
            "schedule": 86400.0,  # once per day; reports only, deletes nothing (doc 16)
        },
        "webhook-maintenance-every-1m": {
            "task": "app.background.tasks.webhook_maintenance_task",
            "schedule": 60.0,  # due/lost deliveries, stale claims, retention (doc 17)
        },
        "billing-reconcile-every-day": {
            "task": "app.background.tasks.billing_reconcile_task",
            "schedule": 86400.0,  # stripe mode only; no-op without STRIPE_SECRET_KEY (doc 19)
        },
        "reconcile-usage-every-day": {
            "task": "app.background.tasks.reconcile_usage_task",
            "schedule": 86400.0,  # current and previous period (doc 16)
        },
    },
)
