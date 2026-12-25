"""Company lifecycle decided by the platform (doc 20): suspension, closure, legal hold,
recovery actions, and the owner's data export.

States: active → suspended ⇄ active; active|suspended → closing (final closure scheduled in 30
days) → closed (tombstone) or closing → suspended (canceled). While suspended or closing the
company has no normal access (portal, /v1, widget, AI, knowledge jobs, webhooks, outbound
email); only the owner can still sign in to a restricted view (status and data export).

These functions change state and stage notices but don't commit and don't write the platform
audit entry: the platform route wraps them in ``platform_admin_service.audited``.
"""
from __future__ import annotations

import hashlib
import hmac
import io
import json
import logging
import zipfile
from datetime import datetime
from typing import Any

from sqlalchemy import delete, func, inspect as sa_inspect, select, update
from sqlalchemy.ext.asyncio import AsyncSession

from app.core import platform_rbac as pr
from app.core.config import settings
from app.core.platform_rbac import PlatformRuleError
from app.models.base import utc_now
from app.models.org import OrganizationORM, UserORM
from app.services import platform_admin_service as svc

logger = logging.getLogger("app.org_lifecycle")

DEFAULT_CUSTOMER_MESSAGE = "This account has been suspended. Contact RelayAI support for assistance."
SUSPENDED_PORTAL_MESSAGE = "This account is suspended."
CLOSING_PORTAL_MESSAGE = "This account is scheduled to close."

# Routes an owner may still use while the company is suspended or closing (status banner and
# data export). Everything else answers 403 organization_suspended.
RESTRICTED_OWNER_PATHS = (
    "/organizations/current",
    "/organizations/current/export",
    "/auth/logout",
    "/auth/me",
)


def is_blocked(org: OrganizationORM | None) -> bool:
    return org is None or org.status in pr.ORG_BLOCKED


def blocked_detail(org: OrganizationORM) -> dict:
    """The company-facing 403 body: customer message and closure date, never the internal reason."""
    message = CLOSING_PORTAL_MESSAGE if org.status == "closing" else SUSPENDED_PORTAL_MESSAGE
    return {
        "code": "organization_suspended",
        "message": f"{message} {org.suspended_customer_message or DEFAULT_CUSTOMER_MESSAGE}".strip(),
        "status": org.status,
        "customer_message": org.suspended_customer_message or DEFAULT_CUSTOMER_MESSAGE,
        "closure_scheduled_for": org.closure_scheduled_for.isoformat() if org.closure_scheduled_for else None,
    }


def owner_restricted_access(org: OrganizationORM, user_id: str, path: str) -> bool:
    """True when this request may pass although the company is blocked: its owner, on the
    restricted routes, while suspended or closing (not closed)."""
    if org.status not in ("suspended", "closing") or not org.owner_user_id or org.owner_user_id != user_id:
        return False
    return any(path == p or path.startswith(p + "/") for p in RESTRICTED_OWNER_PATHS)


async def _locked_org(db: AsyncSession, company_id: str) -> OrganizationORM:
    from app.services.organization_service import lock_organization

    org = await lock_organization(db, company_id)
    if org is None:
        raise PlatformRuleError("company_not_found", 404)
    return org


def org_state(org: OrganizationORM) -> dict:
    return {
        "status": org.status,
        "suspended_at": org.suspended_at.isoformat() if org.suspended_at else None,
        "closure_scheduled_for": org.closure_scheduled_for.isoformat() if org.closure_scheduled_for else None,
        "closed_at": org.closed_at.isoformat() if org.closed_at else None,
        "legal_hold": bool(org.legal_hold),
    }


# ── Notices ──────────────────────────────────────────────────────────────────

async def _company_recipients(db: AsyncSession, org: OrganizationORM, *, owner_only: bool = False) -> list[tuple[str, str]]:
    q = select(UserORM.id, UserORM.email).where(
        UserORM.organization_id == org.id, UserORM.is_active == True,  # noqa: E712
        UserORM.removed_at.is_(None),
    )
    q = q.where(UserORM.id == org.owner_user_id) if owner_only else q.where(
        (UserORM.role == "admin") | (UserORM.id == org.owner_user_id))
    return [(uid, email) for uid, email in (await db.execute(q)).all()]


async def notify_company(db: AsyncSession, org: OrganizationORM, ntype: str, subject: str,
                         paragraphs: list[str], *, owner_only: bool = False,
                         link: tuple[str, str] | None = None) -> int:
    """In-app notification + email (after commit) to the owner and active admins. Content is
    always customer-facing text — never the internal platform reason."""
    from app.models.audit import NotificationORM

    recipients = await _company_recipients(db, org, owner_only=owner_only)
    for user_id, _email in recipients:
        db.add(NotificationORM(organization_id=org.id, user_id=user_id, type=ntype, title=subject,
                               body=" ".join(paragraphs)[:2000]))
    svc.notify_after_commit(db, [e for _, e in recipients], f"{subject} — {org.name}", paragraphs, link)
    return len(recipients)


# ── Suspension ───────────────────────────────────────────────────────────────

async def suspend(db: AsyncSession, ctx: dict, company_id: str, *, reason: str, customer_message: str):
    org = await _locked_org(db, company_id)
    if org.status != "active":
        raise PlatformRuleError("invalid_status_transition", 409, status=org.status)
    before = org_state(org)
    org.status = "suspended"
    org.suspended_reason = reason
    org.suspended_customer_message = customer_message
    org.suspended_at = utc_now()
    org.suspended_by_admin_id = ctx.get("admin_id")
    await db.flush()
    stopped = await _stop_background_work(db, company_id)
    await notify_company(db, org, "organization.suspended", "Your RelayAI account has been suspended",
                         [customer_message, "Your data is kept unchanged. Contact RelayAI support to restore access."])
    return org, before, {**org_state(org), **stopped}


async def _stop_background_work(db: AsyncSession, company_id: str) -> dict:
    """Cancel knowledge jobs and the organization's queued and running AI runs.

    A running run's worker cannot complete it any more (doc 24: ``finalize_run`` completes
    only a run that is still ``running``), so nothing it produced is kept.
    """
    from app.models.ai import AIRunORM
    from app.services.knowledge_service import cancel_organization_jobs

    jobs = await cancel_organization_jobs(db, company_id)
    queued = (await db.execute(select(AIRunORM.id).where(
        AIRunORM.organization_id == company_id, AIRunORM.status.in_(("queued", "running"))))).scalars().all()
    if queued:
        from app.services.usage_service import release_ai_run

        for run_id in queued:
            await release_ai_run(db, run_id)
        await db.execute(update(AIRunORM).where(AIRunORM.id.in_(queued))
                         .values(status="failed", error="organization_inactive", error_code="org_inactive",
                                 completed_at=utc_now(), lease_expires_at=None)
                         .execution_options(synchronize_session=False))
    return {"knowledge_jobs_canceled": jobs, "ai_runs_canceled": len(queued)}


async def restore(db: AsyncSession, ctx: dict, company_id: str, *, reason: str):
    org = await _locked_org(db, company_id)
    if org.status != "suspended":
        raise PlatformRuleError("invalid_status_transition", 409, status=org.status)
    before = org_state(org)
    org.status = "active"
    org.suspended_reason = None
    org.suspended_at = None
    org.suspended_by_admin_id = None
    org.suspended_customer_message = None
    await db.flush()
    await notify_company(db, org, "organization.restored", "Your RelayAI account has been restored",
                         ["Access to your workspace, API and widget is back."])
    return org, before, org_state(org)


# ── Closure ──────────────────────────────────────────────────────────────────

async def schedule_closure(db: AsyncSession, ctx: dict, company_id: str, *, reason: str,
                           customer_message: str | None = None):
    org = await _locked_org(db, company_id)
    if org.status not in ("active", "suspended"):
        raise PlatformRuleError("invalid_status_transition", 409, status=org.status)
    before = org_state(org)
    now = utc_now()
    org.status = "closing"
    org.closure_scheduled_for = now + pr.CLOSURE_GRACE
    org.suspended_at = org.suspended_at or now
    org.suspended_by_admin_id = org.suspended_by_admin_id or ctx.get("admin_id")
    if customer_message:
        org.suspended_customer_message = customer_message
    org.suspended_customer_message = org.suspended_customer_message or (
        "This account is scheduled to close. Contact RelayAI support with any questions.")
    await db.flush()
    stopped = await _stop_background_work(db, company_id)
    when = f"{org.closure_scheduled_for:%Y-%m-%d} (UTC)"
    await notify_company(
        db, org, "organization.closing", "Your RelayAI account is scheduled to close",
        [f"Your account will be closed on {when}. After that, tickets, customers, knowledge and members are removed.",
         "Until then the owner can sign in and download a full export of the data (Settings → Export data)."],
        link=(f"{settings.FRONTEND_URL.rstrip('/')}/settings#section-organization", "Export your data"),
    )
    return org, before, {**org_state(org), **stopped}


async def cancel_closure(db: AsyncSession, ctx: dict, company_id: str, *, reason: str):
    org = await _locked_org(db, company_id)
    if org.status != "closing":
        raise PlatformRuleError("invalid_status_transition", 409, status=org.status)
    before = org_state(org)
    org.status = "suspended"
    org.closure_scheduled_for = None
    await db.flush()
    await notify_company(db, org, "organization.closure_canceled", "The closure of your RelayAI account was canceled",
                         ["Your account stays suspended for now; RelayAI support will contact you about restoring it."],
                         owner_only=True)
    return org, before, org_state(org)


async def set_legal_hold(db: AsyncSession, ctx: dict, company_id: str, *, legal_hold: bool):
    org = await _locked_org(db, company_id)
    before = {"legal_hold": bool(org.legal_hold)}
    org.legal_hold = legal_hold
    await db.flush()
    return org, before, {"legal_hold": legal_hold}


async def _count_delete(db: AsyncSession, stmt) -> int:
    result = await db.execute(stmt.execution_options(synchronize_session=False))
    return int(result.rowcount or 0)


async def finalize_closure(db: AsyncSession, company_id: str, *, actor_admin_id: str | None,
                           ctx: dict | None = None, reason: str | None = None) -> dict:
    """Final closure (idempotent). Steps, each counted:

    keys and widget keys revoked, sessions revoked, tickets + messages + AI runs + inbound email
    deleted, email integrations removed, users soft-removed (emails released), exports deleted,
    notifications deleted, the organization renamed to a tombstone with status closed; then the
    existing purges (knowledge, customers erased, webhooks, invitations). Usage records, the
    usage ledger, Stripe/billing data, company audit logs and the platform audit are kept.
    Commits. A second run on a closed company returns ``already_closed``.
    """
    from app.models.ai import AIResponseORM, AIRunORM, AIStepORM, AISuggestedActionORM, AIToolCallORM
    from app.models.api_key import ApiKeyORM
    from app.models.audit import NotificationORM, NotificationReadORM
    from app.models.email import EmailIntegrationORM, EmailMessageORM
    from app.models.export import OrganizationExportORM
    from app.models.ticket import (
        TagORM,
        TicketAssignmentORM,
        TicketEventORM,
        TicketIdempotencyKeyORM,
        TicketMessageIdempotencyKeyORM,
        TicketMessageORM,
        TicketORM,
        TicketTagORM,
    )
    from app.models.widget import WidgetKeyORM
    from app.services import auth_session_service as sessions
    from app.services.storage_service import delete_export_object

    org = await _locked_org(db, company_id)
    if org.status == "closed":
        await db.rollback()
        return {"already_closed": True}
    if org.status != "closing":
        raise PlatformRuleError("invalid_status_transition", 409, status=org.status)
    if org.legal_hold:
        raise PlatformRuleError("legal_hold", 409)
    now = utc_now()
    before = org_state(org)
    counts: dict[str, Any] = {}

    counts["api_keys_revoked"] = await _count_delete(db, update(ApiKeyORM).where(
        ApiKeyORM.organization_id == company_id, ApiKeyORM.revoked_at.is_(None)).values(is_active=False, revoked_at=now))
    counts["widget_keys_revoked"] = await _count_delete(db, update(WidgetKeyORM).where(
        WidgetKeyORM.organization_id == company_id, WidgetKeyORM.is_active == True).values(is_active=False))  # noqa: E712

    users = (await db.execute(select(UserORM).where(UserORM.organization_id == company_id))).scalars().all()
    removed = 0
    for user in users:
        await sessions.revoke_all_sessions(db, user.id)
        if user.removed_at is None:
            user.is_active = False
            user.removed_at = now
            user.password_hash = None
            user.email = f"removed+{user.id.lower()}@removed.invalid"
            removed += 1
    counts["users_removed"] = removed
    counts["sessions_revoked_users"] = len(users)

    ticket_ids = select(TicketORM.id).where(TicketORM.organization_id == company_id)
    run_ids = select(AIRunORM.id).where(AIRunORM.organization_id == company_id)
    integration_ids = select(EmailIntegrationORM.id).where(EmailIntegrationORM.organization_id == company_id)
    counts["email_messages_deleted"] = await _count_delete(db, delete(EmailMessageORM).where(
        (EmailMessageORM.email_integration_id.in_(integration_ids)) | (EmailMessageORM.ticket_id.in_(ticket_ids))))
    # Doc 29: every AI table carries organization_id; delete by it, and by run as a safety net.
    for model in (AIToolCallORM, AIStepORM, AISuggestedActionORM, AIResponseORM):
        await _count_delete(db, delete(model).where(
            (model.organization_id == company_id) | model.ai_run_id.in_(run_ids)))
    counts["ai_runs_deleted"] = await _count_delete(db, delete(AIRunORM).where(AIRunORM.organization_id == company_id))
    await _count_delete(db, delete(TicketTagORM).where(TicketTagORM.ticket_id.in_(ticket_ids)))
    await _count_delete(db, delete(TicketAssignmentORM).where(TicketAssignmentORM.ticket_id.in_(ticket_ids)))
    await _count_delete(db, delete(TicketEventORM).where(TicketEventORM.ticket_id.in_(ticket_ids)))
    await _count_delete(db, delete(TicketMessageIdempotencyKeyORM).where(
        TicketMessageIdempotencyKeyORM.organization_id == company_id))
    counts["ticket_messages_deleted"] = await _count_delete(db, delete(TicketMessageORM).where(
        TicketMessageORM.ticket_id.in_(ticket_ids)))
    await _count_delete(db, delete(TicketIdempotencyKeyORM).where(TicketIdempotencyKeyORM.organization_id == company_id))
    counts["tickets_deleted"] = await _count_delete(db, delete(TicketORM).where(TicketORM.organization_id == company_id))
    await _count_delete(db, delete(TagORM).where(TagORM.organization_id == company_id))
    counts["email_integrations_deleted"] = await _count_delete(db, delete(EmailIntegrationORM).where(
        EmailIntegrationORM.organization_id == company_id))
    await _count_delete(db, delete(NotificationReadORM).where(NotificationReadORM.organization_id == company_id))
    counts["notifications_deleted"] = await _count_delete(db, delete(NotificationORM).where(
        NotificationORM.organization_id == company_id))
    exports = (await db.execute(select(OrganizationExportORM).where(
        OrganizationExportORM.organization_id == company_id, OrganizationExportORM.storage_key.is_not(None)))).scalars().all()
    for exp in exports:
        try:
            delete_export_object(exp.storage_key)
        except OSError:
            logger.warning("export file %s could not be deleted", exp.id)
        exp.storage_key = None
        exp.status = "expired"
    counts["exports_deleted"] = len(exports)

    org.status = "closed"
    org.closed_at = now
    org.name = f"Closed organization {org.id}"
    org.slug = f"closed-{org.id.lower()}"
    org.closure_reason = None
    await db.commit()

    # Existing purges, now keyed on status = closed (each commits).
    from app.services import customer_service, invitation_service, knowledge_service, webhook_service

    only = [company_id]
    counts["knowledge"] = await knowledge_service.purge_closed_organizations(db, now, organization_ids=only)
    counts["customers"] = await customer_service.erase_closed_organizations(db, now, organization_ids=only)
    counts["webhooks"] = await webhook_service.purge_closed_organizations(db, now, organization_ids=only)
    counts["invitations_deleted"] = await invitation_service.purge_closed_organizations(db, now, organization_ids=only)
    svc.stage_audit(db, ctx, actor_admin_id=actor_admin_id, action="company.closure_finalized",
                    target_type="organization", target_id=company_id, company_id=company_id, reason=reason,
                    before=before, after={**org_state(org), "counts": counts})
    await db.commit()
    logger.info("organization %s closed: %s", company_id, counts)
    return counts


@svc.approval_executor("company.finalize_closure")
async def _exec_finalize(db: AsyncSession, approval, actor_id: str) -> dict:
    counts = await finalize_closure(db, approval.target_id, actor_admin_id=actor_id, reason=approval.reason)
    return {"counts": counts}


async def finalize_due_closures(db: AsyncSession, now: datetime | None = None) -> dict:
    """Maintenance: finalize closures whose date has passed (not under legal hold)."""
    now = now or utc_now()
    due = (await db.execute(select(OrganizationORM.id).where(
        OrganizationORM.status == "closing", OrganizationORM.closure_scheduled_for <= now,
        OrganizationORM.legal_hold == False))).scalars().all()  # noqa: E712
    done = failed = 0
    for org_id in due:
        try:
            result = await finalize_closure(db, org_id, actor_admin_id=None, reason="closure date reached")
            done += 0 if result.get("already_closed") else 1
        except Exception:
            await db.rollback()
            failed += 1
            logger.exception("final closure of %s failed", org_id)
    return {"finalized": done, "failed": failed}


# ── Recovery (recover-admin, owner reassignment) ─────────────────────────────

async def _member(db: AsyncSession, company_id: str, user_id: str) -> UserORM:
    user = (await db.execute(select(UserORM).where(
        UserORM.id == user_id, UserORM.organization_id == company_id, UserORM.removed_at.is_(None)))).scalar_one_or_none()
    if user is None:
        raise PlatformRuleError("user_not_found", 404)
    return user


async def _active_admins(db: AsyncSession, company_id: str) -> list[UserORM]:
    return list((await db.execute(select(UserORM).where(
        UserORM.organization_id == company_id, UserORM.role == "admin", UserORM.is_active == True,  # noqa: E712
        UserORM.removed_at.is_(None)))).scalars().all())


def _recovery_paragraphs(action: str, evidence_ref: str) -> list[str]:
    return [f"RelayAI support performed a recovery action on your company account: {action}.",
            f"Time: {utc_now():%Y-%m-%d %H:%M} UTC. Reference: {evidence_ref}.",
            "If you did not expect this, contact RelayAI support immediately."]


def _notify_recovery(db: AsyncSession, emails: list[str], org: OrganizationORM, action: str, evidence_ref: str) -> None:
    svc.notify_after_commit(db, emails, f"Recovery action on your RelayAI account — {org.name}",
                            _recovery_paragraphs(action, evidence_ref))


async def recover_admin(db: AsyncSession, ctx: dict, company_id: str, user_id: str, *, evidence_ref: str):
    """Make a member an active admin. Allowed only when the company has no active admin, or
    when the target is the current owner being restored."""
    org = await _locked_org(db, company_id)
    user = await _member(db, company_id, user_id)
    admins = await _active_admins(db, company_id)
    if admins and user.id != org.owner_user_id:
        raise PlatformRuleError("active_admin_exists", 409)
    before = {"role": user.role, "is_active": user.is_active}
    user.role = "admin"
    user.is_active = True
    await db.flush()
    emails = [user.email] + [a.email for a in admins]
    if org.owner_user_id and org.owner_user_id != user.id:
        prev = await db.get(UserORM, org.owner_user_id)
        if prev:
            emails.append(prev.email)
    _notify_recovery(db, emails, org, f"{user.name} was made an active admin", evidence_ref)
    return org, user, before, {"role": "admin", "is_active": True, "evidence_ref": evidence_ref}


async def owner_is_active_admin(db: AsyncSession, org: OrganizationORM) -> bool:
    if not org.owner_user_id:
        return False
    owner = await db.get(UserORM, org.owner_user_id)
    return bool(owner and owner.is_active and owner.removed_at is None and owner.role == "admin")


async def reassign_owner(db: AsyncSession, company_id: str, new_owner_user_id: str, *, evidence_ref: str,
                         forced: bool = False) -> tuple[OrganizationORM, str | None, UserORM]:
    """Owner reassignment (rescue). Without ``forced`` the current owner must not be an active
    admin (409 owner_active otherwise)."""
    from app.core.team_policy import TeamRuleError
    from app.services import organization_service as org_service

    org = await _locked_org(db, company_id)
    if not forced and await owner_is_active_admin(db, org):
        raise PlatformRuleError("owner_active", 409)
    try:
        org, previous, new_owner = await org_service.reassign_owner_by_platform(
            db, organization_id=company_id, new_owner_user_id=new_owner_user_id)
    except TeamRuleError as exc:
        raise PlatformRuleError(exc.code, exc.status_code, exc.message)
    emails = [new_owner.email] + [a.email for a in await _active_admins(db, company_id)]
    if previous and previous != new_owner.id:
        prev = await db.get(UserORM, previous)
        if prev:
            emails.append(prev.email)
    _notify_recovery(db, emails, org, f"{new_owner.name} is now the company owner", evidence_ref)
    return org, previous, new_owner


@svc.approval_executor("company.force_owner_reassign")
async def _exec_force_owner(db: AsyncSession, approval, actor_id: str) -> dict:
    payload = approval.payload or {}
    org, previous, new_owner = await reassign_owner(db, approval.target_id, payload["user_id"],
                                                    evidence_ref=payload.get("evidence_ref", ""), forced=True)
    return {"previous_owner_user_id": previous, "owner_user_id": new_owner.id}


async def notify_forced_request(db: AsyncSession, org: OrganizationORM, evidence_ref: str) -> None:
    """A forced owner reassignment was requested: the current owner is emailed immediately."""
    if org.owner_user_id:
        owner = await db.get(UserORM, org.owner_user_id)
        if owner:
            svc.notify_after_commit(db, [owner.email], f"Ownership change requested — {org.name}", [
                "RelayAI support requested to transfer the ownership of your company account to another admin.",
                f"Reference: {evidence_ref}. It takes effect only after a second approval or 24 hours.",
                "If you did not expect this, contact RelayAI support immediately.",
            ])


# ── Company data export (owner) ──────────────────────────────────────────────

_SENSITIVE = ("password", "token", "secret", "hash", "encrypted", "key_hash")


def _row(obj) -> dict:
    out = {}
    for attr in sa_inspect(obj).mapper.column_attrs:
        name = attr.key
        if any(s in name for s in _SENSITIVE):
            continue
        value = getattr(obj, name)
        out[name] = value.isoformat() if isinstance(value, datetime) else value
    return out


def _jsonl(rows: list[dict]) -> bytes:
    return "".join(json.dumps(r, default=str, ensure_ascii=False) + "\n" for r in rows).encode()


async def request_export(db: AsyncSession, org: OrganizationORM, user_id: str):
    from app.models.export import OrganizationExportORM

    if org.status not in ("active", "suspended", "closing"):
        raise PlatformRuleError("invalid_status_transition", 409, status=org.status)
    open_export = (await db.execute(select(OrganizationExportORM).where(
        OrganizationExportORM.organization_id == org.id,
        OrganizationExportORM.status.in_(("queued", "running"))).with_for_update())).scalars().first()
    if open_export is not None:
        raise PlatformRuleError("export_in_progress", 409, "An export is already being prepared.",
                                export_id=open_export.id)
    export = OrganizationExportORM(organization_id=org.id, requested_by_user_id=user_id, status="queued")
    db.add(export)
    await db.flush()
    return export


async def build_export(db: AsyncSession, export_id: str) -> dict:
    """Build the zip (tickets, messages, customers, knowledge metadata and files, members without
    credentials, company audit log), store it, mark it ready for 7 days. Commits."""
    from app.models.audit import AuditLogORM
    from app.models.customer import CustomerORM
    from app.models.export import OrganizationExportORM
    from app.models.knowledge import KnowledgeDocumentORM, KnowledgeDocumentVersionORM
    from app.models.ticket import TicketMessageORM, TicketORM
    from app.services.storage_service import read_document_bytes, save_export_bytes

    claimed = await db.execute(update(OrganizationExportORM)
                               .where(OrganizationExportORM.id == export_id, OrganizationExportORM.status == "queued")
                               .values(status="running").execution_options(synchronize_session=False))
    await db.commit()
    if claimed.rowcount != 1:
        return {"skipped": True}
    export = await db.get(OrganizationExportORM, export_id)
    org_id = export.organization_id
    try:
        tickets = (await db.execute(select(TicketORM).where(TicketORM.organization_id == org_id)
                                    .order_by(TicketORM.created_at))).scalars().all()
        messages = (await db.execute(select(TicketMessageORM).join(TicketORM, TicketORM.id == TicketMessageORM.ticket_id)
                                     .where(TicketORM.organization_id == org_id)
                                     .order_by(TicketMessageORM.created_at))).scalars().all()
        customers = (await db.execute(select(CustomerORM).where(CustomerORM.organization_id == org_id))).scalars().all()
        docs = (await db.execute(select(KnowledgeDocumentORM).where(KnowledgeDocumentORM.organization_id == org_id,
                                                                    KnowledgeDocumentORM.status != "deleted"))).scalars().all()
        members = (await db.execute(select(UserORM).where(UserORM.organization_id == org_id))).scalars().all()
        audit = (await db.execute(select(AuditLogORM).where(AuditLogORM.organization_id == org_id)
                                  .order_by(AuditLogORM.created_at))).scalars().all()
        buf = io.BytesIO()
        files = 0
        with zipfile.ZipFile(buf, "w", zipfile.ZIP_DEFLATED) as zf:
            zf.writestr("tickets.jsonl", _jsonl([_row(t) for t in tickets]))
            zf.writestr("messages.jsonl", _jsonl([_row(m) for m in messages]))
            zf.writestr("customers.jsonl", _jsonl([_row(c) for c in customers]))
            zf.writestr("knowledge_documents.jsonl", _jsonl([_row(d) for d in docs]))
            zf.writestr("members.jsonl", _jsonl([_row(u) for u in members]))
            zf.writestr("audit_log.jsonl", _jsonl([_row(a) for a in audit]))
            for doc in docs:
                version = await db.get(KnowledgeDocumentVersionORM, doc.active_version_id) if getattr(
                    doc, "active_version_id", None) else None
                if version is None:
                    continue
                content = read_document_bytes(version.storage_key, version.storage_path)
                if content is not None:
                    name = (version.original_filename or doc.id).replace("/", "_")
                    zf.writestr(f"files/{doc.id}/{name}", content)
                    files += 1
        data = buf.getvalue()
        key = save_export_bytes(org_id, export.id, data)
        now = utc_now()
        export.status = "ready"
        export.storage_key = key
        export.size_bytes = len(data)
        export.completed_at = now
        export.expires_at = now + pr.EXPORT_TTL
        export.counts = {"tickets": len(tickets), "messages": len(messages), "customers": len(customers),
                         "knowledge_documents": len(docs), "knowledge_files": files, "members": len(members),
                         "audit_entries": len(audit)}
        await db.commit()
        return export.counts
    except Exception:
        await db.rollback()
        await db.execute(update(OrganizationExportORM).where(OrganizationExportORM.id == export_id)
                         .values(status="failed", error_code="build_failed").execution_options(synchronize_session=False))
        await db.commit()
        logger.exception("export %s failed", export_id)
        return {"failed": True}


def _sign_key() -> bytes:
    return hashlib.sha256(b"relayai-export-link\x00" + settings.JWT_SECRET.encode()).digest()


def sign_download(export_id: str, expires_ts: int) -> str:
    return hmac.new(_sign_key(), f"{export_id}:{expires_ts}".encode(), hashlib.sha256).hexdigest()


def download_url(export) -> str | None:
    if export.status != "ready" or not export.expires_at:
        return None
    ts = int(export.expires_at.timestamp()) if export.expires_at.tzinfo else int(
        (export.expires_at - datetime(1970, 1, 1)).total_seconds())
    return f"/organizations/current/export/{export.id}/download?expires={ts}&sig={sign_download(export.id, ts)}"


def verify_download(export_id: str, expires: int, sig: str) -> bool:
    now_ts = int((utc_now() - datetime(1970, 1, 1)).total_seconds())
    return expires >= now_ts and hmac.compare_digest(sign_download(export_id, expires), sig or "")


def export_dict(export) -> dict:
    return {
        "id": export.id, "status": export.status, "size_bytes": export.size_bytes, "counts": export.counts,
        "error_code": export.error_code,
        "created_at": export.created_at.isoformat() if export.created_at else None,
        "completed_at": export.completed_at.isoformat() if export.completed_at else None,
        "expires_at": export.expires_at.isoformat() if export.expires_at else None,
        "download_url": download_url(export),
    }


async def purge_expired_exports(db: AsyncSession, now: datetime | None = None) -> int:
    from app.models.export import OrganizationExportORM
    from app.services.storage_service import delete_export_object

    now = now or utc_now()
    rows = (await db.execute(select(OrganizationExportORM).where(
        OrganizationExportORM.status == "ready", OrganizationExportORM.expires_at <= now))).scalars().all()
    for exp in rows:
        try:
            delete_export_object(exp.storage_key)
        except OSError:
            logger.warning("export file %s could not be deleted", exp.id)
            continue
        exp.storage_key = None
        exp.status = "expired"
    await db.commit()
    return len(rows)


def dispatch_export(export_id: str) -> bool:
    """Queue the build on Celery; False when no broker is configured (the caller builds inline)."""
    if not settings.REDIS_URL:
        return False
    try:
        from app.background.tasks import build_organization_export_task

        build_organization_export_task.delay(export_id)
        return True
    except Exception:
        logger.exception("export dispatch failed: %s", export_id)
        return False


async def count_open_exports(db: AsyncSession, organization_id: str) -> int:
    from app.models.export import OrganizationExportORM

    return int((await db.execute(select(func.count()).select_from(OrganizationExportORM).where(
        OrganizationExportORM.organization_id == organization_id,
        OrganizationExportORM.status.in_(("queued", "running"))))).scalar_one())
