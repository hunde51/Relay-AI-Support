"""Shared identity validation utilities.

Single source of truth for email normalization and password policy across
signup, login, invitation acceptance, and password reset.

The validators are pure: they raise ``IdentityValidationError`` and never
build HTTP responses. Routers translate the error into the standard API
error envelope (see ``app.core.errors.api_error``) so the same rules can be
reused from services and tests.
"""
from __future__ import annotations

import unicodedata

from email_validator import EmailNotValidError
from email_validator import validate_email as _check_email_syntax

# bcrypt hashes at most 72 bytes of input and the installed bcrypt 4.x
# silently truncates anything longer. Reject instead of truncating.
PASSWORD_MIN_LENGTH = 8
PASSWORD_MAX_BYTES = 72
EMAIL_MAX_LENGTH = 254
PERSON_NAME_MAX_LENGTH = 100


class IdentityValidationError(ValueError):
    """An identity input failed validation."""

    def __init__(self, code: str, message: str) -> None:
        super().__init__(message)
        self.code = code
        self.message = message


def normalize_email(raw: str | None) -> str:
    """Trim and lowercase an email address (NFKC-normalized).

    Every database lookup and write of a user email goes through this
    function, so 'User@Example.com ' and 'user@example.com' are one identity.
    """
    if not raw:
        return ""
    return unicodedata.normalize("NFKC", raw).strip().lower()


def validate_email(raw: str | None) -> str:
    """Normalize and syntactically validate an email. Returns the normalized value."""
    email = normalize_email(raw)
    if not email or len(email) > EMAIL_MAX_LENGTH:
        raise IdentityValidationError("invalid_email", "A valid email address is required.")
    try:
        _check_email_syntax(email, check_deliverability=False)
    except EmailNotValidError:
        raise IdentityValidationError("invalid_email", "A valid email address is required.")
    return email


def validate_password(raw: str | None) -> str:
    """Enforce the password policy. Returns the password unchanged.

    - At least ``PASSWORD_MIN_LENGTH`` characters.
    - At most ``PASSWORD_MAX_BYTES`` bytes of UTF-8 (bcrypt input limit) —
      rejected, never truncated.
    """
    if raw is None or len(raw) < PASSWORD_MIN_LENGTH:
        raise IdentityValidationError(
            "invalid_password",
            f"Password must be at least {PASSWORD_MIN_LENGTH} characters.",
        )
    if len(raw.encode("utf-8")) > PASSWORD_MAX_BYTES:
        raise IdentityValidationError(
            "invalid_password",
            f"Password must be at most {PASSWORD_MAX_BYTES} bytes.",
        )
    return raw


def validate_person_name(raw: str | None) -> str:
    """Collapse whitespace and require 1..PERSON_NAME_MAX_LENGTH characters."""
    name = " ".join(unicodedata.normalize("NFKC", raw or "").split())
    if not name:
        raise IdentityValidationError("invalid_name", "Your name is required.")
    if len(name) > PERSON_NAME_MAX_LENGTH:
        raise IdentityValidationError(
            "invalid_name", f"Name must be at most {PERSON_NAME_MAX_LENGTH} characters."
        )
    return name


def password_exceeds_bcrypt_limit(raw: str | None) -> bool:
    """True when the input cannot be hashed by bcrypt without truncation."""
    return raw is not None and len(raw.encode("utf-8")) > PASSWORD_MAX_BYTES
