"""Team-management rules (doc 18): owner, seats, invitation delivery, throttles.

Rule violations raise ``TeamRuleError`` — a ``TicketRuleError`` subclass, so the global handler
in ``app/main.py`` renders ``{"detail": {"code", "message", ...extra}}`` with the right status.
Services roll back their transaction (releasing ``lock_organization``) before raising.
"""
from __future__ import annotations

from datetime import timedelta

from app.core.ticket_policy import TicketRuleError

# ── Invitation delivery ──────────────────────────────────────────────────────
EMAIL_PENDING_SEND = "pending_send"
EMAIL_SENT = "sent"
EMAIL_FAILED = "failed"
EMAIL_NOT_CONFIGURED = "not_configured"
EMAIL_STATUSES = (EMAIL_PENDING_SEND, EMAIL_SENT, EMAIL_FAILED, EMAIL_NOT_CONFIGURED)

RESEND_MIN_INTERVAL = timedelta(seconds=60)
RESEND_WINDOW = timedelta(hours=24)
RESEND_MAX_PER_WINDOW = 5
INVITATIONS_PER_HOUR = 50
INVITATION_ANONYMISE_AFTER = timedelta(days=90)

# ── Member lists ─────────────────────────────────────────────────────────────
PAGE_SIZE_DEFAULT = 25
PAGE_SIZE_MAX = 100
SEARCH_MAX_LENGTH = 200
MEMBER_SORTS = ("created_at_asc", "name_asc")

MESSAGES = {
    "owner_required": "Only the organization owner can do this.",
    "owner_protected": "The organization owner can't be demoted, deactivated or removed. "
                       "Transfer ownership first.",
    "invalid_password": "Your password is incorrect.",
    "invalid_new_owner": "The new owner must be another active admin of this organization.",
    "seat_limit_reached": "All seats on your plan are in use. Remove a member, revoke an invitation "
                          "or ask RelayAI to raise your seat limit.",
    "organization_unavailable": "This organization is not accepting new members right now.",
    "invitation_resend_too_soon": "This invitation was just sent. Wait a minute before sending it again.",
    "invitation_resend_limit": "This invitation was sent too many times today. Copy the link instead, "
                               "or try again tomorrow.",
    "invitation_rate_limited": "Too many invitations were sent in the last hour. Try again later.",
    "invitation_not_found": "Invitation not found.",
    "invitation_already_accepted": "This invitation was already accepted.",
    "invitation_not_pending": "Only a pending invitation can be revoked.",
    "invitation_not_resendable": "This invitation can't be sent again; create a new invitation instead.",
    "limit_above_entitlement": "A company cap can't be higher than your plan's limit.",
    "invalid_limit": "Limits must be whole numbers of at least 1, or empty for no cap.",
    "plan_not_assignable": "This plan is a legacy plan and can't be assigned any more.",
    "invalid_plan": "Unknown plan.",
}

# Neutral on purpose: it must not reveal that the address belongs to an account (T7).
EMAIL_NOT_INVITABLE_MESSAGE = "This person can't be invited with this email. Ask them for a different one."


class TeamRuleError(TicketRuleError):
    def __init__(self, code: str, status_code: int = 409, message: str | None = None,
                 headers: dict[str, str] | None = None, **extra):
        super().__init__(code, status_code, message or MESSAGES.get(code, code), **extra)
        self.headers = headers
