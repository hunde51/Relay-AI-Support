"""Platform admin identity, sessions, MFA, audit, approvals and the company directory (doc 20).

* Tokens: one secret (PLATFORM_ADMIN_SECRET), audience ``platform-admin``, a ``typ`` claim
  (session 8 h, mfa 5 min, reauth 10 min) and the admin's ``token_version`` (``tv``): logout,
  deactivation, role and password changes bump it and every older token dies.
* MFA: TOTP (RFC 6238, 30 s, 6 digits, ±1 step). The secret is Fernet-encrypted under its own
  HKDF label; the last accepted step is stored, so a code is accepted once. Ten one-time
  recovery codes are stored as SHA-256 hashes.
* Audit: every platform write goes through ``audited`` (success staged in the action's
  transaction; refused/failed written in their own short transaction after the rollback).
  Platform audit rows can't be updated or deleted through the ORM (session guard) or on
  PostgreSQL (trigger), except by the retention job.
* Approvals: listed actions need a second active superadmin within 24 h; with only one active
  superadmin they run after a 24 h delay instead (cancellable), and every superadmin is emailed.
"""
from __future__ import annotations

import hashlib
import hmac
import logging
import math
import secrets
import time
from contextlib import asynccontextmanager
from dataclasses import dataclass
from datetime import datetime, timedelta, timezone
from typing import Awaitable, Callable

import jwt
import pyotp
from fastapi import HTTPException
from passlib.context import CryptContext
from sqlalchemy import event, func, or_, select, update
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy.orm import Session
from sqlalchemy.orm.attributes import set_committed_value

from app.core import platform_rbac as pr
from app.core.config import settings
from app.core.identity import IdentityValidationError, normalize_email, validate_email, validate_password
from app.core.login_rate_limit import LoginRateLimiter
from app.core.platform_rbac import PlatformRuleError
from app.core.ticket_policy import TicketRuleError
from app.models.base import utc_now
from app.models.org import OrganizationORM
from app.models.platform_admin import (
    PlatformAdminInvitationORM,
    PlatformAdminORM,
    PlatformApprovalORM,
    PlatformAuditLogORM,
)

logger = logging.getLogger("app.platform_admin")

_pwd_ctx = CryptContext(schemes=["bcrypt"], deprecated="auto")
_PA_AUDIENCE = "platform-admin"
_DUMMY_HASH: str | None = None


def _dummy_hash() -> str:
    global _DUMMY_HASH
    if _DUMMY_HASH is None:
        _DUMMY_HASH = _pwd_ctx.hash("platform-admin-timing-equaliser")
    return _DUMMY_HASH


# ── Passwords ────────────────────────────────────────────────────────────────

def hash_password(password: str) -> str:
    return _pwd_ctx.hash(password)


def verify_password(plain: str, hashed: str) -> bool:
    try:
        return _pwd_ctx.verify(plain, hashed)
    except Exception:
        return False


def check_password_policy(password: str | None) -> str:
    try:
        return validate_password(password)
    except IdentityValidationError as exc:
        raise PlatformRuleError("weak_password", 422, exc.message)


# ── Tokens ───────────────────────────────────────────────────────────────────

def _secret() -> str:
    return getattr(settings, "PLATFORM_ADMIN_SECRET", None) or settings.JWT_SECRET


def _encode(claims: dict, ttl: timedelta) -> str:
    now = datetime.now(timezone.utc)
    return jwt.encode({**claims, "aud": _PA_AUDIENCE, "iat": now, "exp": now + ttl}, _secret(), algorithm="HS256")


def make_session_token(admin: PlatformAdminORM) -> str:
    return _encode({"sub": admin.id, "email": admin.email, "role": admin.role, "typ": "session",
                    "tv": int(admin.token_version or 0)}, pr.SESSION_TTL)


def make_mfa_token(admin: PlatformAdminORM, purpose: str) -> str:
    """Short-lived token between password and second factor (purpose: verify | enroll)."""
    return _encode({"sub": admin.id, "typ": "mfa", "purpose": purpose, "tv": int(admin.token_version or 0)},
                   pr.MFA_TOKEN_TTL)


def make_reauth_token(admin: PlatformAdminORM) -> str:
    return _encode({"sub": admin.id, "typ": "reauth", "tv": int(admin.token_version or 0)}, pr.REAUTH_TTL)


def decode_token(token: str, typ: str) -> dict | None:
    try:
        claims = jwt.decode(token, _secret(), algorithms=["HS256"], audience=_PA_AUDIENCE)
    except Exception:
        return None
    if claims.get("typ") != typ or not claims.get("sub") or not isinstance(claims.get("tv"), int):
        return None
    return claims


def decode_admin_jwt(token: str) -> dict | None:
    """A session token's claims (compat name)."""
    return decode_token(token, "session")


# ── Admin directory ──────────────────────────────────────────────────────────

async def get_admin_by_id(db: AsyncSession, admin_id: str, *, active_only: bool = True) -> PlatformAdminORM | None:
    q = select(PlatformAdminORM).where(PlatformAdminORM.id == admin_id)
    if active_only:
        q = q.where(PlatformAdminORM.is_active == True)  # noqa: E712
    return (await db.execute(q)).scalar_one_or_none()


async def get_admin_by_email(db: AsyncSession, email: str) -> PlatformAdminORM | None:
    normalized = normalize_email(email)
    if not normalized:
        return None
    return (await db.execute(
        select(PlatformAdminORM).where(func.lower(PlatformAdminORM.email) == normalized)
    )).scalar_one_or_none()


async def count_admins(db: AsyncSession) -> int:
    return int((await db.execute(select(func.count()).select_from(PlatformAdminORM))).scalar_one())


async def active_superadmins(db: AsyncSession, *, lock: bool = False) -> list[PlatformAdminORM]:
    q = select(PlatformAdminORM).where(
        PlatformAdminORM.is_active == True,  # noqa: E712
        PlatformAdminORM.role == pr.PlatformRole.SUPERADMIN.value,
    ).order_by(PlatformAdminORM.id)
    if lock:
        q = q.with_for_update()
    return list((await db.execute(q)).scalars().all())


async def create_admin(
    db: AsyncSession,
    email: str,
    name: str,
    password: str,
    permissions: list[str] | None = None,
    *,
    role: str = pr.PlatformRole.READONLY.value,
    commit: bool = True,
) -> PlatformAdminORM:
    """Create a platform admin (bootstrap, CLI, seed, accepted invitation). The legacy
    ``permissions`` list is stored for compatibility and never read."""
    try:
        email = validate_email(email)
    except IdentityValidationError as exc:
        raise PlatformRuleError("invalid_email", 422, exc.message)
    if role not in pr.ROLES:
        raise PlatformRuleError("invalid_role", 422)
    check_password_policy(password)
    name = (name or "").strip()[:200] or email.split("@")[0]
    if await get_admin_by_email(db, email):
        raise PlatformRuleError("admin_exists", 409)
    admin = PlatformAdminORM(email=email, name=name, password_hash=hash_password(password),
                             permissions=permissions or [], role=role, token_version=0,
                             password_changed_at=utc_now())
    db.add(admin)
    await db.flush()
    if commit:
        await db.commit()
        await db.refresh(admin)
    return admin


def bump_token_version(admin: PlatformAdminORM) -> None:
    admin.token_version = int(admin.token_version or 0) + 1


def admin_dict(admin: PlatformAdminORM) -> dict:
    return {
        "id": admin.id, "email": admin.email, "name": admin.name, "role": admin.role,
        "is_active": admin.is_active, "mfa_enabled": admin.mfa_enabled_at is not None,
        "last_login_at": admin.last_login_at.isoformat() if admin.last_login_at else None,
        "deactivated_at": admin.deactivated_at.isoformat() if admin.deactivated_at else None,
        "created_at": admin.created_at.isoformat() if admin.created_at else None,
    }


# ── Login throttling (doc 20: 10 failures per email + IP in 15 minutes) ──────

_login_limiter: LoginRateLimiter | None = None


def get_platform_login_limiter() -> LoginRateLimiter:
    global _login_limiter
    if _login_limiter is None:
        _login_limiter = LoginRateLimiter(
            settings.REDIS_URL, max_attempts=pr.LOGIN_MAX_FAILURES, window_seconds=pr.LOGIN_WINDOW_SECONDS,
            lockout_seconds=pr.LOGIN_LOCKOUT_SECONDS, prefix="relayai:platform-login",
        )
    return _login_limiter


async def check_credentials(db: AsyncSession, email: str, password: str) -> PlatformAdminORM | None:
    """The active admin for these credentials, or None (constant-ish time for unknown emails)."""
    admin = await get_admin_by_email(db, email)
    if not admin or not admin.is_active or not password:
        verify_password(password or "x", _dummy_hash())
        return None
    if not verify_password(password, admin.password_hash):
        return None
    return admin


async def authenticate_admin(db: AsyncSession, email: str, password: str) -> PlatformAdminORM | None:
    """Compat helper (no throttling, no MFA): the admin for these credentials or None."""
    return await check_credentials(db, email, password)


# ── MFA ──────────────────────────────────────────────────────────────────────

TOTP_INTERVAL = 30


def new_mfa_secret() -> str:
    return pyotp.random_base32()


def otpauth_uri(secret: str, email: str) -> str:
    return pyotp.TOTP(secret).provisioning_uri(name=email, issuer_name=pr.MFA_ISSUER)


def mfa_secret(admin: PlatformAdminORM) -> str | None:
    from app.core.encrypt import decrypt_mfa_secret

    if not admin.mfa_secret_encrypted:
        return None
    return decrypt_mfa_secret(admin.mfa_secret_encrypted)


def totp_step(secret: str, code: str, at: float | None = None) -> int | None:
    """The time step (t-1, t, t+1) whose code matches, or None."""
    totp = pyotp.TOTP(secret)
    now_step = int((at if at is not None else time.time()) // TOTP_INTERVAL)
    for step in (now_step - 1, now_step, now_step + 1):
        if hmac.compare_digest(totp.generate_otp(step), code):
            return step
    return None


async def consume_totp(db: AsyncSession, admin: PlatformAdminORM, code: str, *, secret: str | None = None) -> bool:
    """Accept a TOTP code once: the step must be newer than the last accepted one (conditional
    UPDATE, so two parallel uses of one code can't both pass)."""
    secret = secret or mfa_secret(admin)
    if not secret or not code.isdigit() or len(code) != 6:
        return False
    step = totp_step(secret, code)
    if step is None:
        return False
    result = await db.execute(
        update(PlatformAdminORM)
        .where(PlatformAdminORM.id == admin.id,
               or_(PlatformAdminORM.mfa_last_step.is_(None), PlatformAdminORM.mfa_last_step < step))
        .values(mfa_last_step=step)
        .execution_options(synchronize_session=False)
    )
    if result.rowcount != 1:
        return False
    set_committed_value(admin, "mfa_last_step", step)
    return True


def _hash_code(code: str) -> str:
    return hashlib.sha256(code.strip().lower().replace(" ", "").encode()).hexdigest()


def new_recovery_codes() -> tuple[list[str], list[str]]:
    plain = [f"{secrets.token_hex(3)}-{secrets.token_hex(3)}" for _ in range(pr.RECOVERY_CODE_COUNT)]
    return plain, [_hash_code(c) for c in plain]


async def consume_recovery_code(db: AsyncSession, admin: PlatformAdminORM, code: str) -> bool:
    locked = (await db.execute(
        select(PlatformAdminORM).where(PlatformAdminORM.id == admin.id).with_for_update()
        .execution_options(populate_existing=True)
    )).scalar_one()
    hashes = list(locked.recovery_code_hashes or [])
    digest = _hash_code(code)
    match = next((h for h in hashes if hmac.compare_digest(h, digest)), None)
    if match is None:
        return False
    hashes.remove(match)
    locked.recovery_code_hashes = hashes
    await db.flush()
    return True


async def verify_second_factor(db: AsyncSession, admin: PlatformAdminORM, code: str | None) -> str | None:
    """'totp' or 'recovery' when the code is accepted (and consumed), else None."""
    code = (code or "").strip().replace(" ", "")
    if not code or admin.mfa_enabled_at is None:
        return None
    if code.isdigit() and len(code) == 6:
        return "totp" if await consume_totp(db, admin, code) else None
    return "recovery" if await consume_recovery_code(db, admin, code) else None


# ── Audit ────────────────────────────────────────────────────────────────────

def _ctx_value(ctx: dict | None, key: str):
    return (ctx or {}).get(key)


def stage_audit(
    db: AsyncSession,
    ctx: dict | None,
    *,
    action: str,
    target_type: str,
    target_id: str,
    company_id: str | None = None,
    reason: str | None = None,
    before: dict | None = None,
    after: dict | None = None,
    outcome: str = "success",
    actor_admin_id: str | None = None,
) -> PlatformAuditLogORM:
    """Add one platform audit row to the current transaction (the caller commits)."""
    ua = _ctx_value(ctx, "user_agent")
    entry = PlatformAuditLogORM(
        actor_admin_id=actor_admin_id or _ctx_value(ctx, "admin_id"),
        action=action, target_type=target_type, target_id=str(target_id)[:255],
        company_id=company_id, reason=reason, before_state=before, after_state=after,
        request_id=(_ctx_value(ctx, "request_id") or None), outcome=outcome,
        ip=_ctx_value(ctx, "ip"), user_agent=ua[:256] if ua else None,
    )
    db.add(entry)
    return entry


async def record_platform_audit(
    db: AsyncSession,
    *,
    actor_admin_id: str | None,
    action: str,
    target_type: str,
    target_id: str,
    company_id: str | None = None,
    reason: str | None = None,
    before_state: dict | None = None,
    after_state: dict | None = None,
    request_id: str | None = None,
    outcome: str = "success",
    ctx: dict | None = None,
) -> PlatformAuditLogORM:
    """Stage and commit one audit row (compat helper; commits the current transaction)."""
    entry = stage_audit(db, {**(ctx or {}), "request_id": request_id or _ctx_value(ctx, "request_id")},
                        action=action, target_type=target_type, target_id=target_id, company_id=company_id,
                        reason=reason, before=before_state, after=after_state, outcome=outcome,
                        actor_admin_id=actor_admin_id)
    await db.commit()
    return entry


def _outcome_of(exc: BaseException) -> tuple[str, str]:
    if isinstance(exc, TicketRuleError):
        return ("refused" if exc.status_code < 500 else "failed"), exc.code
    if isinstance(exc, HTTPException):
        detail = exc.detail if isinstance(exc.detail, dict) else {}
        return ("refused" if exc.status_code < 500 else "failed"), str(detail.get("code") or f"http_{exc.status_code}")
    return "failed", type(exc).__name__


async def record_outcome(
    db: AsyncSession,
    ctx: dict | None,
    *,
    action: str,
    target_type: str,
    target_id: str,
    outcome: str,
    code: str,
    company_id: str | None = None,
    reason: str | None = None,
) -> None:
    """Write a refused or failed attempt in its own short transaction, after rolling back the
    action's, so it survives. Never raises."""
    try:
        await db.rollback()
        stage_audit(db, ctx, action=action, target_type=target_type, target_id=target_id,
                    company_id=company_id, reason=reason, after={"error_code": code}, outcome=outcome)
        await db.commit()
    except Exception:
        logger.exception("platform audit: could not record %s outcome for %s", outcome, action)
        try:
            await db.rollback()
        except Exception:
            pass


@dataclass
class AuditDraft:
    before: dict | None = None
    after: dict | None = None
    target_id: str | None = None
    company_id: str | None = None
    # True when the service called inside already added its own platform audit row (doc 19
    # plan change, billing source): that row is completed with the request context instead.
    staged_by_service: bool = False


def _complete_staged(db: AsyncSession, ctx: dict) -> None:
    ua = _ctx_value(ctx, "user_agent")
    for obj in db.new:
        if isinstance(obj, PlatformAuditLogORM):
            obj.request_id = obj.request_id or _ctx_value(ctx, "request_id")
            obj.ip = obj.ip or _ctx_value(ctx, "ip")
            obj.user_agent = obj.user_agent or (ua[:256] if ua else None)


@asynccontextmanager
async def audited(
    db: AsyncSession,
    ctx: dict,
    *,
    action: str,
    target_type: str,
    target_id: str,
    company_id: str | None = None,
    reason: str | None = None,
):
    """The one audited workflow for platform writes.

    The body changes state and fills ``draft.before`` / ``draft.after``; on success the audit
    row is added and everything commits together. On any error the transaction is rolled back,
    the attempt is recorded as refused (4xx) or failed (5xx / unexpected) in its own transaction,
    and the error is re-raised.
    """
    draft = AuditDraft(target_id=target_id, company_id=company_id)
    try:
        yield draft
        if draft.staged_by_service:
            _complete_staged(db, ctx)
        else:
            stage_audit(db, ctx, action=action, target_type=target_type, target_id=draft.target_id or target_id,
                        company_id=draft.company_id, reason=reason, before=draft.before, after=draft.after)
        await db.commit()
    except Exception as exc:
        outcome, code = _outcome_of(exc)
        await record_outcome(db, ctx, action=action, target_type=target_type, target_id=draft.target_id or target_id,
                             company_id=draft.company_id, reason=reason, outcome=outcome, code=code)
        raise


async def audit_read(db: AsyncSession, ctx: dict, resource: str, *, target_type: str, target_id: str,
                     company_id: str | None = None, params: dict | None = None) -> None:
    """One ``read.<resource>`` entry per sensitive read (no response data)."""
    stage_audit(db, ctx, action=f"read.{resource}", target_type=target_type, target_id=target_id,
                company_id=company_id, after={"params": params} if params else None)
    await db.commit()


# Session-level append-only guard (PostgreSQL also has a trigger). Only the retention job sets
# session.info["audit_retention"].

def _audit_retention_allowed(session) -> bool:
    return bool(session.info.get("audit_retention"))


@event.listens_for(Session, "before_flush")
def _guard_platform_audit_flush(session, flush_context, instances) -> None:
    if _audit_retention_allowed(session):
        return
    for obj in session.deleted:
        if isinstance(obj, PlatformAuditLogORM):
            raise PlatformRuleError("audit_immutable", 409)
    for obj in session.dirty:
        if isinstance(obj, PlatformAuditLogORM) and session.is_modified(obj):
            raise PlatformRuleError("audit_immutable", 409)


@event.listens_for(Session, "do_orm_execute")
def _guard_platform_audit_bulk(state) -> None:
    if not (state.is_update or state.is_delete) or _audit_retention_allowed(state.session):
        return
    for mapper in state.all_mappers:
        if mapper.class_ is PlatformAuditLogORM:
            raise PlatformRuleError("audit_immutable", 409)


def _audit_filters(*, company_id=None, action=None, admin_id=None, outcome=None, date_from=None,
                   date_to=None, target_type=None, target_id=None) -> list:
    f = []
    if company_id:
        f.append(PlatformAuditLogORM.company_id == company_id)
    if action:
        f.append(PlatformAuditLogORM.action.like(f"{action[:-1]}%") if action.endswith("*")
                 else PlatformAuditLogORM.action == action)
    if admin_id:
        f.append(PlatformAuditLogORM.actor_admin_id == admin_id)
    if outcome:
        f.append(PlatformAuditLogORM.outcome == outcome)
    if date_from:
        f.append(PlatformAuditLogORM.created_at >= date_from)
    if date_to:
        f.append(PlatformAuditLogORM.created_at < date_to)
    if target_type:
        f.append(PlatformAuditLogORM.target_type == target_type)
    if target_id:
        f.append(PlatformAuditLogORM.target_id == target_id)
    return f


async def list_platform_audit(
    db: AsyncSession,
    *,
    page: int = 1,
    page_size: int = 25,
    **filters,
) -> tuple[list[PlatformAuditLogORM], int, int]:
    where = _audit_filters(**filters)
    total = int((await db.execute(select(func.count()).select_from(PlatformAuditLogORM).where(*where))).scalar_one())
    pages = max(1, math.ceil(total / page_size))
    rows = (await db.execute(
        select(PlatformAuditLogORM).where(*where)
        .order_by(PlatformAuditLogORM.created_at.desc(), PlatformAuditLogORM.id.desc())
        .offset((page - 1) * page_size).limit(page_size)
    )).scalars().all()
    return list(rows), total, pages


async def export_platform_audit(db: AsyncSession, **filters) -> list[PlatformAuditLogORM]:
    where = _audit_filters(**filters)
    total = int((await db.execute(select(func.count()).select_from(PlatformAuditLogORM).where(*where))).scalar_one())
    if total > pr.AUDIT_EXPORT_MAX_ROWS:
        raise PlatformRuleError("export_too_large", 422, total=total, max_rows=pr.AUDIT_EXPORT_MAX_ROWS)
    return list((await db.execute(
        select(PlatformAuditLogORM).where(*where).order_by(PlatformAuditLogORM.created_at, PlatformAuditLogORM.id)
    )).scalars().all())


def audit_dict(e: PlatformAuditLogORM) -> dict:
    return {
        "id": e.id, "actor_admin_id": e.actor_admin_id, "action": e.action, "target_type": e.target_type,
        "target_id": e.target_id, "company_id": e.company_id, "reason": e.reason,
        "before_state": e.before_state, "after_state": e.after_state, "outcome": e.outcome,
        "request_id": e.request_id, "ip": e.ip, "user_agent": e.user_agent,
        "created_at": e.created_at.isoformat(),
    }


async def purge_old_audit(db: AsyncSession, now: datetime | None = None) -> dict:
    """Retention (doc 20): platform audit older than 24 months; company audit_logs older than 24
    months except for organizations under legal hold. Only this job may delete audit rows."""
    from sqlalchemy import delete

    from app.models.audit import AuditLogORM

    cutoff = (now or utc_now()) - pr.AUDIT_RETENTION
    db.sync_session.info["audit_retention"] = True
    try:
        if db.bind.dialect.name == "postgresql":
            from sqlalchemy import text

            await db.execute(text("SET LOCAL relayai.audit_retention = 'on'"))
        platform = await db.execute(
            delete(PlatformAuditLogORM).where(PlatformAuditLogORM.created_at < cutoff)
            .execution_options(synchronize_session=False))
        held = select(OrganizationORM.id).where(OrganizationORM.legal_hold == True)  # noqa: E712
        company = await db.execute(
            delete(AuditLogORM).where(AuditLogORM.created_at < cutoff,
                                      or_(AuditLogORM.organization_id.is_(None),
                                          AuditLogORM.organization_id.not_in(held)))
            .execution_options(synchronize_session=False))
        await db.commit()
    finally:
        db.sync_session.info.pop("audit_retention", None)
    out = {"platform_audit_deleted": platform.rowcount or 0, "company_audit_deleted": company.rowcount or 0}
    if any(out.values()):
        logger.info("audit retention: %s", out)
    return out


# ── Emails ───────────────────────────────────────────────────────────────────

def send_notice(to: str, subject: str, paragraphs: list[str], link: tuple[str, str] | None = None) -> bool:
    """Platform notice email; failures are logged, never raised."""
    from app.services import email_sender

    try:
        sent = email_sender.send_platform_notice_email(to, subject, paragraphs, link)
    except Exception:
        logger.exception("platform notice email failed: %s", subject)
        return False
    if not sent:
        logger.warning("platform notice email not sent (email not configured or failed): %s", subject)
    return bool(sent)


def notify_after_commit(db: AsyncSession, recipients: list[str], subject: str, paragraphs: list[str],
                        link: tuple[str, str] | None = None) -> None:
    from app.services.billing_service import after_commit

    for to in dict.fromkeys(r for r in recipients if r):
        after_commit(db, lambda to=to: send_notice(to, subject, paragraphs, link))


# ── Approvals (two-person rule) ──────────────────────────────────────────────

Executor = Callable[[AsyncSession, PlatformApprovalORM, str], Awaitable[dict]]
EXECUTORS: dict[str, Executor] = {}


def approval_executor(action: str):
    def register(fn: Executor) -> Executor:
        EXECUTORS[action] = fn
        return fn
    return register


def approval_dict(a: PlatformApprovalORM) -> dict:
    return {
        "id": a.id, "action": a.action, "payload": a.payload, "target_type": a.target_type,
        "target_id": a.target_id, "company_id": a.company_id, "reason": a.reason, "mode": a.mode,
        "status": a.status, "requested_by": a.requested_by, "approved_by": a.approved_by,
        "decided_by": a.decided_by,
        "expires_at": a.expires_at.isoformat() if a.expires_at else None,
        "execute_after": a.execute_after.isoformat() if a.execute_after else None,
        "decided_at": a.decided_at.isoformat() if a.decided_at else None,
        "executed_at": a.executed_at.isoformat() if a.executed_at else None,
        "result": a.result, "created_at": a.created_at.isoformat() if a.created_at else None,
    }


async def request_approval(
    db: AsyncSession,
    ctx: dict,
    *,
    action: str,
    payload: dict,
    target_type: str,
    target_id: str,
    reason: str,
    company_id: str | None = None,
) -> PlatformApprovalORM:
    """Create an approval request (does not commit). Two or more active superadmins → pending,
    another superadmin must approve within 24 h. One → scheduled, runs after 24 h unless canceled."""
    if action not in EXECUTORS:
        raise PlatformRuleError("approval_not_found", 404)
    supers = await active_superadmins(db)
    now = utc_now()
    two_person = len(supers) >= 2
    approval = PlatformApprovalORM(
        action=action, payload=payload, target_type=target_type, target_id=target_id, company_id=company_id,
        reason=reason, mode="approval" if two_person else "delay",
        status="pending" if two_person else "scheduled", requested_by=ctx["admin_id"],
        expires_at=now + pr.APPROVAL_TTL if two_person else None,
        execute_after=None if two_person else now + pr.SINGLE_SUPERADMIN_DELAY,
    )
    db.add(approval)
    await db.flush()
    stage_audit(db, ctx, action="approval.requested", target_type="approval", target_id=approval.id,
                company_id=company_id, reason=reason,
                after={"action": action, "mode": approval.mode, "target_type": target_type, "target_id": target_id})
    recipients = [s.email for s in supers if two_person is False or s.id != ctx["admin_id"]]
    when = (f"It needs the approval of another superadmin before {approval.expires_at:%Y-%m-%d %H:%M} UTC."
            if two_person else
            f"Only one superadmin is active, so it will run automatically at {approval.execute_after:%Y-%m-%d %H:%M} "
            "UTC unless a superadmin cancels it.")
    notify_after_commit(db, recipients, f"RelayAI platform approval requested: {action}",
                        [f"{ctx.get('name') or ctx['admin_id']} requested {action} on {target_type} {target_id}.", when,
                         "Review it on the Approvals page of the platform admin."],
                        (f"{settings.FRONTEND_URL.rstrip('/')}/platform-admin/approvals", "Open approvals"))
    return approval


async def _get_approval(db: AsyncSession, approval_id: str) -> PlatformApprovalORM:
    a = (await db.execute(select(PlatformApprovalORM).where(PlatformApprovalORM.id == approval_id)
                          .execution_options(populate_existing=True))).scalar_one_or_none()
    if a is None:
        raise PlatformRuleError("approval_not_found", 404)
    return a


async def _execute(db: AsyncSession, approval: PlatformApprovalORM, actor_admin_id: str) -> dict:
    result = await EXECUTORS[approval.action](db, approval, actor_admin_id)
    approval.status = "executed"
    approval.executed_at = utc_now()
    approval.result = result
    return result


async def approve(db: AsyncSession, ctx: dict, approval_id: str) -> PlatformApprovalORM:
    """Approve and execute (one transaction). The approver must be a different active superadmin;
    the conditional UPDATE makes two parallel approvals execute once."""
    now = utc_now()
    result = await db.execute(
        update(PlatformApprovalORM)
        .where(PlatformApprovalORM.id == approval_id, PlatformApprovalORM.status == "pending",
               PlatformApprovalORM.requested_by != ctx["admin_id"], PlatformApprovalORM.expires_at > now)
        .values(status="approved", approved_by=ctx["admin_id"], decided_by=ctx["admin_id"], decided_at=now)
        .execution_options(synchronize_session=False)
    )
    approval = await _get_approval(db, approval_id)
    if result.rowcount != 1:
        if approval.status == "pending" and approval.requested_by == ctx["admin_id"]:
            raise PlatformRuleError("approval_self", 409)
        if approval.status == "pending" and approval.expires_at and approval.expires_at <= now:
            approval.status = "expired"
            await db.commit()
            raise PlatformRuleError("approval_expired", 409)
        raise PlatformRuleError("approval_not_pending", 409, status=approval.status)
    await _execute(db, approval, ctx["admin_id"])
    stage_audit(db, ctx, action="approval.approved", target_type="approval", target_id=approval.id,
                company_id=approval.company_id, after={"action": approval.action, "result": approval.result})
    return approval


async def decide(db: AsyncSession, ctx: dict, approval_id: str, *, status: str, reason: str) -> PlatformApprovalORM:
    """Reject (pending) or cancel (pending or scheduled)."""
    allowed = ("pending",) if status == "rejected" else pr.APPROVAL_OPEN
    now = utc_now()
    result = await db.execute(
        update(PlatformApprovalORM)
        .where(PlatformApprovalORM.id == approval_id, PlatformApprovalORM.status.in_(allowed))
        .values(status=status, decided_by=ctx["admin_id"], decided_at=now)
        .execution_options(synchronize_session=False)
    )
    approval = await _get_approval(db, approval_id)
    if result.rowcount != 1:
        raise PlatformRuleError("approval_not_pending", 409, status=approval.status)
    stage_audit(db, ctx, action=f"approval.{status}", target_type="approval", target_id=approval.id,
                company_id=approval.company_id, reason=reason, after={"action": approval.action})
    return approval


async def list_approvals(db: AsyncSession, *, status: str | None = None, limit: int = 200) -> list[PlatformApprovalORM]:
    q = select(PlatformApprovalORM)
    if status == "open":
        q = q.where(PlatformApprovalORM.status.in_(pr.APPROVAL_OPEN))
    elif status:
        q = q.where(PlatformApprovalORM.status == status)
    return list((await db.execute(q.order_by(PlatformApprovalORM.created_at.desc()).limit(limit))).scalars().all())


async def run_due_approvals(db: AsyncSession, now: datetime | None = None) -> dict:
    """Maintenance: expire pending requests after 24 h; run scheduled (single-superadmin) ones due."""
    now = now or utc_now()
    expired = await db.execute(
        update(PlatformApprovalORM)
        .where(PlatformApprovalORM.status == "pending", PlatformApprovalORM.expires_at <= now)
        .values(status="expired", decided_at=now)
        .execution_options(synchronize_session=False)
    )
    await db.commit()
    due = (await db.execute(
        select(PlatformApprovalORM.id).where(PlatformApprovalORM.status == "scheduled",
                                             PlatformApprovalORM.execute_after <= now)
    )).scalars().all()
    executed = failed = 0
    for approval_id in due:
        claimed = await db.execute(
            update(PlatformApprovalORM)
            .where(PlatformApprovalORM.id == approval_id, PlatformApprovalORM.status == "scheduled")
            .values(status="approved", decided_at=now)
            .execution_options(synchronize_session=False)
        )
        if claimed.rowcount != 1:
            await db.rollback()
            continue
        approval = await _get_approval(db, approval_id)
        try:
            await _execute(db, approval, approval.requested_by)
            stage_audit(db, None, actor_admin_id=approval.requested_by, action="approval.executed_after_delay",
                        target_type="approval", target_id=approval.id, company_id=approval.company_id,
                        after={"action": approval.action, "result": approval.result})
            await db.commit()
            executed += 1
        except Exception as exc:
            _, code = _outcome_of(exc)
            await db.rollback()
            await db.execute(update(PlatformApprovalORM).where(PlatformApprovalORM.id == approval_id)
                             .values(status="failed", result={"error_code": code})
                             .execution_options(synchronize_session=False))
            await db.commit()
            failed += 1
            logger.warning("scheduled platform action %s failed: %s", approval_id, code)
    return {"expired": expired.rowcount or 0, "executed": executed, "failed": failed}


# ── Admin invitations ────────────────────────────────────────────────────────

def _token_hash(token: str) -> str:
    return hashlib.sha256(token.encode()).hexdigest()


async def create_invitation(db: AsyncSession, ctx: dict, *, email: str, name: str, role: str) -> PlatformAdminInvitationORM:
    """Create an invitation (does not commit) and email its link after commit."""
    try:
        email = validate_email(email)
    except IdentityValidationError as exc:
        raise PlatformRuleError("invalid_email", 422, exc.message)
    if role not in pr.ROLES:
        raise PlatformRuleError("invalid_role", 422)
    if await get_admin_by_email(db, email):
        raise PlatformRuleError("admin_exists", 409)
    now = utc_now()
    # One open invitation per email: older open ones are revoked.
    await db.execute(update(PlatformAdminInvitationORM)
                     .where(PlatformAdminInvitationORM.email == email, PlatformAdminInvitationORM.accepted_at.is_(None),
                            PlatformAdminInvitationORM.revoked_at.is_(None))
                     .values(revoked_at=now).execution_options(synchronize_session=False))
    token = secrets.token_urlsafe(32)
    inv = PlatformAdminInvitationORM(email=email, name=(name or "").strip()[:200] or email.split("@")[0], role=role,
                                     token_hash=_token_hash(token), invited_by_admin_id=ctx["admin_id"],
                                     expires_at=now + pr.INVITATION_TTL)
    db.add(inv)
    await db.flush()
    link = f"{settings.FRONTEND_URL.rstrip('/')}/platform-admin/accept?token={token}"
    notify_after_commit(db, [email], "You are invited to the RelayAI platform admin",
                        [f"You were invited as a platform {role}. The link is valid for 72 hours.",
                         "After setting your password you will set up two-factor authentication."],
                        (link, "Accept the invitation"))
    return inv


async def accept_invitation(db: AsyncSession, token: str, password: str, name: str | None = None) -> PlatformAdminORM:
    now = utc_now()
    inv = (await db.execute(select(PlatformAdminInvitationORM).where(
        PlatformAdminInvitationORM.token_hash == _token_hash(token or "")).with_for_update())).scalar_one_or_none()
    if inv is None or inv.accepted_at or inv.revoked_at or inv.expires_at <= now:
        raise PlatformRuleError("invitation_invalid", 404)
    admin = await create_admin(db, inv.email, name or inv.name, password, role=inv.role, commit=False)
    inv.accepted_at = now
    inv.accepted_admin_id = admin.id
    stage_audit(db, {"admin_id": admin.id}, action="admin.invitation_accepted", target_type="platform_admin",
                target_id=admin.id, after={"role": admin.role, "invitation_id": inv.id})
    await db.commit()
    return admin


# ── Admin management rules ───────────────────────────────────────────────────

async def guard_superadmin_removal(db: AsyncSession, target: PlatformAdminORM) -> None:
    """The last active superadmin can't be demoted or deactivated. Locks every active superadmin
    row, so two parallel removals can't each see the other as the remaining one."""
    if target.role != pr.PlatformRole.SUPERADMIN.value or not target.is_active:
        return
    supers = await active_superadmins(db, lock=True)
    if not any(s.id != target.id for s in supers):
        raise PlatformRuleError("last_superadmin", 409)


@approval_executor("admin.grant_superadmin")
async def _exec_grant_superadmin(db: AsyncSession, approval: PlatformApprovalORM, actor_id: str) -> dict:
    payload = approval.payload or {}
    if payload.get("invite"):
        inv = payload["invite"]
        created = await create_invitation(db, {"admin_id": approval.requested_by}, email=inv["email"],
                                          name=inv.get("name") or "", role=pr.PlatformRole.SUPERADMIN.value)
        return {"invitation_id": created.id}
    target = await get_admin_by_id(db, approval.target_id)
    if target is None:
        raise PlatformRuleError("admin_not_found", 404)
    before = target.role
    target.role = pr.PlatformRole.SUPERADMIN.value
    bump_token_version(target)
    return {"admin_id": target.id, "before": before, "after": target.role}


# ── Bootstrap ────────────────────────────────────────────────────────────────

def bootstrap_enabled() -> bool:
    secret = getattr(settings, "PLATFORM_ADMIN_BOOTSTRAP", "") or ""
    env = str(getattr(settings, "ENVIRONMENT", "development")).lower()
    return len(secret) >= 32 and env != "production"


async def bootstrap(db: AsyncSession, *, email: str, name: str, password: str, secret: str, ctx: dict) -> PlatformAdminORM:
    """Create the first superadmin. 404 when disabled (no secret of >= 32 characters, or
    production); 403 for a wrong secret; 409 once any admin exists (every environment)."""
    if not bootstrap_enabled():
        raise PlatformRuleError("bootstrap_disabled", 404)
    expected = settings.PLATFORM_ADMIN_BOOTSTRAP
    if not hmac.compare_digest((secret or "").encode(), expected.encode()):
        stage_audit(db, ctx, action="bootstrap.refused", target_type="platform", target_id="bootstrap",
                    outcome="refused", after={"error_code": "bootstrap_invalid_secret",
                                              "email_fingerprint": pr.email_fingerprint(email)})
        await db.commit()
        raise PlatformRuleError("bootstrap_invalid_secret", 403)
    if db.bind.dialect.name == "postgresql":
        from sqlalchemy import text

        await db.execute(text("LOCK TABLE platform_admins IN SHARE ROW EXCLUSIVE MODE"))
    if await count_admins(db):
        await db.rollback()
        raise PlatformRuleError("already_bootstrapped", 409)
    admin = await create_admin(db, email, name, password, role=pr.PlatformRole.SUPERADMIN.value, commit=False)
    stage_audit(db, {**ctx, "admin_id": admin.id}, action="admin.bootstrapped", target_type="platform_admin",
                target_id=admin.id, after={"role": admin.role, "email": admin.email})
    await db.commit()
    return admin


# ── Company directory ────────────────────────────────────────────────────────

async def list_companies(
    db: AsyncSession,
    *,
    page: int = 1,
    page_size: int = 25,
    search: str | None = None,
    status: str | None = None,
    plan: str | None = None,
) -> tuple[list[OrganizationORM], int, int]:
    filters = []
    if search:
        like = f"%{search}%"
        filters.append(or_(
            OrganizationORM.name.ilike(like),
            OrganizationORM.slug.ilike(like),
            OrganizationORM.id.ilike(like),
        ))
    if status:
        filters.append(OrganizationORM.status == status)
    if plan:
        filters.append(OrganizationORM.plan == plan)

    total = int((await db.execute(select(func.count()).select_from(OrganizationORM).where(*filters))).scalar_one() or 0)
    pages = max(1, math.ceil(total / page_size))
    rows = (await db.execute(
        select(OrganizationORM).where(*filters).order_by(OrganizationORM.created_at.desc())
        .offset((page - 1) * page_size).limit(page_size)
    )).scalars().all()
    return list(rows), total, pages


# ── Company lifecycle (compat wrappers; rules in organization_lifecycle_service) ──

async def suspend_company(db: AsyncSession, *, company_id: str, reason: str, actor_admin_id: str,
                          customer_message: str | None = None) -> OrganizationORM:
    """Suspend through the audited workflow (commits). The API route does the same with the
    full request context."""
    from app.services import organization_lifecycle_service as lifecycle

    ctx = {"admin_id": actor_admin_id}
    async with audited(db, ctx, action="company.suspend", target_type="organization", target_id=company_id,
                       company_id=company_id, reason=reason) as d:
        org, d.before, d.after = await lifecycle.suspend(
            db, ctx, company_id, reason=reason, customer_message=customer_message or lifecycle.DEFAULT_CUSTOMER_MESSAGE)
    return org


async def restore_company(db: AsyncSession, *, company_id: str, reason: str, actor_admin_id: str) -> OrganizationORM:
    from app.services import organization_lifecycle_service as lifecycle

    ctx = {"admin_id": actor_admin_id}
    async with audited(db, ctx, action="company.restore", target_type="organization", target_id=company_id,
                       company_id=company_id, reason=reason) as d:
        org, d.before, d.after = await lifecycle.restore(db, ctx, company_id, reason=reason)
    return org
