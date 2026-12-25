"""One error shape for the public API (/v1).

Every /v1 error answers ``{"detail": ..., "error": {...}}``. ``detail`` is unchanged (a string for
some errors, an object for others), so existing integrations keep working. ``error`` is the same
for every error and is what the developer docs tell integrators to read:

    {"code": "missing_scope", "message": "tickets:write scope required", "status": 403,
     "request_id": "…", ...extras}

Extras: ``field_errors`` (422), ``scope`` (403 missing scope), ``retry_after`` (429), and any other
fields a rule error carried (e.g. ``customer_id`` on 409 ``customer_exists``).
"""
from __future__ import annotations

import re
from typing import Any, Mapping

from fastapi import Request

# The string details the /v1 routes raise, and their stable codes.
STRING_CODES = {
    "X-API-Key required": "api_key_required",
    "Invalid, expired or revoked API key": "invalid_api_key",
    "rate_limit_exceeded": "rate_limit_exceeded",
    "Ticket not found": "ticket_not_found",
    "Source not found": "source_not_found",
    "Not Found": "not_found",
    "Method Not Allowed": "method_not_allowed",
}
STRING_MESSAGES = {
    "rate_limit_exceeded": "Too many requests. Wait Retry-After seconds, then retry.",
    "Not Found": "No such endpoint.",
}
STATUS_CODES = {400: "bad_request", 401: "unauthorized", 403: "forbidden", 404: "not_found", 405: "method_not_allowed",
                409: "conflict", 422: "validation_error", 429: "rate_limit_exceeded", 500: "internal_error",
                503: "service_unavailable"}
_SCOPE = re.compile(r"^([a-z_]+:[a-z_]+) scope required$")


def is_v1(request: Request) -> bool:
    return request.url.path.startswith("/v1/") or request.url.path == "/v1"


def v1_error(request: Request, status: int, detail: Any, headers: Mapping[str, str] | None = None) -> dict:
    request_id = getattr(request.state, "request_id", None)
    extra: dict[str, Any] = {}
    if isinstance(detail, dict):
        code = str(detail.get("code") or STATUS_CODES.get(status, "error"))
        message = str(detail.get("message") or code)
        extra = {k: v for k, v in detail.items() if k not in ("code", "message", "request_id")}
        request_id = detail.get("request_id") or request_id
    else:
        text = str(detail) if detail is not None else ""
        scope = _SCOPE.match(text)
        if scope:
            code, extra = "missing_scope", {"scope": scope.group(1)}
        else:
            code = STRING_CODES.get(text, STATUS_CODES.get(status, "error"))
        message = STRING_MESSAGES.get(text, text or code)
    if status == 429 and headers and headers.get("Retry-After"):
        extra.setdefault("retry_after", int(headers["Retry-After"]))
    return {"code": code, "message": message, "status": status, "request_id": request_id, **extra}


def v1_error_body(request: Request, status: int, detail: Any, headers: Mapping[str, str] | None = None) -> dict:
    return {"detail": detail, "error": v1_error(request, status, detail, headers)}
