import asyncio
import logging


from sqlalchemy import select

from app.background.celery_app import celery_app
from app.core.config import settings
from app.db.database import SessionLocal, engine
from app.db.models import EmailIntegrationORM
from app.models.org import OrganizationORM
from app.services.ai_service import process_ai_run
from app.core import knowledge_policy as kp

logger = logging.getLogger(__name__)


def _run_async(coro):
    """Run a task's coroutine on its own event loop, with no DB connection shared across loops.

    asyncpg connections belong to the event loop that opened them, and every task call
    runs a new ``asyncio.run`` loop in a long-lived worker process. Reusing a pooled
    connection from an earlier task's (closed) loop fails with "another operation is in
    progress", so a pool left behind is dropped first and this task's connections are
    closed while its loop is still running.
    """
    async def _wrapped():
        await engine.dispose(close=False)
        try:
            return await coro
        finally:
            await engine.dispose()

    return asyncio.run(_wrapped())


async def _process_ai_run_async(ai_run_id: str) -> dict:
    """One attempt of a queued run. The claim inside ``process_ai_run`` makes a duplicate
    delivery a no-op; a failed run is never restarted from here (doc 24)."""
    async with SessionLocal() as db:
        return await process_ai_run(db, ai_run_id, allow_retry=True)


async def _ai_maintenance_async() -> dict:
    from app.services.ai_run_service import run_maintenance

    async with SessionLocal() as db:
        return await run_maintenance(db)


async def _process_document_ingestion_async(job_id: str):
    from app.services import knowledge_service

    async with SessionLocal() as db:
        return await knowledge_service.run_ingestion_job(db, job_id, allow_auto_retry=True)


async def _cleanup_knowledge_document_async(document_id: str) -> str:
    from app.services import knowledge_service

    async with SessionLocal() as db:
        return await knowledge_service.cleanup_document(db, document_id)


async def _knowledge_maintenance_async() -> dict:
    from app.services import knowledge_service, ticket_service

    async with SessionLocal() as db:
        result = await knowledge_service.run_maintenance(db)
    # Same 5-minute beat: drop ticket Idempotency-Key records older than 24 h (doc 14).
    try:
        async with SessionLocal() as db:
            result["ticket_idempotency_keys_purged"] = await ticket_service.purge_idempotency_keys(db)
            result["ticket_message_idempotency_keys_purged"] = (
                await ticket_service.purge_message_idempotency_keys(db))
    except Exception:
        logger.warning("Ticket idempotency key purge failed", exc_info=True)
    # Same beat: erase the customers of organizations closed for 30 days (doc 15).
    try:
        from app.services import customer_service

        async with SessionLocal() as db:
            result["closed_organization_customers"] = await customer_service.erase_closed_organizations(db)
    except Exception:
        logger.warning("Closed-organization customer erasure failed", exc_info=True)
    # Same beat: delete the webhooks (endpoints, deliveries, attempts) of closed organizations (doc 17).
    try:
        from app.services import webhook_service

        async with SessionLocal() as db:
            result["closed_organization_webhooks"] = await webhook_service.purge_closed_organizations(db)
    except Exception:
        logger.warning("Closed-organization webhook purge failed", exc_info=True)
    # Same beat (doc 18): delete invitations of closed organizations; anonymise the email of
    # non-pending invitations older than 90 days.
    try:
        from app.services import invitation_service

        async with SessionLocal() as db:
            result["closed_organization_invitations"] = await invitation_service.purge_closed_organizations(db)
            result["invitations_anonymised"] = await invitation_service.anonymise_old_invitations(db)
    except Exception:
        logger.warning("Invitation retention failed", exc_info=True)
    # Same beat (doc 19): past-due grace expiry → starter; quota_blocked emails → tickets when
    # quota is available again (oldest first); Stripe event retention (90 days).
    result.update(await _billing_maintenance_async())
    # Same beat (doc 20): platform approvals, due closures, exports, held email, audit retention.
    result.update(await _platform_maintenance_async())
    return result


async def _platform_maintenance_async() -> dict:
    from app.services import email_service
    from app.services import organization_lifecycle_service as lifecycle
    from app.services import platform_admin_service as platform

    out: dict = {}
    for name, step in (
        ("platform_approvals", platform.run_due_approvals),
        ("closures", lifecycle.finalize_due_closures),
        ("exports_expired", lifecycle.purge_expired_exports),
        ("suspended_emails", email_service.release_suspended_emails),
        ("audit_retention", platform.purge_old_audit),
    ):
        try:
            async with SessionLocal() as db:
                out[name] = await step(db)
        except Exception:
            logger.warning("Platform maintenance step %s failed", name, exc_info=True)
            out[name] = "error"
    return out


@celery_app.task(name="app.background.tasks.build_organization_export_task", acks_late=True)
def build_organization_export_task(export_id: str):
    """Build one company data export (doc 20); a duplicate delivery does nothing (queued claim)."""
    async def _run():
        from app.services import organization_lifecycle_service as lifecycle

        async with SessionLocal() as db:
            return await lifecycle.build_export(db, export_id)
    return _run_async(_run())


async def _billing_maintenance_async() -> dict:
    from app.services import email_service, stripe_webhook

    out: dict = {}
    for name, step in (
        ("grace_expired", stripe_webhook.expire_grace_periods),
        ("quota_blocked_emails", email_service.release_quota_blocked_emails),
        ("stripe_events_purged", stripe_webhook.purge_old_events),
    ):
        try:
            async with SessionLocal() as db:
                out[name] = await step(db)
        except Exception:
            logger.warning("Billing maintenance step %s failed", name, exc_info=True)
            out[name] = "error"
    return out


@celery_app.task(name="app.background.tasks.billing_reconcile_task")
def billing_reconcile_task():
    """Daily (doc 19): compare stripe-billed organizations with Stripe and apply mismatches."""
    async def _run():
        from app.services.stripe_webhook import reconcile_with_stripe

        async with SessionLocal() as db:
            result = await reconcile_with_stripe(db)
        if result["mismatches"] or result["failed"]:
            logger.warning("stripe reconciliation: %s", result)
        return result
    return _run_async(_run())


@celery_app.task(name="app.background.tasks.deliver_webhook_task", bind=True)
def deliver_webhook_task(self, delivery_id: str):
    """One attempt of a webhook delivery (doc 17). No Celery autoretry: the next attempt is
    stored on the delivery (next_attempt_at) and queued explicitly; maintenance re-queues
    any due delivery whose message was lost. A second copy of this task fails the claim."""
    async def _run():
        from app.services.webhook_service import deliver_webhook
        async with SessionLocal() as db:
            return await deliver_webhook(db, delivery_id)
    return _run_async(_run())


@celery_app.task(name="app.background.tasks.webhook_maintenance_task")
def webhook_maintenance_task():
    """Every minute (doc 17): stale claims, inactive organizations, expired rotation secrets,
    30-day retention, and dispatch of due deliveries."""
    async def _run():
        from app.services.webhook_service import run_maintenance
        async with SessionLocal() as db:
            return await run_maintenance(db)
    return _run_async(_run())


@celery_app.task(
    name="app.background.tasks.process_ai_run_task",
    bind=True,
    # Doc 24 (D13, D16): the message is acknowledged only after the attempt, and a worker that
    # dies puts it back. Retries are decided per error (process_ai_run) and re-sent explicitly;
    # there is no blind autoretry. The lease (AI_RUN_LEASE_SECONDS) outlives time_limit.
    acks_late=True,
    reject_on_worker_lost=True,
    soft_time_limit=settings.AI_RUN_SOFT_TIME_LIMIT_SECONDS,
    time_limit=settings.AI_RUN_TIME_LIMIT_SECONDS,
)
def process_ai_run_task(self, ai_run_id: str):
    from app.services.ai_run_service import dispatch

    outcome = _run_async(_process_ai_run_async(ai_run_id))
    delay = outcome.get("retry_in") or outcome.get("requeue_in")
    if delay:
        # Lost if the broker is down: the run stays queued and the dispatcher re-sends it.
        dispatch(ai_run_id, countdown=delay)
    return outcome


async def _execute_proposal_async(proposal_id: str) -> dict:
    from app.services.ai_command_service import execute_auto

    async with SessionLocal() as db:
        return await execute_auto(db, proposal_id)


@celery_app.task(
    name="app.background.tasks.execute_proposal_task",
    # Doc 32: safe to deliver twice (the proposal is locked and runs once), so it is acknowledged
    # only when done. No retries: whatever goes wrong is handed to a person.
    acks_late=True,
    reject_on_worker_lost=True,
    soft_time_limit=120,
    time_limit=150,
)
def execute_proposal_task(proposal_id: str):
    """Run one AI proposal without a person, if every rule still allows it (P10)."""
    return _run_async(_execute_proposal_async(proposal_id))


@celery_app.task(name="app.background.tasks.ai_maintenance_task")
def ai_maintenance_task():
    """Every minute (doc 24): stop runs of inactive organizations, skip stale automatic runs,
    recover expired leases, re-send queued runs nobody picked up."""
    return _run_async(_ai_maintenance_async())


@celery_app.task(name="app.background.tasks.ai_retention_task")
def ai_retention_task():
    """Once a day (doc 34): delete the step journal past its retention."""
    async def _run():
        from app.services.ai_run_service import purge_old_steps

        async with SessionLocal() as db:
            return {"ai_steps_deleted": await purge_old_steps(db)}
    return _run_async(_run())


@celery_app.task(name="app.background.tasks.purge_pending_signups_task")
def purge_pending_signups_task():
    """Hourly: remove self-signups whose verification window has passed."""
    async def _run():
        from app.services.pending_signup_service import purge_expired_pending_signups

        async with SessionLocal() as db:
            return {"pending_signups_deleted": await purge_expired_pending_signups(db)}
    return _run_async(_run())


@celery_app.task(
    name="app.background.tasks.process_document_ingestion_task",
    bind=True,
    acks_late=True,
    # Hard stop shortly after the in-process timeout (knowledge_policy).
    time_limit=kp.PROCESSING_TIMEOUT_SECONDS + 120,
)
def process_document_ingestion_task(self, job_id: str):
    """Run one ingestion job.

    Retries are decided by ``knowledge_service`` (transient failures only, at
    most ``MAX_AUTO_RETRIES``, exponential backoff); the job is back in
    ``queued`` before the retry is scheduled, and a run starts only after an
    atomic queued→processing claim, so duplicate deliveries do nothing.
    """
    outcome = _run_async(_process_document_ingestion_async(job_id))
    if outcome.retry_in is not None:
        raise self.retry(countdown=outcome.retry_in, max_retries=kp.MAX_AUTO_RETRIES + 1)
    return {"status": outcome.status, "job_id": job_id, "error_code": outcome.error_code}


@celery_app.task(name="app.background.tasks.cleanup_knowledge_document_task")
def cleanup_knowledge_document_task(document_id: str):
    """Retry the external cleanup of a ``deleting`` document (idempotent)."""
    return {"document_id": document_id, "status": _run_async(_cleanup_knowledge_document_async(document_id))}


@celery_app.task(name="app.background.tasks.knowledge_maintenance_task")
def knowledge_maintenance_task():
    """Knowledge: stale jobs, due cleanups, stale indexes, expired version files, closure
    purges. Tickets: expired Idempotency-Key records (doc 14)."""
    return _run_async(_knowledge_maintenance_async())


async def _poll_all_gmail_async() -> dict:
    async with SessionLocal() as db:
        result = await db.execute(
            select(EmailIntegrationORM)
            .join(OrganizationORM, OrganizationORM.id == EmailIntegrationORM.organization_id)
            .where(
                EmailIntegrationORM.provider == "gmail",
                EmailIntegrationORM.is_active == True,
                # Doc 20: suspended companies are polled but their mail is held (org_suspended);
                # closing and closed companies are not polled.
                OrganizationORM.status.in_(("active", "suspended")),
            )
        )
        integrations = result.scalars().all()
        from app.services.email_service import poll_gmail
        total = 0
        for integration in integrations:
            try:
                cnt = await poll_gmail(db, integration)
                total += cnt
            except Exception as exc:
                integration.last_error = str(exc)
                await db.commit()
        return {"polled": len(integrations), "new_messages": total}


async def _poll_all_outlook_async() -> dict:
    async with SessionLocal() as db:
        result = await db.execute(
            select(EmailIntegrationORM)
            .join(OrganizationORM, OrganizationORM.id == EmailIntegrationORM.organization_id)
            .where(
                EmailIntegrationORM.provider == "outlook",
                EmailIntegrationORM.is_active == True,
                # Doc 20: suspended companies are polled but their mail is held (org_suspended);
                # closing and closed companies are not polled.
                OrganizationORM.status.in_(("active", "suspended")),
            )
        )
        integrations = result.scalars().all()
        from app.services.email_service import poll_outlook
        total = 0
        for integration in integrations:
            try:
                cnt = await poll_outlook(db, integration)
                total += cnt
            except Exception as exc:
                integration.last_error = str(exc)
                await db.commit()
        return {"polled": len(integrations), "new_messages": total}


@celery_app.task(
    name="app.background.tasks.poll_gmail",
    bind=True,
    autoretry_for=(Exception,),
    retry_backoff=True,
    retry_jitter=True,
    max_retries=2,
)
def poll_gmail_task(self):
    return _run_async(_poll_all_gmail_async())


@celery_app.task(
    name="app.background.tasks.poll_outlook",
    bind=True,
    autoretry_for=(Exception,),
    retry_backoff=True,
    retry_jitter=True,
    max_retries=2,
)
def poll_outlook_task(self):
    return _run_async(_poll_all_outlook_async())


@celery_app.task(
    name="app.background.tasks.archive_old_usage_records",
)
def archive_old_usage_records():
    """Report usage history older than 24 months. Deletes nothing (doc 16).

    Usage records and events are billing history; real archiving (export, then removal) is
    future work. The beat entry is kept so the counts show up in the worker log.
    """
    import asyncio
    from app.services import usage_service

    async def _run():
        async with SessionLocal() as db:
            report = await usage_service.retention_report(db)
            logger.info("usage retention: %s", report)
            return {"archived_records": 0, "archived_events": 0, **report}

    return _run_async(_run())


async def _reconcile_usage_async() -> dict:
    from app.core import usage_policy as up
    from app.services import usage_service

    current = up.current_period()
    periods = [up.shift_period(current, -1), current]
    results = {"periods": periods, "organizations": 0, "corrected": []}
    async with SessionLocal() as db:
        org_ids = await usage_service.organizations_with_usage(db, periods)
    for org_id in org_ids:
        for period in periods:
            async with SessionLocal() as db:
                try:
                    out = await usage_service.reconcile_usage(db, org_id, period)
                except Exception:
                    logger.exception("usage reconciliation failed org=%s period=%s", org_id, period)
                    continue
            if out["differences"]:
                results["corrected"].append(
                    {"organization_id": org_id, "period": period, "differences": out["differences"]}
                )
        results["organizations"] += 1
    return results


@celery_app.task(name="app.background.tasks.reconcile_usage_task")
def reconcile_usage_task():
    """Daily: recompute current and previous period totals from the ledgers (doc 16)."""
    return _run_async(_reconcile_usage_async())
