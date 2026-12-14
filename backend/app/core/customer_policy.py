"""Customer business rules (doc 15) — the single source of truth.

Identity: a customer is one person per (organization, environment, email). Emails
are normalised (NFKC, trimmed, lowercased) and validated by ``app.core.identity``.
``external_id`` is an optional second key, unique per (organization, environment).

Lifecycle: active → archived ↔ active; active/archived → merged (into another
customer of the same organization and environment); any → erased (personal data
removed, history kept).
"""
from __future__ import annotations

import json
import re
from typing import Any

from app.core.identity import IdentityValidationError, normalize_email, validate_email
from app.core.ticket_policy import TicketRuleError

# ── Status / environment ──────────────────────────────────────────────────────

ACTIVE = "active"
ARCHIVED = "archived"
MERGED = "merged"
ERASED = "erased"
STATUSES = (ACTIVE, ARCHIVED, MERGED, ERASED)
LIVE_STATUSES = (ACTIVE, ARCHIVED)          # matchable, editable, linkable

TEST = "test"
PRODUCTION = "production"
ENVIRONMENTS = (TEST, PRODUCTION)

# Channels without an API key environment always create production customers.
WIDGET_ENVIRONMENT = PRODUCTION
EMAIL_ENVIRONMENT = PRODUCTION

SOURCES = ("portal", "api", "widget", "email_gmail", "email_outlook", "ticket")

# ── Field limits ──────────────────────────────────────────────────────────────

NAME_MAX = 200
COMPANY_MAX = 200
EXTERNAL_ID_MAX = 255
METADATA_MAX_BYTES = 16 * 1024
SEARCH_MAX = 200
PAGE_SIZE_DEFAULT = 25
PAGE_SIZE_MAX = 100
MERGE_CHAIN_MAX = 10

ERASED_NAME = "Erased customer"
SORTS = {"created_at_desc", "created_at_asc", "name_asc"}
LIST_STATUS_FILTERS = (*STATUSES, "all")

_ANGLE_ADDR = re.compile(r"\s*<[^<>]*@[^<>]*>\s*$")


def erased_email(customer_id: str) -> str:
    return f"erased+{customer_id.lower()}@invalid"


def clean_email(raw: str | None) -> str:
    """Validated, normalised email; 422 ``invalid_email`` otherwise."""
    try:
        return validate_email(raw)
    except IdentityValidationError as exc:
        raise CustomerRuleError("invalid_email", 422, message=exc.message)


def clean_name(raw: str | None, email: str | None = None) -> str:
    """Collapse whitespace, drop a trailing ``<address>``, clip to 200.

    Empty (or just the address) → the part of the email before ``@``.
    """
    name = _ANGLE_ADDR.sub("", " ".join((raw or "").split())).strip().strip('"').strip()
    if email and normalize_email(name) == email:
        name = ""
    if not name and email:
        name = email.split("@", 1)[0]
    return name[:NAME_MAX]


def clean_optional(raw: str | None, max_len: int, field: str) -> str | None:
    """Trimmed text, ``None`` when empty; 422 when longer than ``max_len``."""
    if raw is None:
        return None
    value = " ".join(str(raw).split()) if field != "external_id" else str(raw).strip()
    if not value:
        return None
    if len(value) > max_len:
        raise CustomerRuleError(
            "validation_error", 422,
            message=f"{field}: at most {max_len} characters.",
            field_errors={field: f"At most {max_len} characters."},
        )
    return value


def clean_external_id(raw: str | None) -> str | None:
    return clean_optional(raw, EXTERNAL_ID_MAX, "external_id")


def clean_company(raw: str | None) -> str | None:
    return clean_optional(raw, COMPANY_MAX, "company")


def clean_metadata(raw: Any) -> dict | None:
    """A JSON object with string keys, at most 16 KB serialised."""
    if raw is None:
        return None
    if not isinstance(raw, dict) or not all(isinstance(k, str) for k in raw):
        raise CustomerRuleError("validation_error", 422, message="metadata: must be a JSON object.",
                                field_errors={"metadata": "Must be a JSON object with string keys."})
    try:
        size = len(json.dumps(raw, separators=(",", ":"), ensure_ascii=False).encode("utf-8"))
    except (TypeError, ValueError):
        raise CustomerRuleError("validation_error", 422, message="metadata: must be JSON.",
                                field_errors={"metadata": "Must be JSON."})
    if size > METADATA_MAX_BYTES:
        raise CustomerRuleError("validation_error", 422,
                                message=f"metadata: at most {METADATA_MAX_BYTES // 1024} KB.",
                                field_errors={"metadata": f"At most {METADATA_MAX_BYTES} bytes."})
    return raw


def clean_environment(raw: str | None) -> str:
    env = (raw or PRODUCTION).strip().lower()
    if env not in ENVIRONMENTS:
        raise CustomerRuleError("validation_error", 422, message="environment: test or production.",
                                field_errors={"environment": "Must be test or production."})
    return env


# ── Errors ────────────────────────────────────────────────────────────────────

MESSAGES = {
    "customer_not_found": "Customer not found.",
    "customer_exists": "A customer with this email or external id already exists.",
    "customer_identity_conflict": "The external id and the email belong to different customers.",
    "customer_merged": "This customer was merged into another customer.",
    "customer_erased": "This customer was erased.",
    "invalid_email": "A valid email address is required.",
    "invalid_merge": "These customers cannot be merged.",
    "invalid_customer": "Customer not found in this organization and environment.",
}


class CustomerRuleError(TicketRuleError):
    """Same envelope and handler as ticket rule errors (``app/main.py``)."""

    def __init__(self, code: str, status_code: int = 409, message: str | None = None, **extra):
        super().__init__(code, status_code, message or MESSAGES.get(code, code), **extra)
