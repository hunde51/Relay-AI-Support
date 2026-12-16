"""Platform-administration roles, permissions and rules (doc 20).

Platform admins are RelayAI operators (``platform_admins``), never company users. Each admin has
one role; each platform route declares the one permission it needs
(``require_platform_permission``). ``platform_admins.permissions`` (the old JSON list) is no
longer read.
"""
from __future__ import annotations

import hashlib
from datetime import timedelta
from enum import Enum

from app.core.ticket_policy import TicketRuleError


class PlatformRole(str, Enum):
    SUPERADMIN = "superadmin"
    OPERATOR = "operator"
    SUPPORT = "support"
    READONLY = "readonly"


ROLES = tuple(r.value for r in PlatformRole)


class PlatformPermission(str, Enum):
    # readonly
    OVERVIEW_READ = "overview.read"
    COMPANIES_READ = "companies.read"          # list + detail (emails masked without USERS_READ)
    PLANS_READ = "plans.read"
    # support
    USERS_READ = "users.read"                  # company users with emails
    API_KEYS_READ = "api_keys.read"            # key metadata, never secrets
    REQUESTS_READ = "requests.read"            # request-log metadata, never bodies
    BILLING_READ = "billing.read"              # Stripe event list, AI-cost alerts
    MODEL_PRICES_READ = "model_prices.read"
    # operator
    COMPANIES_SUSPEND = "companies.suspend"    # suspend / restore
    PLAN_MANAGE = "plan.manage"                # plan, limits
    BILLING_MANAGE = "billing.manage"          # billing source, grace, sync
    API_KEYS_REVOKE = "api_keys.revoke"
    USAGE_RECONCILE = "usage.reconcile"
    MODEL_PRICES_MANAGE = "model_prices.manage"
    # superadmin
    ADMINS_MANAGE = "admins.manage"
    RECOVERY = "recovery"                      # recover-admin, owner reassignment
    CLOSURE_MANAGE = "closure.manage"          # schedule / cancel / finalize
    LEGAL_HOLD = "legal_hold"
    AUDIT_READ = "audit.read"
    AUDIT_EXPORT = "audit.export"
    APPROVALS = "approvals"                    # list, approve, reject, cancel


P = PlatformPermission

_READONLY = frozenset({P.OVERVIEW_READ, P.COMPANIES_READ, P.PLANS_READ})
_SUPPORT = _READONLY | {P.USERS_READ, P.API_KEYS_READ, P.REQUESTS_READ, P.BILLING_READ, P.MODEL_PRICES_READ}
_OPERATOR = _SUPPORT | {P.COMPANIES_SUSPEND, P.PLAN_MANAGE, P.BILLING_MANAGE, P.API_KEYS_REVOKE,
                        P.USAGE_RECONCILE, P.MODEL_PRICES_MANAGE}
_SUPERADMIN = frozenset(PlatformPermission)

ROLE_PERMISSIONS: dict[str, frozenset[PlatformPermission]] = {
    PlatformRole.READONLY.value: frozenset(_READONLY),
    PlatformRole.SUPPORT.value: frozenset(_SUPPORT),
    PlatformRole.OPERATOR.value: frozenset(_OPERATOR),
    PlatformRole.SUPERADMIN.value: _SUPERADMIN,
}


def has_permission(role: str | None, permission: PlatformPermission) -> bool:
    return permission in ROLE_PERMISSIONS.get(role or "", frozenset())


def permissions_for(role: str | None) -> list[str]:
    return sorted(p.value for p in ROLE_PERMISSIONS.get(role or "", frozenset()))


# ── Sessions, MFA, step-up ───────────────────────────────────────────────────

SESSION_TTL = timedelta(hours=8)
MFA_TOKEN_TTL = timedelta(minutes=5)
REAUTH_TTL = timedelta(minutes=10)
REAUTH_HEADER = "X-Platform-Reauth"
LOGIN_MAX_FAILURES = 10
LOGIN_WINDOW_SECONDS = 15 * 60
LOGIN_LOCKOUT_SECONDS = 15 * 60
RECOVERY_CODE_COUNT = 10
PASSWORD_MIN_LENGTH = 12
INVITATION_TTL = timedelta(hours=72)
MFA_ISSUER = "RelayAI Platform"

# ── Reasons, approvals, retention ────────────────────────────────────────────

REASON_MIN, REASON_MAX = 10, 500
RECOVERY_REASON_MIN = 20
EVIDENCE_MAX = 200
CUSTOMER_MESSAGE_MIN, CUSTOMER_MESSAGE_MAX = 10, 1000
APPROVAL_TTL = timedelta(hours=24)
SINGLE_SUPERADMIN_DELAY = timedelta(hours=24)
AUDIT_RETENTION = timedelta(days=730)          # 24 months
AUDIT_EXPORT_MAX_DAYS = 366
AUDIT_EXPORT_MAX_ROWS = 100_000
CLOSURE_GRACE = timedelta(days=30)
SUSPENDED_EMAIL_MAX_AGE = timedelta(days=30)
EXPORT_TTL = timedelta(days=7)

# Approval statuses. pending → approved → executed (two-person); scheduled → executed (single
# superadmin, after a 24 h delay); rejected, expired and canceled are final.
APPROVAL_STATUSES = ("pending", "approved", "rejected", "expired", "executed", "scheduled", "canceled",
                     "failed")
APPROVAL_OPEN = ("pending", "scheduled")
# Actions that need a second superadmin (or the single-superadmin delay).
APPROVAL_ACTIONS = ("company.finalize_closure", "company.force_owner_reassign", "admin.grant_superadmin")

AUDIT_OUTCOMES = ("success", "refused", "failed")

ORG_STATUSES = ("active", "suspended", "closing", "closed")
# Statuses in which the company has no normal access (portal, /v1, widget, jobs).
ORG_BLOCKED = ("suspended", "closing", "closed")

EXPORT_STATUSES = ("queued", "running", "ready", "failed", "expired")


MESSAGES = {
    "platform_auth_required": "Platform admin authentication required.",
    "platform_session_invalid": "Your platform session has ended. Please sign in again.",
    "platform_forbidden": "Your platform role does not allow this action.",
    "invalid_credentials": "Invalid email or password.",
    "too_many_attempts": "Too many failed attempts. Try again later.",
    "mfa_required": "Enter the code from your authenticator app.",
    "mfa_invalid": "The code is invalid or was already used.",
    "mfa_not_enrolled": "Set up two-factor authentication first.",
    "mfa_already_enrolled": "Two-factor authentication is already set up.",
    "mfa_token_invalid": "The sign-in step has expired. Please sign in again.",
    "reauth_required": "Confirm your password (and code) to continue.",
    "reason_required": "Give a reason of 10 to 500 characters.",
    "evidence_required": "Give an evidence reference (support ticket or verification reference).",
    "bootstrap_disabled": "Not found.",
    "bootstrap_invalid_secret": "Invalid bootstrap secret.",
    "already_bootstrapped": "A platform admin already exists. Sign in instead.",
    "admin_not_found": "Platform admin not found.",
    "admin_exists": "A platform admin with this email already exists.",
    "invalid_role": f"Role must be one of {', '.join(ROLES)}.",
    "cannot_change_self": "You cannot change your own role or deactivate yourself.",
    "last_superadmin": "At least one active superadmin must remain.",
    "invitation_invalid": "This invitation is invalid or has expired.",
    "weak_password": f"Use at least {PASSWORD_MIN_LENGTH} characters.",
    "approval_not_found": "Approval request not found.",
    "approval_not_pending": "This request is no longer pending.",
    "approval_self": "Another superadmin must approve this request.",
    "approval_expired": "This request has expired.",
    "company_not_found": "Company not found.",
    "invalid_status_transition": "The company is not in a state that allows this action.",
    "legal_hold": "The company is under legal hold; closure purges are blocked.",
    "owner_active": "The current owner is still an active admin. Use force (needs approval).",
    "active_admin_exists": "The company has an active admin; recover-admin is for companies without one.",
    "user_not_found": "User not found in this company.",
    "invalid_range": f"Give from < to, at most {AUDIT_EXPORT_MAX_DAYS} days apart.",
    "export_too_large": "Too many entries for one export; narrow the range or filters.",
    "export_in_progress": "An export is already being prepared.",
    "invalid_email": "A valid email address is required.",
    "invalid_status": "Unknown status filter.",
    "invalid_outcome": "Unknown outcome filter.",
    "api_key_not_found": "API key not found.",
    "organization_suspended": "This account is suspended.",
    "support_unavailable": "Support is temporarily unavailable.",
    "audit_immutable": "Platform audit entries cannot be changed or deleted.",
}


class PlatformRuleError(TicketRuleError):
    """A platform rule violation: rendered as {"detail": {code, message, ...}} with its status."""

    def __init__(self, code: str, status_code: int = 422, message: str | None = None, *,
                 headers: dict | None = None, **extra):
        super().__init__(code, status_code, message or MESSAGES.get(code, code.replace("_", " ")), **extra)
        self.headers = headers


def mask_email(email: str | None) -> str | None:
    """a***@domain — what readonly admins see."""
    if not email or "@" not in email:
        return email
    local, domain = email.split("@", 1)
    return f"{local[:1]}***@{domain}"


def email_fingerprint(email: str | None) -> str | None:
    if not email:
        return None
    return hashlib.sha256(email.strip().lower().encode()).hexdigest()[:16]


def mfa_required(settings) -> bool:
    explicit = getattr(settings, "PLATFORM_ADMIN_MFA_REQUIRED", None)
    if explicit is not None:
        return bool(explicit)
    return str(getattr(settings, "ENVIRONMENT", "development")).lower() == "production"
