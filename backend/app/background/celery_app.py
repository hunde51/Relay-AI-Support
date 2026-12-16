from celery import Celery

from app.core.config import settings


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
    beat_schedule={
        "poll-gmail-every-60s": {
            "task": "app.background.tasks.poll_gmail_task",
            "schedule": 60.0,
        },
        "poll-outlook-every-60s": {
            "task": "app.background.tasks.poll_outlook_task",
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
