"""Ticket business rules (doc 14): the single source for statuses, transitions,
limits, SLA targets, sender rules and error codes.

Every ticket write path (portal, /v1, widget, email, AI services and tools)
goes through ``app.services.ticket_service``, which applies these rules.
"""
from __future__ import annotations

from dataclasses import dataclass, field
from datetime import datetime, timedelta
from uuid import uuid4

# ── Statuses and transitions ──────────────────────────────────────────────────

OPEN = "open"
IN_PROGRESS = "in_progress"
WAITING = "waiting_on_customer"
RESOLVED = "resolved"
CLOSED = "closed"

STATUSES = (OPEN, IN_PROGRESS, WAITING, RESOLVED, CLOSED)
ACTIVE_STATUSES = (OPEN, IN_PROGRESS, WAITING)
DONE_STATUSES = (RESOLVED, CLOSED)

# Transitions allowed by PATCH, the dedicated endpoints, AI actions and tools.
# closed → open is only possible through ``reopen`` (see REOPEN_FROM_CLOSED).
TRANSITIONS: dict[str, frozenset[str]] = {
    OPEN: frozenset({IN_PROGRESS, WAITING, RESOLVED, CLOSED}),
    IN_PROGRESS: frozenset({OPEN, WAITING, RESOLVED, CLOSED}),
    WAITING: frozenset({OPEN, IN_PROGRESS, RESOLVED, CLOSED}),
    RESOLVED: frozenset({CLOSED, OPEN, IN_PROGRESS}),
    CLOSED: frozenset(),
}
REOPEN_WINDOW_DAYS = 30


def is_reopen(old: str, new: str) -> bool:
    return old in DONE_STATUSES and new in ACTIVE_STATUSES


def can_transition(old: str, new: str, *, via_reopen: bool = False) -> bool:
    if via_reopen and old == CLOSED:
        return new == OPEN
    return new in TRANSITIONS.get(old, frozenset())


# ── Priorities, categories, sources ───────────────────────────────────────────

PRIORITIES = ("low", "medium", "high", "critical")
CATEGORIES = ("billing", "technical", "general", "account")
SOURCES = ("manual", "api", "widget", "email_gmail", "email_outlook")
EMAIL_SOURCES = ("email_gmail", "email_outlook")
# Doc 19: customer channels get a 10 % soft overage on the monthly ticket limit.
INBOUND_SOURCES = ("widget", *EMAIL_SOURCES)
ENVIRONMENTS = ("test", "production")

# SLA: resolution due, counted from created_at.
SLA_HOURS = {"critical": 4, "high": 24, "medium": 72, "low": 120}


def sla_due(created_at: datetime, priority: str) -> datetime:
    return created_at + timedelta(hours=SLA_HOURS.get(priority, SLA_HOURS["medium"]))


def escalated_priority(priority: str) -> str:
    try:
        i = PRIORITIES.index(priority)
    except ValueError:
        return "high"
    return PRIORITIES[min(i + 1, len(PRIORITIES) - 1)]


# ── Input limits ──────────────────────────────────────────────────────────────

TITLE_MAX = 200
BODY_MAX = 20_000
SEARCH_MAX = 200
NAME_MAX = 200
NO_SUBJECT = "(no subject)"


def clip_title(value: str | None, fallback: str = NO_SUBJECT) -> str:
    """For internal callers (email, widget) whose input is not user-validated."""
    text = " ".join((value or "").split())
    return (text or fallback)[:TITLE_MAX]


def clip_body(value: str | None, fallback: str = "(empty message)") -> str:
    text = (value or "").strip()
    return (text or fallback)[:BODY_MAX]


# ── Senders, actors, assignment ───────────────────────────────────────────────

SENDER_AGENT = "agent"
SENDER_CUSTOMER = "customer"
SENDER_AI = "ai"
SENDER_SYSTEM = "system"
SENDER_TYPES = (SENDER_AGENT, SENDER_CUSTOMER, SENDER_AI, SENDER_SYSTEM)
# Who may write internal notes.
INTERNAL_NOTE_SENDERS = (SENDER_AGENT, SENDER_AI, SENDER_SYSTEM)
# Customer-visible messages from these senders count as a first response and
# are emailed on email tickets.
RESPONDER_SENDERS = (SENDER_AGENT, SENDER_AI)

ACTOR_API_KEY = "api_key"
ACTOR_TYPES = (SENDER_AGENT, SENDER_CUSTOMER, SENDER_AI, SENDER_SYSTEM, ACTOR_API_KEY)

ASSIGNABLE_ROLES = ("admin", "developer")

DELIVERY_SENT = "sent"
DELIVERY_FAILED = "failed"


@dataclass(frozen=True)
class Actor:
    """Who performs a ticket change. Never taken from the request body."""

    type: str
    user_id: str | None = None
    customer_id: str | None = None
    api_key_id: str | None = None
    metadata: dict = field(default_factory=dict)

    @classmethod
    def from_principal(cls, principal: dict | None) -> "Actor":
        if not principal:
            return cls.system()
        if principal.get("auth_method") == "api_key" or principal.get("key_id"):
            return cls(ACTOR_API_KEY, api_key_id=principal.get("key_id"))
        return cls(SENDER_AGENT, user_id=principal.get("user_id"))

    @classmethod
    def system(cls, **metadata) -> "Actor":
        return cls(SENDER_SYSTEM, metadata=metadata)

    @classmethod
    def ai(cls, **metadata) -> "Actor":
        return cls(SENDER_AI, metadata=metadata)

    @classmethod
    def customer(cls, customer_id: str | None) -> "Actor":
        return cls(SENDER_CUSTOMER, customer_id=customer_id)

    @property
    def sender_type(self) -> str:
        # An API key writes as the integrating company's agent side.
        return SENDER_AGENT if self.type == ACTOR_API_KEY else self.type

    def event_metadata(self, extra: dict | None = None) -> dict | None:
        data = dict(self.metadata)
        if self.api_key_id:
            data["api_key_id"] = self.api_key_id
        if self.customer_id:
            data["customer_id"] = self.customer_id
        if extra:
            data.update(extra)
        return data or None


# ── Ids ───────────────────────────────────────────────────────────────────────

TICKET_ID_ATTEMPTS = 3


def new_ticket_id() -> str:
    return f"TKT-{uuid4().hex[:10].upper()}"


# ── Idempotency ───────────────────────────────────────────────────────────────

IDEMPOTENCY_TTL_HOURS = 24
IDEMPOTENCY_KEY_MAX = 255


# ── Errors ────────────────────────────────────────────────────────────────────

MESSAGES = {
    "ticket_not_found": "Ticket not found.",
    "invalid_status_transition": "This status change is not allowed.",
    "ticket_closed": "This ticket is closed. Reopen it before adding messages.",
    "ticket_closed_final": f"Closed tickets can only be reopened within {REOPEN_WINDOW_DAYS} days.",
    "invalid_assignee": "The assignee must be an active admin or developer of this organization.",
    "invalid_customer": "Customer not found in this organization.",
    "internal_not_allowed": "Customers cannot write internal notes.",
    "idempotency_key_reused": "This Idempotency-Key was already used with a different request.",
    "invalid_idempotency_key": f"Idempotency-Key must be 1-{IDEMPOTENCY_KEY_MAX} visible characters.",
    "ticket_id_unavailable": "Could not allocate a ticket id. Please retry.",
}


class TicketRuleError(Exception):
    """A business-rule violation; rendered as {"detail": {"code", "message", ...}}."""

    def __init__(self, code: str, status_code: int = 409, message: str | None = None, **extra):
        self.code = code
        self.status_code = status_code
        self.message = message or MESSAGES.get(code, code)
        self.extra = extra
        super().__init__(self.message)

    def detail(self) -> dict:
        return {"code": self.code, "message": self.message, **self.extra}
