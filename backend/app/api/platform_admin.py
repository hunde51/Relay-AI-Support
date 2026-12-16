"""Platform admin API — strictly separate from customer-company and v1 APIs (doc 20).

* Authentication: a platform-admin session JWT (audience ``platform-admin``, ``typ`` session,
  ``tv`` = the admin's token_version). Customer JWTs and API keys never pass.
* Authorization: every route declares a permission with ``require_platform_permission`` (or
  ``require_platform_session`` for the caller's own account). A missing permission → 403
  ``platform_forbidden``, audited as refused. Sensitive actions also need a step-up token in the
  ``X-Platform-Reauth`` header (``POST /auth/reauth``), else 401 ``reauth_required``.
* Every write goes through ``platform_admin_service.audited`` (reason, before/after, request id,
  IP, user agent, outcome success | refused | failed).
* Public routes (no session): login, MFA verify/enroll/confirm (with an ``mfa_token``),
  bootstrap, invitation accept.
"""
from __future__ import annotations

import json
import math
from datetime import datetime as _dt, timedelta, timezone as _tz

from fastapi import APIRouter, Depends, HTTPException, Query, Request
from fastapi.responses import StreamingResponse
from pydantic import BaseModel, Field
from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import AsyncSession

from app.core import platform_rbac as pr
from app.core.config import settings
from app.core.platform_rbac import PlatformPermission as P, PlatformRuleError
from app.db.database import get_db
from app.models.api_key import ApiKeyORM
from app.models.base import utc_now
from app.models.knowledge import KnowledgeDocumentORM
from app.models.org import OrganizationORM, OrganizationSettingsORM, UserORM
from app.models.platform_admin import PlatformAdminInvitationORM, PlatformAdminORM
from app.models.usage import UsageRecordORM
from app.services import api_key_service
from app.services import billing_service
from app.services import organization_lifecycle_service as lifecycle
from app.services import organization_service as org_service
from app.services import platform_admin_service as svc
from app.services.request_log_service import get_api_request_summary

router = APIRouter(prefix="/platform-admin/api", tags=["platform-admin"])

# Routes reachable without a platform session (checked by the route-table test).
PUBLIC_ROUTES = {
    ("POST", "/platform-admin/api/auth/login"),
    ("POST", "/platform-admin/api/auth/mfa/verify"),
    ("POST", "/platform-admin/api/auth/mfa/enroll"),
    ("POST", "/platform-admin/api/auth/mfa/confirm"),
    ("POST", "/platform-admin/api/bootstrap"),
    ("POST", "/platform-admin/api/admins/accept"),
}


# ── Request context and authentication ───────────────────────────────────────

def _client_ip(request: Request) -> str | None:
    return request.client.host if request.client else None


def _base_ctx(request: Request) -> dict:
    return {
        "ip": _client_ip(request),
        "user_agent": request.headers.get("user-agent"),
        "request_id": getattr(request.state, "request_id", None),
    }


def _admin_ctx(request: Request, admin: PlatformAdminORM) -> dict:
    return {
        **_base_ctx(request),
        "admin_id": admin.id, "email": admin.email, "name": admin.name, "role": admin.role,
        "permissions": sorted(pr.permissions_for(admin.role)),
        "mfa_enabled": admin.mfa_enabled_at is not None,
    }


def _bearer(request: Request) -> str | None:
    auth = request.headers.get("authorization") or ""
    if not auth.lower().startswith("bearer "):
        return None
    return auth.split(" ", 1)[1].strip()


async def _session_admin(request: Request, db: AsyncSession) -> PlatformAdminORM:
    token = _bearer(request)
    if not token:
        raise PlatformRuleError("platform_auth_required", 401)
    claims = svc.decode_token(token, "session")
    if not claims:
        raise PlatformRuleError("platform_session_invalid", 401)
    admin = await svc.get_admin_by_id(db, claims["sub"])
    if admin is None or int(admin.token_version or 0) != claims["tv"]:
        raise PlatformRuleError("platform_session_invalid", 401)
    return admin


def _reauth_ok(request: Request, admin: PlatformAdminORM) -> bool:
    token = request.headers.get(pr.REAUTH_HEADER)
    claims = svc.decode_token(token, "reauth") if token else None
    return bool(claims and claims["sub"] == admin.id and claims["tv"] == int(admin.token_version or 0))


def _route_label(request: Request) -> str:
    route = request.scope.get("route")
    return f"{request.method} {getattr(route, 'path', request.url.path)}"


def require_platform_permission(permission: P, *, elevated: bool = False):
    """Dependency: a valid session whose role has ``permission`` (and, when ``elevated``, a
    fresh step-up token). Returns the request context dict used by the audit."""

    async def dependency(request: Request, db: AsyncSession = Depends(get_db)) -> dict:
        admin = await _session_admin(request, db)
        ctx = _admin_ctx(request, admin)
        if not pr.has_permission(admin.role, permission):
            await svc.record_outcome(db, ctx, action="permission.denied", target_type="route",
                                     target_id=_route_label(request), outcome="refused",
                                     code=f"platform_forbidden:{permission.value}")
            raise PlatformRuleError("platform_forbidden", 403, permission=permission.value)
        if elevated and not _reauth_ok(request, admin):
            await svc.record_outcome(db, ctx, action="reauth.missing", target_type="route",
                                     target_id=_route_label(request), outcome="refused", code="reauth_required")
            raise PlatformRuleError("reauth_required", 401)
        return ctx

    dependency.__platform_permission__ = permission.value  # type: ignore[attr-defined]
    dependency.__platform_elevated__ = elevated  # type: ignore[attr-defined]
    return dependency


def require_platform_session(*, elevated: bool = False):
    """Dependency for the caller's own account (any role)."""

    async def dependency(request: Request, db: AsyncSession = Depends(get_db)) -> dict:
        admin = await _session_admin(request, db)
        ctx = _admin_ctx(request, admin)
        if elevated and not _reauth_ok(request, admin):
            await svc.record_outcome(db, ctx, action="reauth.missing", target_type="route",
                                     target_id=_route_label(request), outcome="refused", code="reauth_required")
            raise PlatformRuleError("reauth_required", 401)
        return ctx

    dependency.__platform_permission__ = "session"  # type: ignore[attr-defined]
    dependency.__platform_elevated__ = elevated  # type: ignore[attr-defined]
    return dependency


async def require_platform_admin(request: Request, db: AsyncSession = Depends(get_db)) -> dict:
    """Compat: any valid platform session (no permission check). Not used by routes here."""
    return _admin_ctx(request, await _session_admin(request, db))


def _can(ctx: dict, permission: P) -> bool:
    return pr.has_permission(ctx["role"], permission)


# ── Shared bodies ────────────────────────────────────────────────────────────

Reason = Field(..., min_length=pr.REASON_MIN, max_length=pr.REASON_MAX)


class ReasonRequest(BaseModel):
    reason: str = Reason


LifecycleRequest = ReasonRequest  # compat name


class SuspendRequest(BaseModel):
    reason: str = Reason
    customer_message: str = Field(lifecycle.DEFAULT_CUSTOMER_MESSAGE, min_length=pr.CUSTOMER_MESSAGE_MIN,
                                  max_length=pr.CUSTOMER_MESSAGE_MAX)


class RecoveryRequest(BaseModel):
    reason: str = Field(..., min_length=pr.RECOVERY_REASON_MIN, max_length=pr.REASON_MAX)
    evidence_ref: str = Field(..., min_length=1, max_length=pr.EVIDENCE_MAX)


# ── Auth: login, MFA, step-up, logout, password ──────────────────────────────

class AdminLoginRequest(BaseModel):
    email: str = Field(..., max_length=320)
    password: str = Field(..., max_length=200)


def _session_response(admin: PlatformAdminORM) -> dict:
    return {
        "access_token": svc.make_session_token(admin), "token_type": "bearer",
        "expires_in": int(pr.SESSION_TTL.total_seconds()),
        "admin_id": admin.id, "email": admin.email, "name": admin.name, "role": admin.role,
    }


async def _issue_session(db: AsyncSession, request: Request, admin: PlatformAdminORM, factor: str) -> dict:
    admin.last_login_at = utc_now()
    svc.stage_audit(db, _admin_ctx(request, admin), action="login.success", target_type="platform_admin",
                    target_id=admin.id, after={"factor": factor})
    await db.commit()
    await db.refresh(admin)
    return _session_response(admin)


async def _login_failure(db: AsyncSession, request: Request, email: str, admin_id: str | None, code: str) -> None:
    """Count the failure, audit it, and raise 429 (just locked) or 401."""
    limiter = svc.get_platform_login_limiter()
    ip = _client_ip(request)
    lockout = await limiter.register_failure(email, ip)
    svc.stage_audit(db, {**_base_ctx(request), "admin_id": admin_id}, action="login.failed",
                    target_type="platform_admin", target_id=admin_id or f"email:{pr.email_fingerprint(email)}",
                    outcome="refused", after={"error_code": code, "email_fingerprint": pr.email_fingerprint(email)})
    await db.commit()
    if lockout:
        raise PlatformRuleError("too_many_attempts", 429, headers={"Retry-After": str(lockout)}, retry_after=lockout)
    raise PlatformRuleError(code, 401)


async def _check_not_locked(db: AsyncSession, request: Request, email: str) -> None:
    locked = await svc.get_platform_login_limiter().locked_for(email, _client_ip(request))
    if locked:
        svc.stage_audit(db, _base_ctx(request), action="login.locked", target_type="platform_admin",
                        target_id=f"email:{pr.email_fingerprint(email)}", outcome="refused",
                        after={"error_code": "too_many_attempts", "retry_after": locked})
        await db.commit()
        raise PlatformRuleError("too_many_attempts", 429, headers={"Retry-After": str(locked)}, retry_after=locked)


@router.post("/auth/login")
async def admin_login(req: AdminLoginRequest, request: Request, db: AsyncSession = Depends(get_db)):
    """Password step. Returns a session, or an ``mfa_token`` when a second factor (or MFA
    enrollment) is needed. Unknown email and wrong password give the same 401."""
    email = svc.normalize_email(req.email)
    await _check_not_locked(db, request, email)
    admin = await svc.check_credentials(db, email, req.password)
    if admin is None:
        known = await svc.get_admin_by_email(db, email)
        await _login_failure(db, request, email, known.id if known else None, "invalid_credentials")
    await svc.get_platform_login_limiter().reset(email, _client_ip(request))
    if admin.mfa_enabled_at is not None:
        return {"mfa_required": True, "mfa_token": svc.make_mfa_token(admin, "verify")}
    if pr.mfa_required(settings):
        return {"mfa_enrollment_required": True, "mfa_token": svc.make_mfa_token(admin, "enroll")}
    return await _issue_session(db, request, admin, "password")


class MfaVerifyRequest(BaseModel):
    mfa_token: str
    code: str = Field(..., min_length=6, max_length=32)


async def _mfa_admin(db: AsyncSession, token: str | None, purpose: str) -> PlatformAdminORM:
    claims = svc.decode_token(token or "", "mfa")
    if not claims or claims.get("purpose") != purpose:
        raise PlatformRuleError("mfa_token_invalid", 401)
    admin = await svc.get_admin_by_id(db, claims["sub"])
    if admin is None or int(admin.token_version or 0) != claims["tv"]:
        raise PlatformRuleError("mfa_token_invalid", 401)
    return admin


@router.post("/auth/mfa/verify")
async def mfa_verify(req: MfaVerifyRequest, request: Request, db: AsyncSession = Depends(get_db)):
    """Second step: a TOTP code (each accepted once) or a one-time recovery code."""
    admin = await _mfa_admin(db, req.mfa_token, "verify")
    await _check_not_locked(db, request, admin.email)
    factor = await svc.verify_second_factor(db, admin, req.code)
    if factor is None:
        email, admin_id = admin.email, admin.id
        await db.rollback()
        await _login_failure(db, request, email, admin_id, "mfa_invalid")
    if factor == "recovery":
        svc.stage_audit(db, _admin_ctx(request, admin), action="mfa.recovery_code_used", target_type="platform_admin",
                        target_id=admin.id, after={"remaining": len(admin.recovery_code_hashes or [])})
    await svc.get_platform_login_limiter().reset(admin.email, _client_ip(request))
    return await _issue_session(db, request, admin, factor)


class MfaEnrollRequest(BaseModel):
    mfa_token: str | None = None


async def _enrolling_admin(request: Request, db: AsyncSession, mfa_token: str | None) -> tuple[PlatformAdminORM, bool]:
    """(admin, via_mfa_token). Enrollment is reached with an enroll mfa_token (first login when
    MFA is required) or with a session of an admin who has no MFA yet."""
    if mfa_token:
        return await _mfa_admin(db, mfa_token, "enroll"), True
    return await _session_admin(request, db), False


@router.post("/auth/mfa/enroll")
async def mfa_enroll(req: MfaEnrollRequest, request: Request, db: AsyncSession = Depends(get_db)):
    """Start TOTP enrollment: a new secret, shown once (otpauth URI). Not active until confirmed."""
    from app.core.encrypt import encrypt_mfa_secret

    admin, _ = await _enrolling_admin(request, db, req.mfa_token)
    if admin.mfa_enabled_at is not None:
        raise PlatformRuleError("mfa_already_enrolled", 409)
    secret = svc.new_mfa_secret()
    admin.mfa_secret_encrypted = encrypt_mfa_secret(secret)
    admin.mfa_last_step = None
    await db.commit()
    return {"secret": secret, "otpauth_uri": svc.otpauth_uri(secret, admin.email), "issuer": pr.MFA_ISSUER}


class MfaConfirmRequest(BaseModel):
    mfa_token: str | None = None
    code: str = Field(..., min_length=6, max_length=6)


@router.post("/auth/mfa/confirm")
async def mfa_confirm(req: MfaConfirmRequest, request: Request, db: AsyncSession = Depends(get_db)):
    """Confirm enrollment with a first code. Returns the ten recovery codes (shown once) and,
    when enrolling at login, the session."""
    admin, via_token = await _enrolling_admin(request, db, req.mfa_token)
    if admin.mfa_enabled_at is not None:
        raise PlatformRuleError("mfa_already_enrolled", 409)
    secret = svc.mfa_secret(admin)
    if not secret:
        raise PlatformRuleError("mfa_not_enrolled", 409)
    if not await svc.consume_totp(db, admin, req.code, secret=secret):
        ctx = _admin_ctx(request, admin)
        await svc.record_outcome(db, ctx, action="mfa.enroll", target_type="platform_admin",
                                 target_id=ctx["admin_id"], outcome="refused", code="mfa_invalid")
        raise PlatformRuleError("mfa_invalid", 401)
    plain, hashes = svc.new_recovery_codes()
    admin.mfa_enabled_at = utc_now()
    admin.mfa_enabled = True
    admin.recovery_code_hashes = hashes
    svc.stage_audit(db, _admin_ctx(request, admin), action="mfa.enrolled", target_type="platform_admin",
                    target_id=admin.id)
    out: dict = {"recovery_codes": plain}
    if via_token:
        out.update(await _issue_session(db, request, admin, "totp"))
    else:
        await db.commit()
    return out


@router.post("/auth/mfa/recovery-codes")
async def regenerate_recovery_codes(request: Request, db: AsyncSession = Depends(get_db),
                                    ctx: dict = Depends(require_platform_session(elevated=True))):
    """Replace the recovery codes (the old ones stop working). Shown once."""
    admin = await svc.get_admin_by_id(db, ctx["admin_id"])
    if admin.mfa_enabled_at is None:
        raise PlatformRuleError("mfa_not_enrolled", 409)
    plain, hashes = svc.new_recovery_codes()
    async with svc.audited(db, ctx, action="mfa.recovery_codes_regenerated", target_type="platform_admin",
                           target_id=admin.id):
        admin.recovery_code_hashes = hashes
    return {"recovery_codes": plain}


class ReauthRequest(BaseModel):
    password: str = Field(..., max_length=200)
    code: str | None = Field(None, max_length=32)


@router.post("/auth/reauth")
async def reauth(req: ReauthRequest, request: Request, db: AsyncSession = Depends(get_db),
                 ctx: dict = Depends(require_platform_session())):
    """Step-up: password (+ second factor when enrolled) → a 10-minute token for the
    ``X-Platform-Reauth`` header."""
    admin = await svc.get_admin_by_id(db, ctx["admin_id"])
    await _check_not_locked(db, request, admin.email)
    ok = svc.verify_password(req.password, admin.password_hash)
    if ok and admin.mfa_enabled_at is not None:
        ok = await svc.verify_second_factor(db, admin, req.code) is not None
    if not ok:
        email, admin_id = admin.email, admin.id
        await db.rollback()
        await _login_failure(db, request, email, admin_id, "invalid_credentials")
    svc.stage_audit(db, ctx, action="reauth.success", target_type="platform_admin", target_id=admin.id)
    await db.commit()
    return {"reauth_token": svc.make_reauth_token(admin), "header": pr.REAUTH_HEADER,
            "expires_in": int(pr.REAUTH_TTL.total_seconds())}


@router.post("/auth/logout")
async def admin_logout(db: AsyncSession = Depends(get_db), ctx: dict = Depends(require_platform_session())):
    """Ends every session of this admin (token_version bump)."""
    admin = await svc.get_admin_by_id(db, ctx["admin_id"])
    async with svc.audited(db, ctx, action="logout", target_type="platform_admin", target_id=admin.id):
        svc.bump_token_version(admin)
    return {"logged_out": True}


class PasswordChangeRequest(BaseModel):
    current_password: str = Field(..., max_length=200)
    new_password: str = Field(..., max_length=200)
    code: str | None = Field(None, max_length=32)


@router.post("/auth/password")
async def change_password(req: PasswordChangeRequest, request: Request, db: AsyncSession = Depends(get_db),
                          ctx: dict = Depends(require_platform_session())):
    """Current password + second factor. Every other session ends; a new session is returned."""
    admin = await svc.get_admin_by_id(db, ctx["admin_id"])
    await _check_not_locked(db, request, admin.email)
    ok = svc.verify_password(req.current_password, admin.password_hash)
    if ok and admin.mfa_enabled_at is not None:
        ok = await svc.verify_second_factor(db, admin, req.code) is not None
    if not ok:
        email, admin_id = admin.email, admin.id
        await db.rollback()
        await _login_failure(db, request, email, admin_id, "invalid_credentials")
    async with svc.audited(db, ctx, action="password.changed", target_type="platform_admin", target_id=admin.id):
        svc.check_password_policy(req.new_password)
        admin.password_hash = svc.hash_password(req.new_password)
        admin.password_changed_at = utc_now()
        svc.bump_token_version(admin)
    await db.refresh(admin)
    return _session_response(admin)


@router.get("/auth/me")
async def admin_me(ctx: dict = Depends(require_platform_session())):
    return {k: ctx[k] for k in ("admin_id", "email", "name", "role", "permissions", "mfa_enabled")}


# ── Bootstrap (first superadmin only) ────────────────────────────────────────

class BootstrapRequest(BaseModel):
    email: str = Field(..., max_length=320)
    name: str = Field(..., max_length=200)
    password: str = Field(..., max_length=200)
    bootstrap_secret: str = Field(..., max_length=500)


@router.post("/bootstrap", status_code=201)
async def bootstrap_admin(req: BootstrapRequest, request: Request, db: AsyncSession = Depends(get_db)):
    """Create the first superadmin when no platform admin exists. Needs PLATFORM_ADMIN_BOOTSTRAP
    (≥ 32 characters; otherwise, and in production, 404). Returns no token: sign in next."""
    admin = await svc.bootstrap(db, email=req.email, name=req.name, password=req.password,
                                secret=req.bootstrap_secret, ctx=_base_ctx(request))
    return {"admin_id": admin.id, "email": admin.email, "role": admin.role}


# ── Platform admins (superadmin) ─────────────────────────────────────────────

@router.get("/admins")
async def list_admins(db: AsyncSession = Depends(get_db), _ctx: dict = Depends(require_platform_permission(P.ADMINS_MANAGE))):
    admins = (await db.execute(select(PlatformAdminORM).order_by(PlatformAdminORM.created_at))).scalars().all()
    now = utc_now()
    invites = (await db.execute(select(PlatformAdminInvitationORM).where(
        PlatformAdminInvitationORM.accepted_at.is_(None), PlatformAdminInvitationORM.revoked_at.is_(None),
        PlatformAdminInvitationORM.expires_at > now).order_by(PlatformAdminInvitationORM.created_at))).scalars().all()
    return {
        "items": [svc.admin_dict(a) for a in admins],
        "invitations": [{"id": i.id, "email": i.email, "name": i.name, "role": i.role,
                         "expires_at": i.expires_at.isoformat(), "created_at": i.created_at.isoformat()}
                        for i in invites],
    }


class AdminInviteRequest(BaseModel):
    email: str = Field(..., max_length=320)
    name: str = Field("", max_length=200)
    role: str
    reason: str = Reason


@router.post("/admins/invite", status_code=201)
async def invite_admin(body: AdminInviteRequest, db: AsyncSession = Depends(get_db),
                       ctx: dict = Depends(require_platform_permission(P.ADMINS_MANAGE, elevated=True))):
    """Invite a platform admin (link emailed, 72 h). Inviting a superadmin needs an approval."""
    if body.role == pr.PlatformRole.SUPERADMIN.value:
        async with svc.audited(db, ctx, action="admin.invite_requested", target_type="platform_admin",
                               target_id=f"email:{pr.email_fingerprint(body.email)}", reason=body.reason) as d:
            approval = await svc.request_approval(
                db, ctx, action="admin.grant_superadmin", payload={"invite": {"email": body.email, "name": body.name}},
                target_type="platform_admin", target_id=f"email:{pr.email_fingerprint(body.email)}", reason=body.reason)
            d.after = {"approval_id": approval.id, "role": body.role}
        return {"approval": svc.approval_dict(approval)}
    async with svc.audited(db, ctx, action="admin.invited", target_type="platform_admin",
                           target_id=f"email:{pr.email_fingerprint(body.email)}", reason=body.reason) as d:
        inv = await svc.create_invitation(db, ctx, email=body.email, name=body.name, role=body.role)
        d.target_id = inv.id
        d.after = {"email": inv.email, "role": inv.role, "expires_at": inv.expires_at.isoformat()}
    return {"invitation": {"id": inv.id, "email": inv.email, "role": inv.role, "expires_at": inv.expires_at.isoformat()}}


class AcceptInvitationRequest(BaseModel):
    token: str = Field(..., max_length=200)
    password: str = Field(..., max_length=200)
    name: str | None = Field(None, max_length=200)


@router.post("/admins/accept", status_code=201)
async def accept_admin_invitation(body: AcceptInvitationRequest, db: AsyncSession = Depends(get_db)):
    """Public: set a password for an invitation. Sign in next (MFA enrollment follows)."""
    admin = await svc.accept_invitation(db, body.token, body.password, body.name)
    return {"admin_id": admin.id, "email": admin.email, "role": admin.role}


async def _target_admin(db: AsyncSession, ctx: dict, admin_id: str) -> PlatformAdminORM:
    if admin_id == ctx["admin_id"]:
        raise PlatformRuleError("cannot_change_self", 409)
    target = await svc.get_admin_by_id(db, admin_id, active_only=False)
    if target is None:
        raise PlatformRuleError("admin_not_found", 404)
    return target


class RoleChangeRequest(BaseModel):
    role: str
    reason: str = Reason


@router.patch("/admins/{admin_id}/role")
async def change_admin_role(admin_id: str, body: RoleChangeRequest, db: AsyncSession = Depends(get_db),
                            ctx: dict = Depends(require_platform_permission(P.ADMINS_MANAGE, elevated=True))):
    """Change a role (the target's sessions end). Granting superadmin needs an approval; the last
    active superadmin can't be demoted; nobody changes their own role."""
    if body.role not in pr.ROLES:
        raise PlatformRuleError("invalid_role", 422)
    async with svc.audited(db, ctx, action="admin.role_changed", target_type="platform_admin",
                           target_id=admin_id, reason=body.reason) as d:
        target = await _target_admin(db, ctx, admin_id)
        if body.role == pr.PlatformRole.SUPERADMIN.value and target.role != body.role:
            approval = await svc.request_approval(db, ctx, action="admin.grant_superadmin", payload={},
                                                  target_type="platform_admin", target_id=target.id, reason=body.reason)
            d.after = {"approval_id": approval.id, "requested_role": body.role}
            pending = approval
        else:
            pending = None
            if body.role != pr.PlatformRole.SUPERADMIN.value:
                await svc.guard_superadmin_removal(db, target)
            d.before = {"role": target.role}
            target.role = body.role
            svc.bump_token_version(target)
            d.after = {"role": body.role}
    if pending is not None:
        return {"approval": svc.approval_dict(pending)}
    return svc.admin_dict(target)


@router.post("/admins/{admin_id}/deactivate")
async def deactivate_admin(admin_id: str, body: ReasonRequest, db: AsyncSession = Depends(get_db),
                           ctx: dict = Depends(require_platform_permission(P.ADMINS_MANAGE, elevated=True))):
    async with svc.audited(db, ctx, action="admin.deactivated", target_type="platform_admin",
                           target_id=admin_id, reason=body.reason) as d:
        target = await _target_admin(db, ctx, admin_id)
        if not target.is_active:
            raise PlatformRuleError("invalid_status_transition", 409, status="deactivated")
        await svc.guard_superadmin_removal(db, target)
        target.is_active = False
        target.deactivated_at = utc_now()
        svc.bump_token_version(target)
        d.before, d.after = {"is_active": True}, {"is_active": False}
    return svc.admin_dict(target)


@router.post("/admins/{admin_id}/reactivate")
async def reactivate_admin(admin_id: str, body: ReasonRequest, db: AsyncSession = Depends(get_db),
                           ctx: dict = Depends(require_platform_permission(P.ADMINS_MANAGE, elevated=True))):
    async with svc.audited(db, ctx, action="admin.reactivated", target_type="platform_admin",
                           target_id=admin_id, reason=body.reason) as d:
        target = await _target_admin(db, ctx, admin_id)
        if target.is_active:
            raise PlatformRuleError("invalid_status_transition", 409, status="active")
        target.is_active = True
        target.deactivated_at = None
        svc.bump_token_version(target)
        d.before, d.after = {"is_active": False}, {"is_active": True}
    return svc.admin_dict(target)


@router.post("/admins/{admin_id}/mfa/reset")
async def reset_admin_mfa(admin_id: str, body: ReasonRequest, db: AsyncSession = Depends(get_db),
                          ctx: dict = Depends(require_platform_permission(P.ADMINS_MANAGE, elevated=True))):
    """Remove another admin's second factor (lost device); they enroll again at next sign-in."""
    async with svc.audited(db, ctx, action="mfa.reset", target_type="platform_admin",
                           target_id=admin_id, reason=body.reason) as d:
        target = await _target_admin(db, ctx, admin_id)
        d.before = {"mfa_enabled": target.mfa_enabled_at is not None}
        target.mfa_secret_encrypted = None
        target.mfa_enabled_at = None
        target.mfa_enabled = False
        target.mfa_last_step = None
        target.recovery_code_hashes = None
        svc.bump_token_version(target)
        d.after = {"mfa_enabled": False}
    return svc.admin_dict(target)


# ── Approvals ────────────────────────────────────────────────────────────────

@router.get("/approvals")
async def list_approvals(status: str | None = Query(None, max_length=16), db: AsyncSession = Depends(get_db),
                         _ctx: dict = Depends(require_platform_permission(P.APPROVALS))):
    if status not in (None, "open", *pr.APPROVAL_STATUSES):
        raise PlatformRuleError("invalid_status", 422)
    return {"items": [svc.approval_dict(a) for a in await svc.list_approvals(db, status=status)]}


@router.post("/approvals/{approval_id}/approve")
async def approve_request(approval_id: str, db: AsyncSession = Depends(get_db),
                          ctx: dict = Depends(require_platform_permission(P.APPROVALS, elevated=True))):
    """Approve and execute (another active superadmin than the requester, within 24 h)."""
    try:
        approval = await svc.approve(db, ctx, approval_id)
        await db.commit()
    except Exception as exc:
        outcome, code = svc._outcome_of(exc)
        await svc.record_outcome(db, ctx, action="approval.approved", target_type="approval", target_id=approval_id,
                                 outcome=outcome, code=code)
        raise
    return svc.approval_dict(approval)


@router.post("/approvals/{approval_id}/reject")
async def reject_request(approval_id: str, body: ReasonRequest, db: AsyncSession = Depends(get_db),
                         ctx: dict = Depends(require_platform_permission(P.APPROVALS, elevated=True))):
    try:
        approval = await svc.decide(db, ctx, approval_id, status="rejected", reason=body.reason)
        await db.commit()
    except Exception as exc:
        outcome, code = svc._outcome_of(exc)
        await svc.record_outcome(db, ctx, action="approval.rejected", target_type="approval", target_id=approval_id,
                                 outcome=outcome, code=code, reason=body.reason)
        raise
    return svc.approval_dict(approval)


@router.post("/approvals/{approval_id}/cancel")
async def cancel_request(approval_id: str, body: ReasonRequest, db: AsyncSession = Depends(get_db),
                         ctx: dict = Depends(require_platform_permission(P.APPROVALS, elevated=True))):
    """Cancel a pending request or a delayed (single-superadmin) action before it runs."""
    try:
        approval = await svc.decide(db, ctx, approval_id, status="canceled", reason=body.reason)
        await db.commit()
    except Exception as exc:
        outcome, code = svc._outcome_of(exc)
        await svc.record_outcome(db, ctx, action="approval.canceled", target_type="approval", target_id=approval_id,
                                 outcome=outcome, code=code, reason=body.reason)
        raise
    return svc.approval_dict(approval)


# ── Platform overview ────────────────────────────────────────────────────────

async def _count(db: AsyncSession, model, *where) -> int:
    return int((await db.execute(select(func.count()).select_from(model).where(*where))).scalar_one() or 0)


@router.get("/overview")
async def platform_overview(db: AsyncSession = Depends(get_db),
                            _ctx: dict = Depends(require_platform_permission(P.OVERVIEW_READ))):
    from app.services.usage_service import get_current_period

    period = get_current_period()
    return {
        "total_companies": await _count(db, OrganizationORM),
        "active_companies": await _count(db, OrganizationORM, OrganizationORM.status == "active"),
        "suspended_companies": await _count(db, OrganizationORM, OrganizationORM.status == "suspended"),
        "closing_companies": await _count(db, OrganizationORM, OrganizationORM.status == "closing"),
        "closed_companies": await _count(db, OrganizationORM, OrganizationORM.status == "closed"),
        "total_api_keys": await _count(db, ApiKeyORM),
        "active_api_keys": await _count(db, ApiKeyORM, api_key_service.usable_key_filter(utc_now())),
        "total_requests_this_month": int((await db.execute(
            select(func.sum(UsageRecordORM.api_requests)).where(UsageRecordORM.period == period))).scalar_one() or 0),
    }


# ── Company directory ────────────────────────────────────────────────────────

def _fmt_company(org: OrganizationORM) -> dict:
    return {
        "id": org.id, "name": org.name, "slug": org.slug, "plan": org.plan, "region": org.region,
        "status": org.status, "owner_user_id": org.owner_user_id,
        "billing_source": org.billing_source, "subscription_status": org.subscription_status,
        "suspended_reason": org.suspended_reason,
        "suspended_customer_message": org.suspended_customer_message,
        "suspended_at": org.suspended_at.isoformat() if org.suspended_at else None,
        "closure_requested_at": org.closure_requested_at.isoformat() if org.closure_requested_at else None,
        "closure_requested_by_user_id": org.closure_requested_by_user_id,
        "closure_reason": org.closure_reason,
        "closure_scheduled_for": org.closure_scheduled_for.isoformat() if org.closure_scheduled_for else None,
        "closed_at": org.closed_at.isoformat() if org.closed_at else None,
        "legal_hold": bool(org.legal_hold),
        "created_at": org.created_at.isoformat(), "updated_at": org.updated_at.isoformat(),
    }


def _fmt_user(u: UserORM, *, mask: bool = False) -> dict:
    return {
        "id": u.id, "organization_id": u.organization_id, "name": u.name,
        "email": pr.mask_email(u.email) if mask else u.email, "role": u.role,
        "status": "removed" if u.removed_at else ("active" if u.is_active else "deactivated"),
        "created_at": u.created_at.isoformat(),
    }


async def _get_org_or_404(db: AsyncSession, company_id: str) -> OrganizationORM:
    org = (await db.execute(select(OrganizationORM).where(OrganizationORM.id == company_id))).scalar_one_or_none()
    if not org:
        raise PlatformRuleError("company_not_found", 404)
    return org


@router.get("/companies")
async def list_companies(
    page: int = Query(1, ge=1),
    page_size: int = Query(25, ge=1, le=100),
    search: str | None = Query(None, max_length=200),
    status: str | None = Query(None, max_length=16),
    plan: str | None = Query(None, max_length=32),
    db: AsyncSession = Depends(get_db),
    _ctx: dict = Depends(require_platform_permission(P.COMPANIES_READ)),
):
    companies, total, pages = await svc.list_companies(db, page=page, page_size=page_size, search=search,
                                                       status=status, plan=plan)
    return {"items": [_fmt_company(c) for c in companies], "total": total, "page": page,
            "page_size": page_size, "pages": pages}


@router.get("/companies/{company_id}")
async def get_company(company_id: str, db: AsyncSession = Depends(get_db),
                      ctx: dict = Depends(require_platform_permission(P.COMPANIES_READ))):
    """Company metadata, limits, usage and admins. Admin emails are masked for readonly admins;
    support and above see them (audited as ``read.company_users``). Never customer content."""
    org = await _get_org_or_404(db, company_id)
    org_settings = (await db.execute(select(OrganizationSettingsORM).where(
        OrganizationSettingsORM.organization_id == company_id))).scalar_one_or_none()
    from app.services.usage_service import get_current_period

    usage = (await db.execute(select(UsageRecordORM).where(
        UsageRecordORM.organization_id == company_id, UsageRecordORM.period == get_current_period()))).scalar_one_or_none()
    show_emails = _can(ctx, P.USERS_READ)
    admins = (await db.execute(select(UserORM).where(
        UserORM.organization_id == company_id, UserORM.role == "admin", UserORM.removed_at.is_(None),
    ).order_by(UserORM.created_at))).scalars().all()
    out = {
        **_fmt_company(org),
        "settings": {
            "monthly_ticket_limit": org_settings.monthly_ticket_limit,
            "api_rate_limit": org_settings.api_rate_limit,
            "max_knowledge_docs": org_settings.max_knowledge_docs,
        } if org_settings else None,
        "limits": await billing_service.get_limit_breakdown(db, company_id),
        "seats": await billing_service.seat_usage(db, company_id),
        "usage_limits": await billing_service.get_usage_vs_limits(db, company_id),
        "billing": billing_service.billing_state(org),
        "admins": [_fmt_user(u, mask=not show_emails) for u in admins],
        "api_keys": {
            "total": await _count(db, ApiKeyORM, ApiKeyORM.organization_id == company_id),
            "active": await _count(db, ApiKeyORM, ApiKeyORM.organization_id == company_id,
                                   api_key_service.usable_key_filter(utc_now())),
        },
        "knowledge_documents": await _count(db, KnowledgeDocumentORM, KnowledgeDocumentORM.organization_id == company_id,
                                            KnowledgeDocumentORM.status != "deleted"),
        "usage_this_month": {
            "api_requests": usage.api_requests if usage else 0,
            "ai_runs": usage.ai_runs_executed if usage else 0,
            "llm_cost_usd": float(usage.llm_cost_usd) if usage and usage.llm_cost_usd else 0.0,
        },
        "request_summary_30d": await get_api_request_summary(db, company_id, days=30),
    }
    if show_emails:
        await svc.audit_read(db, ctx, "company_users", target_type="organization", target_id=company_id,
                             company_id=company_id)
    return out


# ── Suspension and closure (doc 20) ──────────────────────────────────────────

@router.post("/companies/{company_id}/suspend")
async def suspend_company(company_id: str, body: SuspendRequest, db: AsyncSession = Depends(get_db),
                          ctx: dict = Depends(require_platform_permission(P.COMPANIES_SUSPEND, elevated=True))):
    """Suspend: no portal access (the owner keeps a restricted view), no /v1, widget, AI,
    knowledge jobs, webhooks or outbound email. Inbound email is held. Keys are kept. The owner
    and admins get ``customer_message`` (never the internal reason)."""
    async with svc.audited(db, ctx, action="company.suspend", target_type="organization", target_id=company_id,
                           company_id=company_id, reason=body.reason) as d:
        org, d.before, d.after = await lifecycle.suspend(db, ctx, company_id, reason=body.reason,
                                                         customer_message=body.customer_message)
    return _fmt_company(org)


@router.post("/companies/{company_id}/restore")
async def restore_company(company_id: str, body: ReasonRequest, db: AsyncSession = Depends(get_db),
                          ctx: dict = Depends(require_platform_permission(P.COMPANIES_SUSPEND, elevated=True))):
    from app.services.email_service import release_suspended_emails

    async with svc.audited(db, ctx, action="company.restore", target_type="organization", target_id=company_id,
                           company_id=company_id, reason=body.reason) as d:
        org, d.before, d.after = await lifecycle.restore(db, ctx, company_id, reason=body.reason)
    released = await release_suspended_emails(db, company_id)
    org = await _get_org_or_404(db, company_id)
    return {**_fmt_company(org), "held_emails": released}


class ClosureRequest(BaseModel):
    reason: str = Reason
    customer_message: str | None = Field(None, min_length=pr.CUSTOMER_MESSAGE_MIN,
                                         max_length=pr.CUSTOMER_MESSAGE_MAX)


@router.post("/companies/{company_id}/closure/schedule")
async def schedule_closure(company_id: str, body: ClosureRequest, db: AsyncSession = Depends(get_db),
                           ctx: dict = Depends(require_platform_permission(P.CLOSURE_MANAGE, elevated=True))):
    """Status closing; final closure in 30 days (the owner can export until then)."""
    async with svc.audited(db, ctx, action="company.closure_scheduled", target_type="organization",
                           target_id=company_id, company_id=company_id, reason=body.reason) as d:
        org, d.before, d.after = await lifecycle.schedule_closure(db, ctx, company_id, reason=body.reason,
                                                                  customer_message=body.customer_message)
    return _fmt_company(org)


@router.post("/companies/{company_id}/closure/cancel")
async def cancel_closure(company_id: str, body: ReasonRequest, db: AsyncSession = Depends(get_db),
                         ctx: dict = Depends(require_platform_permission(P.CLOSURE_MANAGE, elevated=True))):
    """Back to suspended (restore separately)."""
    async with svc.audited(db, ctx, action="company.closure_canceled", target_type="organization",
                           target_id=company_id, company_id=company_id, reason=body.reason) as d:
        org, d.before, d.after = await lifecycle.cancel_closure(db, ctx, company_id, reason=body.reason)
    return _fmt_company(org)


@router.post("/companies/{company_id}/closure/finalize-now", status_code=202)
async def finalize_closure_now(company_id: str, body: ReasonRequest, db: AsyncSession = Depends(get_db),
                               ctx: dict = Depends(require_platform_permission(P.CLOSURE_MANAGE, elevated=True))):
    """Close a closing company before its date: needs a second superadmin (or a 24 h delay)."""
    async with svc.audited(db, ctx, action="company.finalize_requested", target_type="organization",
                           target_id=company_id, company_id=company_id, reason=body.reason) as d:
        org = await _get_org_or_404(db, company_id)
        if org.status != "closing":
            raise PlatformRuleError("invalid_status_transition", 409, status=org.status)
        if org.legal_hold:
            raise PlatformRuleError("legal_hold", 409)
        approval = await svc.request_approval(db, ctx, action="company.finalize_closure", payload={},
                                              target_type="organization", target_id=company_id,
                                              company_id=company_id, reason=body.reason)
        d.after = {"approval_id": approval.id, "mode": approval.mode}
    return {"approval": svc.approval_dict(approval)}


class LegalHoldRequest(BaseModel):
    legal_hold: bool
    reason: str = Reason


@router.post("/companies/{company_id}/legal-hold")
async def set_legal_hold(company_id: str, body: LegalHoldRequest, db: AsyncSession = Depends(get_db),
                         ctx: dict = Depends(require_platform_permission(P.LEGAL_HOLD))):
    """Legal hold blocks final closure, closure purges and audit retention for this company."""
    async with svc.audited(db, ctx, action="company.legal_hold_set" if body.legal_hold else "company.legal_hold_released",
                           target_type="organization", target_id=company_id, company_id=company_id,
                           reason=body.reason) as d:
        org, d.before, d.after = await lifecycle.set_legal_hold(db, ctx, company_id, legal_hold=body.legal_hold)
    return _fmt_company(org)


# ── Recovery (superadmin, step-up, evidence) ─────────────────────────────────

class OwnerRequest(RecoveryRequest):
    user_id: str
    force: bool = False


@router.post("/companies/{company_id}/owner")
async def reassign_company_owner(company_id: str, body: OwnerRequest, db: AsyncSession = Depends(get_db),
                                 ctx: dict = Depends(require_platform_permission(P.RECOVERY, elevated=True))):
    """Make an active admin the owner — only when the current owner is not an active admin
    (409 owner_active). ``force=true`` overrides that through an approval (or 24 h delay); the
    current owner is emailed when the forced request is created."""
    async with svc.audited(db, ctx, action="company.owner_reassigned" if not body.force else "company.owner_force_requested",
                           target_type="organization", target_id=company_id, company_id=company_id,
                           reason=body.reason) as d:
        if body.force:
            org = await org_service.lock_organization(db, company_id)
            if org is None:
                raise PlatformRuleError("company_not_found", 404)
            approval = await svc.request_approval(
                db, ctx, action="company.force_owner_reassign",
                payload={"user_id": body.user_id, "evidence_ref": body.evidence_ref},
                target_type="organization", target_id=company_id, company_id=company_id, reason=body.reason)
            await lifecycle.notify_forced_request(db, org, body.evidence_ref)
            d.after = {"approval_id": approval.id, "user_id": body.user_id, "evidence_ref": body.evidence_ref}
        else:
            org, previous, new_owner = await lifecycle.reassign_owner(db, company_id, body.user_id,
                                                                      evidence_ref=body.evidence_ref)
            d.before = {"owner_user_id": previous}
            d.after = {"owner_user_id": new_owner.id, "evidence_ref": body.evidence_ref}
            approval = None
    if approval is not None:
        return {"approval": svc.approval_dict(approval)}
    return _fmt_company(org)


@router.post("/companies/{company_id}/users/{user_id}/recover-admin")
async def recover_company_admin(company_id: str, user_id: str, body: RecoveryRequest,
                                db: AsyncSession = Depends(get_db),
                                ctx: dict = Depends(require_platform_permission(P.RECOVERY, elevated=True))):
    """Make a member an active admin — only when the company has no active admin, or to restore
    the current owner. The affected people are emailed (never the reason)."""
    async with svc.audited(db, ctx, action="company.recover_admin", target_type="user", target_id=user_id,
                           company_id=company_id, reason=body.reason) as d:
        _org, user, d.before, d.after = await lifecycle.recover_admin(db, ctx, company_id, user_id,
                                                                      evidence_ref=body.evidence_ref)
    return _fmt_user(user)


# ── Plans and limits (doc 18/19) ─────────────────────────────────────────────

class PlanAssignRequest(BaseModel):
    plan: str
    reason: str = Reason
    monthly_ticket_limit: int | None = None
    api_rate_limit: int | None = None
    max_knowledge_docs: int | None = None
    monthly_api_request_limit: int | None = None
    max_members: int | None = None
    monthly_ai_run_limit: int | None = None


class LimitsRequest(BaseModel):
    limits: dict[str, int | None]
    reason: str = Reason


@router.post("/companies/{company_id}/plan")
async def assign_plan(company_id: str, body: PlanAssignRequest, db: AsyncSession = Depends(get_db),
                      ctx: dict = Depends(require_platform_permission(P.PLAN_MANAGE))):
    """Move a company to an assignable plan (``billing_service.change_plan``). Overrides not given
    return to the new plan's defaults; billing_source becomes manual."""
    async with svc.audited(db, ctx, action="company.plan_change", target_type="organization", target_id=company_id,
                           company_id=company_id, reason=body.reason) as d:
        await _get_org_or_404(db, company_id)
        org = await org_service.lock_organization(db, company_id)
        overrides = {k: getattr(body, k) for k in billing_service.LIMIT_KEYS if getattr(body, k) is not None}
        result = await billing_service.change_plan(db, org, body.plan, source="platform", actor=ctx["admin_id"],
                                                   reason=body.reason, overrides=overrides or None)
        d.staged_by_service = True
    return {"company_id": company_id, "plan": body.plan, "previous_plan": result["previous_plan"],
            "billing_source": "manual", "over_limits": result["over_limits"],
            "limits": await billing_service.get_limit_breakdown(db, company_id)}


@router.post("/companies/{company_id}/limits")
async def set_company_limits(company_id: str, body: LimitsRequest, db: AsyncSession = Depends(get_db),
                             ctx: dict = Depends(require_platform_permission(P.PLAN_MANAGE))):
    """Platform overrides of the plan defaults; null returns a limit to its plan default."""
    async with svc.audited(db, ctx, action="company.limits_changed", target_type="organization",
                           target_id=company_id, company_id=company_id, reason=body.reason) as d:
        await _get_org_or_404(db, company_id)
        before, after = await billing_service.set_platform_overrides(db, company_id, body.limits)
        await billing_service.evaluate_over_limits(db, company_id)
        d.before, d.after = {"overrides": before}, {"overrides": after}
    return {"company_id": company_id, "limits": await billing_service.get_limit_breakdown(db, company_id),
            "seats": await billing_service.seat_usage(db, company_id)}


@router.get("/plans")
async def list_plans(_ctx: dict = Depends(require_platform_permission(P.PLANS_READ))):
    return billing_service.plan_catalog()


# ── Billing (doc 19) ─────────────────────────────────────────────────────────

from app.core import billing_policy as bp  # noqa: E402
from app.core.billing_policy import BillingRuleError  # noqa: E402
from app.services import stripe_webhook as stripe_svc  # noqa: E402


class BillingSourceRequest(BaseModel):
    billing_source: str
    reason: str = Reason


class GraceRequest(BaseModel):
    grace_until: _dt
    reason: str = Reason


def _naive_utc(value: _dt) -> _dt:
    return value.astimezone(_tz.utc).replace(tzinfo=None) if value.tzinfo else value


@router.post("/companies/{company_id}/billing/source")
async def set_billing_source(company_id: str, body: BillingSourceRequest, db: AsyncSession = Depends(get_db),
                             ctx: dict = Depends(require_platform_permission(P.BILLING_MANAGE))):
    """manual = only the platform changes the plan (Stripe events ignored); stripe = Stripe drives it."""
    async with svc.audited(db, ctx, action="company.billing_source_changed", target_type="organization",
                           target_id=company_id, company_id=company_id, reason=body.reason) as d:
        await _get_org_or_404(db, company_id)
        org = await org_service.lock_organization(db, company_id)
        result = await billing_service.set_billing_source(db, org, body.billing_source, admin_id=ctx["admin_id"],
                                                          reason=body.reason)
        d.staged_by_service = True
    return {"company_id": company_id, **result, "billing": billing_service.billing_state(org)}


@router.post("/companies/{company_id}/billing/grace")
async def extend_grace(company_id: str, body: GraceRequest, db: AsyncSession = Depends(get_db),
                       ctx: dict = Depends(require_platform_permission(P.BILLING_MANAGE))):
    """Extend a past-due organization's grace period (future, at most 90 days ahead)."""
    async with svc.audited(db, ctx, action="company.grace_extended", target_type="organization",
                           target_id=company_id, company_id=company_id, reason=body.reason) as d:
        await _get_org_or_404(db, company_id)
        org = await org_service.lock_organization(db, company_id)
        until = _naive_utc(body.grace_until)
        now = stripe_svc._now()
        if until <= now or until > now + bp.GRACE_EXTENSION_MAX:
            raise BillingRuleError("invalid_grace_until", 422)
        if org.subscription_status != "past_due":
            raise BillingRuleError("not_past_due", 409)
        d.before = {"grace_until": org.grace_until.isoformat() if org.grace_until else None}
        org.grace_until = until
        d.after = {"grace_until": until.isoformat()}
    return {"company_id": company_id, "billing": billing_service.billing_state(org)}


@router.post("/companies/{company_id}/billing/sync")
async def sync_billing(company_id: str, body: ReasonRequest, db: AsyncSession = Depends(get_db),
                       ctx: dict = Depends(require_platform_permission(P.BILLING_MANAGE))):
    """Fetch the subscription from Stripe and apply it (Stripe's current state is the truth)."""
    async with svc.audited(db, ctx, action="company.billing_synced", target_type="organization",
                           target_id=company_id, company_id=company_id, reason=body.reason) as d:
        await _get_org_or_404(db, company_id)
        org = await org_service.lock_organization(db, company_id)
        result = await stripe_svc.sync_organization(db, org, actor=f"platform:{ctx['admin_id']}")
        d.before, d.after = result["before"], result["after"]
    return {"company_id": company_id, "changed": result["changed"], "billing": billing_service.billing_state(org)}


@router.get("/billing/stripe-events")
async def list_stripe_events(
    status: str | None = Query(None),
    company_id: str | None = Query(None),
    page: int = Query(1, ge=1),
    page_size: int = Query(25, ge=1, le=100),
    db: AsyncSession = Depends(get_db),
    ctx: dict = Depends(require_platform_permission(P.BILLING_READ)),
):
    """Recorded Stripe events (90 days), newest first; ``status=failed`` lists the ones to act on."""
    from app.models.billing import StripeEventORM

    if status is not None and status not in bp.EVENT_STATUSES:
        raise BillingRuleError("invalid_status", 422, f"status must be one of {list(bp.EVENT_STATUSES)}")
    filters = []
    if status:
        filters.append(StripeEventORM.status == status)
    if company_id:
        filters.append(StripeEventORM.organization_id == company_id)
    total = await _count(db, StripeEventORM, *filters)
    rows = (await db.execute(
        select(StripeEventORM).where(*filters).order_by(StripeEventORM.received_at.desc())
        .offset((page - 1) * page_size).limit(page_size)
    )).scalars().all()
    await svc.audit_read(db, ctx, "stripe_events", target_type="stripe_event", target_id=company_id or "*",
                         company_id=company_id, params={"status": status, "page": page})
    return {
        "items": [{
            "event_id": r.event_id, "type": r.type, "status": r.status, "error_code": r.error_code,
            "organization_id": r.organization_id, "stripe_created_at": r.stripe_created_at,
            "received_at": r.received_at, "processed_at": r.processed_at,
        } for r in rows],
        "total": total, "page": page, "page_size": page_size, "pages": max(1, -(-total // page_size)),
    }


@router.get("/alerts/ai-cost")
async def list_ai_cost_alerts(period: str | None = Query(None), db: AsyncSession = Depends(get_db),
                              _ctx: dict = Depends(require_platform_permission(P.BILLING_READ))):
    """Organizations whose AI cost passed AI_COST_ALERT_USD in a period (platform only)."""
    from app.models.billing import UsageAlertORM

    q = select(UsageAlertORM, OrganizationORM.name).join(
        OrganizationORM, OrganizationORM.id == UsageAlertORM.organization_id
    ).where(UsageAlertORM.metric == bp.AI_COST)
    if period:
        q = q.where(UsageAlertORM.period == period)
    rows = (await db.execute(q.order_by(UsageAlertORM.created_at.desc()).limit(200))).all()
    return {
        "threshold_usd": float(getattr(settings, "AI_COST_ALERT_USD", 50.0)),
        "items": [{"company_id": a.organization_id, "company_name": name, "period": a.period,
                   "cost_usd": a.used, "threshold_usd": a.limit_value, "alerted_at": a.created_at}
                  for a, name in rows],
    }


# ── API keys (metadata only) ─────────────────────────────────────────────────

@router.post("/companies/{company_id}/api-keys/{key_id}/revoke")
async def admin_revoke_key(company_id: str, key_id: str, body: ReasonRequest, db: AsyncSession = Depends(get_db),
                           ctx: dict = Depends(require_platform_permission(P.API_KEYS_REVOKE))):
    async with svc.audited(db, ctx, action="api_key.admin_revoke", target_type="api_key", target_id=key_id,
                           company_id=company_id, reason=body.reason) as d:
        key = (await db.execute(select(ApiKeyORM).where(
            ApiKeyORM.id == key_id, ApiKeyORM.organization_id == company_id))).scalar_one_or_none()
        if not key:
            raise PlatformRuleError("api_key_not_found", 404, "API key not found")
        d.before = {"is_active": key.is_active, "revoked_at": str(key.revoked_at)}
        key.is_active = False
        key.revoked_at = utc_now()
        d.after = {"is_active": False}
    return {"key_id": key_id, "company_id": company_id, "revoked": True}


@router.get("/companies/{company_id}/api-keys")
async def list_company_keys(company_id: str, db: AsyncSession = Depends(get_db),
                            ctx: dict = Depends(require_platform_permission(P.API_KEYS_READ))):
    keys = (await db.execute(select(ApiKeyORM).where(ApiKeyORM.organization_id == company_id)
                             .order_by(ApiKeyORM.created_at.desc()))).scalars().all()
    await svc.audit_read(db, ctx, "api_keys", target_type="organization", target_id=company_id, company_id=company_id)
    return [{
        "id": k.id, "name": k.name, "key_prefix": k.key_prefix, "scopes": k.scopes, "environment": k.environment,
        "is_active": k.is_active,
        "last_used_at": k.last_used_at.isoformat() if k.last_used_at else None,
        "expires_at": k.expires_at.isoformat() if k.expires_at else None,
        "revoked_at": k.revoked_at.isoformat() if k.revoked_at else None,
        "created_at": k.created_at.isoformat(),
    } for k in keys]


@router.get("/companies/{company_id}/requests")
async def company_requests(company_id: str, days: int = Query(30, ge=1, le=90), db: AsyncSession = Depends(get_db),
                           ctx: dict = Depends(require_platform_permission(P.REQUESTS_READ))):
    """Request-log metadata (route templates, status, timing): no query strings or bodies."""
    out = await get_api_request_summary(db, company_id, days=days)
    await svc.audit_read(db, ctx, "requests", target_type="organization", target_id=company_id,
                         company_id=company_id, params={"days": days})
    return out


# ── Platform audit trail ─────────────────────────────────────────────────────

def _audit_filters(company_id, action, outcome, admin_id, target_type, target_id, date_from, date_to) -> dict:
    if outcome is not None and outcome not in pr.AUDIT_OUTCOMES:
        raise PlatformRuleError("invalid_outcome", 422, f"outcome must be one of {list(pr.AUDIT_OUTCOMES)}")
    return {"company_id": company_id, "action": action, "outcome": outcome, "admin_id": admin_id,
            "target_type": target_type, "target_id": target_id,
            "date_from": _naive_utc(date_from) if date_from else None,
            "date_to": _naive_utc(date_to) if date_to else None}


@router.get("/audit")
async def platform_audit(
    page: int = Query(1, ge=1),
    page_size: int = Query(25, ge=1, le=100),
    company_id: str | None = Query(None),
    action: str | None = Query(None, max_length=100),
    outcome: str | None = Query(None),
    admin_id: str | None = Query(None),
    target_type: str | None = Query(None, max_length=64),
    target_id: str | None = Query(None, max_length=255),
    date_from: _dt | None = Query(None, alias="from"),
    date_to: _dt | None = Query(None, alias="to"),
    db: AsyncSession = Depends(get_db),
    _ctx: dict = Depends(require_platform_permission(P.AUDIT_READ)),
):
    filters = _audit_filters(company_id, action, outcome, admin_id, target_type, target_id, date_from, date_to)
    items, total, pages = await svc.list_platform_audit(db, page=page, page_size=page_size, **filters)
    return {"items": [svc.audit_dict(e) for e in items], "total": total, "page": page,
            "page_size": page_size, "pages": pages}


@router.get("/audit/export")
async def export_platform_audit(
    date_from: _dt = Query(..., alias="from"),
    date_to: _dt = Query(..., alias="to"),
    company_id: str | None = Query(None),
    action: str | None = Query(None, max_length=100),
    db: AsyncSession = Depends(get_db),
    ctx: dict = Depends(require_platform_permission(P.AUDIT_EXPORT, elevated=True)),
):
    """JSON Lines, oldest first; at most 366 days and 100 000 rows. The export itself is audited."""
    start, end = _naive_utc(date_from), _naive_utc(date_to)
    if end <= start or end - start > timedelta(days=pr.AUDIT_EXPORT_MAX_DAYS):
        raise PlatformRuleError("invalid_range", 422)
    async with svc.audited(db, ctx, action="audit.exported", target_type="platform_audit", target_id="export",
                           company_id=company_id) as d:
        rows = await svc.export_platform_audit(db, company_id=company_id, action=action, date_from=start, date_to=end)
        lines = [json.dumps(svc.audit_dict(r), default=str) + "\n" for r in rows]
        d.after = {"from": start.isoformat(), "to": end.isoformat(), "company_id": company_id, "action": action,
                   "rows": len(lines)}

    def stream():
        yield from lines

    filename = f"platform-audit-{start:%Y%m%d}-{end:%Y%m%d}.jsonl"
    return StreamingResponse(stream(), media_type="application/x-ndjson",
                             headers={"Content-Disposition": f'attachment; filename="{filename}"'})


# ── Platform-wide users ──────────────────────────────────────────────────────

@router.get("/users")
async def list_platform_users(
    company_id: str | None = Query(default=None),
    q: str | None = Query(default=None, max_length=200, description="Case-insensitive email/name search"),
    page: int = Query(default=1, ge=1),
    page_size: int = Query(default=50, ge=1, le=200),
    db: AsyncSession = Depends(get_db),
    ctx: dict = Depends(require_platform_permission(P.USERS_READ)),
):
    """Platform-wide user listing (never credentials). Audited as ``read.users``."""
    where = []
    if company_id:
        where.append(UserORM.organization_id == company_id)
    if q:
        like = f"%{q.strip().lower()}%"
        where.append(func.lower(UserORM.email).like(like) | func.lower(UserORM.name).like(like))
    total = await _count(db, UserORM, *where)
    rows = (await db.execute(select(UserORM).where(*where).order_by(UserORM.created_at.desc())
                             .limit(page_size).offset((page - 1) * page_size))).scalars().all()
    await svc.audit_read(db, ctx, "users", target_type="organization", target_id=company_id or "*",
                         company_id=company_id, params={"q": bool(q), "page": page})
    return {"items": [_fmt_user(u) for u in rows], "total": total, "page": page, "page_size": page_size,
            "pages": max(1, math.ceil(total / page_size))}


# ── Usage: prices and reconciliation (doc 16) ────────────────────────────────

from app.services import usage_service  # noqa: E402


class ModelPriceCreate(BaseModel):
    model: str = Field(..., min_length=1, max_length=100)
    input_per_1m: str = Field(..., max_length=20, description="USD per 1M input tokens, up to 6 decimals")
    output_per_1m: str = Field(..., max_length=20, description="USD per 1M output tokens, up to 6 decimals")
    effective_from: _dt | None = None
    source: str | None = Field(None, max_length=500)
    reason: str = Reason


@router.get("/model-prices")
async def list_model_prices(model: str | None = Query(None, max_length=100), db: AsyncSession = Depends(get_db),
                            _ctx: dict = Depends(require_platform_permission(P.MODEL_PRICES_READ))):
    return {"items": [usage_service.price_dict(p) for p in await usage_service.list_prices(db, model)]}


@router.post("/model-prices", status_code=201)
async def add_model_price(body: ModelPriceCreate, db: AsyncSession = Depends(get_db),
                          ctx: dict = Depends(require_platform_permission(P.MODEL_PRICES_MANAGE))):
    """Add a price row. Existing rows are never edited; the newest effective_from applies."""
    async with svc.audited(db, ctx, action="model_price.added", target_type="model_price", target_id=body.model,
                           reason=body.reason) as d:
        price = await usage_service.add_price(
            db, model=body.model, input_per_1m=body.input_per_1m, output_per_1m=body.output_per_1m,
            effective_from=body.effective_from, source=body.source, created_by=ctx["admin_id"],
        )
        out = usage_service.price_dict(price)
        d.target_id, d.after = price.id, out
    return out


class ReconcileRequest(BaseModel):
    reason: str = Reason


@router.post("/companies/{company_id}/usage/reconcile")
async def reconcile_company_usage(company_id: str, body: ReconcileRequest,
                                  period: str | None = Query(None, max_length=7), db: AsyncSession = Depends(get_db),
                                  ctx: dict = Depends(require_platform_permission(P.USAGE_RECONCILE))):
    """Recompute one period's totals from the ledgers; differences become adjustment events."""
    await _get_org_or_404(db, company_id)
    period = period or usage_service.get_current_period()
    try:
        result = await usage_service.reconcile_usage(db, company_id, period, reason=body.reason, actor=ctx["admin_id"])
    except Exception as exc:
        outcome, code = svc._outcome_of(exc)
        await svc.record_outcome(db, ctx, action="usage.reconciled", target_type="usage_record",
                                 target_id=f"{company_id}:{period}", company_id=company_id, outcome=outcome,
                                 code=code, reason=body.reason)
        raise
    await svc.record_platform_audit(
        db, actor_admin_id=ctx["admin_id"], action="usage.reconciled", target_type="usage_record",
        target_id=f"{company_id}:{result['period']}", company_id=company_id, reason=body.reason,
        after_state={"differences": result["differences"], "adjustment_id": result["adjustment_id"],
                     "priced_events": result["priced_events"]}, ctx=ctx,
    )
    return result
